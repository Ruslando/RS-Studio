import { uniqueDetectedNotes } from "./note-merge.js";
import { operationRequest } from "./operation-progress.js";
import { toast } from "./notify.js";
import { placeFloating } from "./floating-position.js";
// On-demand note detection: the per-stem model dropdown, the floating detect
// panel, running a detector over a whole stem or an Alt-dragged time frame, and
// merging the results into the active edit layer.
//
// Everything this file used to draw now lives in note-render.js.

import { confirmAppendBtn, confirmBackdrop, confirmCancelBtn, confirmMsgEl, confirmReplaceBtn, detectBtn, detectClose, detectInstrumentRow, detectInstrumentSel, detectModelSel, detectPanel, detectStatus, detectStemNameEl, detectTargetLayer } from "./dom.js";
import { ESC_DEPTH, registerEscapeLayer } from "./escape-stack.js";
import { draw } from "./repaint.js";
import { commit, snapshotEdit } from "./edit-history.js";
import { nid } from "./ids.js";
import { S, setSelection } from "./store.js";
import { projectStart } from "./project-position-core.js";
import { activateLane, curStemObj, editLanes, refreshCounts, renderLanes, targetLane } from "./lanes.js";
import { selectStem } from "./project.js";
import { timeField } from "./time-field.js";
import { fmtTime } from "./util.js";
import { fileTimeOf, songTimeOf } from "./audio-offset.js";

// ---- on-demand detection (per stem) ----
let detectorCatalog = [];
let instrumentManuallyChosen = false;
let lastInstrumentStem = null;
let requiredModel = null;
let detectionEpoch = 0;
let completedDetections = 0;
let detecting = false;
let cancelMerge = null;

function updateDetectButton() {
  document.getElementById("detectButtonLabel").textContent = "Detect";
  detectBtn?.setAttribute("aria-busy", String(detecting));
  if (detectBtn) detectBtn.disabled = detecting ||
    !!detectModelSel?.selectedOptions[0]?.disabled ||
    (!!requiredModel && detectModelSel?.value !== requiredModel);
}

function selectedDetectorInfo() {
  return detectorCatalog.find((item) => item.id === detectModelSel?.value) || null;
}

function defaultInstrumentFor(stem, options) {
  const valid = new Set(options.map((opt) => opt.id));
  const hint = `${stem?.separation?.part || ""} ${stem?.id || ""} ${stem?.name || ""}`.toLowerCase();
  if (hint.includes("guitar") && valid.has("guitar")) return "guitar";
  if (hint.includes("bass") && valid.has("bass")) return "bass";
  if ((hint.includes("piano") || hint.includes("keys")) && valid.has("piano")) return "piano";
  if ((hint.includes("vocal") || hint.includes("voice")) && valid.has("voice")) return "voice";
  return valid.has("all") ? "all" : (options[0]?.id || "");
}

function syncInstrumentPicker({ resetToStem = false } = {}) {
  if (!detectInstrumentRow || !detectInstrumentSel) return;
  const options = selectedDetectorInfo()?.instruments || [];
  if (!options.length) {
    detectInstrumentRow.hidden = true;
    detectInstrumentSel.innerHTML = "";
    return;
  }
  const previous = detectInstrumentSel.value;
  detectInstrumentSel.innerHTML = options
    .map((opt) => `<option value="${opt.id}">${opt.label}</option>`).join("");
  if (!resetToStem && previous && options.some((opt) => opt.id === previous)) {
    detectInstrumentSel.value = previous;
  } else {
    detectInstrumentSel.value = defaultInstrumentFor(curStemObj(), options);
  }
  detectInstrumentRow.hidden = false;
}

export function requireDetectModel(model = null) {
  requiredModel = model;
  if (model && [...(detectModelSel?.options || [])].some((option) => option.value === model))
    detectModelSel.value = model;
  syncInstrumentPicker();
  updateDetectButton();
}

export const detectCompletionCount = () => completedDetections;

// Results from a step the reader has left must not write into restored state.
export function cancelPendingDetection() {
  detectionEpoch++;
  cancelMerge?.();
  detecting = false;
  updateDetectButton();
}

