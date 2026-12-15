import { issueIgnored, openIssueMenu } from "./issue-state.js";
import { paintDragGhost, paintMarkerFlag, paintWarningSymbol } from "./canvas-components.js";
import { placeFloating } from "./floating-position.js";
import { markerIssues } from "./rocksmith-check.js";
// Standalone song-section flags. Unlike tempo/meter markers, moving one never
// retimes the grid or notes: it is an audio-time annotation that snaps to the
// current note grid.

import { mmctx as minimapCtx, scroll, sctx, sectionMarkerCopy, sectionMarkerDelete, sectionMarkerHelpIcon, sectionMarkerKind, sectionMarkerName, sectionMarkerNameWrap, sectionMarkerPop, sectionMarkerPopClose, sectionMarkerTime, sectionMarkerType, sectionMarkerTypeWrap, stage } from "./dom.js";
import { stageUi } from "./constants.js";
import { draw } from "./repaint.js";
import { STATE_RESTORED, commitStructure, snapshotEdit } from "./edit-history.js";
import { timeAt, xOf } from "./geometry.js";
import { snap, snapBar } from "./grid-read.js";
import { TEMPO_MARKER_HEIGHT as MARK_H } from "./constants.js";
import { clearDragGhost, dragGhostTime, inRailBand, isMarkerSelected, pastClickSlop, railBand, registerMarkerRail, setDragGhost, setRailOrigin } from "./marker-rails.js";
import { copyMarkerItem } from "./marker-clipboard.js";
import { refreshSaveState } from "./save-state.js";
import {
  SECTION_GROUPS, SECTION_HELP, normalizeSectionMarkers, sectionTypeLabel,
  validSectionType,
} from "./section-marker-core.js";
import { PAINT } from "./stage-paint.js";
import { S } from "./store.js";
import { SONG, timingIdOf, withTiming } from "./timing.js";

const SECTION_MARK_H = 25;
const bandY = () => railBand("section").y;
const inBand = (localY) => inRailBand("section", localY);

let markerRects = [];
let editMarker = null;
let editTiming = null;
const inEditTiming = fn => (...args) => withTiming(editTiming || S.state.liveTiming || SONG, () => fn(...args));
const commonSectionTypes = new Set(
  SECTION_GROUPS.flatMap(([, entries]) => entries.map(([value]) => value)));

// Editing a marker in the popover is a session, not a keystroke: typing a custom
// name fires an input event per character, and all of them are one Ctrl+Z. Take
// the snapshot before the session's first mutation and commit it when the
// popover closes. When *undo* is what closed it, the STATE_RESTORED listener
// clears popSnapshot first — committing there would push the very state being
// reverted back onto the stack.
let popSnapshot = null;
const beginPopEdit = () => { if (!popSnapshot) popSnapshot = snapshotEdit(); };
const endPopEditInTiming = inEditTiming(() => { const prev = popSnapshot; popSnapshot = null; if (prev) commitStructure(prev); });
const endPopEdit = () => { if (popSnapshot) endPopEditInTiming(); };

function sectionMarkers() {
  if (!S.state.sectionMarkers) S.state.sectionMarkers = [];
  return S.state.sectionMarkers;
}

function toCanvas(cx, cy) {
  const rect = stage.getBoundingClientRect();
  return [cx - rect.left + scroll.scrollLeft, cy - rect.top + scroll.scrollTop];
}

export function snapSectionTime(value, sectionType = "") {
  const duration = Number(S.state?.duration) || Number(S.state?.scoreDuration) || Infinity;
  const time = Math.max(0, Math.min(duration, Number(value) || 0));
  return Math.max(0, Math.min(duration, sectionType === "end" ? snap(time) : snapBar(time)));
}

export function snapSectionMarkerToBar(lane, markerId) {
  if (!S.state || !markerId) return;
  const marker = sectionMarkers().find((item) => item.id === markerId);
  if (!marker) return;
  const prev = snapshotEdit();
  marker.t = withTiming(timingIdOf(lane), () => snapSectionTime(marker.t, marker.sectionType));
  if (editMarker?.id === marker.id) sectionMarkerTime.value = String(+marker.t.toFixed(3));
  markersChanged();
  commitStructure(prev);
  changed();
}

function changed() {
  markersChanged();
  const editingId = editMarker?.id;
  S.state.sectionMarkers = normalizeSectionMarkers(sectionMarkers(),
    Number(S.state.duration) || Number(S.state.scoreDuration) || Infinity);
  if (editingId) editMarker = S.state.sectionMarkers.find((marker) => marker.id === editingId) || null;
  refreshSaveState();
  draw();
}

function kindIsCustom() { return sectionMarkerKind.value === "custom"; }

