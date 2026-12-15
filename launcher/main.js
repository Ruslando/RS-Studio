// RS Studio's desktop window: installs RS Studio (setup.js) when it is not, starts the
// Python server (standalone.py --serve) and shows the app from it.
//   installed (electron-builder): the installation setup chose, else setup
//   npm start                     the checkout, with its .venv (development)
//   npm start -- --install-root <folder> [--version <v>] [--config <bootstrap-release.json>]
//                                 a version installed there (default: the default one), else setup
"use strict";
const { app, BrowserWindow, Menu, dialog, ipcMain, screen, session, shell } = require("electron");
const { execFile, spawn } = require("node:child_process");
const { createHash, randomUUID } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const readline = require("node:readline");
const { Setup } = require("./setup");

const repo = path.resolve(__dirname, "..");
const packaged = app.isPackaged;
// A packaged build brings the installer, its trust key, the setup page and its fonts
// (package.json, build.extraResources); a development run takes them from the checkout.
const bundled = (...parts) => path.join(process.resourcesPath, ...parts);
const explicitPython = process.env.RS_STUDIO_PYTHON || null;
const sourceVenvPython = (name) => path.join(repo, name, ...(process.platform === "win32" ? ["Scripts", "python.exe"] : ["bin", "python"]));
const python = explicitPython || sourceVenvPython(".venv");
const sourceRuntimeFile = path.join(repo, "runtime.json");
const sourceCudaStamp = path.join(repo, ".venv-cuda", ".rs-studio-cuda.json");
const SOURCE_CUDA_ARCHS = [50, 60, 70, 75, 80, 86, 90];
const SOURCE_CUDA_DRIVER_MIN = process.platform === "win32" ? [528, 33] : [525, 60];
let sourceVariant = null;   // "cpu" | "cuda" when running a source checkout without RS_STUDIO_PYTHON
let sourceCudaChild = null;
let sourceGpuCache = null;

function sourceLockHash() {
  try {
    return createHash("sha256").update(fs.readFileSync(path.join(repo, "uv.lock"))).digest("hex");
  } catch {
    return null;
  }
}

function sourceRuntimePreference() {
  try {
    const value = JSON.parse(fs.readFileSync(sourceRuntimeFile, "utf8"))?.runtime;
    return value === "cuda" || value === "cpu" ? value : null;
  } catch {
    return null;
  }
}

function writeSourceRuntimePreference(mode) {
  fs.writeFileSync(sourceRuntimeFile, JSON.stringify({ runtime: mode }, null, 2) + "\n");
}

function readSourceCudaStamp() {
  try {
    const data = JSON.parse(fs.readFileSync(sourceCudaStamp, "utf8"));
    return data && typeof data === "object" ? data : null;
  } catch {
    return null;
  }
}

function writeSourceCudaStamp() {
  fs.mkdirSync(path.dirname(sourceCudaStamp), { recursive: true });
  fs.writeFileSync(sourceCudaStamp, JSON.stringify({ lock_sha256: sourceLockHash() }, null, 2) + "\n");
}

function sourceCudaReady() {
  return fs.existsSync(sourceVenvPython(".venv-cuda")) && readSourceCudaStamp() !== null;
}

function sourceCudaUpToDate() {
  if (!sourceCudaReady()) return false;
  const current = sourceLockHash();
  return !current || readSourceCudaStamp()?.lock_sha256 === current;
}

function parseNvidiaSmi(output) {
  const runs = (arch) => SOURCE_CUDA_ARCHS.some((built) => Math.floor(built / 10) === Math.floor(arch / 10) && built <= arch);
  let best = null;
  for (const line of String(output || "").trim().split(/\r?\n/)) {
    const parts = line.split(",").map((part) => part.trim());
    if (parts.length < 4) continue;
    const [name, driverText, memoryText, capText] = parts;
    const driver = driverText.split(".").slice(0, 2).map((n) => Number.parseInt(n, 10));
    const memory = Math.trunc(Number.parseFloat(memoryText));
    const arch = Math.round(Number.parseFloat(capText) * 10);
    if (!name || driver.length < 2 || driver.some(Number.isNaN) || Number.isNaN(memory) || Number.isNaN(arch)) continue;
    const gpu = { name, driver, memory, arch };
    if (!best || (runs(gpu.arch) > runs(best.arch)) || (runs(gpu.arch) === runs(best.arch) && gpu.memory > best.memory)) {
      best = gpu;
    }
  }
  if (!best) return { useful: false, gpu: null, reason: "No NVIDIA graphics card found." };
  if (!runs(best.arch)) {
    const problem = best.arch > Math.max(...SOURCE_CUDA_ARCHS) ? "not supported by this CUDA build" : "too old for CUDA";
    return { useful: false, gpu: best.name, reason: `${best.name} is ${problem}.` };
  }
  const [minMajor, minMinor] = SOURCE_CUDA_DRIVER_MIN;
  if (best.driver[0] < minMajor || (best.driver[0] === minMajor && best.driver[1] < minMinor)) {
    return { useful: false, gpu: best.name, reason: `${best.name}: NVIDIA driver too old.` };
  }
  if (best.memory < 4096) {
    return { useful: true, gpu: best.name, reason: `${best.name} · ${(best.memory / 1024).toFixed(1)} GB (low VRAM)` };
  }
  return { useful: true, gpu: best.name, reason: `${best.name} · ${Math.round(best.memory / 1024)} GB` };
}

