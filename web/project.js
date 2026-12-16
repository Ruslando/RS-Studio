// Project lifecycle: the self-contained .chart save/open bundle, unsaved-change
// tracking, the stem tab strip, and applying a loaded project's state into the
// editor.
//
// This module owns "is a project open" — the one place that decides whether the
// editor or the launcher is on screen, and the one place a project's state is
// built up or torn down. Three screens hang off it and none of them import back;
// each is handed its callbacks in init_project:
//
//   project-library.js   the launcher + the Open-project picker
//   new-project.js       the New Project modal (it owns its own draft)
//   stem-settings.js     the stem panel (its buttons call the ops below)

import { loadNotePositions } from "./voicing-core.js";
import { syncAllPhraseNames } from "./phrase-markers.js";
import { laneClock } from "./reference-clock.js";
import { alignAnchors } from "./reference-core.js";
import { settleRefGrid } from "./references.js";
import { operationRequest, uploadRequest } from "./operation-progress.js";
import { INSTRUMENTS, PX_PER_SEC, ZOOM_MAX_X, ZOOM_MAX_Y, ZOOM_MIN_X, ZOOM_MIN_Y, instrKey } from "./constants.js";
import { confirmAction, confirmChoice } from "./dialog.js";
import { updateDetectStatus } from "./detect.js";
import { appshell, attachAudioBtn, audio, bpmInput, clearArriving, closeProjBtn, detectStemNameEl, homeBtn, inTourCard, offsetInput, openBtn, openFileInput, projDirtyDot, projTab, projTabName, saveAsBtn, saveBtn, speedSel, stemTabsEl, tsDenInput, tsNumInput, warnEl } from "./dom.js";
import { draw } from "./repaint.js";
import { icon } from "./icons.js";
import { ESC_DEPTH, registerEscapeLayer } from "./escape-stack.js";
import { updateUndoButtons } from "./edit-history.js";
import { layout, syncRowHeight, updateZoomLabels } from "./geometry.js";
import { currentGridState, gridSubdiv, setSubdiv } from "./grid-controls.js";
import { dedupeIds, syncUidPastLoaded } from "./ids.js";
import { curStemObj, rebuildLanes, renderLanes } from "./lanes.js";
import { audioFileFromTransfer, metadataPayload, normalizeMetadata, projectName } from "./metadata.js";
import { applyPreservePitch, applyStemGains, disposeSynths, ensureStemMixer, isMasterStem, masterStem, masterStemAudible, pauseTransport, refreshStemAudio, resetStemMixer, warmSynths } from "./playback.js";
import { initNewProject, openNewProject, setMainFile } from "./new-project.js";
import { hideWelcome, initProjectLibrary, showWelcome } from "./project-library.js";
import { backendLabel, loadSeparators, separators } from "./separators.js";
import { closeStemSettings, initStemSettings, openStemSettings } from "./stem-settings.js";
import { chooseExportFile, toast } from "./notify.js";
import { loadWithScreen } from "./project-loading.js";
import { S } from "./store.js";
import { savedSplitView } from "./split-view.js";
import { beginProjectView, currentView, initProjectView, restoreView, savedView } from "./project-view.js";
import { coverScoreDuration, normalizeScoreBars } from "./score-structure-core.js";
import { normalizedLaneFields } from "./marker-rails.js";
import { withStartTone, toneMarkersForSave } from "./tone-marker-core.js";
import { loadPresetFolderData, readAvailableSoundPresets } from "./sound-presets-core.js";
import { START_TONES, loadOfficialTones } from "./official-tones.js";
import { normalizeSectionMarkers, sectionMarkersFromScoreBars, withEndSection } from "./section-marker-core.js";
import { normalizeComments } from "./comment-core.js";
import { acceptSavedAudio, configureSaveState, isDirty, markSaved, refreshSaveState } from "./save-state.js";
export { markSaved };
import { inferTablatureEnabled, laneScrollSpeed } from "./layer-role.js";
import { migrateMotifs } from "./motifs.js";
import { DEFAULT_REPEAT_MODE, normalizeRepeatGroups, normalizeRepeatMode } from "./repeats-core.js";
import { obeyedHolds } from "./hand-anchor-core.js";
import { HAND_ANCHOR_VERSION, normalizeHandAnchors } from './hand-anchor-state.js';
import { laneFingering } from './lane-fingering.js';
import { laneFretTuning, resolveTuning } from "./lane-tuning.js";
import { setView } from "./tablature.js";
import { clearMatches, prepareSpectSample } from "./tracing.js";
import { clamp, normLayerVolume } from "./util.js";
import { busLevel, mountBus, normMix, volumeControl } from "./volume.js";
import { SONG, loadTimings, timingData, timingIdOf, timingsForSave, withTiming } from "./timing.js";

// Mute a stem in the mixer. No argument (the shortcut) targets the viewed stem.
export function toggleStemMute(stem) {
  if (!S.state) return;
  stem = stem || curStemObj();
  if (!stem) return;
  const isMaster = isMasterStem(stem);
  if (!isMaster) {
    const fullSong = masterStem();
    if (fullSong) fullSong.muted = true;
  }
  stem.muted = !stem.muted;
  if (isMaster && !stem.muted) {
    for (const other of S.state.stems) {
      if (!isMasterStem(other)) { other.muted = false; other.solo = false; }
    }
  }
  applyStemGains();
  renderStemTabs();
  refreshSaveState();
  toast(`${isMaster ? "Full song" : `“${stem.name}”`} ${stem.muted ? "muted" : "unmuted"}`);
}

function toggleStemSolo(stem) {
  if (!S.state || !stem || isMasterStem(stem)) return;
  const master = masterStem();
  if (master) master.muted = true;
  stem.solo = !stem.solo;
  applyStemGains(); renderStemTabs(); refreshSaveState();
}

// ---- project save / open (self-contained .chart files) ----
// Snapshot the editor state in the shape the server merges into the manifest.
function projectBody() {
  const serialize = (l) => ({
    id: l.id, name: l.name, kind: l.kind, color: l.color, visible: l.visible,
    locked: !!l.locked,
    autoMuted: !!l._autoMuted,
    instrument: l.instrument, tuning: l.tuning, customTuning: l.customTuning,
    volume: normLayerVolume(l.volume),
    muted: l.muted, active: l.active, tablatureEnabled: l.tablatureEnabled !== false,
    ...(l.rocksmithArrangement ? { rocksmithArrangement: l.rocksmithArrangement } : {}), notes: l.notes,
    ...(Number.isFinite(l.scrollSpeed) ? { scrollSpeed: l.scrollSpeed } : {}),
    ...(l.bassPicked ? { bassPicked: true } : {}),
    ...(timingIdOf(l) !== SONG ? { timing: l.timing } : {}),   // absent: follows the song's timing
    ...normalizedLaneFields(l, Number(S.state.duration) || Infinity),
    ...(Number.isFinite(l.gmProgram) ? { gmProgram: l.gmProgram } : {}),
    ...(l.gpSource ? { gpSource: l.gpSource } : {}),
    ...(l.scoreText?.length ? { scoreText: l.scoreText } : {}),
    ...(l.gpTrack ? { gpTrack: l.gpTrack } : {}),
    ...(Number.isFinite(l.capo) ? { capo: l.capo } : {}),
    ...(Number.isFinite(l.transpositionPitch) ? { transpositionPitch: l.transpositionPitch } : {}),
    ...(Number.isFinite(l.displayTranspositionPitch) ? { displayTranspositionPitch: l.displayTranspositionPitch } : {}),
    ...(l.refBoxes && Object.keys(l.refBoxes).length ? { refBoxes: l.refBoxes } : {}),
    ...(l.repeatGroups?.length ? { repeatGroups: l.repeatGroups } : {}),
    ...(l.repeatMode && normalizeRepeatMode(l.repeatMode) !== DEFAULT_REPEAT_MODE ? { repeatMode: normalizeRepeatMode(l.repeatMode) } : {}),
    // Where the player put the fretting hand, in seconds. Written only when there is
    // one, so an untouched project gains no field.
    ...(l.handHolds?.length ? { handHolds: l.handHolds.map((h) => ({ id: h.id, t: h.t, fret: h.fret, ...(h.stay ? { stay: true } : {}) })) } : {}),
    ...(l.handAnchorVersion === HAND_ANCHOR_VERSION ? { handAnchorVersion: HAND_ANCHOR_VERSION } : {}),
  });
  const song = timingData(SONG);
  return {
    name: projectName(S.state),
    metadata: metadataPayload(S.state.metadata || {}),
    // Audio-mixer choices belong to the project too. Keep the persisted shape
    // deliberately small: audio/spectrogram metadata remains server-owned.
    stemSettings: S.state.stems.map((stem) => ({
      id: stem.id, muted: !!stem.muted, solo: !!stem.solo, volume: normLayerVolume(stem.volume), channel: stem.channel || "stereo",
      offset: stemOffset(stem),   // where the layer sits in the song (audio-offset.js)
    })),
    mix: normMix(S.state.mix),   // the two buses: all note layers, all audio layers
    projectStart: Number(S.state.projectStart) || 0,
    editLanes: S.state.editLanes.map(serialize),
    // The project's own grid, sections and bars are the SONG's timing — whichever
    // layer is active; layers with their own timing save theirs under `timings`.
    sectionMarkers: normalizeSectionMarkers(song.sectionMarkers || [], Number(S.state.duration) || Infinity),
    scoreBars: (song.scoreBars || []).map((bar) => ({ ...bar })),
    timings: timingsForSave(),
    scoreDuration: Number(S.state.scoreDuration) || Number(S.state.duration) || 1,
    view: { ...currentView(), split: savedSplitView() },
    grid: {
      bpm: song.grid.bpm, offset: song.grid.offset, subdiv: song.grid.subdiv,
      snap: true, showGrid: true,
      tsNum: song.grid.tsNum, tsDen: song.grid.tsDen,
      tempoMap: (song.tempoMap || []).map((m) => ({ t: +m.t, bpm: +m.bpm, tsNum: +m.tsNum, tsDen: +m.tsDen, subdiv: +m.subdiv || song.grid.subdiv })),
    },
  };
}

