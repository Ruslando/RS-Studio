import { initLayerDialog } from "./layer-dialog.js";
import { snapshotInputs, revertInputs, inputsDirty } from "./settings-inputs.js";
import { OWN_ARROWS, initSettingsArrows } from "./arrow-nav.js";
import { rememberModalOpener } from "./modal-focus.js";
import { renderCoverPreview } from "./cover-preview.js";
import { closeMenus, wireMenuAnchors, wireMenu } from "./menus.js";
import { panelControls, syncPanelControls } from "./canvas-controls.js";
import { icon } from "./icons.js";
// Top-level chrome: the File/Edit/View menu bar, toolbar view switch, and the
// floating (non-modal) Settings panel.

import { ZOOM_STEP } from "./constants.js";
import { ESC_DEPTH, registerEscapeLayer } from "./escape-stack.js";
import { $, inTourCard, stage } from "./dom.js";
import { draw } from "./repaint.js";
import { refreshEditorPreviews } from "./editor-previews.js";
import { initCollapsibleSections, setSection } from './collapsible-sections.js';
import { setTimelineScrollPreviewVisible } from "./timeline-scroll-preview.js";
import { redo, undo, updateUndoButtons } from "./edit-history.js";
import { resetZoom, zoomCenter } from "./geometry.js";
import { FIXED_SHORTCUTS, KEY_COMMANDS, conflictOf, eventKey, keyOf, keySnapshot, resetKeys, restoreKeys, setKey, shortcutTitle } from "./keymap.js";
import { beginTuningDraft, dropTuningDraft, revertTuningDraft, saveTuningDraft, tuningDraftOpen, tuningDraftDirty } from "./tuning-editor.js";
import { beginSoundDraft, dropSoundDraft, revertSoundDraft, saveSoundDraft, selectToneSound, soundDraftDirty } from "./sound-designer.js";
import { railScale, railsHidden, setRailScale, setRailsHidden } from "./marker-rails.js";
import { panelMotion } from "./panel-motion.js";
import { applyCoverChange, coverStatus, latinFields, metadataPayload, normalizeMetadata, uploadDroppedProjectCover, uploadProjectCover } from "./metadata.js";
import { setTuning } from "./project.js";
import { refreshSaveState } from "./save-state.js";
import { renderModels, stopModelPolling } from "./models.js";
import { S } from "./store.js";
import { exportRocksmith, fillRocksmithSettings } from "./rocksmith-export.js";
import { exportModernGp, exportTab, setView } from "./tablature.js";
import { runFindSimilar } from "./tracing.js";
import { detectTempoMap } from "./tempo-detect.js";

// ---- spectrogram drag mode ----
// Empty-space drag pans; Ctrl/Cmd draws and Shift/Alt retain selection gestures.
const TOOL_CURSOR = { pan: "grab", select: "default", trace: "crosshair", marquee: "crosshair", frame: "col-resize" };

function setTool(tool) {
  S.toolMode = tool;
  if (stage) stage.style.cursor = TOOL_CURSOR[tool] || "default";
  draw();
}

// ---- menu bar (File / Edit / View) ----
const menubarEl = $("menubar");

// (The top-level Stem menu was removed — stem solo/mute live on the per-stem
// S/M buttons in the sidebar; Add stem is the "+ Add stem" button there.)

// ---- Settings: two context-sensitive surfaces ----
// 1. Layer modal (#settingsPanel): centered overlay. Opened by a layer's edit button.
// 2. Settings modal (#settingsModal): centered window from the menu-bar Settings
//    dropdown (Trace for now; more sections will swap into its body later).
const settingsModalBackdrop = $("settingsModalBackdrop"), settingsModalClose = $("settingsModalClose");

// One modal, panes swapped by `section` ("trace" | "project" | "keys" | "appearance" | "models").
const SP_TITLES = { trace: "Editor options", project: "Project details", keys: "Keyboard shortcuts", appearance: "Appearance", models: "Models", tunings: "Tunings" };
// Rule 20: the primary names the work. A settings window applies; an editor saves.
let spSection = "trace";