function sourceGpuCheck() {
  if (sourceGpuCache) return Promise.resolve(sourceGpuCache);
  if (process.platform === "darwin") {
    sourceGpuCache = { useful: false, gpu: null, reason: "NVIDIA CUDA is not available on macOS." };
    return Promise.resolve(sourceGpuCache);
  }
  const candidates = process.platform === "win32"
    ? ["nvidia-smi", path.join(process.env.SystemRoot || "C:\\Windows", "System32", "nvidia-smi.exe")]
    : ["nvidia-smi"];
  const args = ["--query-gpu=name,driver_version,memory.total,compute_cap", "--format=csv,noheader,nounits"];
  const tryAt = (index) => new Promise((resolve) => {
    if (index >= candidates.length) {
      resolve({ useful: false, gpu: null, reason: "No NVIDIA graphics card found." });
      return;
    }
    execFile(candidates[index], args, { timeout: 15000, windowsHide: true }, (error, stdout) => {
      if (error) resolve(tryAt(index + 1));
      else resolve(parseNvidiaSmi(stdout));
    });
  });
  return tryAt(0).then((result) => { sourceGpuCache = result; return result; });
}

function runSourceCudaSync(onStage) {
  const args = ["sync", "--no-group", "cpu", "--group", "cuda"];
  if (fs.existsSync(path.join(repo, "uv.lock"))) args.splice(1, 0, "--frozen");
  return new Promise((resolve, reject) => {
    const syncEnv = { ...process.env, UV_PROJECT_ENVIRONMENT: path.join(repo, ".venv-cuda") };
    delete syncEnv.VIRTUAL_ENV;
    const child = spawn("uv", args, {
      cwd: repo,
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
      env: syncEnv,
    });
    sourceCudaChild = child;
    let lastError = "";
    const handleLine = (line) => {
      const text = line.trim();
      if (!text) return;
      if (/^Downloading\b/i.test(text)) onStage?.("Downloading packages");
      else if (/^Prepared\b|^Installing\b|^Installed\b/i.test(text)) onStage?.("Installing packages");
      else if (/^Resolved\b|^Building\b|^Built\b/i.test(text)) onStage?.("Preparing packages");
      if (/^error:/i.test(text) || /^cause:/i.test(text)) lastError = text;
    };
    readline.createInterface({ input: child.stdout }).on("line", handleLine);
    readline.createInterface({ input: child.stderr }).on("line", (line) => {
      process.stderr.write(line + "\n");
      handleLine(line);
    });
    child.on("error", (error) => {
      if (sourceCudaChild === child) sourceCudaChild = null;
      reject(error.code === "ENOENT" ? new Error("uv was not found on PATH.") : error);
    });
    child.on("close", (code) => {
      if (sourceCudaChild === child) sourceCudaChild = null;
      if (code === 0) {
        writeSourceCudaStamp();
        resolve();
      } else {
        reject(new Error(lastError || `uv sync exited with code ${code}.`));
      }
    });
  });
}
const option = (name) => { const at = process.argv.indexOf(name); return at > 0 ? process.argv[at + 1] : undefined; };
// Development only: setup's window on made-up states (tools/setup-preview.js), installing nothing.
const preview = !packaged && process.argv.includes("--setup-preview");

// Where setup installed RS Studio, for the next start.
const installationFile = path.join(app.getPath("appData"), "RS Studio", "installation.json");
function rememberedRoot() {
  try { return JSON.parse(fs.readFileSync(installationFile, "utf8")).root || null; } catch { return null; }
}
const defaultRoot = path.join(process.platform === "win32" ? process.env.LOCALAPPDATA || app.getPath("appData")
  : path.join(app.getPath("home"), ".local", "share"), "RS Studio");
// null: the checkout runs (development).
const installRoot = option("--install-root") ? path.resolve(option("--install-root"))
  : packaged ? rememberedRoot() || defaultRoot : null;
// Chromium's profile (cache, localStorage) lives with the app's data, like the
// server's (paths.data_root(): the checkout for a source run), not in %APPDATA%.
const dataRoot = installRoot ? path.join(installRoot, "data") : path.resolve(process.env.RS_STUDIO_DATA_ROOT || repo);
// The preview has a profile of its own, so it opens beside a running RS Studio.
app.setPath("userData", preview ? path.join(app.getPath("temp"), "rs-studio-setup-preview") : path.join(dataRoot, ".electron"));
app.setAppUserModelId("com.rsstudio.app");
// The app is in English: number fields write 1.1, not the system's 1,1.
app.commandLine.appendSwitch("lang", "en-US");
// No browser menu: its shortcuts (Ctrl+R reload, Ctrl+W close, Ctrl+plus zoom,
// devtools, Alt for a menu bar) would act on the app behind its back.
Menu.setApplicationMenu(null);

let win = null, server = null, appUrl = null, quitting = false;
const errorTail = [];

function quit() {
  quitting = true;
  app.quit();
}

function stopped(message) {
  if (quitting) return;
  dialog.showErrorBox("RS Studio stopped", message);
  quit();
}

// The window has no frame on Windows and Linux: each page draws its title bar (web/titlebar.js
// for the app) and the window's own minimise, maximise and close buttons are laid over it, in
// the colours the page asks for, as tall as the bar is at the current interface scale, less its
// bottom line, which they would otherwise cover. macOS keeps its system frame for now.
const FRAMELESS = process.platform === "win32" || process.platform === "linux";
const TITLEBAR_HEIGHT = 32;
const HEX = /^#[0-9a-f]{6}$/i;