function projectFileName() {
  return (projectBody().name || "project").replace(/[^A-Za-z0-9._ -]+/g, "_") + ".chart";
}

async function projectBundle(overwrite) {
  if (!S.state) return;
  await prepareProjectHands();
  const state = S.state, body = structuredClone(projectBody());
  const used = new Set(body.editLanes.flatMap(lane => (lane.toneMarkers || []).map(marker => marker.tone)));
  body.tonePresets = Object.fromEntries(readAvailableSoundPresets().filter(preset => used.has(preset.id)).map(preset => [preset.id, preset.tone]));
  const res = await fetch(`/api/projects/${S.state.job}/export${overwriteQuery(overwrite)}`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "save failed");
  if (S.state === state) markSaved(body);
  return { blob: await res.blob(), name: projectFileName() };
}

// A project saved by a newer RS Studio (server.py PROJECT_FORMAT) is written only
// once the user agreed to (saveProject, which alone passes `overwrite`); the server
// refuses it otherwise.
const overwriteQuery = (overwrite) => overwrite ? "?overwrite=true" : "";

// Persist the current editor state into the project's library folder (its .runs
// dir). This is a true in-place save that works in every browser; reopening the
// project from the library reflects it.
export async function saveToServer({ overwrite = false } = {}) {
  if (S.state?.job === "tutorial") throw new Error("The walkthrough project cannot be saved");
  await prepareProjectHands();
  const state = S.state, body = structuredClone(projectBody());
  const editLanes = body.editLanes.map(lane => lane.toneMarkers ? { ...lane, toneMarkers: toneMarkersForSave(lane.toneMarkers) } : lane);
  const res = await fetch(`/api/projects/${state.job}${overwriteQuery(overwrite)}`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...body, editLanes }),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "save failed");
  if (S.state === state) markSaved(body);
}

// Capture old and newly generated hands once, including layers not yet viewed.
async function prepareProjectHands() {
  await Promise.all((S.state?.editLanes || []).filter(l => l.handAnchorVersion !== HAND_ANCHOR_VERSION
    || (l.notes.length && !l.handHolds?.length))
    .map(l => laneFingering(l)));
}

// Supply lifecycle-owned serialization without making editing features import
// the project loader, mixer and library back into their dependency graph.
configureSaveState({ S, projectBody, projectName, projTab, projTabName, projDirtyDot, saveBtn, saveAsBtn });

function projectLabel() { return projectName(S.state); }

// Leaving a project throws away everything since the last save, so ask first.
// True when it is safe to proceed: saved, discarded, or nothing to lose.
export async function confirmLeave() {
  if (!isDirty()) return true;
  const choice = await confirmChoice({
    title: `Save changes to “${projectLabel()}”?`,
    message: "You will lose your unsaved changes.",
    confirmLabel: "Save",
    discardLabel: "Do not save",
  });
  if (choice === "cancel") return false;
  return choice === "discard" || await saveProject();
}

// Save model:
//   • Save (Ctrl+S) → persist editor state into the project's library folder
//     in place. Works in every browser; reopening from the library reflects it.
//   • Export .chart (Ctrl+Shift+S) → download a portable, self-contained .chart
//     snapshot to import later or on another machine. It is NOT live-linked —
//     edits after export go to the library, not the file.
// True when the project is on disk afterwards — confirmLeave must not let go of
// unsaved work because a save failed.
export async function saveProject({ saveAs = false } = {}) {
  if (!S.state) return false;
  if (S.state.job === "tutorial") return false;
  if (S.state.newerFormat && !await confirmAction({
    title: "Save a project from a newer version?",
    message: "A newer version saved this project. If you save it here, you can lose data.",
    confirmLabel: "Save anyway", danger: true,
  })) return false;
  const overwrite = !!S.state.newerFormat;   // true only when the question above was answered
  try {
    if (saveAs) {
      const target = await chooseExportFile(projectFileName());   // where to, before anything is built
      if (!target) return false;
      const { blob } = await projectBundle(overwrite);
      await target.save(blob);
      toast(`Exported ${target.name}`, 2200, "ok");
    } else {
      await saveToServer({ overwrite });
      toast("Saved", 2200, "ok");
    }
    if (S.state.newerFormat) { S.state.newerFormat = false; refreshSaveState(); }   // it is this version's project now
    return true;
  } catch (e) {
    toast("Cannot save: " + e.message, 2200, "error");
    return false;
  }
}

// Import = upload a .chart; the server extracts it into a fresh library folder and
// returns the same payload shape as analyze, so the editor just restores it.
// `ask`: the project may stay in the library, unopened.
async function openProjectFile(file, { ask = true } = {}) {
  if (!file) return;
  let data;
  if (!await loadWithScreen(async () => {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/projects/import", { method: "POST", body: fd });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "Import failed");
    data = await res.json();
  }, { title: "Importing project", failureTitle: "Cannot import the project" })) return;
  if (ask && !await confirmAction({ title: "Open the project?", message: `“${data.name || file.name}” is in your library.`,
    confirmLabel: "Open", alternativeLabel: "Not now" })) {
    if (!S.state) showWelcome();   // its list now has the project
    return;
  }
  if (!await confirmLeave()) return;
  await loadWithScreen(async () => {
    await applyProject(data, { preferSavedView: false });
    await waitForProjectVisuals();
  });
}

// Import a .chart into the library. The hidden file input works in every browser;
// the imported project then lives in the library, not the picked file.
export function openProject() {
  openFileInput.click();
}

async function attachAudio(file) {
  if (!S.state || S.state.stems.length || !file) return;
  try {
    const state = S.state;
    const body = new FormData();
    body.append("audio", file);
    const data = await uploadRequest(`/api/projects/${state.job}/audio`, body, "Attaching audio", file.name);
    if (S.state !== state) return;
    await applyProject(data, { retainEdits: true });
    acceptSavedAudio(projectBody().stemSettings);
    toast("Audio attached", 2200, "ok");
  } catch (error) {
    toast("Cannot attach the audio: " + error.message, 6000, "error");
  }
}

function chooseAudioAttachment() {
  const input = document.createElement("input");
  input.type = "file"; input.accept = "audio/*,.mp3,.wav,.flac,.m4a,.ogg,.opus,.aac,.aiff";
  input.addEventListener("change", () => attachAudio(input.files[0]), { once: true });
  input.click();
}