// Rule 17: the scrim is a promise that nothing has changed yet. These panes all
// applied live — theme and trace threshold repaint as you touch
// them, which is the only way to judge them — so staging here is a snapshot on
// open and a revert on Cancel, not a deferred write. Escape, Cancel, the close
// and a backdrop click are all the same key, and all four take this path.
// The Tunings page keeps its own draft (tuning-editor.js), so it stays out of this.
let spSnapshot = null;
let projectDraft = null;
function snapshotSettings() {
  const elements = new Set([...(spSnapshot?.inputs || []).map(({ el }) => el),
    ...snapshotInputs($("settingsModal")).map(({ el }) => el)]);
  spSnapshot = { keys: keySnapshot(), inputs: [...elements].map(el => ({ el,
    v: ["checkbox", "radio"].includes(el.type) ? el.checked : el.value })) };
  syncSettingsActions();
}
function syncSettingsActions() {
  const keys = value => JSON.stringify(Object.entries(value).sort(([a], [b]) => a.localeCompare(b)));
  const inputs = spSnapshot?.inputs.filter(({ el }) => !["projPitchTarget", "projPitchShiftAudio"].includes(el.id)) || [];
  const dirty = !!spSnapshot && (inputsDirty(inputs) || keys(keySnapshot()) !== keys(spSnapshot.keys)
    || soundDraftDirty() || tuningDraftDirty() || (projectDraft && projectDraft.state === S.state &&
      ['coverArt', 'coverArtName', 'coverArtUpdatedAt'].some(key => projectDraft.metadata[key] !== S.state.metadata?.[key])));
  const project = spSection === "project";
  $("settingsApply").textContent = project ? "Save changes" : "Apply";
  $("settingsApply").hidden = !project && (!dirty || spSection === "models");
  $("settingsApply").disabled = project && (!dirty || !S.state || S.state.job === "tutorial");
  $("settingsApply").classList.toggle("primary", project);   // elsewhere "Apply & close" leads
  $("settingsApplyClose").hidden = project || $("settingsApply").hidden;
  $("settingsCancel").hidden = !project && $("settingsApply").hidden;
  const footer = $("settingsApply").closest(".dialog-footer");
  footer.hidden = $("settingsApply").hidden && $("keymapReset").hidden;
}
function revertSettings() {
  if (!spSnapshot) return;
  revertInputs(spSnapshot.inputs);
  restoreKeys(spSnapshot.keys);
  spSnapshot = null;
}

function showSettingsPane(section) {
  if (spSection === "models" && section !== "models") stopModelPolling();
  spSection = section;
  $("spTempo").hidden = true;
  const editorPane = section === "trace" || section === "fretboard";
  $("spTrace").hidden = !editorPane;
  $("spTrace").dataset.view = section;
  $("spTraceTitle").textContent = section === "fretboard" ? "Fretboard" : "Spectrogram";
  if (editorPane) for (const sec of $("spTrace").querySelectorAll(".sound-section")) setSection(sec, true);   // the sidebar chooses the section; none stays folded
  $("spProject").hidden = section !== "project";
  $("spKeys").hidden = section !== "keys";
  $("spAppearance").hidden = section !== "appearance";
  $("spModels").hidden = section !== "models";
  $("spTunings").hidden = section !== "tunings";
  $("spSounds").hidden = section !== "sounds";
  $("spExport").hidden = section !== "export";
  $("settingsModalTitle").textContent = section === "project" ? SP_TITLES.project : "Settings";
  $("settingsApply").textContent = "Apply";
  $("settingsApply").disabled = false;   // renderProjectSettings disables it with no project open
  $("keymapReset").hidden = section !== "keys";
  // Rule 18: 720 only because the body carries repeating rows — the shortcut
  // table, and the model list, whose rows need name, state and size on one line.
  $("settingsModal").classList.toggle("settings-window", section !== "project");
  $("settingsModal").classList.toggle("project-window", section === "project");
  $("settingsNav").hidden = section === "project";
  document.querySelectorAll("[data-settings-pane]").forEach((button) => {
    const selected = button.dataset.settingsPane === section;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-current", selected ? "page" : "false");
  });
  if (section === "project") renderProjectSettings();
  if (section === "models") renderModels();
  if (section === "tunings" && !tuningDraftOpen()) beginTuningDraft(tuningSelect);
  if (section === "sounds") beginSoundDraft();
  if (section === "keys") { setKeyTab("edit"); renderKeymap(); }
  if (editorPane) refreshEditorPreviews();
  setTimelineScrollPreviewVisible(section === "trace");
  syncSettingsActions();
}