// How the app looked when it last ran (its title bar, its ground, its text: the theme),
// which the app tells us (set_titlebar) and which is kept in the window's profile. The window
// opens in those colours, and its start page wears them, instead of dark until the app has
// loaded and said what it is.
const lookFile = path.join(app.getPath("userData"), "look.json");
const look = { color: "#191a1e", symbolColor: "#bec1c8", ground: "#101113", text: "#f1f2f4" };   // the dark theme
try {
  for (const [key, value] of Object.entries(JSON.parse(fs.readFileSync(lookFile, "utf8")))) {
    if (key in look && HEX.test(value)) look[key] = value;
  }
} catch { /* the first start */ }
function rememberLook(colors) {
  const changed = Object.keys(look).filter((key) => HEX.test(colors?.[key]) && colors[key] !== look[key]);
  if (!changed.length) return;
  for (const key of changed) look[key] = colors[key];
  try { fs.mkdirSync(path.dirname(lookFile), { recursive: true }); fs.writeFileSync(lookFile, JSON.stringify(look)); } catch { /* only a convenience */ }
}

// What the window's buttons are drawn in now: the start page has no bar of its own, so they
// blend into its ground; the app's page has one and says its colour.
const overlay = { color: look.ground, symbolColor: look.symbolColor };
function setTitleBar(colors = {}) {
  Object.assign(overlay, colors);
  if (!FRAMELESS) return;
  // Under the bar's border-box (32 css px) and its line (at least one device pixel): rounded
  // down, so that the buttons never cover the line at a half-pixel scale.
  const zoom = win.webContents.getZoomFactor();
  try {
    win.setTitleBarOverlay({ ...overlay, height: Math.floor(TITLEBAR_HEIGHT * zoom - Math.max(1, zoom)) });
  } catch { /* the window is closing */ }
}

// A plain page in the window: while starting, or why it could not.
function showPage(title, text) {
  const escaped = (value) => value.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[c]);
  setTitleBar({ color: look.ground, symbolColor: look.symbolColor });
  win.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(
    `<title>RS Studio</title><body style="margin:0;height:100vh;display:grid;place-content:center;gap:8px;text-align:center;`
    + `background:${look.ground};color:${look.symbolColor};font:14px system-ui,sans-serif">`
    + (FRAMELESS ? `<div style="position:fixed;top:0;left:0;right:0;height:${TITLEBAR_HEIGHT}px;-webkit-app-region:drag"></div>` : "")
    + `<b style="color:${look.text}">${escaped(title)}</b>`
    + (text ? `<div style="max-width:60ch;white-space:pre-wrap">${escaped(text)}</div>` : "") + "</body>"));
}

// One action of the installer (bootstrap/installer.py) on an installation; resolves to its
// result. onProgress gets its progress lines, onLog what it and its tools write to stderr.
function installer(args, { root = installRoot, onProgress, onLog } = {}) {
  // The trust key comes with the launcher. A development run without --config trusts the
  // installation's copy, which setup wrote there.
  const config = option("--config") || (packaged ? bundled("bootstrap-release.json") : path.join(root, "bootstrap-release.json"));
  // RS_STUDIO_INSTALLER: development and tests only, another script in place of installer.py.
  const [program, ...base] = packaged ? [bundled("installer", process.platform === "win32" ? "rs-installer.exe" : "rs-installer")]
    : [python, process.env.RS_STUDIO_INSTALLER || path.join(repo, "bootstrap", "installer.py")];
  // RS_STUDIO_ALLOW_LOCAL: a test release on loopback, as the app's update check takes it.
  const local = !packaged && process.env.RS_STUDIO_ALLOW_LOCAL === "1" ? ["--allow-local"] : [];
  return new Promise((resolve, reject) => {
    const child = spawn(program, [...base, "--root", root, "--config", config, ...local, ...args],
      // The installer leaves the running server's environment where it is (collect).
      { stdio: ["ignore", "pipe", "pipe"], windowsHide: true,
        env: running ? { ...process.env, RS_STUDIO_IN_USE: running.python } : process.env });
    readline.createInterface({ input: child.stderr }).on("line", (line) => {
      process.stderr.write(line + "\n");
      onLog?.(line);
    });
    let last = null;
    readline.createInterface({ input: child.stdout }).on("line", (line) => {
      let message;
      try { message = JSON.parse(line); } catch { return; /* not ours */ }
      if (!message || typeof message !== "object") return;   // a stray "5" or "null" from a library
      last = message;
      if ("progress" in last) onProgress?.(last);
    });
    child.on("error", reject);
    child.on("close", () => (last && "result" in last ? resolve(last.result) : reject(new Error(last?.error || "The installer did not answer."))));
  });
}

let setup = null;

// An update that did not start (its version), so it is not tried or downloaded again.
const failedFile = () => path.join(installRoot, "update-failed.json");
function failedVersion() {
  try { return JSON.parse(fs.readFileSync(failedFile(), "utf8")).version; } catch { return null; }
}

