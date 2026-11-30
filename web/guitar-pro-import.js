// Browser-facing Guitar Pro import flow. Parsing stays client-side in alphaTab;
// the chosen staves come in as new layers, each keeping its part of the file.

import { bpmInput, gpImportBackdrop, gpImportClose, gpImportConfirm, gpImportFile, gpImportStatus, gpImportSummary, gpImportTracks, importGpBtn, offsetInput, tsDenInput, tsNumInput, welcomeGpBtn } from "./dom.js";
import { draw } from "./repaint.js";
import { convertGpScore, gpProjectionSignature, inspectGpScore, packLaneSource, textComments } from "./guitar-pro-core.js";
import { currentGridState, setSubdiv } from "./grid-controls.js";
import { rebuildLanes, refreshCounts, renderLanes } from "./lanes.js";
import { loadWithScreen } from "./project-loading.js";
import { openNewProject } from "./new-project.js";
import { mapLane, saveToServer } from "./project.js";
import { markSaved, refreshSaveState } from "./save-state.js";
import { S } from "./store.js";
import { TUNINGS } from "./tunings.js";
import { dedupeIds } from "./ids.js";
import { projectShiftPlan, projectStart } from "./project-position-core.js";
import { addTiming, syncTiming, timingIdOf } from "./timing.js";
import { coverScoreDuration, normalizeScoreBars } from "./score-structure-core.js";
import { sectionMarkersFromScoreBars } from "./section-marker-core.js";
import { loadAlphaTab, refreshTabIfOpen } from "./tablature.js";

let pending = null;
// True only while confirmImport() is in flight. closeImport() guards on this and
// not on gpImportConfirm.disabled: Confirm is *also* disabled when the file has
// no guitar/bass tracks and when it failed to parse, and those are exactly the
// cases where you most need a way out. Keying the guard off the button made the
// dialog uncloseable there — no Cancel, no X, no backdrop, no Escape.
let importing = false;

// Bars, keys and repeats ride along with an imported score. They used to be
// installed by the Score structure overlay, which the design system deletes;
// this is the only caller, so the function lives at its call site now.
export function importedStructure(converted) {
  const target = Math.max(Number(converted?.duration) || 0, Number(S.state.duration) || 0,
    ...S.state.editLanes.flatMap((lane) => lane.notes.map((note) => Number(note.end) || 0)));
  const scoreBars = coverScoreDuration(
    normalizeScoreBars(converted?.guitarPro?.score?.masterBars || [], converted?.duration), target);
  return { scoreBars, sectionMarkers: sectionMarkersFromScoreBars(scoreBars), target };
}

function installImportedScoreBars(converted) {
  if (!S.state) return;
  const { scoreBars, sectionMarkers, target } = importedStructure(converted);
  S.state.scoreBars = scoreBars;
  S.state.sectionMarkers = sectionMarkers;
  S.state.scoreDuration = target;
}

// Imported into an existing project: the file's layers get their own timing — its
// grid, tempo markers, bars and sections — and the song's stays as it was.
function ownImportedTiming(converted, lanes) {
  const { scoreBars, sectionMarkers, target } = importedStructure(converted);
  const g = converted.grid;
  const id = addTiming({
    grid: { bpm: g.bpm, offset: +g.offset || 0, subdiv: g.subdiv, tsNum: g.tsNum, tsDen: g.tsDen },
    tempoMap: g.tempoMap, sectionMarkers, scoreBars,
  });
  for (const lane of lanes) lane.timing = id;
  S.state.scoreDuration = Math.max(Number(S.state.scoreDuration) || 0, target);
}

function setImportStatus(message = "", error = false) {
  gpImportStatus.textContent = message;
  gpImportStatus.hidden = !message;
  gpImportStatus.classList.toggle("error", error);
}

function closeImport() {
  if (importing) return;
  gpImportBackdrop.hidden = true;
  pending = null;
  setImportStatus();
}

