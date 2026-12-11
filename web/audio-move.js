// Move the shown audio layer on the stage: a green vertical start line matching the
// grid start line (project-position.js). Dragging sideways moves only the layer shown
// on the spectrogram (audio-offset.js); on the master layer the song length and End
// section follow. Double-clicking resets the shown layer to 0.000 s.
import { $, scroll, stage } from "./dom.js";
import { S } from "./store.js";
import { fileLength, masterOf, shownStem, stemOffset, timelineLength } from "./audio-offset.js";
import { commitStructure, redo, snapshotEdit, STATE_RESTORED, undo } from "./edit-history.js";
import { layout, xOf } from "./geometry.js";
import { matchKey } from "./keymap.js";
import { closeMarkerPop } from "./markers.js";
import { closeSectionMarkerPop, sectionMarkersChanged } from "./section-markers.js";
import { closeToneMarkerPop } from "./tone-markers.js";
import { closePhraseMarkerPop } from "./phrase-markers.js";
import { closeCrowdEventPop } from "./crowd-events.js";
import { clearMatches } from "./tracing.js";
import { isMasterStem, playbackTime, realignAudio, seekPlayback } from "./playback.js";
import { draw, drawNow } from "./repaint.js";
import { refreshSaveState } from "./save-state.js";
import { SONG, timingData } from "./timing.js";
import { hideTooltip } from "./tooltip.js";

const handle = $("audioStartHandle");
const readout = handle.querySelector("output");
const handleWidth = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--s-panel")) || 12;

let gesture = null;
let lastMasterOffset = 0;
let lastOffsetsKey = "";
let lastDuration = 0;

const fmtSigned = (v) => (v > 0 ? `+${v.toFixed(3)}` : v < 0 ? v.toFixed(3) : "0.000");

function offsetsKey(state) {
  return (state?.stems || []).map((stem) => `${stem.id}:${stemOffset(stem)}`).join("|");
}

function rememberOffsets() {
  lastMasterOffset = stemOffset(masterOf(S.state));
  lastOffsetsKey = offsetsKey(S.state);
  lastDuration = Number(S.state?.duration) || 0;
}

export function syncAudioStartHandle() {
  const stem = shownStem(S.state);
  if (!S.state || !S.state.spec || !stem) { handle.hidden = true; return; }
  const offset = stemOffset(stem);
  // When moved earlier than the visible lead-in, pin the line at the song's left
  // edge so the readout and grab handle stay reachable instead of scrolling off-screen.
  const x = Math.max(0, xOf(offset));
  handle.hidden = x < scroll.scrollLeft || x > scroll.scrollLeft + scroll.clientWidth;
  handle.style.left = `${scroll.offsetLeft + x - scroll.scrollLeft - handleWidth / 2}px`;
  handle.style.top = `${scroll.offsetTop}px`;
  handle.style.height = `${S.stageHeight}px`;
  const signed = fmtSigned(offset);
  const master = isMasterStem(stem);
  const label = master ? "Audio" : stem.name;
  readout.value = master ? `${signed} s` : `${stem.name} ${signed} s`;
  readout.hidden = !gesture && Math.abs(offset) < 1e-6;
  handle.dataset.tip = `${label} offset · ${signed} s\nDrag to shift this audio layer. Double-click to reset to 0.`;
  handle.setAttribute("aria-label", `${label} offset: ${signed} s. Drag to move this audio layer.`);
}

function applyOffset(state, stem, value) {
  const len = fileLength(stem, state) || 1;
  const master = isMasterStem(stem);
  const min = 1 - len;
  const max = master ? 3600 : Math.max(0, (Number(state.duration) || len) - 1);
  const next = Math.round(Math.max(min, Math.min(max, value)) * 1000) / 1000;
  const from = stemOffset(stem);
  if (next === from) return false;
  const at = playbackTime();   // the song position stays; the audio under it moves
  const prevDur = state.duration;
  stem.offset = next;
  if (master) {
    state.duration = timelineLength(state);
    const ids = new Set([SONG, state.liveTiming || SONG, ...Object.keys(state.timings || {})]);
    for (const marker of new Set([...ids].flatMap((id) => timingData(id).sectionMarkers || [])))
      if (marker.sectionType === "end") marker.t = Math.max(0, Math.min(state.duration, marker.t + next - from));
    sectionMarkersChanged();
    if (state.duration !== prevDur) layout();
  }
  rememberOffsets();
  seekPlayback(at);
  drawNow();
  return true;
}