// Return the UI to its initial "no project open" state.
// Notes/lanes share one object shape in every lane, so copy-paste is trivial.
export function mapLane(l, startAt = 0) {
  const instrument = instrKey(l.instrument);
  const tuning = resolveTuning(l);
  // The strings a position is checked against: an older project's stale override gives way to its kept answer.
  const fretTuning = laneFretTuning({ instrument, tuning,
    customTuning: l.customTuning || "", capo: Number.isFinite(l.capo) ? l.capo : 0,
    transpositionPitch: Number.isFinite(l.transpositionPitch) ? l.transpositionPitch : 0 });
  const notes = loadNotePositions(l.notes, fretTuning);
  migrateMotifs(notes);
  return {
    id: l.id, name: l.name, kind: "edit", color: l.color,
    visible: l.visible !== false, active: !!l.active, locked: !!l.locked,
    instrument,   // names the sound too (toneOf); a saved `tone` is dropped
    tuning,
    customTuning: l.customTuning || "",
    volume: normLayerVolume(l.volume),
    // "none" was the old field's way of saying a layer makes no sound. There is no
    // silent tone — the lane already has two controls for that — so it migrates to
    // the one the UI can show, rather than becoming a fourth state nothing draws.
    muted: !!l.muted || l.instrument === "none",
    _autoMuted: l.autoMuted === true,
    tablatureEnabled: inferTablatureEnabled(l),
    rocksmithArrangement: ["none", "lead", "rhythm", "alt_lead", "alt_rhythm", "bonus_lead", "bonus_rhythm", "bass", "alt_bass", "bonus_bass"].includes(l.rocksmithArrangement)
      ? l.rocksmithArrangement : undefined,
    scrollSpeed: l.scrollSpeed == null ? undefined : laneScrollSpeed(l),
    bassPicked: l.bassPicked === true || undefined,
    // Read back defensively: a bad fret or a bad time is dropped rather than
    // reaching the voicer, where it would move a hand nobody put.
    handAnchorVersion: l.handAnchorVersion === HAND_ANCHOR_VERSION ? HAND_ANCHOR_VERSION : undefined,
    handHolds: l.handAnchorVersion === HAND_ANCHOR_VERSION
      ? (Array.isArray(l.handHolds) && l.handHolds.length ? normalizeHandAnchors(notes, l.handHolds) : []) : Array.isArray(l.handHolds)
      ? obeyedHolds(notes, l.handHolds
        .map((h) => ({ id: h?.id || `anchor_${h?.t}_${h?.fret}`, t: Number(h?.t), fret: Number(h?.fret) }))
        .filter((h) => Number.isFinite(h.t) && Number.isFinite(h.fret) && h.fret >= 0)
        .sort((a, b) => a.t - b.t))
      : [],
    gmProgram: Number.isFinite(l.gmProgram) ? l.gmProgram : undefined,
    // Its part of the Guitar Pro file it was imported from (guitar-pro-core.js
    // packLaneSource). Older projects linked layers to one file kept with the
    // project instead; those load as ordinary layers.
    gpSource: typeof l.gpSource?.data === "string" ? l.gpSource : undefined,
    // A file's text and chord names over rests: kept for the Guitar Pro export, not shown.
    scoreText: Array.isArray(l.scoreText) && l.scoreText.length ? l.scoreText : undefined,
    gpTrack: l.gpTrack && typeof l.gpTrack === "object" ? l.gpTrack : undefined,
    timing: typeof l.timing === "string" ? l.timing : undefined,
    capo: Number.isFinite(l.capo) ? l.capo : 0,
    transpositionPitch: Number.isFinite(l.transpositionPitch) ? l.transpositionPitch : 0,
    displayTranspositionPitch: Number.isFinite(l.displayTranspositionPitch) ? l.displayTranspositionPitch : 0,
    notes,
    ...normalizedLaneFields(l),
    toneMarkers: withStartTone(normalizedLaneFields(l).toneMarkers, { instrument, rocksmithArrangement: l.rocksmithArrangement }, undefined, startAt),
    refBoxes: l.refBoxes && typeof l.refBoxes === "object" ? l.refBoxes : {},
    repeatGroups: normalizeRepeatGroups(l.repeatGroups, notes),
    ...(l.repeatMode && normalizeRepeatMode(l.repeatMode) !== DEFAULT_REPEAT_MODE ? { repeatMode: normalizeRepeatMode(l.repeatMode) } : {}),
  };
}

// Restore the full editor from a project payload (same shape from analyze & load).
// Load a project payload into the editor. Nine phases, in an order that matters:
//
//   1. tear down whatever was open (synths, the stem panel)
//   2. rebuild the SCORE STRUCTURE — bars first, because section markers snap to
//      bar boundaries and the migration below reads them
//   3. migrate section markers, which were briefly saved per layer
//   4. build S.state
//   5. repair ids, so freshly minted ones cannot collide with loaded ones
//   6. restore the active layer
//   7. restore view settings (stem, zoom, speed)
//   8. restore the grid, then the stem mixer
//   9. show the editor and paint
//
// Anything reading S.state must come after phase 4; anything minting an id must
// come after phase 5.
let projectVisuals = Promise.resolve();
export const waitForProjectVisuals = () => projectVisuals;

// Before project format 2 comments were the song's: the first layer takes them.
function adoptSongComments(lanes, comments) {
  const song = normalizeComments(comments);
  if (lanes[0] && song.length) lanes[0].comments = [...(lanes[0].comments || []), ...song];
}

// The audible end is the file's; the audio may sit earlier or later in the song (audio-offset.js).
const audibleEnd = (data) => Number(data.songEnd) > 0 ? Math.max(0, Number(data.songEnd) + stemOffset(data.stems?.[0])) : 0;
const restoredDuration = (data) => (data.duration ? timelineLength({ audioDuration: data.duration, stems: data.stems }) : data.duration);

// Restore file-owned structure before replacing the currently open state.
function restoredProjectStructure(data) {
  const duration = restoredDuration(data);
  // 2. score structure. The imported file's bars stand in for the song's only while
  // its layers follow the song; on their own timing they are that timing's bars.
  const gpOwnTiming = (data.editLanes || []).some((lane) => lane.sourceTrackIndex != null && data.timings?.[lane.timing]);
  const restoredBars = normalizeScoreBars(data.scoreBars?.length ? data.scoreBars : gpOwnTiming ? [] : data.guitarPro?.score?.masterBars,
    Number(data.scoreDuration) || Number(data.guitarPro?.score?.durationSeconds) || Number(duration));
  const noteEnd = Math.max(0, ...(data.editLanes || []).flatMap((lane) => (lane.notes || []).map((note) => Number(note.end) || 0)));
  const coveredBars = coverScoreDuration(restoredBars, Math.max(Number(duration) || 0, Number(data.scoreDuration) || 0, noteEnd));
  const sourceLanes = data.editLanes || [];

  // 3. section markers. Briefly, they were saved per layer. Fold those saves back into
  // the global song structure and deduplicate the cloned migration copies.
  const layerSections = sourceLanes.flatMap((lane) => lane.sectionMarkers || []);
  const sectionSource =
    Array.isArray(data.sectionMarkers) && data.sectionMarkers.length
      ? data.sectionMarkers
      : layerSections.length ? layerSections : sectionMarkersFromScoreBars(coveredBars);
  const restoredSections = withEndSection(sectionSource,
    audibleEnd(data) || Number(duration) || Number(data.scoreDuration),
    Number(duration) || Number(data.scoreDuration) || Infinity)
    .filter((marker, index, all) => index === all.findIndex((candidate) =>
      Math.abs(candidate.t - marker.t) < 1e-6 &&
      candidate.text === marker.text &&
      candidate.sectionType === marker.sectionType));

  return { sourceLanes, coveredBars, restoredSections };
}