const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
const GM_GUITARS = { 24: "Nylon guitar", 25: "Steel guitar", 26: "Jazz guitar", 27: "Clean guitar", 28: "Muted guitar", 29: "Overdriven guitar", 30: "Distortion guitar", 31: "Guitar harmonics",
  32: "Acoustic bass", 33: "Finger bass", 34: "Pick bass", 35: "Fretless bass", 36: "Slap bass", 37: "Slap bass", 38: "Synth bass", 39: "Synth bass" };
const mmss = (seconds) => { const t = Math.round(seconds); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`; };

// Tuning is always said: the app's own name when the strings match one, else the note letters,
// lowest string first. Guitar Pro's own name is often empty.
function tuningLabel(track) {
  const staff = track.staves.find((st) => st.tuning.length);
  if (!staff) return "";
  const known = Object.values(TUNINGS).find((t) => t.tuning.length === staff.tuning.length && t.tuning.every((n, i) => n === staff.tuning[i]));
  const name = known ? known.label : [...staff.tuning].reverse().map((n) => NOTE_NAMES[((n % 12) + 12) % 12]).join(" ");
  return staff.capo > 0 ? `${name} · capo ${staff.capo}` : name;
}

const picked = (list) => [...list.querySelectorAll('input[type="checkbox"]:checked')].map((input) => Number(input.value));

function syncCount() {
  const total = gpImportTracks.querySelectorAll('input[type="checkbox"]:not(:disabled)').length, n = picked(gpImportTracks).length;
  const count = document.getElementById("gpImportCount");
  if (count) count.textContent = `${n} of ${total} selected`;
  gpImportConfirm.disabled = n === 0;
  gpImportConfirm.textContent = `Add ${n} track${n === 1 ? "" : "s"}`;
}

// The track rows, in whichever list asks: this window's, or the New project window's right column.
function renderTracks(inspection, list, onChange) {
  list.replaceChildren();
  for (const track of inspection.tracks) {
    const row = document.createElement("label");
    row.className = `gp-import-track${track.supported ? "" : " unsupported"}`;
    const check = document.createElement("input");
    check.type = "checkbox";
    check.value = String(track.index);
    check.checked = track.supported;
    check.disabled = !track.supported;
    check.addEventListener("change", onChange);
    const main = document.createElement("span");
    main.className = "gp-import-track-main";
    const name = document.createElement("span");
    name.className = "gp-import-track-name";
    name.textContent = track.name;
    const detail = document.createElement("span");
    detail.className = track.supported ? "gp-import-track-detail" : "gp-import-track-reason";
    detail.textContent = track.supported
      ? [GM_GUITARS[track.program] || "", tuningLabel(track)].filter(Boolean).join(" · ")
      : track.reason;
    const count = document.createElement("span");
    count.className = "gp-import-track-kind";
    count.textContent = track.supported ? track.noteCount.toLocaleString("en-US") : "";
    main.append(name, detail);
    row.append(check, main, count);
    list.append(row);
  }
}

function renderSummary(inspection, file) {
  gpImportSummary.replaceChildren();
  const title = document.createElement("b"); title.className = "gp-sum-title"; title.textContent = inspection.title || file.name;
  const who = [inspection.artist, inspection.album].filter(Boolean).join(" · ");
  const facts = document.createElement("span"); facts.className = "gp-sum-facts";
  facts.textContent = [inspection.duration ? mmss(inspection.duration) : "", inspection.tempo ? `${Math.round(inspection.tempo)} BPM` : ""].filter(Boolean).join(" · ");
  gpImportSummary.append(title);
  if (who) { const w = document.createElement("span"); w.className = "gp-sum-who"; w.textContent = who; gpImportSummary.append(w); }
  if (facts.textContent) gpImportSummary.append(facts);
  // Only when the lengths really differ: the score will not line up with the audio.
  const audio = Number(S.state?.duration) || 0;
  if (audio && inspection.duration && Math.abs(audio - inspection.duration) > 2) {
    const warn = document.createElement("span"); warn.className = "gp-sum-warn";
    warn.textContent = `The score is ${mmss(inspection.duration)} long, the audio is ${mmss(audio)}.`;
    gpImportSummary.append(warn);
  }
}

async function chooseFile(file) {
  const standalone = !S.state;   // no project open: the file starts one, in the New project window
  if (!standalone) {
    setImportStatus(`Reading ${file.name}…`);
    gpImportBackdrop.hidden = false;
    gpImportConfirm.disabled = true;
  }
  try {
    await loadAlphaTab();
    const bytes = new Uint8Array(await file.arrayBuffer());
    const score = alphaTab.importer.ScoreLoader.loadScoreFromBytes(bytes, new alphaTab.Settings());
    const version = alphaTab.Environment?.version || "";
    const inspection = inspectGpScore(score, version);
    pending = { file, score, inspection, version };
    if (standalone) return await startProjectFromScore(file, inspection);
    const supported = inspection.tracks.filter((track) => track.supported).length;
    document.getElementById("gpImportTitle").textContent = "Add from Guitar Pro";
    renderSummary(inspection, file);
    renderTracks(inspection, gpImportTracks, syncCount);
    setImportStatus();
    syncCount();
    if (supported === 0) gpImportConfirm.disabled = true;
  } catch (error) {
    pending = null;
    gpImportBackdrop.hidden = false;
    document.getElementById("gpImportTitle").textContent = "Import Guitar Pro";
    gpImportSummary.textContent = file.name;
    gpImportTracks.replaceChildren();
    setImportStatus(`Could not read this Guitar Pro file: ${error.message}`, true);
    gpImportConfirm.disabled = true;
  }
}

function applyImportedGrid(grid) {
  bpmInput.value = grid.bpm;
  offsetInput.value = (+grid.offset || 0).toFixed(3);
  setSubdiv(grid.subdiv);
  tsNumInput.value = grid.tsNum;
  tsDenInput.value = String(grid.tsDen);
  S.state.tempoMap = grid.tempoMap.map((marker) => ({ ...marker }));
  S.appliedGrid = currentGridState();
  S.appliedOffset = S.appliedGrid.offset;
}

// The New project window with the score's details filled in and its tracks to choose from.
// Create makes the project (with or without audio), then the chosen tracks come into it.
async function startProjectFromScore(file, inspection) {
  const list = document.createElement("div");
  list.className = "gp-import-tracks";
  const { score } = pending;
  const draft = {
    title: inspection.title || file.name.replace(/\.(?:gp|gpx|gp[345])$/i, ""), artist: inspection.artist, album: inspection.album,
    facts: [inspection.duration ? mmss(inspection.duration) : "", inspection.tempo ? `${Math.round(inspection.tempo)} BPM` : ""].filter(Boolean).join(" · "),
    finalize: { scoreDuration: inspection.duration, tempo: inspection.tempo, filename: file.name },
    list, selected: () => picked(list),
    total: () => list.querySelectorAll('input[type="checkbox"]:not(:disabled)').length,
    afterCreate: (tracks) => importScore(tracks, true),
    dispose: () => { if (pending?.score === score) pending = null; },
  };
  const render = (onChange) => renderTracks(inspection, list, onChange);
  draft.render = render;
  if (!await openNewProject({ gp: draft })) pending = null;
}

// `fresh`: the project was just made from this file (New project window), so the file's
// timing is the project's. Otherwise the layers come into an open project with their own.
async function importScore(selected, fresh) {
  const converted = convertGpScore(pending.score, selected, pending.version);
  const startAt = projectStart(S.state);
  if (startAt) {
    // A newly imported score starts at the project's boundary too.
    const importedState = { ...converted, scoreDuration: converted.duration, stems: [] };
    projectShiftPlan(importedState, [{ grid: converted.grid, tempoMap: converted.grid.tempoMap,
      scoreBars: converted.guitarPro.score.masterBars }]).apply(startAt);
    converted.duration = importedState.duration;
  }
  if (fresh) {
    // The window already filled these in; the score only supplies what is still empty.
    const mine = S.state.metadata || {};
    for (const [key, value] of Object.entries(converted.metadata || {})) if (value && !mine[key]) mine[key] = value;
    S.state.metadata = mine;
  }

  // Every layer already in the project stays; the file's layers come in beside them.
  const retained = S.state.editLanes;
  // Remove only the untouched initial placeholder. Empty user-created/configured
  // lanes are real project content and should survive an import.
  const lonePlaceholder = retained.length === 1 && !retained[0].notes.length
    && /^Layer 1$/i.test(retained[0].name || "") && /^edit(?:_|$)/.test(retained[0].id || "");
  const base = lonePlaceholder ? [] : retained;
  for (const lane of base) lane.active = false;
  const imported = converted.editLanes.map(lane => mapLane(lane, projectStart(S.state)));
  if (imported[0]) imported[0].active = true;
  // Each layer keeps its staff of the file (guitar-pro-core.js packLaneSource);
  // the file itself is not kept. The staves of one track stay one part.
  const full = JSON.parse(alphaTab.model.JsonConverter.scoreToJson(pending.score));
  const importId = Date.now().toString(36);
  const sources = await Promise.all(converted.editLanes.map((lane) =>
    packLaneSource(full, lane.sourceTrackIndex, lane.sourceStaffIndex)));
  // Into an existing project the file's layers bring their own timing, so the
  // song's tempo markers and sections stay untouched (Layer settings can make
  // them follow the song). A project made from the file takes the file's timing.
  const own = !fresh;
  if (own) ownImportedTiming(converted, imported);
  imported.forEach((lane, i) => {
    lane.gpSource = { data: sources[i], part: `${importId}:${converted.editLanes[i].sourceTrackIndex}`,
      timing: timingIdOf(lane), projection: gpProjectionSignature(lane) };
  });
  S.state.editLanes = [...base, ...imported];
  for (const lane of imported) lane.comments = [...(lane.comments || []), ...textComments(lane)];
  dedupeIds();   // the same file again brings the same layer and note ids; the new copies get fresh ones
  syncTiming();   // live: the first imported layer's timing
  if (!own) { installImportedScoreBars(converted); applyImportedGrid(converted.grid); }

  S.selection = new Set();
  S.voicingRevision++;
  rebuildLanes();
  renderLanes();
  refreshCounts();
  draw();
  refreshSaveState();
  // A project from a newer version stays unsaved: only the user's own save, which
  // asks first (saveProject), may write it.
  if (!S.state.newerFormat) {
    await saveToServer();
    markSaved();
  }
  pending = null;
  refreshTabIfOpen();
}

async function confirmImport() {
  if (!pending) return;
  const selected = picked(gpImportTracks);
  if (!selected.length) { setImportStatus("Select at least one guitar or bass track.", true); return; }
  importing = true;
  gpImportConfirm.disabled = true;
  gpImportClose.disabled = true;
  setImportStatus();
  // The loading screen: the window cannot be used while this runs. A failure is
  // said there, and Back returns to this window.
  try {
    await loadWithScreen(async () => {
      await importScore(selected, false);
      gpImportBackdrop.hidden = true;
    }, { title: "Importing Guitar Pro", failureTitle: "Could not import the file" });
  } finally {
    importing = false;
    gpImportConfirm.disabled = false;
    gpImportClose.disabled = false;
  }
}

export function init_guitar_pro_import() {
  importGpBtn.addEventListener("click", () => gpImportFile.click());
  welcomeGpBtn?.addEventListener("click", () => gpImportFile.click());
  // A window event, not an exported function project.js could call: this module
  // already imports five names from project.js, so a direct call back would close
  // an import cycle. The dispatch side is project.js's drop/open handler.
  window.addEventListener("cw-open-guitar-pro", (event) => chooseFile(event.detail));
  gpImportFile.addEventListener("change", () => {
    const file = gpImportFile.files[0];
    gpImportFile.value = "";
    if (file) chooseFile(file);
  });
  gpImportClose.addEventListener("click", closeImport);
  gpImportConfirm.addEventListener("click", confirmImport);
  document.getElementById("gpImportAll")?.addEventListener("click", () => {
    gpImportTracks.querySelectorAll('input[type="checkbox"]:not(:disabled)').forEach((box) => { box.checked = true; });
    syncCount();
  });
  document.getElementById("gpImportCancel")?.addEventListener("click", closeImport);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !gpImportBackdrop.hidden) closeImport();
  });
}

