// Components pane: what is installed and what each backend runs on, and fetching the
// weights that aren't here yet. The server owns the inventory (models.py); this renders it and polls
// while a download is in flight.
//
// Rule 17: a window stages its values, but an action inside it fires. Download
// is a job with its own progress — it runs when pressed and does not wait for
// Apply.

import { confirmAction } from "./dialog.js";
import { icon } from './icons.js';
import { $ } from "./dom.js";
import { recheckWwise, wwiseLink, wwiseName, wwiseStatus } from "./wwise.js";

const POLL_MS = 1000;
let pollTimer = null;
let inventoryState = "";

// Ready and bundled are the same answer to the only question a tile's mark and tint
// ask: can I use this now.
const HERE = new Set(["ready", "bundled"]);

// Download progress stays in MB, so the done and total figures share a unit.
const mb = (bytes) => `${(bytes / 1e6).toFixed(1)} MB`;
// What a model weighs at rest: "412 MB", "1.23 GB", never "1230.0 MB".
const weight = (bytes) => (bytes >= 1e9 ? `${(bytes / 1e9).toFixed(2)} GB` : `${Math.round(bytes / 1e6)} MB`);

// Speed is measured here rather than on the server: the poll already carries
// the byte count and the clock, so the server would only be re-deriving what
// two consecutive responses already say. Keyed by model id, since two can run.
const seen = new Map();

function speed(model) {
  const now = performance.now();
  const last = seen.get(model.id);
  seen.set(model.id, { at: now, done: model.done });
  if (!last || model.done <= last.done) return "";
  const rate = ((model.done - last.done) / (now - last.at)) * 1000;
  // A resumed transfer jumps by whatever was already on disk, which is not a
  // rate anyone can act on. Nothing here goes faster than a gigabit line.
  if (!Number.isFinite(rate) || rate > 2e8) return "";
  return ` · ${(rate / 1e6).toFixed(1)} MB/s`;
}

function setModelStatus(root, message, error = false) {
  const el = root.querySelector(".model-status");
  el.textContent = message || "";
  el.hidden = !message;
  el.classList.toggle("error", !!message && error);
}

// A tile's third line is what the model weighs, or how far its download is; one
// that ships with the app says so.
const percent = (model) => (model.size ? Math.floor((model.done / model.size) * 100) : 0);

// How far, out of how much, and how fast. The percent is the glance and the
// fraction is the answer to "will this finish before I need the machine" — on a
// 699 MB model over an unreliable line those are different questions, so the
// megabytes are not redundant with the percentage and both stay.
function progress(model) {
  return `${percent(model)}% · ${(model.done / 1e6).toFixed(1)} / ${mb(model.size)}`;
}

function modelValue(model) {
  if (model.state === "downloading") return progress(model) + speed(model);
  // Stopped part-way, by a pause or a dropped connection — same row either way,
  // because the bytes are kept either way and Resume continues from them.
  if (model.state === "paused" || (model.state === "error" && model.done)) {
    return progress(model);
  }
  if (model.state === "bundled") return "Included";
  return model.size ? weight(model.size) : "";
}

// Every row ends in a button, and a state you cannot act on says so by being
// disabled rather than by going missing — an empty slot reads as "still
// loading", which is the one thing none of these are.
//
// A model that is here says so with its dot; its button is what can still be
// done about it, which is taking it off the disk again. One that ships inside a
// library cannot be removed on its own, so that row keeps a disabled label.
// `act` is what pressing it does, so a running download is not a dead label any
// more: it is the one row state whose button stops the work rather than starting
// it. Resume and Retry are the same job — continue from the bytes on disk — and
// they are named apart only because one of them was the user's own decision.
const ACTIONS = {
  ready:       { label: "Remove", act: "remove" },
  bundled:     { label: "Included", act: null },
  downloading: { label: "Pause", act: "pause" },
  paused:      { label: "Resume", act: "download" },
  missing:     { label: "Download", act: "download" },
  error:       { label: "Retry", act: "download" },
};

// A state this build has no label for means the page and the server disagree —
// a Python change needs a restart while the JS reloads on its own, so the pair
// can be one version apart. It has to say that, not fall back to some other
// state's label: falling back to `missing` is what drew a dead "Download" on a
// model that was sitting on disk the whole time.
const UNKNOWN = { label: "Unavailable", act: false };