function restoredProjectState(data, { sourceLanes, coveredBars, restoredSections }) {
  const duration = restoredDuration(data);
  return {
    job: data.job, viewKey: data.viewKey || data.job, newerFormat: !!data.newerFormat,
    savedSplitView: data.view?.split,
    name: data.name,
    filename: data.filename,
    // `duration` is the timeline: the master's file, moved (audio-offset.js); `audioDuration` the file.
    duration,
    audioDuration: data.duration,
    projectStart: Math.max(0, Math.min(Number(duration) || Infinity, Number(data.projectStart) || 0)),
    detectedTempo: data.tempo,
    separated: data.separated,
    separator: data.separator,
    metadata: normalizeMetadata(data.metadata || {}),
    tuning: { estimate: null, reference: 0, shift: 0, ...data.tuning },   // cents from A440 (server.py _tuning)
    sectionMarkers: restoredSections,
    timings: loadTimings(data.timings, audibleEnd(data) || Number(duration) || Number(data.scoreDuration),
      Number(duration) || Number(data.scoreDuration) || Infinity),
    scoreBars: coveredBars,
    scoreDuration: coveredBars.length ? coveredBars.at(-1).seconds + coveredBars.at(-1).durationSeconds
      : Number(data.scoreDuration) || Number(data.duration) || 1,
    // Full song is the default audible source. Separated stems start neutral; when
    // the full song is muted they play as a combined stem mix.
    stems: (data.stems || []).map((s) => ({
      id: s.id, name: s.name, spec: s.spectrogram, audioUrl: s.audio_url,
      muted: !!s.muted, solo: !!s.solo, volume: normLayerVolume(s.volume), channel: s.channel || "stereo",
      separation: s.separation || null, offset: stemOffset(s),
    })),
    mix: normMix(data.mix),
    editLanes: sourceLanes.map(lane => mapLane(lane, Number(data.projectStart) || 0)),
    curStem: null,         // set by selectStem below
    spec: null, rowH: 0, lanes: [],
  };
}

function restoreLoadedProjectView(data, preferSavedView) {
  const live = data.view?.split?.live;
  const v = { ...(live ? { ...live, stem: live.stemId, activeLane: live.laneId } : {}),
    ...(data.view || {}), ...(preferSavedView ? savedView(data.job, data.viewKey) || {} : {}) };
  S.state.viewIntensity = Array.isArray(v.intensity) ? v.intensity : [0, 100];
  S.state.paneView = v.paneView && typeof v.paneView === 'object' ? { ...v.paneView } : {};
  S.state.specView = typeof v.spectrogram === 'string' ? v.spectrogram : 'fine';
  S.state.specSharp = !!v.sharp;
  S.zoomX = clamp(+v.zoomX || 1, ZOOM_MIN_X, ZOOM_MAX_X);
  S.zoomY = clamp(+v.zoomY || 1, ZOOM_MIN_Y, ZOOM_MAX_Y);
  S.pxPerSec = PX_PER_SEC * S.zoomX;
  updateZoomLabels();
  speedSel.value = data.job === "tutorial" ? "1" : String(v.speed ?? "1");
  return v;
}

function restoreLoadedProjectGrid(data) {
  const g = data.grid || {};
  S.state.baseGrid = { bpm: Number(g.bpm) || 120, offset: Number(g.offset) || 0,
    subdiv: Number(g.subdiv) || 2, tsNum: Number(g.tsNum) || 4, tsDen: Number(g.tsDen) || 4 };
  S.scorePlaying = false; S.scoreTime = 0;
  if (g.bpm) bpmInput.value = g.bpm;
  if (g.offset != null) offsetInput.value = (+g.offset).toFixed(3);
  if (g.subdiv) setSubdiv(g.subdiv);
  if (g.tsNum) tsNumInput.value = g.tsNum;
  if (g.tsDen) tsDenInput.value = String(g.tsDen);
  // Extra tempo/meter markers (segment 0 = the inputs above; these are additional).
  S.state.tempoMap = Array.isArray(g.tempoMap)
    ? g.tempoMap.map((m) => ({ t: +m.t, bpm: +m.bpm || 0, tsNum: parseInt(m.tsNum, 10) || 4, tsDen: parseInt(m.tsDen, 10) || 4, subdiv: Math.max(1, parseInt(m.subdiv, 10) || gridSubdiv()) })).filter((m) => Number.isFinite(m.t))
    : [];
  S.appliedGrid = currentGridState();
  S.appliedOffset = S.appliedGrid.offset;   // baseline so the first offset tweak shifts notes by the delta, not the absolute value
}

function renderLoadedProjectWarnings(data, idsRepaired) {
  const warnings = [...(data.warnings || [])];
  if (idsRepaired) warnings.unshift(
    `Repaired ${idsRepaired} duplicate id${idsRepaired === 1 ? "" : "s"} from an older save.`);
  // textContent, not innerHTML: server warnings quote layer names, and those are
  // whatever the user typed (`tab.py` emits `f"{track.name}: note {pitch} out of range"`).
  warnEl.replaceChildren(...warnings.map((w) => {
    const el = document.createElement("div");
    el.className = "warn";
    el.textContent = `⚠ ${w}`;
    return el;
  }));
}

export async function applyProject(data, { preferSavedView = true, retainEdits = false } = {}) {
  // The kept edits already hold any comments an older file still lists for the song.
  if (retainEdits) data = { ...data, ...projectBody(), comments: [] };
  beginProjectView();
  try { await loadPresetFolderData(); }
  catch (error) { console.warn("Tone presets could not be loaded", error); }
  await loadOfficialTones([...Object.values(START_TONES), ...(data.editLanes || []).flatMap(lane => (lane.toneMarkers || []).map(marker => marker.tone))]);
  projectVisuals = Promise.resolve();
  // 1. tear down the previous project
  disposeSynths();
  closeStemSettings();   // an open stem panel targets the previous project's stem

  // 2–3. Restore score structure and migrate old per-layer section markers.
  const structure = restoredProjectStructure(data);

  // 4. Publish the payload-derived state before repairing ids and restoring views.
  S.state = restoredProjectState(data, structure);
  S.state.restoreFileView = !preferSavedView;
  adoptSongComments(S.state.editLanes, data.comments);
  // 5. ids
  syncUidPastLoaded();   // bump uid past loaded ids so new notes/lanes never collide
  const idsRepaired = dedupeIds();   // heal duplicate ids baked in by the old uid bug

  // 6. active layer. Restore the saved one; only fall back to the first edit lane when
  // nothing was marked active (older projects, or all-empty restores).
  const anyActive = S.state.editLanes.some((l) => l.active);
  if (!anyActive && S.state.editLanes[0]) S.state.editLanes[0].active = true;

  // 7. view settings (which stem, zoom, speed) so reload lands where you left off.
  // Where you left it last time, over what the file saved (see project-view.js).
  const v = restoreLoadedProjectView(data, preferSavedView);
  if (v.activeLane && S.state.editLanes.some(lane => lane.id === v.activeLane))
    S.state.editLanes.forEach(lane => { lane.active = lane.id === v.activeLane; });

  S.selection = new Set();
  S.clipboard = []; S.clipboardRef = null; S.clipboardSrc = [];
  S.detectRegion = null;
  clearMatches();
  S.undoStack = []; S.redoStack = []; updateUndoButtons();

  // 8. the grid, then the stem mixer below it
  restoreLoadedProjectGrid(data);
  // Needs the grid: anchors drifted off their notes in older projects (reference-core.js).
  for (const lane of S.state.editLanes) {
    for (const group of Object.values(lane.refBoxes)) alignAnchors(group, laneClock(lane));
    withTiming(timingIdOf(lane), () => settleRefGrid(lane));   // its own grid cells decide box membership
  }
  await prepareProjectHands();

  renderLoadedProjectWarnings(data, idsRepaired);
  if (data.newerFormat) toast("A newer version saved this project. If you save it here, you can lose data.", 8000, "warn");

  // 9. reveal the editor and paint
  hideWelcome();
  appshell.hidden = false;
  // Whatever was open belongs to the project that just left.
  setView("spec");
  saveBtn.disabled = data.job === "tutorial";
  saveAsBtn.disabled = data.job === "tutorial";

  // The master clock element is the full song (stem 0) and never changes with the
  // viewed stem — so A/B-ing stems by ear or switching the spectrogram view never
  // disturbs playback. Separated stems play as slaved followers (see stem mixer).
  audio.src = S.state.stems[0] ? S.state.stems[0].audioUrl : "";
  audio.playbackRate = parseFloat(speedSel.value) || 1;
  applyPreservePitch();
  resetStemMixer();   // drop any followers from a previous project

  // sets spec/canvas, draws — prefer the saved stem if it still exists
  const savedStem = v.stem && S.state.stems.some((s) => s.id === v.stem) ? v.stem : null;
  if (S.state.stems.length) {
    selectStem(savedStem || S.state.stems[0].id);
  } else {
    const pitches = S.state.editLanes.flatMap((lane) => lane.notes.map((note) => Number(note.pitch))).filter(Number.isFinite);
    const low = pitches.length ? Math.max(0, Math.min(...pitches) - 12) : 21;
    const high = pitches.length ? Math.min(127, Math.max(...pitches) + 12) : 96;
    S.state.spec = { midi_low: low, midi_high: high, duration: S.state.duration };
    S.spectImg = null;
    syncRowHeight(); rebuildLanes(); layout(); renderStemTabs(); renderLanes(); draw();
  }
  if (attachAudioBtn) attachAudioBtn.hidden = S.state.stems.length > 0;
  // Schema names for unnamed phrases are filled in on load, before the clean baseline is taken.
  syncAllPhraseNames();
  if (!retainEdits) markSaved();
  await restoreView(v);
  warmSynths();   // start fetching the guitar samples ahead of first play
  // The editor exists now, which is the only moment its walkthrough can be
  // pointed at anything. An event rather than a call: tour.js reaches into the
  // fretboard, the marker rails and the tablature view, and this module already
  // sits upstream of all three. project-library.js hands GP drops back the same
  // way ("cw-open-guitar-pro").
  window.dispatchEvent(new CustomEvent("cw-project-opened"));
}

