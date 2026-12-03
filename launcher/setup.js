// First-run setup, in the window: bootstrap/installer.html, which polls status() and
// calls the rest through the bridge (preload.js), with the installer's command line
// (bootstrap/installer.py) doing the work.
"use strict";
const { randomUUID } = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const isInstallation = (folder) => fs.existsSync(path.join(folder, "installer.lock"));
// Files of something else. The window's own profile (main.js: data/.electron) is already
// in the folder it starts on, before anything is installed.
function occupied(folder) {
  try {
    const entries = fs.existsSync(folder) ? fs.readdirSync(folder) : [];
    const ownProfile = entries.length === 1 && entries[0] === "data"
      && fs.readdirSync(path.join(folder, "data")).every((name) => name === ".electron");
    return entries.length > 0 && !ownProfile;
  } catch {
    return true;   // not a folder that can be read through (a file named data, no access): not ours
  }
}

// Usual installer behaviour for a chosen folder: an installation or an empty folder is
// used as is; any other folder gets an "RS Studio" subfolder.
function installTarget(folder) {
  return isInstallation(folder) || !occupied(folder) ? folder : path.join(folder, "RS Studio");
}

class Setup {
  // installer(args, { root, onProgress }) runs one installer action, resolving to its result.
  // chooseFolder(start) asks for a folder; openApp(root) starts RS Studio; close() ends the window.
  constructor({ root, installer, chooseFolder, openApp, close }) {
    Object.assign(this, { root, installer, chooseFolder, openApp, close });
    this.busy = false;
    this.closing = false;
    this.offer = null;       // the newest version, as `installer offer` describes it
    this.installed = null;   // the default version here, as `installer installed` lists it
    this.models = [];
    this.cancelFile = null;
    this.log = [];           // the installation's details, for the page
    this.logged = 0;         // how many lines ever, so the page sees a change once the log is full
    this.set("checking", "Checking your installation…");
  }

  // What the page polls.
  status() { return { ...this.state, log: this.log, logged: this.logged }; }

  // A line of the details; what belongs under a heading is indented.
  note(line) {
    this.log.push(line);
    if (this.log.length > 500) this.log.shift();
    this.logged += 1;
  }

  set(state, message, details = {}) { this.state = { state, message, done: 0, total: 0, ...details }; }

  // Look at the folder: installed, interrupted, foreign files or empty; and what can be installed.
  async inspect() {
    const root = this.root;
    try {
      this.set("checking", `Checking ${root}…`);
      const rows = await this.installer(["installed"], { root });
      this.installed = rows.find((row) => row.default) || null;
      const ready = !!this.installed?.ready;
      try {
        this.offer = await this.installer(["offer"], { root });
      } catch (error) {
        if (!ready) throw error;   // nothing to open offline
        this.offer = null;
      }
      // An installation of an older version that this window cannot start (one from before
      // 1.0): updated in place, keeping its projects (data/) and its libraries as a start.
      // Never the other way round: a newer one that is incomplete is repaired (start below).
      const older = !ready && this.installed && this.offer?.newer;
      let kind = ready ? "installed" : older ? "update" : isInstallation(root) ? "continue" : "install";
      if (kind === "install" && occupied(root)) kind = "occupied";   // never mix RS Studio into other files
      const details = { kind, folder: root, installed_runtime: this.installed?.runtime ?? null };
      if (this.installed) details.installed_version = this.installed.version;
      if (this.offer) Object.assign(details, { version: this.offer.version, core: this.offer.core, cuda: this.offer.cuda, models: this.offer.models });
      if (root === this.root) this.set("ready", "", details);
    } catch (error) {
      if (root !== this.root) return;
      this.note(`error: ${error.message}`);
      this.set("error", error.message, { folder: root });
    }
  }

  install(cuda, models) {
    const offered = new Set((this.offer?.models || []).map((model) => model.id));
    this.models = (models || []).filter((id) => offered.has(id));
    this.start(cuda, false);
  }

  repair(cuda) { this.start(cuda, true); }

  start(cuda, repair) {
    if (this.busy || this.closing) return;
    // What is here is repaired, needing no release: asked for, or when the channel's newest is
    // not newer (Continue on an incomplete installation of it, or of a newer preview).
    const kept = this.installed && (repair || !this.offer?.newer) ? this.installed : null;
    if (!this.offer && !kept) { this.inspect(); return; }   // e.g. Retry after the release could not be reached
    this.busy = true;
    this.log = [];
    this.perform(!!cuda, kept ? this.installed.version : null).finally(() => {
      this.busy = false;
      if (this.closing) this.close();
    });
  }

  async perform(cuda, repairing) {
    const root = this.root;
    this.cancelFile = path.join(os.tmpdir(), `rs-studio-cancel-${randomUUID()}`);
    const cancel = ["--cancel-file", this.cancelFile];
    let stage = null, file = null;
    const onProgress = (m) => {
      if (m.progress !== stage) { this.note(m.progress); stage = m.progress; file = null; }
      if (m.file && m.file !== file) { this.note(`  ${m.file}`); file = m.file; }
      this.set("installing", m.progress, {
        done: m.done, total: m.total, file: m.file, speed: m.speed, eta: m.speed && m.total ? (m.total - m.done) / m.speed : null });
    };
    const onLog = (line) => { if (line.trim()) this.note(`  ${line}`); };
    try {
      // The page greys CUDA out without a usable GPU; this is what enforces it.
      const runtime = cuda && (this.offer ? this.offer.cuda?.useful : this.installed.runtime === "cuda") ? "cuda" : "core";
      const version = repairing || this.offer.version;
      this.note(`RS Studio ${version} (${runtime}) in ${root}`);
      this.set("installing", "Downloading");
      await this.installer([...cancel, "install", version, "--runtime", runtime, "--default",
        ...(repairing ? ["--repair"] : ["--from", this.offer.manifest_url])], { root, onProgress, onLog });
      this.installed = { version, runtime, ready: true, default: true };
      // The installation is complete here; models are extra and may fail on their own.
      const failed = this.models.length && !repairing
        ? (await this.installer([...cancel, "models", version, ...this.models], { root, onProgress, onLog })).failed : [];
      this.set("done", repairing ? "RS Studio is repaired." : "RS Studio is installed.", { folder: root, models_failed: failed });
    } catch (error) {
      this.note(`error: ${error.message}`);
      this.set("error", error.message, { folder: root });
    } finally {
      fs.rmSync(this.cancelFile, { force: true });
    }
  }

  // The finish page (shortcuts come from the window's own Windows installer).
  finish(openApp) {
    if (this.state.state !== "done") return;
    this.set("finishing", "Finishing setup…");
    if (openApp) this.openApp(this.root);
    else this.close();
  }

  open() {
    if (this.installed?.ready && !this.busy) this.openApp(this.root);
  }

  async browse() {
    if (this.busy || !["ready", "error"].includes(this.state.state)) return;
    const chosen = await this.chooseFolder(fs.existsSync(this.root) ? this.root : path.dirname(this.root));
    if (!chosen || this.busy) return;
    this.root = installTarget(path.resolve(chosen));
    await this.inspect();
  }

  // Close, or Cancel while installing: the installer stops at its next step and keeps its downloads.
  quit() {
    this.closing = true;
    if (!this.busy) { this.close(); return; }
    this.set("stopping", "Stopping setup…");
    fs.writeFileSync(this.cancelFile, "");
  }
}

module.exports = { Setup, installTarget };