// Warnings travel with the wrapping name and keep their full explanation in
// the tooltip and accessible name; the row may grow with its content.
// The tooltip goes on a wrapping span with role/aria-label, never as title= on
// the <svg>, where the attribute is inert and leaves the mark unnamed.
function warnMark(text) {
  const span = document.createElement("span");
  span.className = "model-warn";
  span.title = text;
  span.setAttribute("role", "img");
  span.setAttribute("aria-label", text);
  span.innerHTML = icon('warning');
  return span;
}

// Rule 24: an explanation belongs to the control it describes. Each of these is
// the sentence the button would need if it were allowed one.
function modelTitle(model) {
  if (!ACTIONS[model.state]) {
    return "Restart the app.";
  }
  if (model.state === "error") return model.detail;
  if (model.state === "missing" && !model.downloadable) {
    return model.manual_url ? "Get the file on Hugging Face, then put it in the folder." : "Put the file in the folder.";
  }
  return "";
}

// "Demucs (6-stem model)" is the name and what it is.
function parts(label) {
  const [, name = label, what = ""] = /^(.*?) \((.*?)(?: model)?\)$/.exec(label) || [];
  return [name, what && what[0].toUpperCase() + what.slice(1)];
}

const span = (className, text) => {
  const el = document.createElement("span");
  el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
};

// The tile both kinds of entry are: mark, then name, what it is and its value.
function tile(name, here, value) {
  const row = document.createElement("div");
  row.className = "model-row";
  row.toggleAttribute("data-here", here);
  const mark = span("model-mark");
  mark.innerHTML = icon(here ? "check" : "download");
  const text = span("model-text");
  const title = span("model-name");
  title.append(span("model-label", name));
  const detail = span("model-detail");
  text.append(title, detail, span("model-size", value));
  row.append(mark, text);
  return { row, title, detail };
}

function modelRow(model, root) {
  const [label, what] = parts(model.label);
  const { row, title: name, detail } = tile(label, HERE.has(model.state), modelValue(model));
  if (what) detail.append(span("model-what", what));
  const modes = span("model-modes");
  modes.setAttribute("aria-label", "Supported modes");
  // A model that wants a big GPU says how big; the full sentence stays in the tooltip.
  if (model.vram) modes.append(span("model-mode", `GPU ${model.vram} GB+`));
  else for (const mode of model.modes || []) modes.append(span("model-mode", mode.toUpperCase()));
  detail.append(modes);
  if (model.warning) name.append(warnMark(model.warning));
  if (model.state === "downloading" || model.state === "paused") {
    const bar = span("model-bar");
    bar.style.setProperty("--done", `${percent(model)}%`);
    row.append(bar);
  }

  const action = ACTIONS[model.state] || UNKNOWN;
  // One that ships with the app has nothing to press: its third line says so.
  if (model.state !== "bundled") {
    if (model.state === "missing" && !model.downloadable && model.manual_url) {
      const actions = document.createElement("div");
      actions.className = "model-actions";
      // Both on one line, so this tile is as tall as every other one.
      const link = Object.assign(document.createElement("a"), {
        className: "btn clickable model-get",
        href: model.manual_url,
        target: "_blank",
        rel: "noopener noreferrer",
      });
      link.innerHTML = `Hugging Face${icon("external", 12)}`;
      link.setAttribute("aria-label", `Get ${model.label} on Hugging Face`);
      const folder = Object.assign(document.createElement("button"), {
        type: "button",
        className: "model-get model-folder",
        title: "Open folder",
      });
      folder.innerHTML = icon("folderClosed");
      folder.setAttribute("aria-label", `Open folder for ${model.label}`);
      folder.addEventListener("click", () => openFolder(model.id, root));
      actions.append(link, folder);
      row.append(actions);
    } else {
      const go = document.createElement("button");
      go.type = "button";
      go.className = model.state === "ready" ? "model-get btn--ghost" : "model-get";
      // A model with no URL can't be fetched however missing it is, so its button
      // states what it wants instead of offering something that would fail.
      const usable = action.act && (model.downloadable || action.act !== "download");
      go.textContent = usable || model.state !== "missing" ? action.label : "Not installed";
      go.disabled = !usable;
      go.setAttribute("aria-label", `${go.textContent} ${model.label}`);
      if (usable) go.addEventListener("click", () => (action.act === "remove" ? remove(model, root) : post(model.id, action.act, root)));
      row.append(go);
    }
  }

  // What it needs to run belongs to every row, not just the warned ones: rule
  // 24's explanation-on-demand, and the answer to "installed, but will it be
  // usable" — which is a different question from the one the mark answers.
  const title = [modelTitle(model), model.needs].filter(Boolean).join("\n");
  if (title) row.title = title;
  return row;
}