export function updateAudioStartAt(x) {
  if (!gesture || S.state !== gesture.state) return;
  if (!gesture.prev && Math.abs(x - gesture.x0) < 3) return;
  if (!gesture.prev) gesture.prev = snapshotEdit();
  applyOffset(gesture.state, gesture.stem, gesture.from + (x - gesture.x0) / S.pxPerSec);
  gesture.delta = stemOffset(gesture.stem) - gesture.from;
}

function finish(cancel = false) {
  if (!gesture) return;
  const edit = gesture;
  gesture = null;
  S.drag = null;
  if (S.autoScrollRaf) cancelAnimationFrame(S.autoScrollRaf);
  S.autoScrollRaf = 0; S.autoScrollVel = 0;
  document.body.classList.remove("col-resizing");
  handle.classList.remove("is-dragging");
  handle.style.removeProperty("--at");
  if (handle.hasPointerCapture(edit.pointer)) handle.releasePointerCapture(edit.pointer);
  if (S.state === edit.state && edit.prev) {
    if (cancel) applyOffset(edit.state, edit.stem, edit.from);
    else if (Math.abs(edit.delta || 0) > 1e-9) commitStructure(edit.prev, { preserveTiming: true });
    refreshSaveState();
  }
  handle.blur();
  draw();
}

function closeEditors() {
  closeMarkerPop(); closeSectionMarkerPop();
  closeToneMarkerPop(); closePhraseMarkerPop(); closeCrowdEventPop(); clearMatches();
}

export function initAudioMove({ updateAutoScroll } = {}) {
  const point = (event) => {
    const box = handle.getBoundingClientRect();
    const at = Math.max(14, Math.min(box.height - 14, event.clientY - box.top));
    handle.style.setProperty("--at", `${at}px`);
  };
  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || !S.state || S.drag) return;
    const stem = shownStem(S.state);
    if (!stem) return;
    event.preventDefault();
    hideTooltip();
    closeEditors();
    point(event);
    readout.hidden = false;
    gesture = {
      mode: "audioStart", state: S.state, stem, pointer: event.pointerId,
      x0: event.clientX - stage.getBoundingClientRect().left + scroll.scrollLeft,
      from: stemOffset(stem), prev: null, delta: 0,
    };
    S.drag = gesture;
    handle.setPointerCapture(event.pointerId);
    handle.classList.add("is-dragging");
    document.body.classList.add("col-resizing");
  });
  handle.addEventListener("pointerleave", () => { if (!gesture) handle.style.removeProperty("--at"); });
  handle.addEventListener("pointermove", (event) => {
    point(event);
    if (gesture) {
      S.lastPointerX = event.clientX; S.lastPointerY = event.clientY;
      updateAudioStartAt(event.clientX - stage.getBoundingClientRect().left + scroll.scrollLeft);
      updateAutoScroll?.(event.clientX);
    }
  });
  handle.addEventListener("pointerup", () => finish());
  handle.addEventListener("pointercancel", () => finish(true));
  handle.addEventListener("lostpointercapture", () => finish(true));
  handle.addEventListener("dblclick", (event) => {
    if (!S.state || S.drag) return;
    const stem = shownStem(S.state);
    handle.blur();
    if (!stem || stemOffset(stem) === 0) return;
    event.preventDefault();
    const prev = snapshotEdit();
    if (applyOffset(S.state, stem, 0)) {
      commitStructure(prev, { preserveTiming: true });
      refreshSaveState();
    }
  });
  handle.addEventListener("keydown", (event) => {
    const again = matchKey(event, "redo");
    if (!again && !matchKey(event, "undo")) return;
    event.preventDefault(); event.stopPropagation();
    if (again) redo(); else undo();
  });
  window.addEventListener("keydown", (event) => {
    const cancelUndo = matchKey(event, "undo") || matchKey(event, "redo");
    if (gesture && (event.key === "Escape" || cancelUndo)) {
      event.preventDefault(); event.stopImmediatePropagation(); finish(true);
    }
  }, true);
  window.addEventListener("blur", () => finish(true));
  window.addEventListener("cw-project-opened", () => rememberOffsets());
  // Undo puts other offsets back: keep the playhead on its song position and resize if duration changed.
  window.addEventListener(STATE_RESTORED, () => {
    if (!S.state) return;
    const prevMaster = lastMasterOffset, prevKey = lastOffsetsKey, prevDur = lastDuration;
    rememberOffsets();
    if (prevDur !== lastDuration) layout();
    if (prevKey !== lastOffsetsKey) realignAudio(prevMaster);
    else draw();
  });
}
