import { issueIgnored, openIssueMenu } from "./issue-state.js";
import { paintDragGhost, paintMarkerFlag, paintWarningSymbol } from "./canvas-components.js";
import { placeFloating } from "./floating-position.js";
import { markerIssues } from "./rocksmith-check.js";
// Per-layer practice-phrase boundaries. These subdivide the global song
// sections for exporters that model repeatable practice phrases; Guitar Pro has
// no equivalent and intentionally ignores them.

import { MM_HEAD, stageUi } from "./constants.js";
import { mmctx as minimapCtx, phraseMarkerCopy, phraseMarkerDelete, phraseMarkerName, phraseMarkerPop, phraseMarkerPopClose, phraseMarkerSolo, phraseMarkerTime, scroll, sctx, stage } from "./dom.js";
import { draw } from "./repaint.js";
import { STATE_RESTORED, commitStructure, snapshotEdit } from "./edit-history.js";
import { timeAt, xOf } from "./geometry.js";
import { snapBeat, timingSegments } from "./grid-read.js";
import { clearDragGhost, dragGhostTime, inRailBand, isMarkerSelected, pastClickSlop, railBand, registerLaneField, registerMarkerRail, setDragGhost } from "./marker-rails.js";
import { copyMarkerItem } from "./marker-clipboard.js";
import { isDirty, markSaved, refreshSaveState } from "./save-state.js";
import { assignAutoPhraseNames, normalizePhraseBoundaries, phraseName } from "./section-marker-core.js";
import { PAINT } from "./stage-paint.js";
import { S } from "./store.js";
import { timingData, timingIdOf, withTiming } from "./timing.js";

const PHRASE_MARK_H = 22;
const bandY = () => railBand("phrase").y;
const inBand = (localY) => inRailBand("phrase", localY);

let markerRects = [];
let editBoundary = null;
let editLaneId = null;
const editingLane = () => S.state?.editLanes.find(lane => lane.id === editLaneId);

// One popover session is one undo step, as on the section rail: snapshot before
// its first change, commit when it closes. Undo closing it clears the snapshot
// first, so the state being reverted is not pushed back.
let popSnapshot = null;
const beginPopEdit = () => { if (!popSnapshot) popSnapshot = snapshotEdit(); };
function endPopEdit() {
  const prev = popSnapshot;
  popSnapshot = null;
  if (prev) commitStructure(prev);
}

function activePhraseLane() {
  const lanes = S.state?.editLanes || [];
  return lanes.find((lane) => lane.active) || lanes[0] || null;
}

function boundaries(lane = activePhraseLane()) {
  if (!lane) return [];
  if (!lane.phraseBoundaries) lane.phraseBoundaries = [];
  return lane.phraseBoundaries;
}

function toCanvas(clientX, clientY) {
  const rect = stage.getBoundingClientRect();
  return [
    clientX - rect.left + scroll.scrollLeft,
    clientY - rect.top + scroll.scrollTop,
  ];
}

export function syncPhraseNames(lane = activePhraseLane()) {
  if (!S.state || !lane || !lane.phraseBoundaries?.length) return false;
  const data = timingData(timingIdOf(lane));
  const segs = timingSegments(data);
  const duration = Number(S.state.duration) || Number(S.state.scoreDuration) || Infinity;
  const updated = assignAutoPhraseNames(lane.phraseBoundaries, lane.notes, data.sectionMarkers, segs, duration);
  if (updated && editBoundary && editingLane() === lane && document.activeElement !== phraseMarkerName) {
    phraseMarkerName.value = editBoundary.name || "";
  }
  return updated;
}

export function syncAllPhraseNames() {
  if (!S.state?.editLanes) return false;
  let updated = false;
  for (const lane of S.state.editLanes) {
    if (syncPhraseNames(lane)) updated = true;
  }
  return updated;
}

function changed(lane = activePhraseLane()) {
  if (!lane) return;
  const editingId = editBoundary?.id;
  lane.phraseBoundaries = normalizePhraseBoundaries(boundaries(lane),
    Number(S.state.duration) || Number(S.state.scoreDuration) || Infinity);
  syncPhraseNames(lane);
  // normalize replaces the array, so the open popover is holding an object that
  // is no longer in it — the same re-find the tone rail does.
  if (editingId) editBoundary = lane.phraseBoundaries.find((item) => item.id === editingId) || null;
  refreshSaveState();
  draw();
}