// The application itself and its CUDA libraries. CUDA can be added from here in the
// desktop window (launcher/main.js, installCuda), which keeps its state; this only shows it.
const CUDA_BUTTON = { idle: ["Install", "install"], ready: ["Use CUDA", "use-cuda"],
                      downloading: ["Pause", "pause"], paused: ["Resume", "install"],
                      failed: ["Retry", "install"], installed: ["Restart"], unavailable: ["Install"] };
let cudaTimer = null;

function componentTile(name, what, here, value) {
  const made = tile(name, here, value);
  made.row.dataset.component = name;
  made.detail.append(span("model-what", what));
  return made.row;
}

// Wwise is installed by the user, so its tile only reports it and checks again.
// One element, filled in place; `contents` leaves its tile in the list's grid.
const wwise = Object.assign(document.createElement("div"), { style: "display: contents" });

// undefined before the first answer, null when there is none.
export function wwiseRow(status) {
  const found = status?.found === true;
  const row = componentTile(wwiseName(status), "Rocksmith audio export", found,
    status === undefined ? "Checking…" : !status ? "Cannot check" : !found ? "Not found"
      : status.version ? `Installed · ${status.version}` : "Installed");
  if (status?.detail) row.title = status.detail;
  if (status && !found) {
    const { href, label } = wwiseLink(status);
    row.append(Object.assign(document.createElement("a"),
      { className: "model-get rs-wwise-get", href, textContent: label, target: "_blank", rel: "noopener noreferrer" }));
  }
  const again = Object.assign(document.createElement("button"), { type: "button", className: "model-get", textContent: "Check again" });
  again.addEventListener("click", recheckWwise);
  row.append(again);
  return row;
}

const showWwise = (status) => wwise.replaceChildren(wwiseRow(status));

async function renderComponents(list, shell) {
  const core = componentTile("Core", "Required", true, "Included");
  if (!list.childElementCount) list.append(core, wwise);   // the version's first answer loads torch: seconds
  wwiseStatus().then(showWwise);
  const { variant, gpu } = await (await fetch("/api/version")).json();
  const show = (cuda) => list.replaceChildren(core, wwise, cuda);
  if (variant === "CUDA") {
    const drawActive = (status) => {
      const switched = status?.state === "switched-cpu";
      const row = componentTile("NVIDIA CUDA", gpu || "No CUDA device accessible", !switched,
        switched ? "CPU used after a restart" : "Installed");
      if (status?.message) row.title = status.message;
      if (switched || status?.canSwitchCpu) {
        const go = document.createElement("button");
        go.type = "button";
        go.className = "model-get";
        go.textContent = switched ? "Restart" : "Use CPU";
        go.setAttribute("aria-label", switched ? "Restart RS Studio on CPU" : "Switch to CPU runtime");
        go.addEventListener("click", async () => {
          if (switched) window.cwQuitRequested?.(() => shell.restart());
          else drawActive(await shell.cuda("use-cpu"));
        });
        row.append(go);
      }
      show(row);
    };
    drawActive(shell?.cuda ? await shell.cuda() : null);
    return;
  }
  const draw = (status) => {
    const { state, size, done, total, speed: rate, message } = status;
    const part = total ? Math.floor((done / total) * 100) : 0;
    const value = {
      idle: size ? weight(size) : "Not installed",
      ready: "Ready",
      downloading: total ? `${part}% · ${(done / 1e6).toFixed(1)} / ${mb(total)}${rate ? ` · ${(rate / 1e6).toFixed(1)} MB/s` : ""}` : status.stage || "Starting",
      paused: total ? `${part}% · ${(done / 1e6).toFixed(1)} / ${mb(total)}` : "Paused",
      failed: "Error", installed: "Used after a restart", unavailable: "Not installed",
    }[state];
    const what = status.gpu && (state === "idle" || state === "ready" || state === "installed")
      ? (message || status.gpu) : "GPU acceleration";
    const row = componentTile("NVIDIA CUDA", what, state === "installed" || state === "ready", value);
    if (message) row.title = message;
    if ((state === "downloading" || state === "paused") && total) {
      const bar = span("model-bar");
      bar.style.setProperty("--done", `${part}%`);
      row.append(bar);
    }
    const [label, action] = CUDA_BUTTON[state] || CUDA_BUTTON.unavailable;
    const go = document.createElement("button");
    go.type = "button";
    go.className = "model-get";
    go.textContent = label;
    go.setAttribute("aria-label", `${label} NVIDIA CUDA`);
    go.disabled = state === "unavailable";
    go.addEventListener("click", async () => {
      if (state === "installed") window.cwQuitRequested?.(() => shell.restart());   // asks about unsaved work first
      else follow(await shell.cuda(action));
    });
    show(row);
    row.append(go);
  };
  // Redrawn while it downloads; a closed pane stops asking and reads it again when opened.
  const follow = (status) => {
    clearTimeout(cudaTimer);
    draw(status);
    if (status.state === "downloading") {
      cudaTimer = setTimeout(async () => { if (!list.closest("[hidden]")) follow(await shell.cuda()); }, POLL_MS);
    }
  };
  if (!shell?.cuda) {
    draw({ state: "unavailable", message: "Install this in the RS Studio window." });
    return;
  }
  follow(await shell.cuda());
}