// The first page: the app when a version is ready, else setup. A version asked for by
// name (--version) that is not there is only reported.
async function start() {
  if (preview) return showSetup();
  if (!installRoot) {
    if (explicitPython) {
      startServer({ python: explicitPython, args: [path.join(repo, "standalone.py"), "--serve"], cwd: repo, env: {}, unset: [] });
      return;
    }
    const pref = sourceRuntimePreference();
    const wantsCuda = pref === "cuda" || (pref !== "cpu" && sourceCudaReady());
    if (wantsCuda) {
      if (!sourceCudaUpToDate()) {
        showPage("Updating NVIDIA CUDA", "Syncing Python packages for your NVIDIA graphics card.");
        try {
          await runSourceCudaSync();
        } catch (error) {
          console.error("Failed to update NVIDIA CUDA environment:", error.message);
          if (!sourceCudaReady()) {
            sourceVariant = "cpu";
            startServer({ python: sourceVenvPython(".venv"), args: [path.join(repo, "standalone.py"), "--serve"], cwd: repo, env: {}, unset: [] });
            return;
          }
        }
      }
      sourceVariant = "cuda";
      startServer({ python: sourceVenvPython(".venv-cuda"), args: [path.join(repo, "standalone.py"), "--serve"], cwd: repo, env: {}, unset: [] });
      return;
    }
    sourceVariant = "cpu";
    startServer({ python: sourceVenvPython(".venv"), args: [path.join(repo, "standalone.py"), "--serve"], cwd: repo, env: {}, unset: [] });
    return;
  }
  try {
    if (option("--version")) {
      startServer(await installer(["command", option("--version")]));
      return;
    }
    // A newer version, installed beside the default by an update, takes over on this
    // start. It becomes the default once it is up; the default starts if it cannot.
    const rows = await installer(["installed"]);   // newest first
    const current = rows.find((row) => row.default), newest = rows.find((row) => row.ready);
    if (current && newest && rows.indexOf(newest) < rows.indexOf(current) && newest.version !== failedVersion()) {
      try {
        startServer(await installer(["command", newest.version]), { fallback: true });
        return;
      } catch (error) {
        fs.writeFileSync(failedFile(), JSON.stringify({ version: newest.version, error: error.message }));
      }
    }
    startServer(await installer(["command"]));
  } catch (error) {
    if (option("--version")) showPage("RS Studio cannot start", error.message);
    else showSetup();
  }
}

// ---- Updates ------------------------------------------------------------------------
// Only when asked: nothing is downloaded until "Update now" in the app. The newest version
// of the update channel is then installed beside the running one (installer offer /
// install), to take over on the next start (start above), which the app asks for at once
// (bridge: update_now, restart).

let running = null;   // the version this window shows: { version, runtime, python }
let appUpdate = { state: "idle" };   // idle | checking | downloading | ready | failed | unsupported
const updateReceivers = new Set();
let updateCancelFile = null;
// The installer locks the installation folder, so what changes it (an update, removing the
// old version, adding CUDA) runs one at a time.
let installing = Promise.resolve();
const oneAtATime = (work) => (installing = installing.then(work, work));

function setUpdate(state) {
  appUpdate = state;
  for (const contents of updateReceivers) if (!contents.isDestroyed()) contents.send("app-update", state);
}

async function updateApp() {
  if (!installRoot || !running || option("--version")) {
    return setUpdate({ state: "unsupported", message: installRoot
      ? "This window does not update."
      : "This copy runs from source. Update it with git pull." });
  }
  if (["checking", "downloading", "ready"].includes(appUpdate.state)) return;
  setUpdate({ state: "checking" });
  try {
    const offer = await installer(["offer"]);
    if (!offer.newer) return setUpdate({ state: "idle" });
    if (offer.version === failedVersion()) {
      return setUpdate({ state: "idle", message: `RS Studio ${offer.version} did not start here. Setup does not install it again. `
        + "Setup installs a newer release." });
    }
    const report = (stage, done = 0, total = 0) => setUpdate({ state: "downloading", version: offer.version, stage, done, total });
    if (!offer.ready) {
      report("Downloading");
      updateCancelFile = path.join(app.getPath("temp"), `rs-studio-update-${randomUUID()}`);
      // The runtime is read when its turn comes: CUDA may be added while this waits.
      await oneAtATime(() => installer(["--cancel-file", updateCancelFile, "install", offer.version, "--from", offer.manifest_url,
        "--runtime", running.runtime], { onProgress: (m) => report(m.progress, m.done, m.total) }));
    }
    // The app's update counts without the window's.
    await updateLauncher(report).catch((error) => console.error("Launcher update failed:", error.message));
    setUpdate({ state: "ready", version: offer.version });
  } catch (error) {
    setUpdate({ state: "failed", message: error.message });
  } finally {
    if (updateCancelFile) fs.rmSync(updateCancelFile, { force: true });
    updateCancelFile = null;
  }
}

// The profile setup's window left in the folder it started on, when RS Studio was installed
// elsewhere (openApp): removed with the folders it made, unless RS Studio is installed there.
function forgetSetupProfile() {
  const folder = option("--forget-profile");
  if (!folder || folder === installRoot || fs.existsSync(path.join(folder, "installer.lock"))) return;
  // The previous window may still be closing: its files can stay locked for a moment.
  fs.promises.rm(path.join(folder, "data", ".electron"), { recursive: true, force: true, maxRetries: 10, retryDelay: 500 })
    .then(() => { for (const empty of [path.join(folder, "data"), folder]) fs.rmdirSync(empty); })
    .catch(() => { /* not empty or still in use: left as it is */ });
}

// Quitting stops a download; asking again continues it.
function cancelUpdate() {
  for (const file of [updateCancelFile, cudaCancelFile]) {
    if (file) try { fs.writeFileSync(file, ""); } catch { /* already done */ }
  }
  if (sourceCudaChild) {
    cudaPausing = true;
    try { sourceCudaChild.kill(); } catch { /* already gone */ }
  }
}