function syncCustomFields() {
  const custom = kindIsCustom();
  sectionMarkerNameWrap.hidden = !custom;
  sectionMarkerTypeWrap.hidden = !custom;
}

function syncSectionHelp() {
  const type = validSectionType(kindIsCustom() ? sectionMarkerType.value : sectionMarkerKind.value);
  const help = SECTION_HELP[type] || "";
  sectionMarkerHelpIcon.title = help;
  sectionMarkerHelpIcon.hidden = !help;
  sectionMarkerCopy.hidden = type === "end";
}

function markerText(marker) {
  return marker.text || sectionTypeLabel(marker.sectionType);
}

function ensureImportedTypeOption(select, type) {
  if (commonSectionTypes.has(type) || [...select.options].some((option) => option.value === type)) return;
  const option = new Option(`${sectionTypeLabel(type)} (imported)`, type);
  option.title = SECTION_HELP[type] || "";
  select.append(option);
}

export function openSectionMarkerPop(clientX, clientY, marker, timing = S.state.liveTiming || SONG) {
  endPopEdit();   // opening a popover starts a session, so close whichever was open
  editTiming = timing;
  editMarker = marker;
  const type = validSectionType(marker.sectionType || marker.text);
  ensureImportedTypeOption(sectionMarkerKind, type);
  ensureImportedTypeOption(sectionMarkerType, type);
  const builtIn = !marker.custom;
  sectionMarkerKind.value = builtIn ? type : "custom";
  sectionMarkerName.value = markerText(marker);
  sectionMarkerType.value = validSectionType(marker.sectionType);
  sectionMarkerTime.value = String(+Number(marker.t).toFixed(3));
  syncCustomFields();
  syncSectionHelp();
  sectionMarkerPop.hidden = false;
  placeFloating(sectionMarkerPop, clientX, clientY);
}

export function closeSectionMarkerPop() {
  sectionMarkerPop.hidden = true;
  editMarker = null;
  endPopEdit();
}

function addSectionMarkerAtTime(time, clientX, clientY) {
  if (!S.state || !Number.isFinite(Number(time))) return;
  const snapped = snapSectionTime(time);
  const existing = sectionMarkers().find((marker) => Math.abs(Number(marker.t) - snapped) < 1e-5);
  if (existing) {
    openSectionMarkerPop(clientX, clientY, existing);
    return;
  }
  const prev = snapshotEdit();
  const type = sectionMarkers().some(marker => marker.sectionType !== 'end') ? "riff" : "intro";
  const marker = {
    id: `section_${Date.now()}_${Math.round(snapped * 1000)}`,
    t: snapped,
    text: sectionTypeLabel(type),
    marker: "",
    sectionType: type,
    custom: false,
  };
  sectionMarkers().push(marker);
  markersChanged();
  commitStructure(prev);   // the add is its own step; the popover edits are the next
  changed();
  openSectionMarkerPop(clientX, clientY,
    sectionMarkers().find((item) => item.id === marker.id) || marker);
}

function applyFields() {
  if (!editMarker) return;
  const custom = kindIsCustom();
  const type = validSectionType(custom ? sectionMarkerType.value : sectionMarkerKind.value);
  const text = custom ? sectionMarkerName.value.trim() : sectionTypeLabel(type);
  if (!text) return;
  beginPopEdit();
  if (type === 'end') {
    // A timing has one terminal section. Converting another flag replaces the
    // previous End in the same undoable edit.
    S.state.sectionMarkers = sectionMarkers().filter(marker => marker === editMarker || marker.sectionType !== 'end');
  }
  editMarker.text = text;
  editMarker.marker = custom ? editMarker.marker || text : text;
  editMarker.sectionType = type;
  editMarker.custom = custom;
  changed();
}

function applyTime() {
  if (!editMarker) return;
  beginPopEdit();
  editMarker.t = snapSectionTime(sectionMarkerTime.value, editMarker.sectionType);
  sectionMarkerTime.value = String(+editMarker.t.toFixed(3));
  changed();
}

function markerAt(x, y) {
  return markerRects.find((rect) => x >= rect.x0 && x <= rect.x1 && y >= rect.y0 && y <= rect.y1) || null;
}

function sectionMarkerCursorAt(x, y) {
  if (!S.state || !inBand(y - scroll.scrollTop)) return null;
  return markerAt(x, y) ? "grab" : null;
}