// Close the project and hand the window back to the launcher — phases 1 and 4 of
// applyProject running backwards, and nothing else: everything a project owns is
// rebuilt from its payload on the way back in, so there is no third thing to
// reset here. The sound has to stop before the state it is playing from is gone.
export async function closeProject(options = {}) {
  if (!S.state) return false;
  const discardTutorial = options?.discardTutorial === true && S.state.job === "tutorial";
  if (!discardTutorial && !await confirmLeave()) return false;
  window.cwSaveProjectView?.();
  // Let transient project UI tear itself down before the launcher becomes visible.
  window.dispatchEvent(new Event("cw-project-closed"));
  pauseTransport();
  disposeSynths();
  resetStemMixer();
  closeStemSettings();
  audio.removeAttribute("src");
  audio.load();
  speedSel.value = "1";
  S.state = null;
  S.spectImg = null;
  S.selection = new Set();
  S.undoStack = []; S.redoStack = []; updateUndoButtons();
  clearMatches();
  warnEl.replaceChildren();
  saveBtn.disabled = true;
  saveAsBtn.disabled = true;
  appshell.hidden = true;
  markSaved();     // no project: drops the baseline and takes the tab off the bar
  showWelcome();
  return true;
}

// Change the concert pitch (cents from A440, see server.py _tuning). The server
// answers with the stems' new URLs: spectrograms always move with `reference`,
// the audio only when `shift` changed.
export async function setTuning(change) {
  const state = S.state;
  const res = await fetch(`/api/projects/${state.job}/tuning`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(change),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "Cannot change the tuning");
  const data = await res.json();
  if (S.state !== state) return data.tuning;
  const shiftChanged = data.tuning.shift !== state.tuning.shift;
  state.tuning = data.tuning;
  const at = audio.currentTime;
  if (shiftChanged) pauseTransport();
  for (const fresh of data.stems) {
    const stem = state.stems.find((item) => item.id === fresh.id);
    if (!stem) continue;
    stem.spec.url = fresh.spectrogram.url;
    if (shiftChanged) refreshStemAudio(stem, fresh.audio_url);
  }
  if (shiftChanged) audio.currentTime = at;
  if (state.curStem) selectStem(state.curStem);
  return data.tuning;
}

// Switch the *viewed* stem: swaps only the spectrogram backdrop. Audio is the
// mixer's job now (master clock + slaved stem followers), so the playhead, play
// state and what you hear are untouched — switch the view freely while playing.
// The edit lanes are global, so they stay put across stems.
let stemViewGeneration = 0;
const channelRequests = new WeakMap();
// Centered "Loading spectrogram…" while any backdrop image is in flight.
let spectLoads = 0;
function trackSpectLoad(promise) {
  const el = document.getElementById('spectLoading');
  if (el) el.hidden = !++spectLoads;
  promise.finally(() => { spectLoads--; if (el) el.hidden = !spectLoads; }).catch(() => {});
  return promise;
}
// After the visible layer loads, render the others' images server-side one at a
// time, so switching layers afterwards is a cache hit.
const warmed = new Set();
let warming = null;
function warmOtherStems() {
  if (warming) return;
  const state = S.state;
  warming = (async () => {
    for (const stem of state?.stems || []) {
      const href = spectrogramUrl(stem, stem.channel || 'stereo').href;
      if (S.state !== state || stem.id === state.curStem || warmed.has(href)) continue;
      warmed.add(href);
      try { await fetch(href, { priority: 'low' }); } catch { /* best-effort */ }
    }
  })().finally(() => { warming = null; });
}
export function spectrogramUrl(stem, channel) {
  const url = new URL(stem.spec.url, location.href);
  url.searchParams.set('channel', channel);
  // Default view is the fine CQT (3 rows per semitone); 'energy' (1 row) stays server-side only.
  const view = S.state?.specView || 'fine';
  const sharp = S.state?.specSharp && ['fine', 'fundamental'].includes(view);
  url.searchParams.set('view', sharp ? `${view}-sharp` : view);
  return url;
}

export async function changeStemChannel(stem, channel) {
  const state = S.state, request = Symbol();
  channelRequests.set(stem, request);
  const url = spectrogramUrl(stem, channel);
  const image = new Image(); image.src = url.href;
  try { await trackSpectLoad(image.decode()); }
  catch { toast('Cannot load the audio channel'); return; }
  if (S.state !== state || channelRequests.get(stem) !== request || !state.stems.includes(stem)) return;
  stem.channel = channel;
  warmOtherStems();
  applyStemGains(); refreshSaveState();
  window.dispatchEvent(new Event("cw-stem-view-changed"));
  if (state.curStem === stem.id) {
    stemViewGeneration++;
    clearMatches(); S.spectImg = image; prepareSpectSample(); draw();
  }
  return true;
}

export function selectStem(id) {
  if (!S.state || !S.state.stems.length) return;
  const stem = S.state.stems.find((s) => s.id === id) || S.state.stems[0];
  clearMatches();   // suggestions are tied to the previous stem's spectrogram
  S.state.curStem = stem.id;
  window.dispatchEvent(new Event("cw-stem-view-changed"));
  S.state.spec = stem.spec;
  syncRowHeight();
  rebuildLanes();

  // Keep the old backdrop until the new image decodes, then swap (no blank flash).
  const generation = ++stemViewGeneration;
  const requestedChannel = stem.channel || 'stereo';
  const img = new Image();
  projectVisuals = trackSpectLoad(new Promise((resolve) => {
    img.onload = () => {
      if (generation === stemViewGeneration && S.state?.stems.includes(stem) && S.state.curStem === stem.id && (stem.channel || 'stereo') === requestedChannel) {
        S.spectImg = img; prepareSpectSample(); layout(); draw();
      }
      resolve(); warmOtherStems();
    };
    img.onerror = () => resolve();
  }));
  const specUrl = spectrogramUrl(stem, stem.channel || 'stereo');
  img.src = specUrl.href;

  if (detectStemNameEl) detectStemNameEl.textContent = stem.name;
  updateDetectStatus();
  layout();
  renderStemTabs(); renderLanes();
  draw();
}

const EDIT_ICON = icon("edit", 14);

let stemDrag = null;

function clearStemDropIndicators() {
  stemTabsEl?.querySelectorAll(".stem-row.drop-before, .stem-row.drop-after")
    .forEach((row) => row.classList.remove("drop-before", "drop-after"));
}

function reorderStem(moving, target, before) {
  if (!moving || !target || moving === target || isMasterStem(moving) || isMasterStem(target)) return;
  const stems = S.state.stems;
  stems.splice(stems.indexOf(moving), 1);
  const targetIndex = stems.indexOf(target);
  stems.splice(targetIndex + (before ? 0 : 1), 0, moving);
  renderStemTabs();
  refreshSaveState();
}