// ---- NVIDIA CUDA, added from the app (Settings > Components) -------------------------
// Installed Windows copies add CUDA beside the running environment via bootstrap/installer.py.
// Source checkouts sync a side-by-side .venv-cuda via uv and save the choice in runtime.json.

let cuda = null;   // { state: unavailable | idle | ready | active | downloading | paused | failed | installed | switched-cpu, ... }
let cudaCancelFile = null, cudaPausing = false;

const sourceCudaManaged = () => !installRoot && !explicitPython;

async function cudaStatus() {
  if (cuda) return cuda;
  if (sourceCudaManaged()) {
    if (sourceVariant === "cuda") {
      const gpu = await sourceGpuCheck();
      return { state: "active", canSwitchCpu: true, gpu: gpu.gpu, message: gpu.reason };
    }
    const gpu = await sourceGpuCheck();
    if (!gpu.useful) return { state: "unavailable", message: gpu.reason };
    if (sourceCudaUpToDate()) {
      return { state: "ready", gpu: gpu.gpu, message: gpu.reason };
    }
    return { state: "idle", gpu: gpu.gpu, message: gpu.reason };
  }
  if (!installRoot || !running || option("--version") || process.platform !== "win32") {
    // Without a card, that is the reason, whatever else stands in the way (installer, cuda_check).
    const { gpuDevice = [] } = await app.getGPUInfo("basic").catch(() => ({}));
    const message = !gpuDevice.some((gpu) => gpu.vendorId === 0x10de) ? "No NVIDIA graphics card found."
      : installRoot ? "CUDA cannot be added to this window." : "This copy runs from source.";
    return { state: "unavailable", message };
  }
  try {
    const found = (await installer(["offer"])).cuda;
    cuda ??= found?.useful ? { state: "idle", size: found.download_bytes }
      : { state: "unavailable", message: found?.reason || "This release has no CUDA runtime." };
    return cuda;
  } catch (error) {
    return { state: "failed", message: error.message };   // offline: asked again next time
  }
}

async function installSourceCuda(status) {
  if (!["idle", "ready", "paused", "failed"].includes(status?.state)) return;
  const gpu = status.gpu || null;
  const message = status.message || "";
  if (sourceCudaUpToDate()) {
    writeSourceRuntimePreference("cuda");
    cuda = { state: "installed", gpu, message };
    return;
  }
  cudaPausing = false;
  cuda = { state: "downloading", stage: "Preparing packages", done: 0, total: 0, speed: 0, gpu, message };
  try {
    await runSourceCudaSync((stage) => {
      if (cuda?.state === "downloading") cuda = { ...cuda, stage };
    });
    writeSourceRuntimePreference("cuda");
    cuda = { state: "installed", gpu, message };
  } catch (error) {
    cuda = cudaPausing
      ? { state: "paused", gpu, message: "Paused. Click Resume to continue." }
      : { state: "failed", gpu, message: error.message };
  }
}

// Call after cudaStatus. The state is "downloading" as soon as this returns.
async function installCuda(status) {
  if (sourceCudaManaged()) {
    await installSourceCuda(status);
    return;
  }
  if (!["idle", "paused", "failed"].includes(cuda?.state)) return;
  const { size } = cuda;
  const report = (m = {}) => { cuda = { state: "downloading", size, stage: m.progress, done: m.done || 0, total: m.total || 0, speed: m.speed || 0 }; };
  report();
  cudaPausing = false;
  cudaCancelFile = path.join(app.getPath("temp"), `rs-studio-cuda-${randomUUID()}`);
  const add = (version, extra = []) => installer(["--cancel-file", cudaCancelFile, "install", version, "--runtime", "cuda", ...extra],
    { onProgress: report });
  try {
    await oneAtATime(async () => {
      // An update already waiting takes over on the next start, so it gets CUDA too.
      if (appUpdate.state === "ready") await add(appUpdate.version);
      await add(running.version, ["--default"]);
      running.runtime = "cuda";   // later updates are installed with it
    });
    cuda = { state: "installed", size };
  } catch (error) {
    cuda = { ...cuda, state: cudaPausing ? "paused" : "failed", message: error.message };
  } finally {
    fs.rmSync(cudaCancelFile, { force: true });
    cudaCancelFile = null;
  }
}

// What arrived is kept; installing again continues from there.
function pauseCuda() {
  if (sourceCudaChild) {
    cudaPausing = true;
    try { sourceCudaChild.kill(); } catch { /* already gone */ }
    return;
  }
  if (!cudaCancelFile) return;
  cudaPausing = true;
  fs.writeFileSync(cudaCancelFile, "");
}

function useSourceCpu() {
  if (!sourceCudaManaged()) return;
  writeSourceRuntimePreference("cpu");
  cuda = { state: "switched-cpu" };
}