let tuningSelect = null;   // the tuning the Tunings page opens on
export function openSettingsModal(section = "trace", selectTuning = null) {
  projectDraft = section === 'project' && S.state ? { state: S.state, metadata: normalizeMetadata(S.state.metadata) } : null;
  dropTuningDraft();
  dropSoundDraft();
  tuningSelect = selectTuning;
  fillRocksmithSettings();   // the export window may have saved new values since
  showSettingsPane(section);
  settingsModalBackdrop.hidden = false;
  snapshotSettings();
  // It opens on its page in the left list, where the arrow keys start.
  if (section !== "project" && !OWN_ARROWS.includes(section)) {
    rememberModalOpener($("settingsModal"), document.activeElement);
    $("settingsNav").querySelector(".active")?.focus();
  }
}

function switchSettingsPane(section) {
  showSettingsPane(section);
  // Capture each pane on its first visit. Returning to a pane must keep its
  // original values so Cancel restores changes across the whole window.
  const seen = new Set(spSnapshot.inputs.map(({ el }) => el));
  spSnapshot.inputs.push(...snapshotInputs($("settingsModal")).filter(({ el }) => !seen.has(el)));
  syncSettingsActions();
}

// Toggle the two sub-tabs of the keyboard pane (Editable / Fixed).
function setKeyTab(name) {
  $("keysPaneEdit").hidden = name !== "edit";
  $("keysPaneFixed").hidden = name !== "fixed";
  document.querySelectorAll("#spKeys .keymap-tab").forEach((b) => {
    const active = b.dataset.keytab === name;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", String(active));
    b.tabIndex = active ? 0 : -1;
  });
}

// Cancel: every page goes back to how it was when the window opened or was last applied. The
// window stays open, on the same page and the same tuning or tone preset.
function discardSettings() {
  revertSettings();
  revertTuningDraft();
  if (spSection === "sounds") revertSoundDraft();
  else dropSoundDraft();
  showSettingsPane(spSection);
  snapshotSettings();
}

// Closing stops the Models poll: a closed window that keeps asking the server
// every second is a window that never actually closed.
function cancelSettingsModal() { projectDraft = null; revertSettings(); dropTuningDraft(); dropSoundDraft(); stopModelPolling(); setTimelineScrollPreviewVisible(false); settingsModalBackdrop.hidden = true; }
// Project details is the one pane whose values live on the server, so its
// primary is the only one that has work left to do when it is pressed.
async function applySettingsModal() {
  if (spSection === "project") { saveProjectSettings(); return; }
  if (!(await saveTuningDraft({ keepOpen: true }))) return;   // an unsaved built-in edit made them stay
  if (!saveSoundDraft()) { showSettingsPane("sounds"); return; }
  snapshotSettings();
  return true;
}

// The editor's Settings menu lists the window's own sidebar, a line where it starts a new group.
function fillSettingsMenu(list) {
  for (const entry of $("settingsNav").children) {
    if (entry.classList.contains("nav-group")) {
      if (list.children.length) list.append(Object.assign(document.createElement("div"), { className: "menu-sep" }));
      continue;
    }
    const item = Object.assign(document.createElement("button"), { type: "button", className: "menu-item", textContent: entry.textContent });
    item.dataset.openPane = entry.dataset.settingsPane;
    item.addEventListener("click", () => openSettingsModal(item.dataset.openPane));
    list.append(item);
  }
}

// The footer floats over the page. A page too long for the window gets room to scroll its end
// clear of the buttons; one that fits gets none, so showing them never brings up a scrollbar.
function watchSettingsFit() {
  const body = $("settingsModal").querySelector(".settings-layout > .dialog-body");
  const panes = [...body.querySelectorAll(":scope > .sp-pane")];
  const sizes = new ResizeObserver(() => {
    const pane = panes.find(p => !p.hidden);
    body.classList.toggle("under-actions", !!pane && pane.offsetHeight + 2 * parseFloat(getComputedStyle(body).paddingTop) > body.clientHeight + 1);
  });
  for (const el of [body, ...panes]) sizes.observe(el);
}

function projectSettingsMeta() {
  if (!S.state) return normalizeMetadata({});
  return projectDraft?.state === S.state ? projectDraft.metadata : normalizeMetadata(S.state.metadata);
}

const projLatin = latinFields({ title: "projTitle", artist: "projArtist", album: "projAlbum" });