function wireStemDrag(row, stem) {
  row.draggable = true;
  row.title = "Drag to reorder";
  row.addEventListener("dragstart", (event) => {
    stemDrag = { stem };
    row.classList.add("dragging");
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", stem.id);
    }
  });
  row.addEventListener("dragover", (event) => {
    if (!stemDrag || stemDrag.stem === stem) return;
    event.preventDefault();
    const before = event.clientY < row.getBoundingClientRect().top + row.offsetHeight / 2;
    clearStemDropIndicators();
    row.classList.add(before ? "drop-before" : "drop-after");
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
  });
  row.addEventListener("drop", (event) => {
    event.preventDefault();
    const moving = stemDrag?.stem;
    const before = row.classList.contains("drop-before");
    clearStemDropIndicators();
    reorderStem(moving, stem, before);
  });
  row.addEventListener("dragend", () => {
    row.classList.remove("dragging");
    clearStemDropIndicators();
    stemDrag = null;
  });
}

// Vertical mixer: one row per stem. Clicking the name views that stem (spectrogram).
// Full song is the default source and only has a dedicated mute button; separated
// stems expose normal solo/mute controls for the combined stem mix.
function renderStemTabs() {
  const actions = document.getElementById('audioLayerActions');
  if (!stemTabsEl) return;
  stemTabsEl.innerHTML = "";
  mountBus("audio", "stems", "All audio layers", { apply: applyStemGains, rerender: renderStemTabs, done: refreshSaveState });
  const anySolo = S.state.stems.some((s) => !isMasterStem(s) && s.solo);
  const masterOn = masterStemAudible();
  for (const stem of S.state.stems) {
    const master = isMasterStem(stem);
    const viewing = stem.id === S.state.curStem;
    const row = document.createElement("div");
    row.dataset.stem = stem.id;
    row.className = "stem-row arriving" + (master ? " stem-master" : "")
      + (viewing ? " viewing" : "")
      + (stem.muted ? " muted" : "");
    row.addEventListener("click", () => { if (stem.id !== S.state.curStem) selectStem(stem.id); });

    const name = document.createElement("button");
    name.className = "stem-name";
    name.textContent = stem.name;
    name.setAttribute("aria-label", `View ${stem.name} on the spectrogram`);


    const mute = volumeControl(stem, { name: stem.name,
      onChange: applyStemGains, onMute: () => toggleStemMute(stem), onDone: refreshSaveState });
    if (!busLevel("audio") || (!master && !masterOn && anySolo && !stem.solo)) mute.classList.add("dim");   // silent by the bus or another's solo

    const edit = document.createElement("button");
    edit.className = "stem-btn edit";
    edit.innerHTML = EDIT_ICON;
    edit.title = "Edit audio source";
    edit.setAttribute("aria-label", edit.title);
    // The panel can't ask playback itself — that would put it back in the cycle —
    // and the master can't change while it is open, so it is captured here.
    edit.addEventListener("click", (ev) => { ev.stopPropagation(); openStemSettings(stem, isMasterStem(stem)); });

    const ctrls = document.createElement("div");
    ctrls.className = "stem-ctrls";
    if (master) {
      ctrls.append(edit, mute);
    } else {
      const solo = document.createElement("button");
      solo.className = "stem-btn solo" + (stem.solo ? " on" : "");
      solo.textContent = "S";
      solo.title = "Solo";
      solo.addEventListener("click", (ev) => { ev.stopPropagation(); toggleStemSolo(stem); });
      ctrls.append(edit, solo, mute);
    }
    row.append(name, ctrls);
    if (!master) wireStemDrag(row, stem);
    stemTabsEl.append(row);
  }
  // Render a new stem in its final position while its separation runs. It is
  // deliberately non-interactive until its audio and spectrogram are ready.
  if (pendingStem) {
    const row = document.createElement("div");
    row.className = "stem-row stem-pending busy";
    row.setAttribute("aria-label", `Separating ${pendingStem.label}`);

    const name = document.createElement("span");
    name.className = "stem-name";
    name.textContent = pendingStem.label;

    row.append(name);
    stemTabsEl.append(row);
  }

  // Score-only projects still need a clear route to bring audio into the editor.
  // Attaching a full song creates the first (master) stem, after which normal
  // separation and per-stem tools become available.
  if (!S.state.stems.length) {
    const add = document.createElement("button");
    add.className = "icon-btn icon-btn--compact layer-add";
    add.innerHTML = icon('plus',16);
    add.setAttribute('aria-label', 'Add audio layer');
    add.addEventListener("click", chooseAudioAttachment);
    actions.replaceChildren(add);
  // "+" row: create another stem (e.g. drums) from the full song on demand.
  } else {
    const add = document.createElement("button");
    add.className = "icon-btn icon-btn--compact layer-add";
    add.innerHTML = icon('plus',16);
    add.setAttribute('aria-label', 'Add audio layer');
    add.addEventListener("click", () => openAddStemMenu(add));
    actions.replaceChildren(add);
  }
  stemTabsEl.append(actions);

  // Solo and mute rebuild these rows under an already-hovering pointer, so they
  // arrive with their transitions suppressed and settle two frames later.
  clearArriving(stemTabsEl);
}

// Placeholder row shown in the stem list while a new stem is being separated —
// no buttons until its audio is ready; progress lives in the processing toast.
let pendingStem = null;

function startPendingStem(label) {
  pendingStem = { label };
  renderStemTabs();
}

function stopPendingStem() {
  pendingStem = null;
}

// Popover for adding an audio layer, shaped like the app's other job popovers
// (.live-editor + .pop-head + .dp-body + .dp-actions, matching #detectPanel).
let addStemMenuEl = null;
let addStemOnPaste = null;

export function closeAddStemMenu() {
  const wasOpen = !!addStemMenuEl;
  if (addStemMenuEl) { addStemMenuEl.remove(); addStemMenuEl = null; }
  addStemOnPaste = null;
  // Always drop the outside-click listener here — picking an item closes the
  // menu before the click bubbles to `onceCloseAddStem`, so it can't clean up
  // after itself and would otherwise leak and kill the next menu we open.
  document.removeEventListener("click", onceCloseAddStem);
  return wasOpen;
}
registerEscapeLayer(ESC_DEPTH.popover, closeAddStemMenu);
window.addEventListener("paste", (e) => {
  if (!addStemMenuEl || !addStemOnPaste) return;
  const audio = audioFileFromTransfer(e.clipboardData);
  if (!audio) return;
  e.preventDefault();
  addStemOnPaste(audio);
});

export function addStemMenuMode(mode) {
  if (mode !== "separate" && mode !== "upload") return false;
  const button = addStemMenuEl?.querySelector(`[data-pick="${mode}"]`);
  if (!button) return false;
  if (!button.classList.contains("active")) button.click();
  return true;
}