function setupPage() {
  let html = fs.readFileSync(packaged ? bundled("installer.html") : path.join(repo, "bootstrap", "installer.html"), "utf8");
  if (preview) {
    const fake = fs.readFileSync(path.join(repo, "tools", "setup-preview.js"), "utf8");
    html = html.replace("<script>", () => `<script>${fake}</script>\n<script>`);
  }
  // The app's UI fonts, inlined: the page may not fetch anything (its Content-Security-Policy).
  const fonts = packaged ? bundled("fonts") : path.join(repo, "web", "fonts");
  const faces = [["Atkinson Hyperlegible Next", "400 700", "atkinson-hyperlegible-next-400-700-latin.woff2"],
    ["IBM Plex Mono", "400", "ibm-plex-mono-400-latin.woff2"]]
    .filter(([, , file]) => fs.existsSync(path.join(fonts, file)))
    .map(([family, weight, file]) => `@font-face { font-family: '${family}'; font-weight: ${weight}; `
      + `src: url(data:font/woff2;base64,${fs.readFileSync(path.join(fonts, file)).toString("base64")}) format('woff2'); }`);
  return "data:text/html;charset=utf-8," + encodeURIComponent(html.replace("/*fonts*/", () => faces.join("\n")));
}

function showSetup() {
  setup = new Setup({
    root: installRoot, installer,
    chooseFolder: async (start) => {
      const chosen = await dialog.showOpenDialog(win, { title: "Install RS Studio in", defaultPath: start, properties: ["openDirectory", "createDirectory"] });
      return chosen.canceled ? null : chosen.filePaths[0];
    },
    openApp,
    close: quit,
  });
  // Setup is smaller than the app but of the same proportions; openApp gives the app its size back.
  const { width, height } = appSize();
  const setupHeight = Math.min(640, height);
  win.setMinimumSize(540, 560);
  win.setSize(Math.round(setupHeight * width / height), setupHeight);
  win.center();
  win.loadURL(setupPage());
  if (!preview) setup.inspect();
}

// The app's window size: most of the screen, up to 1500×950.
function appSize() {
  const area = screen.getPrimaryDisplay().workArea;
  return { width: Math.min(1500, Math.round(area.width * 0.8)), height: Math.min(950, Math.round(area.height * 0.8)) };
}

// After setup: remember where RS Studio is, and start it. In another folder than the one
// this window's profile is in (app.setPath above), a fresh start puts the profile there.
function openApp(root) {
  if (packaged) {
    fs.mkdirSync(path.dirname(installationFile), { recursive: true });
    fs.writeFileSync(installationFile, JSON.stringify({ root }));
  }
  if (root !== installRoot) {
    const args = process.argv.slice(1);
    for (const name of ["--install-root", "--forget-profile"]) {
      const at = args.indexOf(name);
      if (at >= 0) args.splice(at, 2);
    }
    // The profile this window used while in setup stays in the folder it was started on.
    app.relaunch({ args: [...args, "--install-root", root, "--forget-profile", installRoot] });
    quit();
    return;
  }
  setup = null;
  const { width, height } = appSize();
  win.setMinimumSize(Math.min(1000, width), Math.min(640, height));
  win.setSize(width, height);
  win.center();
  showPage("Starting RS Studio…");
  start();
}

// fallback: this is an update's first start. Once it is up it becomes the only version;
// if it ends before that, it is not tried again and the default starts instead.
function startServer(command, { fallback = false } = {}) {
  const env = { ...process.env, ...command.env, RS_STUDIO_SHELL_PID: String(process.pid) };
  for (const name of command.unset) delete env[name];
  // The server quits once this process is gone (RS_STUDIO_SHELL_PID), also after a crash.
  // No stdin: a pipe there would be inherited by every FFmpeg and Wwise the server starts.
  server = spawn(command.python, command.args, { cwd: command.cwd, stdio: ["ignore", "pipe", "pipe"], windowsHide: true, env });
  server.stderr.on("data", (chunk) => {
    process.stderr.write(chunk);
    errorTail.push(...chunk.toString().split(/\r?\n/).filter(Boolean));
    errorTail.splice(0, errorTail.length - 15);
  });
  readline.createInterface({ input: server.stdout }).on("line", (line) => {
    process.stdout.write(line + "\n");
    const ready = /^RS_STUDIO_READY (\d+)$/.exec(line);
    if (ready && !appUrl) {
      appUrl = `http://127.0.0.1:${ready[1]}/`;
      win.loadURL(appUrl);
      if (!installRoot) return;
      running = { version: command.version, runtime: command.runtime, python: command.python };
      if (fallback) oneAtATime(() => installer(["default", command.version, "--only"])).catch((error) => console.error(error.message));
    }
  });
  // The server ended, or never started (spawnError). Once: after "error", "exit" may follow.
  let over = false;
  const ended = (code, spawnError) => {
    if (over) return;
    over = true;
    if (fallback && !appUrl && !quitting) {
      fs.writeFileSync(failedFile(), JSON.stringify({ version: command.version, error: spawnError || errorTail.join("\n") }));
      errorTail.length = 0;
      installer(["command"]).then((previous) => startServer(previous))
        .catch((error) => showPage("RS Studio cannot start", error.message));
      return;
    }
    if (spawnError) stopped(spawnError);
    else if (code === 0) quit();   // a deliberate exit
    else stopped(`RS Studio stopped (code ${code}). ${errorTail.join("\n")}`);
  };
  server.on("error", (error) => ended(null, `Cannot start ${command.python}: ${error.message}`));
  server.on("exit", (code) => ended(code));
}