async function loadDetectors() {
  if (!detectModelSel) return;
  try {
    const items = await (await fetch("/api/detectors")).json();
    detectorCatalog = Array.isArray(items) ? items : [];
    // Read after the request: a model picked while the list loads is kept.
    const selected = detectModelSel.value;
    detectModelSel.innerHTML = detectorCatalog
      .map((d) => `<option value="${d.id}" ${d.available ? "" : "disabled"}>${d.label}${d.available ? "" : ` — ${d.reason || "Missing model files"}`}</option>`).join("");
    if (detectorCatalog.some((item) => item.id === selected && item.available)) detectModelSel.value = selected;
    if (requiredModel && [...detectModelSel.options].some((option) => option.value === requiredModel))
      detectModelSel.value = requiredModel;
    syncInstrumentPicker({ resetToStem: !instrumentManuallyChosen });
    updateDetectButton();
  } catch { /* leave empty; Detect will no-op */ }
}

// Reflect what Detect will run on (whole stem, or the Alt-dragged frame) while
// idle. Result/error text overwrites this until the next frame change.
export function updateDetectStatus() {
  const $ = id => document.getElementById(id);
  const state = S.state;
  if (state) {
    const stemSel = $("detectStemSelect"), layerSel = $("detectLayerSelect");
    if (stemSel) {
      stemSel.innerHTML = state.stems.map(st => `<option value="${st.id}">${st.name}</option>`).join("");
      stemSel.value = state.curStem;
    }
    if (layerSel) {
      const lanes = editLanes(), target = targetLane();
      layerSel.innerHTML = lanes.map((l, i) => `<option value="${i}">${l.name}</option>`).join("") || `<option value="">No note layer</option>`;
      layerSel.value = String(Math.max(0, lanes.indexOf(target)));
    }
    const whole = $("detectWhole"), from = $("detectFrom"), to = $("detectTo");
    if (whole && from && to) {
      const r = S.detectRegion;
      whole.checked = !r;
      from.value = String(+(r ? Math.min(r.t0, r.t1) : 0).toFixed(3));
      to.value = String(+(r ? Math.max(r.t0, r.t1) : state.duration || 0).toFixed(3));
      from.disabled = to.disabled = !r;
    }
  }
  if (detectStatus) detectStatus.textContent = "";
}

// The three Detect inputs that change what it runs on: the viewed audio, the target layer
// and the range. Each writes straight to the state the rest of the editor already reads.
function wireDetectSources() {
  const $ = id => document.getElementById(id);
  $("detectStemSelect")?.addEventListener("change", e => {
    selectStem(e.target.value);
    instrumentManuallyChosen = false;
    lastInstrumentStem = e.target.value;
    syncInstrumentPicker({ resetToStem: true });
    updateDetectStatus();
  });
  $("detectLayerSelect")?.addEventListener("change", e => {
    const lane = editLanes()[+e.target.value];
    if (lane) activateLane(lane);
    updateDetectStatus();
  });
  const whole = $("detectWhole"), from = $("detectFrom"), to = $("detectTo");
  const apply = () => {
    if (!S.state) return;
    if (whole.checked) S.detectRegion = null;
    else {
      const dur = S.state.duration || 0;
      let t0 = Math.min(Math.max(0, +from.value || 0), dur), t1 = Math.min(Math.max(0, +to.value || 0), dur);
      if (t1 - t0 < 0.05) t1 = Math.min(dur, t0 + 0.05);
      S.detectRegion = { t0, t1 };
    }
    draw();
  };
  whole?.addEventListener("change", () => {
    if (!whole.checked && !S.detectRegion && S.state) S.detectRegion = { t0: 0, t1: S.state.duration || 0 };
    else if (whole.checked) S.detectRegion = null;
    updateDetectStatus(); draw();
  });
  from?.addEventListener("change", () => { if (!whole.checked) { apply(); updateDetectStatus(); } });
  to?.addEventListener("change", () => { if (!whole.checked) { apply(); updateDetectStatus(); } });
  timeField(from); timeField(to);
}