export function openPhraseMarkerPop(clientX, clientY, boundary, lane = activePhraseLane()) {
  endPopEdit();   // the previous boundary's session is its own undo step
  // Refresh the schema names (identical phrases share one) only now: it is no
  // edit, so a saved project stays saved.
  const wasClean = !isDirty();
  if (syncPhraseNames(lane) && wasClean) markSaved();
  editLaneId = lane?.id;
  editBoundary = boundary;
  phraseMarkerTime.value = String(+Number(boundary.t).toFixed(3));
  phraseMarkerName.value = boundary.name || "";
  phraseMarkerSolo.checked = !!boundary.solo;
  phraseMarkerPop.hidden = false;
  placeFloating(phraseMarkerPop, clientX, clientY);
}

export function closePhraseMarkerPop() {
  endPopEdit();
  phraseMarkerPop.hidden = true;
  editBoundary = null;
}

function applyTime() {
  if (!editBoundary) return;
  const lane = editingLane();
  if (!lane) return;
  beginPopEdit();
  editBoundary.t = withTiming(timingIdOf(lane), () => snapPhraseTime(phraseMarkerTime.value));
  phraseMarkerTime.value = String(+editBoundary.t.toFixed(3));
  changed(lane);
}

function applyName() {
  const lane = editingLane();
  if (!editBoundary || !lane) return;
  beginPopEdit();
  const cleaned = phraseName(phraseMarkerName.value);
  if (cleaned) {
    editBoundary.name = cleaned;
    delete editBoundary.auto;
  } else {
    delete editBoundary.name;
    editBoundary.auto = true;
  }
  editBoundary.solo = phraseMarkerSolo.checked;
  changed(lane);
  if (editBoundary) phraseMarkerName.value = editBoundary.name || "";
}

function applySolo() {
  const lane = editingLane();
  if (!editBoundary || !lane) return;
  beginPopEdit();
  editBoundary.solo = phraseMarkerSolo.checked;
  changed(lane);
}

// What the flag and the Artifacts list call a boundary.
// The schema names follow the notes, so they are refreshed once per committed
// edit (the revision bumps then, not during a gesture). They are derived data:
// the edit that moved them is already its own undo step.
let namesRevision = -1;
export function phraseLabel(boundary, fallback = "Phrase") {
  if (namesRevision !== S.voicingRevision) { namesRevision = S.voicingRevision; syncAllPhraseNames(); }
  return `${boundary.name || fallback}${boundary.solo ? " · Solo" : ""}`;
}

// The active layer's phrases, in song order, for the top bar's readout and list.
export const phraseList = () => [...(activePhraseLane()?.phraseBoundaries || [])]
  .sort((a, b) => a.t - b.t).map((boundary) => ({ t: boundary.t, name: phraseLabel(boundary) }));

export function snapPhraseTime(value) {
  const duration = Number(S.state?.duration) || Number(S.state?.scoreDuration) || Infinity;
  const time = Math.max(0, Math.min(duration, Number(value) || 0));
  return Math.max(0, Math.min(duration, snapBeat(time)));
}

export function snapPhraseBoundaryToBeat(lane, boundaryId) {
  if (!S.state || !lane || !boundaryId) return;
  const boundary = boundaries(lane).find((item) => item.id === boundaryId);
  if (!boundary) return;
  const prev = snapshotEdit();
  boundary.t = withTiming(timingIdOf(lane), () => snapPhraseTime(boundary.t));
  if (editBoundary?.id === boundary.id) phraseMarkerTime.value = String(+boundary.t.toFixed(3));
  changed(lane);
  commitStructure(prev);
}

function addPhraseBoundaryAtTime(time, clientX, clientY) {
  if (!S.state || !Number.isFinite(Number(time))) return;
  const lane = activePhraseLane();
  if (!lane) return;
  const snapped = snapPhraseTime(time);
  const existing = boundaries(lane).find((boundary) =>
    Math.abs(Number(boundary.t) - snapped) < 1e-5);
  if (existing) return openPhraseMarkerPop(clientX, clientY, existing);
  const prev = snapshotEdit();
  const boundary = {
    id: `phrase_${Date.now()}_${Math.round(snapped * 1000)}`,
    t: snapped,
    auto: true,
  };
  boundaries(lane).push(boundary);
  changed(lane);
  commitStructure(prev);
  openPhraseMarkerPop(clientX, clientY,
    boundaries(lane).find((item) => item.id === boundary.id) || boundary);
}