// Where a file goes: asked with the file's name, starting in the folder the last one
// went to (a Rocksmith DLC folder, usually). The path, or null when the question is cancelled.
// Where exports go, without a question: the folder chosen in Settings, else Downloads.
const exportFolderFile = () => path.join(app.getPath("userData"), "export-folder.txt");
function exportFolder() {
  try {
    const chosen = fs.readFileSync(exportFolderFile(), "utf8").trim();
    if (chosen) return chosen;
  } catch { /* none chosen */ }
  return app.getPath("downloads");
}
function pickFolder(title, start) {
  return dialog.showOpenDialogSync(win, { title, defaultPath: start || undefined,
    properties: ["openDirectory", "createDirectory"] })?.[0] || null;
}
// Never over a file that is there: "Song (2).psarc".
function freeName(folder, name) {
  const { name: stem, ext } = path.parse(name);
  let target = path.join(folder, name);
  for (let n = 2; fs.existsSync(target); n++) target = path.join(folder, `${stem} (${n})${ext}`);
  return target;
}

function destinationFor(name) {
  const folder = exportFolder();
  try {
    fs.mkdirSync(folder, { recursive: true });
    return freeName(folder, name);
  } catch { /* not there now (a drive): ask */ }
  const extension = path.extname(name).slice(1);
  return dialog.showSaveDialogSync(win, {
    title: "Save " + name, defaultPath: path.join(app.getPath("downloads"), name),
    filters: extension ? [{ name: extension.toUpperCase() + " file", extensions: [extension] }] : [],
  }) || null;
}

// What the page did not ask for itself (a plain download link) is asked here, when it arrives.
// Exports ask first instead, through choose_save, and are written once they are built.
function saveDownload(item) {
  const target = destinationFor(item.getFilename());
  if (target) item.setSavePath(target);
  else item.cancel();
}

// The destinations handed to the page, by id: save_file writes only to those, never to a
// path the page names. Kept for the session; there are a few at most.
const destinations = new Map();

const fromApp = (event) => !!appUrl && event.senderFrame?.url.startsWith(appUrl);
const fromSetup = (event) => !!setup && !appUrl && event.senderFrame?.url.startsWith("data:");

// .chart files RS Studio was opened with (the file association), for the page once it takes them.
const charts = (args, cwd) => args.filter((arg) => /\.chart$/i.test(arg)).map((arg) => path.resolve(cwd, arg))
  .filter((file) => fs.existsSync(file));
const chartsWaiting = charts(process.argv.slice(1), process.cwd());
let chartReceiver = null;
function deliverCharts() {
  if (!chartReceiver || chartReceiver.isDestroyed()) return;
  for (const file of chartsWaiting.splice(0)) {
    try {
      chartReceiver.send("open-file", path.basename(file), fs.readFileSync(file));
    } catch (error) {
      dialog.showErrorBox("Cannot open the file", `${file}\n\n${error.message}`);
    }
  }
}

// Hand the close to the page, which asks about unsaved work in its own dialog and
// answers through the bridge's quit. A page that can't take it (not loaded,
// crashed, hung, from an older build) gets no say: the window closes.
const ASK_PAGE = "(() => { try { return !!window.cwQuitRequested && (window.cwQuitRequested(), true); } catch { return false; } })()";

async function askPageToClose() {
  const taken = await Promise.race([
    win.webContents.executeJavaScript(ASK_PAGE, true).catch(() => false),
    new Promise((resolve) => setTimeout(() => resolve(false), 3000)),
  ]);
  if (!taken) quit();
}

function createWindow() {
  const { width, height } = appSize();
  win = new BrowserWindow({
    width, height, minWidth: Math.min(1000, width), minHeight: Math.min(640, height), center: true, show: false,
    title: "RS Studio", backgroundColor: look.ground,
    ...(FRAMELESS ? { titleBarStyle: "hidden", titleBarOverlay: { ...overlay, height: TITLEBAR_HEIGHT - 1 } } : {}),
    // A packaged build has its icon in the executable.
    icon: packaged ? undefined : path.join(repo, "assets", process.platform === "win32" ? "icon.ico" : "icon.png"),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"), contextIsolation: true, sandbox: true, nodeIntegration: false,
      autoplayPolicy: "no-user-gesture-required",   // the sound engine starts before the first click
      backgroundThrottling: false,   // playback keeps its timing while the window is in the background
      spellcheck: false,
    },
  });
  win.once("ready-to-show", () => win.show());
  showPage("Starting RS Studio…");

  const contents = win.webContents;
  // Links leave for the browser; nothing opens a second app window.
  contents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/i.test(url) && !(appUrl && url.startsWith(appUrl))) shell.openExternal(url);
    return { action: "deny" };
  });
  // The window only ever shows the app. A file dropped outside a drop zone would
  // otherwise replace it with that file, losing the open project.
  contents.on("will-navigate", (event, url) => {
    if (appUrl && url.startsWith(appUrl)) return;
    event.preventDefault();
    if (/^https?:/i.test(url)) shell.openExternal(url);
  });
  contents.on("before-input-event", (event, input) => {
    if (input.type === "keyDown" && input.key === "F12" && !app.isPackaged) contents.toggleDevTools();
  });
  win.on("close", (event) => {
    if (quitting) return;
    if (setup?.busy) {   // an installation stops first, keeping its downloads
      event.preventDefault();
      setup.quit();
      return;
    }
    if (!appUrl) return;
    event.preventDefault();
    askPageToClose();
  });
}