function render(list, root) {
  const state = JSON.stringify(list.map(({ id, state }) => [id, state]));
  if (state !== inventoryState) {
    inventoryState = state;
    window.dispatchEvent(new Event("models-changed"));
  }
  if (root.closest("[hidden]")) return;
  const panes = {
    "Stem separation": root.querySelector(".model-list-separation"),
    "Note detection": root.querySelector(".model-list-detection"),
  };
  for (const el of Object.values(panes)) el.replaceChildren();
  for (const model of list) panes[model.kind]?.append(modelRow(model, root));

  const busy = list.some((m) => m.state === "downloading");
  clearTimeout(pollTimer);
  pollTimer = busy ? setTimeout(() => renderModels(root, null), POLL_MS) : null;
}

export async function renderModels(root = $("spModels"), shell = window.desktop) {
  const components = root.querySelector(".model-list-components");   // not in the first-run setup
  if (components && shell !== null) renderComponents(components, shell).catch((error) => setModelStatus(root, error.message, true));
  try {
    const res = await fetch("/api/models");
    if (!res.ok) throw new Error(`Request failed (${res.status})`);
    setModelStatus(root, "");
    render(await res.json(), root);
  } catch (error) {
    setModelStatus(root, error.message, true);
  }
}

window.addEventListener("cw-wwise-status", (event) => showWwise(event.detail));

export function stopModelPolling() {
  clearTimeout(pollTimer);
  pollTimer = null;
}

// The one destructive action here, so the one that asks first: a model is
// hundreds of megabytes to fetch again.
async function remove(model, root) {
  const size = model.size ? ` (${weight(model.size)})` : "";
  if (!await confirmAction({ title: `Remove ${model.label}?`,
    message: `This deletes the files${size}. You can download them again.`,
    confirmLabel: "Remove", danger: true })) return;
  setModelStatus(root, "");
  try {
    const res = await fetch(`/api/models/${model.id}`, { method: "DELETE" });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "remove failed");
    render(await res.json(), root);
  } catch (error) {
    setModelStatus(root, error.message, true);
  }
}

async function post(id, verb, root) {
  setModelStatus(root, "");
  seen.delete(id);  // a fresh transfer, so the old byte count is not a rate
  try {
    const res = await fetch(`/api/models/${id}/${verb}`, { method: "POST" });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `${verb} failed`);
    render(await res.json(), root);
  } catch (error) {
    setModelStatus(root, error.message, true);
  }
}

async function openFolder(id, root) {
  setModelStatus(root, "");
  try {
    const res = await fetch(`/api/models/${id}/open-folder`, { method: "POST" });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "Cannot open folder");
    // Re-check once the user switches back after dropping weights into the folder.
    window.addEventListener("focus", () => renderModels(root, null), { once: true });
  } catch (error) {
    setModelStatus(root, error.message, true);
  }
}