function sectionMarkerMouseDown(event) {
  if (!S.state || event.button !== 0) return false;
  const [x, y] = toCanvas(event.clientX, event.clientY);
  if (!inBand(y - scroll.scrollTop)) return false;
  const hit = markerAt(x, y);
  if (!hit) return false;
  event.preventDefault();
  const marker = hit.marker, startT = Number(marker.t), grabDelta = timeAt(x) - startT;
  const duration = Number(S.state?.duration) || Number(S.state?.scoreDuration) || Infinity;
  let moved = null;   // the pre-drag snapshot, taken lazily: a click must not pay for one
  const onMove = (moveEvent) => {
    if (!moved && !pastClickSlop(event, moveEvent)) return;
    if (!moved) moved = snapshotEdit();   // before the first write, so it captures the original time
    const [moveX] = toCanvas(moveEvent.clientX, moveEvent.clientY);
    marker.t = Math.max(0, Math.min(duration, timeAt(moveX) - grabDelta));
    setDragGhost("section", marker.id, snapSectionTime(marker.t, marker.sectionType));
    markersChanged();
    draw();
  };
  const onUp = (upEvent) => {
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
    clearDragGhost();
    if (moved) {
      marker.t = snapSectionTime(marker.t, marker.sectionType);
      markersChanged();
      if (Math.abs(marker.t - startT) > 1e-6) { commitStructure(moved); changed(); }
      else draw();
    } else openSectionMarkerPop(upEvent.clientX, upEvent.clientY, marker);
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
  return true;
}

// normalizeSectionMarkers allocates, runs a regex per marker and sorts. Both
// draw paths called it every frame, and one then did a linear `find` per marker
// to map the normalized copy back to the live object — O(n^2) on a path that
// runs on every mousemove of a marker drag.
//
// Invalidated explicitly rather than keyed on a revision counter: a drag mutates
// `marker.t` in place without going through changed(), so nothing else in the
// app would know. Every mutation site in this file calls markersChanged(); if
// you add one, call it there too or the rail draws the old positions.
let normalizedCache = null;
const markersChanged = () => { normalizedCache = null; };
// Tempo markers move section flags too (drag, BPM retime) — they call this.
export const sectionMarkersChanged = markersChanged;

function normalizedMarkers() {
  const live = sectionMarkers();
  // A layer switch or undo swaps the whole array (timing.js), which no call site here sees.
  if (normalizedCache?.live === live) return normalizedCache;
  normalizedCache = {
    live,
    list: normalizeSectionMarkers(live),
    byId: new Map(live.map((marker) => [marker.id, marker])),
  };
  return normalizedCache;
}

// Every section, in song order, for the top bar's readout and list.
export const sectionList = () => normalizedMarkers().list.map((marker) => ({ t: marker.t, name: markerText(marker) }));

const activeSectionLane = () => (S.state?.editLanes || []).find((lane) => lane.active) || S.state?.editLanes?.[0] || null;

function drawSectionMarkers() {
  markerRects = [];
  if (!S.state) return;
  const lane = activeSectionLane();
  const top = scroll.scrollTop + bandY();
  const left = scroll.scrollLeft, right = left + scroll.clientWidth;
  sctx.save();
  const { list, byId } = normalizedMarkers();
  for (const marker of list) {
    const x = xOf(marker.t), text = markerText(marker);
    const issues = markerIssues(lane, marker.id);
    const warn = issues.length > 0;
    const ignored = warn && issues.every((issue) => issueIgnored(lane, issue));
    // A flag floats free of any note, so 11. "Verse 2" is a name, not a value.
    // 700 stays: unlike the tempo card's label this is the only text on its chip,
    // so it has nothing to be quieter than.
    sctx.font = stageUi(11, 600);
    const width = Math.max(52, Math.ceil(sctx.measureText(text).width) + 18 + (warn ? 14 : 0));
    const leftEdge = marker.sectionType === 'end' ? x - width : x;
    const rect = { marker: byId.get(marker.id) || marker,
      x0: leftEdge, x1: leftEdge + width, y0: top + 2, y1: top + SECTION_MARK_H - 2 };
    markerRects.push(rect);
    if (rect.x0 > right || rect.x1 < left) continue;
    paintMarkerFlag(sctx, rect, PAINT.section, { selected: isMarkerSelected("section", marker.id), right: leftEdge !== x });
    const landing = dragGhostTime("section", marker.id);
    if (landing != null) paintDragGhost(sctx, rect, xOf(landing) - xOf(marker.t));
    if (warn) {
      sctx.save(); if (ignored) sctx.globalAlpha = 0.35;
      paintWarningSymbol(sctx, leftEdge + 7, top + 7.5, 10); sctx.restore();
    }
    sctx.fillStyle = PAINT.text; sctx.textBaseline = "middle";
    sctx.fillText(text, leftEdge + 9 + (warn ? 14 : 0), top + SECTION_MARK_H / 2);
  }
  sctx.restore();
}

function drawMinimapSectionMarkers(at, mmctx = minimapCtx) {
  if (!S.state) return;
  const lane = activeSectionLane();
  for (const marker of normalizedMarkers().list) {
    const x = at(marker.t);
    const warn = markerIssues(lane, marker.id).some((issue) => !issueIgnored(lane, issue));
    mmctx.fillStyle = warn ? PAINT.warn : PAINT.section;
    mmctx.beginPath();
    mmctx.moveTo(x - 4, 13); mmctx.lineTo(x + 4, 13); mmctx.lineTo(x, 3); mmctx.closePath();
    mmctx.fill();
  }
}

export function init_section_markers() {
  // The rail stack begins below the tempo/meter flag strip.
  setRailOrigin(MARK_H);
  registerMarkerRail({
    id: "section",
    height: SECTION_MARK_H,
    count: () => (S.state?.sectionMarkers || []).length,
    draw: drawSectionMarkers,
    drawMinimap: drawMinimapSectionMarkers,
    cursorAt: sectionMarkerCursorAt,
    tipAt: (x, y) => {
      if (!S.state || !inBand(y - scroll.scrollTop)) return null;
      const hit = markerAt(x, y), lane = activeSectionLane();
      const issue = hit && markerIssues(lane, hit.marker.id)[0];
      return issue ? { title: issue.title, body: issue.help, tone: issue.tone, diagnostic: { lane, issue } } : null;
    },
    flags: () => markerRects.map((r) => ({ ...r, kind: "section", key: r.marker.id, t: +r.marker.t })),
    mouseDown: sectionMarkerMouseDown,
    menuLabel: "Add section marker",
    addAt: addSectionMarkerAtTime,
    contextMenu: (event) => {
      const [x, y] = toCanvas(event.clientX, event.clientY), hit = markerAt(x, y);
      if (!hit) return false;
      const lane = activeSectionLane(), issues = markerIssues(lane, hit.marker.id);
      if (issues.length) openIssueMenu(event.clientX, event.clientY, issues.map((issue) => ({ lane, issue })));
      else openSectionMarkerPop(event.clientX, event.clientY, hit.marker);
      return true;
    },
  });
  for (const [groupLabel, entries] of SECTION_GROUPS) {
    const kindGroup = document.createElement("optgroup");
    const typeGroup = document.createElement("optgroup");
    kindGroup.label = groupLabel;
    typeGroup.label = groupLabel;
    for (const [value, label] of entries) {
      const kindOption = new Option(label, value), typeOption = new Option(label, value);
      kindOption.title = SECTION_HELP[value] || "";
      typeOption.title = SECTION_HELP[value] || "";
      kindGroup.append(kindOption);
      typeGroup.append(typeOption);
    }
    sectionMarkerKind.append(kindGroup);
    sectionMarkerType.append(typeGroup);
  }
  sectionMarkerKind.append(new Option("Custom…", "custom"));
  sectionMarkerKind.addEventListener("change", inEditTiming(() => { syncCustomFields(); syncSectionHelp(); applyFields(); }));
  // `change`, not `input`: applyFields normalizes every marker in the project
  // and repaints the canvas, which is not something to do per keystroke.
  // syncSectionHelp on input keeps the help text live, and it is cheap.
  sectionMarkerName.addEventListener("input", syncSectionHelp);
  sectionMarkerName.addEventListener("change", inEditTiming(applyFields));
  sectionMarkerType.addEventListener("change", inEditTiming(() => { syncSectionHelp(); applyFields(); }));
  sectionMarkerTime.addEventListener("change", inEditTiming(applyTime));
  sectionMarkerCopy.addEventListener("click", inEditTiming(() => {
    if (!editMarker || editMarker.sectionType === "end") return;
    const { id, ...rest } = editMarker;
    copyMarkerItem({ ...rest, kind: "section", t: +editMarker.t });
    closeSectionMarkerPop();
  }));
  sectionMarkerDelete.addEventListener("click", inEditTiming(() => {
    if (!editMarker) return;
    beginPopEdit();   // closeSectionMarkerPop commits it, so the delete is one entry
    S.state.sectionMarkers = sectionMarkers().filter((marker) => marker !== editMarker);
    closeSectionMarkerPop();
    changed();
  }));
  // Undo replaced S.state.sectionMarkers, so editMarker points at an object that
  // is no longer in it. Drop the session without committing and shut the popover.
  window.addEventListener(STATE_RESTORED, () => {
    markersChanged();   // undo replaced the whole array
    popSnapshot = null;
    closeSectionMarkerPop();
  });
  sectionMarkerPopClose.addEventListener("click", closeSectionMarkerPop);

  // Marker editors stay open until their close button is pressed.
}