// The launcher updates itself from the GitHub releases (electron-updater), as part of
// "Update now" (updateApp): installed by the restart, else when RS Studio quits. The
// installation's update channel decides whether pre-releases count.
let launcherUpdate = null;   // the updater, once it has a downloaded launcher
async function updateLauncher(report) {
  if (!packaged) return;
  let channel = "stable";
  try { channel = JSON.parse(fs.readFileSync(path.join(installRoot, "bootstrap-release.json"), "utf8")).channel || channel; } catch { /* not installed yet */ }
  const { autoUpdater } = require("electron-updater");
  autoUpdater.allowPrerelease = channel === "preview";
  autoUpdater.removeAllListeners("download-progress").on("download-progress", (p) => report("Downloading", p.transferred, p.total));
  const found = await autoUpdater.checkForUpdates();
  if (!found?.downloadPromise) return;   // no newer launcher
  await found.downloadPromise;
  launcherUpdate = autoUpdater;
}

if (!app.requestSingleInstanceLock()) {
  app.quit();   // already running: that window comes forward (second-instance)
} else {
  app.on("second-instance", (_event, argv, workingDirectory) => {
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.focus();
    chartsWaiting.push(...charts(argv.slice(1), workingDirectory));
    deliverCharts();
  });
  ipcMain.on("quit", (event) => {
    if (fromApp(event)) quit();
    else if (fromSetup(event)) setup.quit();
  });
  ipcMain.handle("setup", (event, name, ...args) => {
    if (!fromSetup(event) || !["status", "install", "repair", "open", "browse", "finish"].includes(name)) return null;
    const result = setup[name](...args);
    return name === "status" ? result : undefined;   // the page polls for what follows
  });
  // The app's update dialog: the background update's state, now and as it changes;
  // update_now starts it if it is not under way; restart opens the new version.
  ipcMain.handle("app-update", (event) => {
    if (!fromApp(event)) return null;
    updateReceivers.add(event.sender);
    return appUpdate;
  });
  ipcMain.handle("update-now", (event) => {
    if (!fromApp(event)) return null;
    updateReceivers.add(event.sender);
    if (["idle", "failed"].includes(appUpdate.state)) updateApp();
    return appUpdate;
  });
  // The Components page's CUDA tile, which polls: what it is now, and Install, Pause, Use CUDA or Use CPU.
  ipcMain.handle("cuda", async (event, action) => {
    if (!fromApp(event)) return null;
    const status = await cudaStatus();
    if (action === "install" || action === "use-cuda") installCuda(status);
    else if (action === "pause") pauseCuda();
    else if (action === "use-cpu") useSourceCpu();
    return cuda || status;
  });
  ipcMain.on("restart", (event) => {
    if (!fromApp(event)) return;
    if (launcherUpdate) {
      // Its installer replaces the window and opens it again; a relaunch would run into it.
      quitting = true;
      launcherUpdate.quitAndInstall(true, true);
      return;
    }
    app.relaunch();
    quit();
  });
  ipcMain.on("open-file-ready", (event) => {
    if (!fromApp(event)) return;
    chartReceiver = event.sender;
    deliverCharts();
  });
  ipcMain.handle("choose-save", (event, name) => {
    if (!fromApp(event)) return null;
    const target = destinationFor(path.basename(String(name)));
    if (!target) return null;
    const id = randomUUID();
    destinations.set(id, target);
    return { id, name: path.basename(target) };
  });
  ipcMain.handle("choose-folder", (event, start) =>
    fromApp(event) ? pickFolder("Choose the projects folder", String(start || "")) : null);
  // The export folder is set only by the window's own folder picker, never by a path the page names.
  ipcMain.handle("export-folder", (event, action) => {
    if (!fromApp(event)) return null;
    if (action === "choose") {
      const picked = pickFolder("Choose the export folder", exportFolder());
      if (picked) fs.writeFileSync(exportFolderFile(), picked);
    }
    return exportFolder();
  });
  ipcMain.handle("save-file", async (event, id, bytes) => {
    const target = fromApp(event) && destinations.get(id);
    if (!target) throw new Error("Cannot save the file. Export again.");
    await fs.promises.writeFile(target, Buffer.from(bytes));
    return target;
  });
  ipcMain.handle("zoom", (event, factor) => {
    if (!fromApp(event)) return false;
    event.sender.setZoomFactor(Math.min(2, Math.max(0.5, Number(factor) || 1)));   // the slider's range
    setTitleBar();   // its buttons grow with the bar
    return true;
  });
  // The page's title bar colours (#rrggbb), for the window's buttons over it. The app also says
  // its ground and text colours: how it looks, kept for the next start (rememberLook).
  // Whether the pages draw the title bar (preload.js asks before any page runs).
  ipcMain.on("frameless", (event) => { event.returnValue = FRAMELESS; });
  // Answered at once (sendSync): the page waits for it.
  ipcMain.on("titlebar", (event, colors) => {
    event.returnValue = false;
    if (event.sender !== win?.webContents || !HEX.test(colors?.color) || !HEX.test(colors?.symbolColor)) return;
    setTitleBar({ color: colors.color, symbolColor: colors.symbolColor });
    event.returnValue = true;
    if (fromApp(event)) rememberLook(colors);
  });
  app.whenReady().then(() => {
    // Clipboard writes (copy buttons) only; no camera, microphone, location or notifications.
    session.defaultSession.setPermissionRequestHandler((_contents, permission, callback) =>
      callback(permission === "clipboard-sanitized-write"));
    session.defaultSession.on("will-download", (_event, item) => saveDownload(item));
    createWindow();
    start();
    forgetSetupProfile();
  });
  app.on("will-quit", () => {
    quitting = true;
    cancelUpdate();
  });
}