// Ask whether detected notes should replace the notes already there or be appended
// alongside them. `scoped` is true for an Alt-dragged time frame (replace clears
// just the frame), false for a whole-lane detect (replace clears the whole lane).
// Resolves "replace" | "append" | null (cancel).
function confirmDetectMerge(count, laneName, scoped) {
  return new Promise((resolve) => {
    confirmMsgEl.textContent = scoped
      ? `The selected time frame already has ${count} note${count === 1 ? "" : "s"} in “${laneName}”.`
      : `“${laneName}” already has ${count} note${count === 1 ? "" : "s"}.`;
    confirmBackdrop.hidden = false;
    let done = false;
    const finish = (v) => {
      if (done) return; done = true;
      if (cancelMerge === onCancel) cancelMerge = null;
      confirmBackdrop.hidden = true;
      confirmReplaceBtn.removeEventListener("click", onReplace);
      confirmAppendBtn.removeEventListener("click", onAppend);
      confirmCancelBtn.removeEventListener("click", onCancel);
      window.removeEventListener("keydown", onKey, true);
      resolve(v);
    };
    const onReplace = () => finish("replace");
    const onAppend = () => finish("append");
    const onCancel = () => finish(null);
    cancelMerge = onCancel;
    const onKey = (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); onCancel(); } };
    confirmReplaceBtn.addEventListener("click", onReplace);
    confirmAppendBtn.addEventListener("click", onAppend);
    confirmCancelBtn.addEventListener("click", onCancel);
    window.addEventListener("keydown", onKey, true);   // capture so it beats the global Esc handlers
    confirmReplaceBtn.focus();
  });
}

// A note counts as "in the frame" if its span overlaps it at all — so the merge
// prompt fires (and Replace clears) for anything visibly inside the band.
const inFrame = (n, r) => n.start < r.t1 && n.end > r.t0;

async function runDetect() {
  if (!S.state || !detectModelSel.value ||
      detectModelSel.selectedOptions[0]?.disabled ||
      (requiredModel && detectModelSel.value !== requiredModel)) return;
  const epoch = ++detectionEpoch;
  // Detection can take a while; the user may open a different project — or delete
  // the target layer — before the response lands. `lane` and the status line
  // belong to THIS project and THIS layer, so every await below re-checks both.
  // Only the Detect button is disabled during the request; the layer list stays
  // live, and writing into a removed layer loses the notes while reporting
  // success.
  const state = S.state;
  const lane = targetLane();
  if (!lane) { detectStatus.textContent = "no note layer"; return; }
  const stillTargeting = () => S.state === state && editLanes().includes(lane);
  const model = detectModelSel.value, stemId = state.curStem;
  const channel = curStemObj()?.channel || "stereo";
  const region = S.detectRegion;   // snapshot — the band may be cleared mid-request
  detecting = true;
  closeDetectPanel();
  updateDetectButton();
  try {
    // If the target layer already holds notes (inside the frame, or anywhere when
    // detecting the whole lane), ask how to merge instead of silently appending.
    let mergeMode = "append";
    const existing = region
      ? lane.notes.filter((n) => inFrame(n, region)).length
      : lane.notes.length;
    if (existing) {
      mergeMode = await confirmDetectMerge(existing, lane.name, !!region);
      if (epoch !== detectionEpoch) return;
      if (mergeMode === null) { detectStatus.textContent = "cancelled"; return; }
      if (!stillTargeting()) return;
    }
    detectStatus.textContent = region ? "detecting range…" : "detecting…";
    const body = { job: state.job, stem: stemId, model, channel };
    const detectorInfo = selectedDetectorInfo();
    const instrumentId = detectorInfo?.instruments?.length ? detectInstrumentSel?.value : "";
    if (instrumentId) body.instruments = instrumentId;
    // The server reads the file: its own time, not the song's (audio-offset.js).
    const source = state.stems.find((stem) => stem.id === stemId);
    if (region) { body.start = Math.max(0, fileTimeOf(region.t0, source)); body.end = Math.max(0, fileTimeOf(region.t1, source)); }
    const modelName = detectModelSel.selectedOptions[0]?.textContent || model;
    const instLabel = instrumentId && instrumentId !== "all"
      ? (detectorInfo.instruments.find((opt) => opt.id === instrumentId)?.label || "")
      : "";
    const sourceName = curStemObj()?.name || stemId;
    const detail = `${instLabel ? `${modelName} · ${instLabel}` : modelName} · ${sourceName} → ${lane.name}`;
    const data = await operationRequest("/api/detect", body, "Detecting notes", detail);
    if (data.warning) toast(data.warning, 6000, "warn");
    if (epoch !== detectionEpoch || !stillTargeting()) return;
    // Drop the detector's raw note timings straight into the active edit lane
    // (shifted only by the stem's audio offset and clamped to the song's span)
    // without snapping or adjusting to the editor's grid/tempo settings.
    const floor = projectStart(state);
    const ceiling = Number.isFinite(state.duration) && state.duration > 0 ? state.duration : Infinity;
    let added = (data.notes || [])
      .map((n) => ({ ...n, start: songTimeOf(n.start, source), end: songTimeOf(n.end, source) }))
      .filter((note) => note.start >= 0 && note.end > floor)   // none from audio before the song
      .map((n) => ({ ...n, start: Math.max(floor, n.start), end: Math.min(ceiling, n.end), id: nid() }))
      .filter((note) => note.end > note.start);
    if (added.length) {
      const prev = snapshotEdit();
      // Replace clears the frame's notes (scoped detect) or the whole lane (full detect).
      if (mergeMode === "replace") lane.notes = region ? lane.notes.filter((n) => !inFrame(n, region)) : [];
      added = uniqueDetectedNotes(lane.notes, added);
      lane.notes.push(...added);
      commit(prev, undefined, null, { preserveTiming: true });
      setSelection(new Set(added));
      S.state.lanes.forEach((l) => (l.active = l === lane));
      renderLanes(); refreshCounts(); draw();
    }
    detectStatus.textContent = (added.length
      ? `${mergeMode === "replace" ? "replaced → " : "+"}${added.length} note${added.length === 1 ? "" : "s"} → “${lane.name}”`
      : "no notes found" + (region ? " in range" : "")) +
      (data.warning ? ` · ⚠ ${data.warning}` : "");
    completedDetections++;
  } catch (e) {
    if (epoch === detectionEpoch && S.state === state)
      detectStatus.textContent = e.cancelled ? "detection cancelled" : "detection failed: " + e.message;
  } finally {
    if (epoch === detectionEpoch) {
      detecting = false;
      updateDetectButton();
    }
  }
}