function collectProjectSettingsMeta() {
  const meta = normalizeMetadata(projectSettingsMeta());
  meta.title = ($("projTitle").value || "").trim();
  meta.artist = ($("projArtist").value || "").trim();
  meta.album = ($("projAlbum").value || "").trim();
  meta.year = ($("projYear").value || "").trim();
  return projLatin.read(meta);
}

function setProjectMetaStatus(msg, error = false) {
  const el = $("projMetaStatus");
  if (!el) return;
  el.textContent = msg || "";
  el.hidden = !msg;
  // Status is an 8px dot, never coloured text — the class draws it.
  el.classList.toggle("error", error);
}

function renderProjectCover(meta) {
  renderCoverPreview(meta, {
    thumb: $("projCoverThumb"), title: $("projCoverTitle"),
    sub: $("projCoverSub"), clear: $("projCoverClear"),
  });
}

// Concert pitch: cents from A440 <-> the integer target A4 frequency.
const hzOf = (cents) => 440 * 2 ** (cents / 1200);
const centsOfHz = (hz) => 1200 * Math.log2(hz / 440);

function desiredProjectTuning() {
  const tuning = S.state?.tuning || { reference: 0, shift: 0 };
  const reference = tuning.reference || 0;
  const target = centsOfHz(Number($("projPitchTarget").value));
  return { reference, shift: $("projPitchShiftAudio").checked ? target - reference : 0 };
}

function projectPitchPending() {
  const current = S.state?.tuning || { reference: 0, shift: 0 };
  const activeShift = Math.abs(current.shift || 0) >= 0.05;
  if (!$("projPitchShiftAudio").checked) return activeShift;
  if (!$("projPitchTarget").checkValidity()) return true;
  const targetHz = Math.round(Number($("projPitchTarget").value));
  const currentHz = Math.round(hzOf((current.reference || 0) + (current.shift || 0)));
  return !activeShift ? targetHz !== Math.round(hzOf(current.reference || 0)) : targetHz !== currentHz;
}

function renderTuningNotes() {
  const tuning = S.state?.tuning || { estimate: null, reference: 0, shift: 0 };
  const hasAudio = !!S.state?.stems?.length;
  $("projPitchDetected").textContent = !hasAudio || tuning.estimate == null
    ? "Not detected" : `${Math.round(hzOf(tuning.estimate))} Hz`;
  const tunable = !!S.state && S.state.job !== "tutorial" && hasAudio;
  $("projPitchTarget").disabled = !tunable;
  $("projPitchShiftAudio").disabled = !tunable;
  $("projPitchApply").hidden = !tunable || !projectPitchPending();
  $("projPitchApply").disabled = !tunable;
}

// One Pitch section, shown in Project details and in the Rocksmith export window:
// it moves to whichever is opening, so the controls and their state stay one.
function placePitchSection(host) {
  const section = $("projTuning");
  if (host) host.append(section);
  else $("projMetaStatus").before(section);
  setPitchStatus("");
  fillTuningFields();
}

function setPitchStatus(msg, error = false) {
  const el = $("projPitchStatus");
  el.textContent = msg || "";
  el.hidden = !msg;
  el.classList.toggle("error", error);
}

function fillTuningFields() {
  const tuning = S.state?.tuning || { reference: 0, shift: 0 };
  $("projPitchTarget").value = String(Math.round(hzOf((tuning.reference || 0) + (tuning.shift || 0))));
  $("projPitchShiftAudio").checked = Math.abs(tuning.shift || 0) >= 0.05;
  renderTuningNotes();
}

async function applyProjectPitchShift() {
  if (!S.state || !projectPitchPending()) return;
  if ($("projPitchShiftAudio").checked && !$("projPitchTarget").reportValidity()) return;
  const state = S.state;
  const button = $("projPitchApply");
  $("projPitchTarget").disabled = true;
  $("projPitchShiftAudio").disabled = true;
  button.disabled = true;
  button.textContent = "Applying…";
  setPitchStatus("Applying pitch shift...");
  try {
    await setTuning(desiredProjectTuning());
    if (S.state !== state) return;
    fillTuningFields();
    setPitchStatus("Pitch shift applied");
    if (!$("settingsModalBackdrop").hidden) snapshotSettings();
  } catch (err) {
    setPitchStatus(err.message, true);
  } finally {
    button.textContent = "Apply pitch shift";
    renderTuningNotes();
  }
}