function markerAt(x, y) {
  return markerRects.find((rect) =>
    x >= rect.x0 && x <= rect.x1 && y >= rect.y0 && y <= rect.y1) || null;
}

function phraseMarkerCursorAt(x, y) {
  if (!S.state || !inBand(y - scroll.scrollTop)) return null;
  return markerAt(x, y) ? "grab" : null;
}

function phraseMarkerMouseDown(event) {
  if (!S.state || event.button !== 0) return false;
  const [x, y] = toCanvas(event.clientX, event.clientY);
  if (!inBand(y - scroll.scrollTop)) return false;
  const hit = markerAt(x, y);
  if (!hit) return false;
  event.preventDefault();
  const { boundary, lane } = hit;
  const startT = Number(boundary.t), grabDelta = timeAt(x) - startT;
  const duration = Number(S.state?.duration) || Number(S.state?.scoreDuration) || Infinity;
  let moved = null;   // the pre-drag snapshot, taken lazily: a click must not pay for one
  // Free movement while dragging, snapped to a beat on release, as the section rail does.
  const onMove = (moveEvent) => {
    if (!moved && !pastClickSlop(event, moveEvent)) return;
    if (!moved) moved = snapshotEdit();
    const [moveX] = toCanvas(moveEvent.clientX, moveEvent.clientY);
    boundary.t = Math.max(0, Math.min(duration, timeAt(moveX) - grabDelta));
    setDragGhost("phrase", boundary.id, withTiming(timingIdOf(lane), () => snapPhraseTime(boundary.t)));
    draw();
  };
  const onUp = (upEvent) => {
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
    clearDragGhost();
    if (moved) {
      boundary.t = withTiming(timingIdOf(lane), () => snapPhraseTime(boundary.t));
      if (Math.abs(boundary.t - startT) > 1e-6) { changed(lane); commitStructure(moved); }
      else draw();
    }
    else openPhraseMarkerPop(upEvent.clientX, upEvent.clientY, boundary);   // a click (no drag) edits
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
  return true;
}

function drawPhraseMarkers() {
  markerRects = [];
  if (!S.state) return;
  const lane = activePhraseLane();
  if (!lane) return;
  const top = scroll.scrollTop + bandY();
  const left = scroll.scrollLeft;
  const right = left + scroll.clientWidth;
  sctx.save();
  for (const normalized of normalizePhraseBoundaries(boundaries(lane))) {
    const boundary = boundaries(lane).find((item) => item.id === normalized.id) || normalized;
    const x = xOf(normalized.t);
    // A flag floats free of any note, so 11, and the same 700 the section rail
    // uses: it is the only text on its chip and has nothing to be quieter than.
    // The width is measured, not the 58 that used to be assumed — rule 13, and
    // the reason "Phrase" sat left in its pill while "Crunch" looked centred.
    sctx.font = stageUi(11, 600);
    const label = phraseLabel(boundary);
    const issues = markerIssues(lane, boundary.id);
    const warn = issues.length > 0;
    const ignored = warn && issues.every((issue) => issueIgnored(lane, issue));
    const width = Math.max(52, Math.ceil(sctx.measureText(label).width) + 18 + (warn ? 14 : 0));
    const rect = {
      boundary, lane, x0: x, x1: x + width,
      y0: top + 2, y1: top + PHRASE_MARK_H - 2,
    };
    markerRects.push(rect);
    if (rect.x0 > right || rect.x1 < left) continue;
    paintMarkerFlag(sctx, rect, PAINT.phrase, { selected: isMarkerSelected("phrase", boundary.id) });
    const landing = dragGhostTime("phrase", boundary.id);
    if (landing != null) paintDragGhost(sctx, rect, xOf(landing) - xOf(boundary.t));
    if (warn) {
      sctx.save(); if (ignored) sctx.globalAlpha = 0.35;
      paintWarningSymbol(sctx, x + 7, top + 6, 10); sctx.restore();
    }
    sctx.fillStyle = PAINT.text;
    sctx.textBaseline = "middle";
    sctx.fillText(label, x + 9 + (warn ? 14 : 0), top + PHRASE_MARK_H / 2);
  }
  sctx.restore();
}

function drawMinimapPhraseMarkers(at, mmctx = minimapCtx) {
  if (!S.state) return;
  const lane = activePhraseLane();
  if (!lane) return;
  for (const boundary of normalizePhraseBoundaries(boundaries(lane))) {
    const x = at(boundary.t);
    const warn = markerIssues(lane, boundary.id).some((issue) => !issueIgnored(lane, issue));
    // In the headroom with the sections: they point down from the top, phrases up from the bottom.
    mmctx.fillStyle = warn ? PAINT.warn : PAINT.phrase;
    mmctx.beginPath();
    mmctx.moveTo(x - 4, MM_HEAD - 1); mmctx.lineTo(x + 4, MM_HEAD - 1); mmctx.lineTo(x, 3); mmctx.closePath();
    mmctx.fill();
  }
}

export function init_phrase_markers() {
  window.addEventListener(STATE_RESTORED, () => { popSnapshot = null; closePhraseMarkerPop(); });   // undo replaced the marker it holds
  registerMarkerRail({
    id: "phrase",
    height: PHRASE_MARK_H,
    count: () => (activePhraseLane()?.phraseBoundaries || []).length,
    draw: drawPhraseMarkers,
    drawMinimap: drawMinimapPhraseMarkers,
    cursorAt: phraseMarkerCursorAt,
    tipAt: (x, y) => {
      if (!S.state || !inBand(y - scroll.scrollTop)) return null;
      const hit = markerAt(x, y), lane = hit?.lane || activePhraseLane();
      const issue = hit && markerIssues(lane, hit.boundary.id)[0];
      return issue ? { title: issue.title, body: issue.help, tone: issue.tone, diagnostic: { lane, issue } } : null;
    },
    flags: () => markerRects.map((r) => ({ ...r, kind: "phrase", key: r.boundary.id, t: +r.boundary.t })),
    mouseDown: phraseMarkerMouseDown,
    menuLabel: "Add phrase boundary",
    addAt: addPhraseBoundaryAtTime,
    contextMenu: (event) => {
      const [x, y] = toCanvas(event.clientX, event.clientY), hit = markerAt(x, y);
      if (!hit) return false;
      const lane = hit.lane || activePhraseLane(), issues = markerIssues(lane, hit.boundary.id);
      if (issues.length) openIssueMenu(event.clientX, event.clientY, issues.map((issue) => ({ lane, issue })));
      else openPhraseMarkerPop(event.clientX, event.clientY, hit.boundary, lane);
      return true;
    },
  });
  // `practiceBoundaries` is the pre-rename key; the alias belongs to this
  // feature, not to core's persistence code.
  registerLaneField("phraseBoundaries", {
    normalize: normalizePhraseBoundaries,
    aliases: ["practiceBoundaries"],
  });
  phraseMarkerTime.addEventListener("change", applyTime);
  phraseMarkerName.addEventListener("change", applyName);
  phraseMarkerSolo.addEventListener("change", applySolo);
  // Deleting was a double-click on the flag, which is not a thing the app does
  // anywhere else and which nothing on screen said. It is the popover's bin now,
  // where the section and tone rails keep theirs.
  phraseMarkerCopy.addEventListener("click", () => {
    if (!editBoundary) return;
    const { id, ...rest } = editBoundary;
    copyMarkerItem({ ...rest, kind: "phrase", t: +editBoundary.t });
    closePhraseMarkerPop();
  });
  phraseMarkerDelete.addEventListener("click", () => {
    if (!editBoundary) return;
    const lane = editingLane();
    if (!lane) return;
    beginPopEdit();
    lane.phraseBoundaries = boundaries(lane).filter((boundary) => boundary !== editBoundary);
    closePhraseMarkerPop();
    changed(lane);
  });
  phraseMarkerPopClose.addEventListener("click", closePhraseMarkerPop);

  // Marker editors stay open until their close button is pressed.
}