// ---- detect panel (floating popover: opened explicitly from the context menu) ----


function detectPanelOpen() { return detectPanel && !detectPanel.hidden; }

function closeDetectPanel() {
  if (detectPanel) detectPanel.hidden = true;
  document.removeEventListener("mousedown", detectPanelOutside, true);
}

function detectPanelOutside(e) {
  // Answering a child dialog or navigating the walkthrough is not a click
  // outside this workflow. Closing here also moves the tour card mid-click.
  if (e.target.closest?.(".tour-card, #actionConfirmBackdrop, #confirmBackdrop")) return;
  if (detectPanelOpen() && !detectPanel.contains(e.target)) closeDetectPanel();
}

export function openDetectPanel(clientX, clientY) {
  if (!detectPanel || !S.state) return;
  if (detectStemNameEl) detectStemNameEl.textContent = curStemObj() ? curStemObj().name : S.state.curStem;
  const stemChanged = lastInstrumentStem !== S.state.curStem;
  if (stemChanged) {
    lastInstrumentStem = S.state.curStem;
    instrumentManuallyChosen = false;
  }
  loadDetectors();
  syncInstrumentPicker({ resetToStem: stemChanged || !instrumentManuallyChosen });
  updateDetectStatus();
  detectPanel.hidden = false;
  // Clamp into the viewport near the click.
  placeFloating(detectPanel, clientX, clientY, 0);
  setTimeout(() => document.addEventListener("mousedown", detectPanelOutside, true), 0);
}

export function init_detect() {
  registerEscapeLayer(ESC_DEPTH.panel, () => {
    if (!detectPanelOpen()) return false;
    closeDetectPanel(); return true;
  });
  wireDetectSources();
  if (detectBtn) detectBtn.addEventListener("click", () => { runDetect(); });
  detectModelSel?.addEventListener("change", () => {
    syncInstrumentPicker({ resetToStem: !instrumentManuallyChosen });
    updateDetectButton();
  });
  detectInstrumentSel?.addEventListener("change", () => { instrumentManuallyChosen = true; });
  loadDetectors();
  window.addEventListener("models-changed", loadDetectors);
  detectClose?.addEventListener("click", closeDetectPanel);
}