function renderProjectSettings() {
  const on = !!S.state && S.state.job !== "tutorial";
  const meta = projectSettingsMeta();
  $("projTitle").value = meta.title || (S.state && (S.state.name || S.state.filename)) || "";
  $("projArtist").value = meta.artist || "";
  $("projAlbum").value = meta.album || "";
  $("projYear").value = meta.year || "";
  renderProjectCover(meta);
  placePitchSection(null);   // back from the export window, if it was there
  for (const id of ["projTitle", "projArtist", "projAlbum", "projYear", "projCoverDrop", "settingsApply"])
    if ($(id)) $(id).disabled = !on;
  projLatin.fill(meta);
  $("projCoverDrop").setAttribute("aria-disabled", String(!on));
  $("projCoverDrop").tabIndex = on ? 0 : -1;
  $("projCoverClear").disabled = !on;
  setProjectMetaStatus("");
}

async function saveProjectSettings() {
  if (!S.state || S.state.job === "tutorial") return;
  const meta = collectProjectSettingsMeta();
  if (!meta.title || !meta.artist) { setProjectMetaStatus("Enter a song title and an artist.", true); return; }
  const state = S.state;
  setProjectMetaStatus("Saving...");
  try {
    const res = await fetch(`/api/projects/${S.state.job}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ metadata: metadataPayload(meta) }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "save failed");
    if (S.state !== state) return;
    state.metadata = meta;
    if (projectDraft?.state === state) projectDraft.metadata = normalizeMetadata(meta);
    refreshSaveState();   // the project is named after these details
    setProjectMetaStatus("Saved");
    snapshotSettings();
  } catch (err) {
    setProjectMetaStatus(err.message, true);
  }
}

async function changeProjectSettingsCover(run, working, done) {
  if (!S.state || S.state.job === "tutorial") return;
  const draft = projectDraft;
  const meta = await applyCoverChange(collectProjectSettingsMeta(), run, coverStatus($("projCoverDrop"), setProjectMetaStatus), working, done);
  if (!meta || !draft || projectDraft !== draft || draft.state !== S.state) return;
  draft.metadata = meta;
  renderProjectSettings();
  syncSettingsActions();
}

const uploadProjectSettingsCover = (file) => file && changeProjectSettingsCover(
  () => uploadProjectCover(S.state.job, file, { draft: true }), "Uploading cover art...", "Cover art staged");
const uploadProjectSettingsCoverFromDrop = (dataTransfer) => changeProjectSettingsCover(
  () => uploadDroppedProjectCover(S.state.job, dataTransfer, { draft: true }), "Uploading cover art...", "Cover art staged");
const clearProjectSettingsCover = () => changeProjectSettingsCover(
  () => Promise.resolve({ coverArt: null, coverArtName: '', coverArtUpdatedAt: null, coverArtUrl: '' }), "Removing cover art...", "Cover art removed");

// One row per remappable command: its label + a button showing the bound key.
// Clicking the button captures the next keypress (Esc cancels); a key already in
// use is rejected with an inline note rather than silently stealing the binding.
let keyCapture = null;   // { id } while waiting for the next keypress
function renderKeymap() {
  const list = $("keymapList");
  list.replaceChildren(...KEY_COMMANDS.map((c) => {
    const row = document.createElement("div");
    row.className = "keymap-row";
    row.dataset.command = c.id;
    const name = document.createElement("span");
    name.className = "keymap-name"; name.textContent = c.label;
    const btn = document.createElement("button");
    btn.className = "keymap-key" + (keyCapture && keyCapture.id === c.id ? " capturing" : "");
    // The paragraph that said this is gone (rule 24); the sentence belongs to
    // the control it is about, and the control is the chip you click.
    btn.title = "Click, then press the new key";
    btn.setAttribute('aria-label', `Bind ${c.label}`);
    btn.textContent = keyCapture && keyCapture.id === c.id ? "press a key…" : keyOf(c.id) || "Unassigned";
    btn.addEventListener("click", () => { keyCapture = { id: c.id }; renderKeymap(); });
    const controls = document.createElement('span'); controls.className = 'keymap-actions';
    controls.append(btn);
    const clear = document.createElement('button'); clear.type = 'button';
    clear.className = 'icon-btn icon-btn--compact'; clear.innerHTML = icon('close', 12);
    clear.title = 'Remove shortcut'; clear.setAttribute('aria-label', `Unbind ${c.label}`);
    clear.disabled = !keyOf(c.id);
    clear.addEventListener('click', () => { keyCapture = null; setKey(c.id, null); renderKeymap(); });
    controls.append(clear); row.append(name, controls);
    return row;
  }));
  $("keymapFixed").replaceChildren(...FIXED_SHORTCUTS.map((f) => {
    const row = document.createElement("div");
    row.className = "keymap-row";
    const name = document.createElement("span");
    name.className = "keymap-name"; name.textContent = f.label;
    const key = document.createElement("span");
    key.className = "keymap-key keymap-fixed-key"; key.textContent = f.keys;
    row.append(name, key);
    return row;
  }));
  syncSettingsActions();
}

// Active only while a row is in capture mode; runs at capture phase so the
// pressed key rebinds instead of firing its old action.
function captureKey(e) {
  if (!keyCapture) return;
  e.preventDefault(); e.stopPropagation();
  if (e.key === "Escape") { keyCapture = null; renderKeymap(); return; }
  if (/^(Shift|Control|Alt|Meta)$/.test(e.key)) return;   // wait for a real key
  const key = eventKey(e), id = keyCapture.id;
  const clash = conflictOf(key, id);
  keyCapture = null;
  if (clash) { renderKeymap(); $("keymapList").querySelector(".keymap-row").scrollIntoView({ block: "nearest" }); toastKeyClash(clash.label, key); return; }
  setKey(id, key); renderKeymap();
}

function toastKeyClash(label, key) {
  let n = $("keymapNote");
  if (!n) { n = document.createElement("p"); n.id = "keymapNote"; n.className = "sp-note keymap-clash"; $("spKeys").append(n); }
  n.textContent = `“${key}” is already used by ${label}.`;
}

// The marker layer has two ways in — the View menu item and the chevron on the
// stage — so both go through here and the check, the chevron and the canvas
// cannot disagree. The menu item carries no label of its own state: a toggled
// item shows an accent check in the shortcut column, which is the whole readout.
// The chevron does name its action, because a mark on a canvas has no other way
// to say which direction it goes.
function setMarkerLanes(hidden) {
  const from = railScale();
  setRailsHidden(hidden);
  revealRails(from);
  $("menuMarkerLanesCheck").hidden = hidden;
  const label = hidden ? "Show marker lanes" : "Hide marker lanes";
  syncPanelControls("markers", !hidden, label);
  draw();
}

// Reveal the complete stack like the other panels. Reversing mid-gesture starts
// from its current extent; reduced motion settles immediately.
let railFrame = 0;
function revealRails(from) {
  cancelAnimationFrame(railFrame);
  const to = railScale();
  if (from === to) return;
  const { duration: dur, ease } = panelMotion();
  const t0 = performance.now();
  const step = () => {
    const k = dur > 0 ? Math.min(1, (performance.now() - t0) / dur) : 1;
    const eased = ease(k);
    setRailScale(from + (to - from) * eased);
    draw();
    if (k < 1) railFrame = requestAnimationFrame(step);
  };
  step();
}

// Keep the toolbar's read-only tempo/meter/grid readout in sync with grid state.
export function init_ui({ doCopy, doCut, doDelete, doPaste, renderLayerSettings }) {
  // Live editors keep playback usable: blank space releases field focus, and
  // the large field labels must not activate an input through their default click.
  const liveEditorControl = 'input, select, textarea, button, a, [contenteditable], [role="button"], [role="checkbox"], [role="radio"]';
  document.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || event.target.closest(liveEditorControl)) return;
    const labelControl = event.target.closest('label')?.control;
    if (labelControl?.matches('input[type="checkbox"], input[type="radio"]')) return;
    const active = document.activeElement;
    if (active?.closest('.live-editor')) active.blur();
  }, true);
  document.addEventListener('click', (event) => {
    if (!event.target.closest('.live-editor') || event.target.closest(liveEditorControl)) return;
    const control = event.target.closest('label')?.control;
    if (control?.matches('input:not([type="checkbox"]):not([type="radio"]), select, textarea')) {
      event.preventDefault();
    }
  }, true);
  const syncShortcutHints = () => {
    for (const [id, command, label] of [
      ['zoomIn', 'zoomIn', 'Zoom in'], ['zoomOut', 'zoomOut', 'Zoom out'],
      ['zoomReset', 'resetZoom', 'Reset zoom'], ['menuZoomReset', 'resetZoom', 'Reset zoom'],
      ['menuDelete', 'delete', 'Delete selection'],
    ]) $(id).title = shortcutTitle(label, command);
    $('menuZoomIn').querySelector('.kbd').textContent = keyOf('zoomIn') || '';
    $('menuZoomOut').querySelector('.kbd').textContent = keyOf('zoomOut') || '';
    $('menuZoomReset').querySelector('.kbd').textContent = keyOf('resetZoom') || '';
    $('menuDelete').querySelector('.kbd').textContent = keyOf('delete') || '';
    for (const control of document.querySelectorAll('[data-panel-toggle]')) {
      const id = { sidebar: 'sidebar', artifacts: 'artifacts', markers: 'markerLanes', fretboard: 'fretboard' }[control.dataset.panelToggle];
      if (id) control.title = shortcutTitle(control.getAttribute('aria-label'), id);
    }
  };
  window.addEventListener('cw-keymap-changed', syncShortcutHints);
  syncShortcutHints();
  initCollapsibleSections($("spTrace"), 'rs-studio.editor-sections.collapsed', () => {
    refreshEditorPreviews();
    setTimelineScrollPreviewVisible(!$("spTrace").hidden && !$("spectrogramSettings").hasAttribute('data-collapsed'));
  });
  window.addEventListener('cw-open-tone-designer', event => {
    if (settingsModalBackdrop.hidden) openSettingsModal('sounds'); else switchSettingsPane('sounds');
    selectToneSound(event.detail.laneId, event.detail.markerId);
  });
  for (const slot of document.querySelectorAll('[data-ui-icon]')) {
    slot.innerHTML = icon(slot.dataset.uiIcon, Number(slot.dataset.iconSize) || 16, slot.dataset.iconClass);
  }
  // A number field marked data-stepper gets its up/down pair. The
  // field's own min, max and step decide what a press does.
  for (const input of document.querySelectorAll('.stepper input[data-stepper]')) {
    const step = up => {
      if (up) input.stepUp(); else input.stepDown();
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    };
    // data-stepper="joined": [ − ] 1.3 × [ + ] in one outlined box, for a value you nudge more than you type.
    if (input.dataset.stepper === 'joined') {
      const box = input.closest('.stepper'); box.classList.add('stepper--joined');
      const mk = (text, title, up) => {
        const button = document.createElement('button');
        button.type = 'button'; button.className = 'stepper-btn'; button.textContent = text; button.title = title; button.setAttribute('aria-label', title);
        button.addEventListener('click', () => step(up));
        return button;
      };
      const unit = document.createElement('span'); unit.className = 'stepper-unit'; unit.textContent = '×';
      input.before(mk('−', 'Decrease', false)); input.after(unit, mk('+', 'Increase', true));
      continue;
    }
    const nudge = document.createElement('span');
    nudge.className = 'stepper-nudge';
    for (const [name, title, up] of [['chevronUp', 'Increase', true], ['chevronDown', 'Decrease', false]]) {
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'stepper-btn'; button.tabIndex = -1;   // arrow keys already step the field
      button.title = title; button.setAttribute('aria-label', title); button.innerHTML = icon(name, 12);
      button.addEventListener('click', () => {
        if (up) input.stepUp(); else input.stepDown();
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
      });
      nudge.append(button);
    }
    input.closest('.stepper').append(nudge);
  }
  document.querySelector('#spKeys .keymap-tabs').addEventListener('keydown', (event) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const name = event.key === 'Home' ? 'edit' : event.key === 'End' ? 'fixed' :
      $("keysPaneEdit").hidden ? 'edit' : 'fixed';
    setKeyTab(name);
    document.querySelector(`[data-keytab="${name}"]`).focus();
  });
  document.querySelectorAll("[data-settings-pane]").forEach((button) =>
    button.addEventListener("click", () => switchSettingsPane(button.dataset.settingsPane)));
  initSettingsArrows($("settingsModal"));

  registerEscapeLayer(ESC_DEPTH.modal, () => {
    if (settingsModalBackdrop.hidden) return false;
    cancelSettingsModal(); return true;   // rule 17: Escape and Cancel are the same key
  });
  initLayerDialog({ renderLayerSettings, openTunings: key => openSettingsModal("tunings", key) });
  setTool("pan");
  fillSettingsMenu($("settingsMenu"));
  wireMenuAnchors(menubarEl, updateUndoButtons);
  $("welcomeSettingsBtn").addEventListener("click", () => openSettingsModal("appearance"));
  wireMenuAnchors($("welcome"), updateUndoButtons);
  document.addEventListener("click", (e) => {
    if (!inTourCard(e.target) && !e.target.closest(".menu-anchor")) closeMenus();
  });
  wireMenu("menuPreviewTab", () => setView("tab"));
  wireMenu("menuExportModernGp", () => exportModernGp());
  wireMenu("menuExportTab", exportTab);
  wireMenu("menuExportRocksmith", () => { if (S.state) placePitchSection($("rsPitchHost")); exportRocksmith(); });
  wireMenu("menuUndo", undo);
  wireMenu("menuRedo", redo);
  wireMenu("menuCut", doCut);
  wireMenu("menuCopy", doCopy);
  wireMenu("menuPaste", () => doPaste());
  wireMenu("menuDelete", doDelete);
  wireMenu("menuFindSimilar", runFindSimilar);
  wireMenu("menuZoomIn", () => zoomCenter("x", ZOOM_STEP));
  wireMenu("menuZoomOut", () => zoomCenter("x", 1 / ZOOM_STEP));
  wireMenu("menuZoomReset", resetZoom);
  wireMenu("menuMarkerLanes", () => setMarkerLanes(!railsHidden()));
  for (const button of panelControls("markers")) button.addEventListener("click", () => setMarkerLanes(!railsHidden()));
  settingsModalClose.addEventListener("click", cancelSettingsModal);
  $("settingsApply").addEventListener("click", applySettingsModal);
  $("settingsApplyClose").addEventListener("click", async () => { if (await applySettingsModal()) cancelSettingsModal(); });   // nothing left to revert
  watchSettingsFit();
  for (const type of ["input", "change", "click"]) {
    $("settingsModal").addEventListener(type, () => queueMicrotask(syncSettingsActions));
  }
  window.addEventListener("settings-draft-changed", syncSettingsActions);
  wireMenu("menuProjectSettings", () => openSettingsModal("project"));
  wireMenu("menuDetectTempo", detectTempoMap);
  $("projCoverDrop").addEventListener("click", (e) => {
    if (S.state?.job !== "tutorial" && !e.target.closest(".cover-clear")) $("projCoverInput").click();
  });
  $("projCoverDrop").addEventListener("keydown", (e) => {
    if (S.state?.job === "tutorial") return;
    if (e.target.closest(".cover-clear")) return;
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("projCoverInput").click(); }
  });
  $("projCoverInput").addEventListener("change", () => {
    if ($("projCoverInput").files[0]) uploadProjectSettingsCover($("projCoverInput").files[0]);
    $("projCoverInput").value = "";
  });
  $("projCoverClear").addEventListener("click", (e) => { e.stopPropagation(); clearProjectSettingsCover(); });
  // Project details is a dialog of its own, so its Cancel closes it.
  $("settingsCancel").addEventListener("click", () => (spSection === "project" ? cancelSettingsModal() : discardSettings()));
  $("projPitchTarget").addEventListener("input", renderTuningNotes);
  $("projPitchShiftAudio").addEventListener("change", renderTuningNotes);
  $("projPitchApply").addEventListener("click", applyProjectPitchShift);
  ["dragenter", "dragover"].forEach((ev) => $("projCoverDrop").addEventListener(ev, (e) => {
    e.preventDefault();
    if (S.state?.job !== "tutorial") $("projCoverDrop").classList.add("drag");
  }));
  ["dragleave", "drop"].forEach((ev) => $("projCoverDrop").addEventListener(ev, (e) => { e.preventDefault(); $("projCoverDrop").classList.remove("drag"); }));
  $("projCoverDrop").addEventListener("drop", (e) => {
    if (S.state?.job !== "tutorial") uploadProjectSettingsCoverFromDrop(e.dataTransfer);
  });
  $("keymapReset").addEventListener("click", () => { resetKeys(); renderKeymap(); });
  document.querySelectorAll("#spKeys .keymap-tab").forEach((b) =>
    b.addEventListener("click", () => setKeyTab(b.dataset.keytab)));
  window.addEventListener("keydown", captureKey, true);   // capture phase: rebinds before the key fires its action
}