async function openAddStemMenu(anchor) {
  closeAddStemMenu();
  const menu = document.createElement("div");
  menu.className = "live-editor stem-add-menu";
  menu.setAttribute("role", "dialog");
  menu.setAttribute("aria-label", "Add audio");

  const head = document.createElement("div");
  head.className = "pop-head";
  const title = document.createElement("span");
  title.className = "pop-title";
  title.textContent = "Add audio";
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "pop-x";
  closeBtn.title = "Close (Esc)";
  closeBtn.setAttribute("aria-label", "Close");
  closeBtn.innerHTML = icon("close", 14);
  closeBtn.addEventListener("click", closeAddStemMenu);
  head.append(title, closeBtn);

  const body = document.createElement("div");
  body.className = "dp-body";
  const loading = document.createElement("div");
  loading.className = "busy stem-add-busy";
  loading.textContent = "Loading separators";
  body.append(loading);
  menu.append(head, body);

  document.body.append(menu);
  addStemMenuEl = menu;
  const r = anchor.getBoundingClientRect();
  placeFloating(menu, r.left, r.bottom, 4);
  setTimeout(() => document.addEventListener("click", onceCloseAddStem), 0);

  await loadSeparators();
  if (addStemMenuEl !== menu) return;  // closed while separator metadata was loading

  // The tutorial's bass is already rendered on disk. Its Demucs choice is a
  // demonstration even when the model is not installed on this computer.
  const tutorialDemucs = separators.find((separator) => separator.id === "demucs");
  const models = S.state?.job === "tutorial"
    ? [{ id: "demucs", label: tutorialDemucs?.label || "Demucs", available: true,
         stems: tutorialDemucs?.stems?.length ? tutorialDemucs.stems : [{ id: "bass", label: "Bass" }] },
       ...separators.filter((separator) => separator.id !== "demucs")]
    : separators;
  const available = models.filter((separator) => separator.available);
  let mode = available.length ? "separate" : "upload";
  let pickedSourceFile = null;

  const take = (file) => { if (file) { closeAddStemMenu(); uploadStem(file); } };
  const partsOf = (separator) => separator?.stems || [];

  const fileDropZone = ({ ariaLabel, emptyText, file, onPick }) => {
    const drop = document.createElement("div");
    drop.className = `sc-drop stem-add-drop${file ? " has-file" : ""}`;
    drop.tabIndex = 0;
    drop.setAttribute("role", "button");
    drop.setAttribute("aria-label", ariaLabel);
    const syncContent = (current) => {
      drop.classList.toggle("has-file", !!current);
      drop.innerHTML = "";
      if (current) {
        const iconSpan = document.createElement("span");
        iconSpan.innerHTML = icon("waveform", 16);
        const name = document.createElement("span");
        name.className = "stem-add-file";
        name.textContent = current.name;
        name.title = current.name;
        const change = document.createElement("span");
        change.className = "stem-add-change";
        change.textContent = "Change…";
        drop.append(iconSpan, name, change);
      } else {
        const iconSpan = document.createElement("span");
        iconSpan.innerHTML = icon("upload", 16);
        const text = document.createElement("span");
        text.textContent = emptyText;
        drop.append(iconSpan, text);
      }
    };
    syncContent(file);
    drop._syncFile = syncContent;
    const choose = () => pickStemUpload((chosen) => { if (chosen) { syncContent(chosen); onPick(chosen); } });
    drop.addEventListener("click", choose);
    drop.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(); }
    });
    drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("drag"); });
    drop.addEventListener("dragleave", () => drop.classList.remove("drag"));
    drop.addEventListener("drop", (e) => {
      e.preventDefault();
      drop.classList.remove("drag");
      const chosen = e.dataTransfer?.files?.[0];
      if (chosen) { syncContent(chosen); onPick(chosen); }
    });
    return drop;
  };

  const fieldRow = (text, control) => {
    const label = document.createElement("label");
    label.className = "field-group block";
    const span = document.createElement("span");
    span.className = "label";
    span.textContent = text;
    label.append(span, control);
    return label;
  };

  const buildSeparateFields = (container) => {
    const source = document.createElement("select");
    source.setAttribute("aria-label", "Source audio");
    const stems = S.state?.stems || [];
    for (const s of stems) {
      const opt = document.createElement("option");
      opt.value = `stem:${s.id}`;
      opt.textContent = s.name;
      source.append(opt);
    }
    const fileOpt = document.createElement("option");
    fileOpt.value = "file";
    fileOpt.textContent = "An audio file…";
    if (S.state?.job === "tutorial") fileOpt.disabled = true;
    source.append(fileOpt);
    if (stems.length) source.value = `stem:${stems[0].id}`;

    const backend = document.createElement("select");
    backend.setAttribute("aria-label", "Separation model");
    backend.innerHTML = models.map((separator) => `<option value="${separator.id}" ${separator.available ? "" : "disabled"}>${separator.label}${separator.available ? "" : ` — ${separator.reason || "Missing model files"}`}</option>`).join("");
    backend.value = S.state?.job === "tutorial" ? "demucs" : available[0].id;

    const part = document.createElement("select");
    part.setAttribute("aria-label", "Part to separate");

    const go = document.createElement("button");
    go.type = "button";
    go.className = "primary dp-run";
    go.textContent = "Separate";

    const syncRunState = () => {
      const parts = partsOf(models.find((separator) => separator.id === backend.value));
      go.disabled = !parts.length || (source.value === "file" && !pickedSourceFile);
    };

    const sourceDrop = fileDropZone({
      ariaLabel: "Choose or drop a source audio file to separate",
      emptyText: "Drop an audio file, or click to choose",
      file: pickedSourceFile,
      onPick: (file) => { pickedSourceFile = file; syncRunState(); },
    });
    const syncSourceDrop = () => {
      sourceDrop.hidden = source.value !== "file";
      syncRunState();
      placeFloating(menu, r.left, r.bottom, 4);
    };

    const fillParts = () => {
      const parts = partsOf(models.find((separator) => separator.id === backend.value));
      part.innerHTML = parts.map((stem) => `<option value="${stem.id}">${stem.label}</option>`).join("");
      syncRunState();
    };
    fillParts();
    if (S.state?.job === "tutorial" && [...part.options].some((option) => option.value === "bass"))
      part.value = "bass";
    syncSourceDrop();

    source.addEventListener("change", syncSourceDrop);
    backend.addEventListener("change", fillParts);
    go.addEventListener("click", () => {
      const selected = models.find((separator) => separator.id === backend.value);
      const stem = partsOf(selected).find((item) => item.id === part.value);
      if (!selected || !stem) return;
      if (source.value === "file") {
        if (!pickedSourceFile) return;
        addStem(stem.id, stem.label, selected.id, { sourceFile: pickedSourceFile });
        return;
      }
      const sourceStem = source.value.startsWith("stem:") ? source.value.slice(5) : null;
      addStem(stem.id, stem.label, selected.id, { sourceStem });
    });

    const actions = document.createElement("div");
    actions.className = "dp-actions";
    actions.append(go);

    container.append(
      fieldRow("From", source),
      sourceDrop,
      fieldRow("Model", backend),
      fieldRow("Part", part),
      actions,
    );
    addStemOnPaste = (file) => {
      if (S.state?.job === "tutorial") return;
      pickedSourceFile = file;
      source.value = "file";
      sourceDrop._syncFile?.(file);
      syncSourceDrop();
    };
  };

  const render = () => {
    body.innerHTML = "";
    const sw = document.createElement("div");
    sw.className = "view-switch";
    sw.setAttribute("role", "group");
    sw.setAttribute("aria-label", "New audio source");
    sw.innerHTML = `
      <button type="button" class="mode ${mode === "separate" ? "active" : ""}" data-pick="separate"
        ${available.length ? "" : "disabled title='No separation model is installed'"}>Separate</button>
      <button type="button" class="mode ${mode === "upload" ? "active" : ""}" data-pick="upload">Upload my own</button>`;
    sw.querySelectorAll("[data-pick]").forEach((b) =>
      b.addEventListener("click", () => { mode = b.dataset.pick; render(); }));
    body.append(sw);
    if (mode === "separate") {
      buildSeparateFields(body);
    } else {
      addStemOnPaste = take;
      body.append(fileDropZone({
        ariaLabel: "Choose or drop an audio file",
        emptyText: "Drop an audio file, or click to choose",
        file: null,
        onPick: take,
      }));
    }
    placeFloating(menu, r.left, r.bottom, 4);
  };
  render();
}

// The file input is built per pick and thrown away: a permanent hidden input in
// index.html is markup that exists for one click a session.
function pickStemUpload(then) {
  const input = document.createElement("input");
  input.type = "file";
  input.accept = "audio/*";
  input.addEventListener("change", () => then(input.files[0]));
  input.click();
}

async function uploadStem(file) {
  const state = S.state;
  const label = file.name.replace(/\.[^.]+$/, "") || "Stem";
  startPendingStem(label);
  try {
    // Persist the audio asset independently of unsaved note edits.
    const body = new FormData();
    body.append("file", file);
    body.append("name", label);
    const s = (await uploadRequest(`/api/projects/${state.job}/stems/upload`, body, "Adding audio", file.name)).stem;
    if (S.state !== state) return;   // project switched while it was transcoding
    S.state.stems.push({
      id: s.id, name: s.name, spec: s.spectrogram, audioUrl: s.audio_url,
      muted: false, solo: false,
    });
    acceptSavedAudio(projectBody().stemSettings);
    ensureStemMixer();
    stopPendingStem();
    renderStemTabs();
    selectStem(s.id);
  } catch (e) {
    if (S.state === state) {
      stopPendingStem();
      renderStemTabs();
      if (!e.cancelled) toast("Cannot add the audio layer: " + e.message, 2200, "error");
    }
  }
}

function onceCloseAddStem(e) {
  if (inTourCard(e.target)) return;
  // Switching sources rebuilds the clicked button before this event bubbles.
  // Its original event path still includes the menu after that replacement.
  if (addStemMenuEl && !e.composedPath().includes(addStemMenuEl)) closeAddStemMenu();
}

export async function addStem(stemId, label, backend, { sourceStem = null, sourceFile = null } = {}) {
  // Separation can take minutes; if another project is opened meanwhile, the
  // response must not land in it (a stem row pointing at the old job's audio).
  const state = S.state;
  closeAddStemMenu();
  startPendingStem(label);
  try {
    const body = { job: state.job, stem: stemId, backend, ...(label ? { name: label } : {}) };
    if (sourceFile) {
      const form = new FormData();
      form.append("file", sourceFile);
      const uploaded = await uploadRequest(`/api/projects/${state.job}/stems/source`, form, "Uploading source audio", sourceFile.name);
      if (S.state !== state) return false;
      body.source_file = uploaded.source_id;
    } else if (sourceStem) {
      body.source_stem = sourceStem;
    }
    const data = await operationRequest("/api/stems/add",
      body,
      "Separating audio", `${backendLabel(backend)} · ${label || stemId}`);
    if (S.state !== state) return false;   // project switched while separating — drop it
    const s = data.stem;
    S.state.stems.push({
      id: s.id, name: s.name, spec: s.spectrogram, audioUrl: s.audio_url,
      muted: false, solo: false, separation: s.separation || null,
    });
    ensureStemMixer();   // build the follower element + gain for the new stem
    stopPendingStem();
    renderStemTabs();
    selectStem(s.id);
    if (data.warning) toast(data.warning, 6000, "warn");
    return true;
  } catch (e) {
    if (S.state === state) {
      stopPendingStem();
      renderStemTabs();
      if (!e.cancelled) toast("Cannot add the audio layer: " + e.message, 2200, "error");
    }
    return false;
  }
}

// ---- stem operations (the stem settings panel triggers these) ----
// The panel in stem-settings.js is a screen; these three are the project changes
// its buttons ask for. They live here so the next way to rename, remove or
// replace a stem reuses them instead of importing them out of a panel.

// True on success. The panel reverts its input on false.
async function renameStem(stem, name) {
  try {
    const res = await fetch(`/api/projects/${S.state.job}/stems/${stem.id}/rename`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "rename failed");
    stem.name = name;
    renderStemTabs();
    return true;
  } catch (e) {
    toast("Cannot rename the audio layer: " + e.message, 2200, "error");
    return false;
  }
}

// Delete the stem, then repair the editor around the hole it leaves: playback has
// to stop pointing at it, the viewed stem has to move, and losing the last stem
// drops the whole editor out of spectrogram view. True on success.
export async function removeStem(stem) {
  const state = S.state;
  if (!stem || !state || isMasterStem(stem)) return false;   // the full song is the project's clock
  try {
    const res = await fetch(`/api/projects/${state.job}/stems/${stem.id}`, { method: "DELETE" });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "remove failed");

    const wasMaster = isMasterStem(stem);
    const wasViewing = state.curStem === stem.id;
    state.stems = state.stems.filter((item) => item !== stem);
    if (S.state === state) acceptSavedAudio(projectBody().stemSettings);
    resetStemMixer();

    if (state.stems.length) {
      const next = wasViewing ? state.stems[0] : state.stems.find((item) => item.id === state.curStem) || state.stems[0];
      if (wasMaster) {
        audio.pause();
        audio.src = state.stems[0].audioUrl;
        audio.load();
        applyPreservePitch();
      }
      ensureStemMixer();
      selectStem(next.id);
    } else {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
      state.curStem = null;
      state.spec = null;
      // Removing the last audio leaves a score-only project. It used to swing
      // the main view over to the tab, which the tab is no longer — it is a
      // window, and opening one on the way out of a delete is not what the
      // click asked for. The stage is empty and File → Tablature view is there.
      syncRowHeight();
      rebuildLanes();
      renderStemTabs();
      renderLanes();
      draw();
    }
    if (attachAudioBtn) attachAudioBtn.hidden = state.stems.length > 0;
    toast("Audio layer removed");
    return true;
  } catch (err) {
    toast("Cannot remove the audio layer: " + err.message, 2200, "error");
    return false;
  }
}

// Point the project at a stem's new audio + spectrogram. Runs whether or not the
// panel is still showing this stem — the panel guards its own half.
function applyStemReplacement(stem, s, warn, duration) {
  stem.spec = s.spectrogram;
  stem.separation = s.separation || null;   // an upload clears it, a separation records it
  refreshStemAudio(stem, s.audio_url);
  if (stem.id === S.state.curStem) selectStem(stem.id);
  // The master's file can change length on replace — resize the canvas to match
  // (separated stems are assumed to match the full song's existing length).
  if (duration != null && isMasterStem(stem)) {
    S.state.audioDuration = duration;
    S.state.duration = timelineLength(S.state);
    // Preserve an authored End section when replacing the recording.
    const songEnd = Number(s.spectrogram?.songEnd) > 0 ? Math.max(0, Number(s.spectrogram.songEnd) + stemOffset(stem)) : duration;
    S.state.sectionMarkers = withEndSection(S.state.sectionMarkers, songEnd, S.state.duration);
    layout(); draw();
    // The server dropped the old recording's tuning: take its answer, every layer's audio with it.
    setTuning({}).catch((err) => toast(err.message, 6000, "warn"));
  }
  if (warn) toast(warn, 6000, "warn");
}

export async function loadCached(job) {
  if (!await confirmLeave()) return;
  await loadWithScreen(async () => {
    const res = await fetch(`/api/projects/${job}`);
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "Load failed");
    await applyProject(await res.json());
    await waitForProjectVisuals();
  });
}

export function init_project() {
  initProjectView();
  saveBtn.addEventListener("click", () => saveProject());
  saveAsBtn.addEventListener("click", () => saveProject({ saveAs: true }));
  openBtn.addEventListener("click", openProject);
  // Two ways home: the arrow leading the menu bar, and the verb in the File menu
  // where the rest of the project lifecycle already lives.
  homeBtn?.addEventListener("click", closeProject);
  closeProjBtn?.addEventListener("click", closeProject);
  openFileInput.addEventListener("change", () => {
    if (openFileInput.files[0]) openProjectFile(openFileInput.files[0]);
    openFileInput.value = "";   // allow re-opening the same file
  });
  attachAudioBtn?.addEventListener("click", chooseAudioAttachment);

  // The three screens below are not part of this lifecycle — they call back in
  // here rather than importing us. See each module's banner.
  initProjectLibrary({
    onNew: async (file) => { if (await openNewProject() && file) setMainFile(file); },
    onOpenFile: openProject,
    onImportFile: openProjectFile,
    onPick: loadCached,
  });
  initNewProject({
    onCreated: async (data) => { await applyProject(data); await waitForProjectVisuals(); },
    onClosed: () => { if (!S.state) showWelcome(); },   // cancelled with nothing open
    canLeave: confirmLeave,   // the modal ends in a project swap, so ask before it opens
  });
  initStemSettings({ onRename: renameStem, onRemove: removeStem, onReplaced: applyStemReplacement,
    onVolume: () => { applyStemGains(); refreshSaveState(); } });

  // Closing the window. The desktop shell cancels its own close and calls this
  // instead, so the question gets asked in the app's own dialog; it then quits for
  // real through the bridge. The window (launcher/main.js) asks every time rather than
  // mirroring a dirty flag over — the page is the only thing that knows, and a mirror that
  // goes stale loses work silently. `then` is how it goes: quitting, or a restart into an update.
  window.cwQuitRequested = (then = () => window.desktop.quit()) => {
    confirmLeave().then(async (ok) => {
      if (!ok) return;
      window.cwSaveProjectView?.();
      try { await window.cwFlushPreferences?.(); }
      catch (error) {
        // The project is not at stake here, so this may not hold the window open.
        if (!await confirmAction({ title: "Preferences not saved",
          message: `${error.message}. Your project is safe. Recent view and app settings can be lost.`,
          confirmLabel: "Continue anyway" })) return;
      }
      then();
    });
  };
  // A browser has no such hook: `beforeunload` buys nothing but its own native
  // prompt, which is all a tab will ever show. It stays for that case only — in
  // the desktop shell it would put a second dialog in front of the real one.
  window.addEventListener("beforeunload", (e) => { if (!window.desktop && isDirty()) e.preventDefault(); });

  showWelcome();
  // A .chart opened with RS Studio (the desktop window's file association): opening
  // it was the request, so only the usual question about unsaved work.
  window.desktop?.on_open_file?.((name, bytes) => openProjectFile(new File([bytes], name), { ask: false }));
}
import { placeFloating } from "./floating-position.js";
import { stemOffset, timelineLength } from "./audio-offset.js";
