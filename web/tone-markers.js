import { issueIgnored, showIgnored, openIssueMenu } from './issue-state.js';
import { paintDragGhost, paintMarkerFlag, paintWarningSymbol } from "./canvas-components.js";
import { placeFloating } from "./floating-position.js";
import { markerIssues } from "./rocksmith-check.js";
// Per-lane amp tone switches. A marker selects a preset from its time
// onward; the next marker replaces it. They are audio-time annotations, snapped
// to the current beat grid like phrase boundaries.

import { stageUi } from "./constants.js";
import { mmctx as minimapCtx, scroll, sctx, stage, toneMarkerCopy, toneMarkerDelete, toneMarkerPop, toneMarkerPopClose, toneMarkerTime } from "./dom.js";
import { draw } from "./repaint.js";
import { STATE_RESTORED, commitStructure, snapshotEdit } from "./edit-history.js";
import { timeAt, xOf } from "./geometry.js";
import { snap } from "./grid-read.js";
import { clearDragGhost, dragGhostTime, inRailBand, isMarkerSelected, pastClickSlop, railBand, registerLaneField, registerMarkerRail, setDragGhost } from "./marker-rails.js";
import { copyMarkerItem } from "./marker-clipboard.js";
import { refreshSaveState } from "./save-state.js";
import { toast } from "./notify.js";
import { PAINT } from "./stage-paint.js";
import { normalizeToneMarkers, startTone, tonePresetLabel, tonePresetMissing } from "./tone-marker-core.js";
import { S } from "./store.js";
import { timingIdOf, withTiming } from "./timing.js";
import { readAvailableSoundPresets, readSoundLibrary, rememberOfficialTones, normalizeSound } from "./sound-presets-core.js";
import { presetPicker, describePreset, tagPills } from "./preset-picker.js";

const TONE_MARK_H = 22;
const bandY = () => railBand("tone").y;
const inBand = (localY) => inRailBand("tone", localY);

let markerRects = [];
let editMarker = null;
let editLaneId = null;
const editingLane = () => S.state?.editLanes.find(lane => lane.id === editLaneId);

function activeToneLane() {
  const lanes = S.state?.editLanes || [];
  return lanes.find((lane) => lane.active) || lanes[0] || null;
}

function markers(lane = activeToneLane()) {
  if (!lane) return [];
  if (!lane.toneMarkers) lane.toneMarkers = [];
  return lane.toneMarkers;
}

function toCanvas(clientX, clientY) {
  const rect = stage.getBoundingClientRect();
  return [clientX - rect.left + scroll.scrollLeft, clientY - rect.top + scroll.scrollTop];
}

export function snapToneTime(value) {
  const duration = Number(S.state?.duration) || Number(S.state?.scoreDuration) || Infinity;
  return Math.max(0, Math.min(duration, snap(Number(value) || 0)));
}

function changed(lane = activeToneLane()) {
  if (!lane) return;
  const editingId = editMarker?.id;
  lane.toneMarkers = normalizeToneMarkers(markers(lane),
    Number(S.state?.duration) || Number(S.state?.scoreDuration) || Infinity);
  if (editingId) editMarker = lane.toneMarkers.find((marker) => marker.id === editingId) || null;
  refreshSaveState();
  draw();
}

export function openToneMarkerPop(clientX, clientY, marker, lane = activeToneLane()) {
  editLaneId = lane?.id;
  editMarker = marker;
  refreshPresetCard(marker);
  toneMarkerTime.value = String(+Number(marker.t).toFixed(3));
  toneMarkerPop.hidden = false;
  placeFloating(toneMarkerPop, clientX, clientY);
}

export function closeToneMarkerPop() {
  document.getElementById("toneMarkerPicker").hidePopover();
  toneMarkerPop.hidden = true;
  editMarker = null;
}

export function addToneMarkerAtTime(time, clientX, clientY) {
  if (!S.state || !Number.isFinite(Number(time))) return;
  const lane = activeToneLane();
  if (!lane) return;
  const snapped = snapToneTime(time);
  const existing = markers(lane).find((marker) => Math.abs(Number(marker.t) - snapped) < 1e-5);
  if (existing) return openToneMarkerPop(clientX, clientY, existing);
  const marker = {
    id: `tone_${Date.now()}_${Math.round(snapped * 1000)}`,
    t: snapped,
    tone: startTone(lane) || "",
  };
  const preset = readAvailableSoundPresets().find(entry => entry.id === marker.tone);
  if (!preset) {
    toast("Add a preset in Settings > Tone presets.", 6000, "warn");
    return;
  }
  markers(lane).push(marker);
  changed(lane);
  openToneMarkerPop(clientX, clientY, lane.toneMarkers.find((item) => item.id === marker.id) || marker);
}

function applyPreset(entry) {
  if (!editMarker) return;
  if (entry.id.startsWith("official:")) rememberOfficialTones([entry]);
  editMarker.tone = entry.id;
  if (readAvailableSoundPresets().some(preset => preset.id === entry.id)) delete editMarker.toneData;
  changed(editingLane());
  refreshPresetCard();
  document.getElementById("toneMarkerChange").focus();
}

function applyTime() {
  if (!editMarker) return;
  const lane = editingLane();
  if (!lane) return;
  editMarker.t = withTiming(timingIdOf(lane), () => snapToneTime(toneMarkerTime.value));
  toneMarkerTime.value = String(+editMarker.t.toFixed(3));
  changed(lane);
}

function markerAt(x, y) {
  return markerRects.find((rect) => x >= rect.x0 && x <= rect.x1 && y >= rect.y0 && y <= rect.y1) || null;
}

function toneMarkerCursorAt(x, y) {
  if (!S.state || !inBand(y - scroll.scrollTop)) return null;
  return markerAt(x, y) ? "grab" : null;
}

function toneMarkerMouseDown(event) {
  if (!S.state || event.button !== 0) return false;
  const [x, y] = toCanvas(event.clientX, event.clientY);
  if (!inBand(y - scroll.scrollTop)) return false;
  const hit = markerAt(x, y);
  if (!hit) return false;
  event.preventDefault();
  const { marker, lane } = hit;
  const grabDelta = timeAt(x) - Number(marker.t);
  const duration = Number(S.state?.duration) || Number(S.state?.scoreDuration) || Infinity;
  const startT = Number(marker.t);
  let moved = null;   // the pre-drag snapshot, taken lazily: a click must not pay for one
  // Free movement while dragging, snapped on release; the outline shows where it lands.
  const onMove = (moveEvent) => {
    if (!moved && !pastClickSlop(event, moveEvent)) return;
    if (!moved) moved = snapshotEdit();
    const [moveX] = toCanvas(moveEvent.clientX, moveEvent.clientY);
    marker.t = Math.max(0, Math.min(duration, timeAt(moveX) - grabDelta));
    setDragGhost("tone", marker.id, withTiming(timingIdOf(lane), () => snapToneTime(marker.t)));
    draw();
  };
  const onUp = (upEvent) => {
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
    clearDragGhost();
    if (moved) {
      marker.t = withTiming(timingIdOf(lane), () => snapToneTime(marker.t));
      if (Math.abs(marker.t - startT) > 1e-6) { changed(lane); commitStructure(moved); }
      else draw();
    }
    else openToneMarkerPop(upEvent.clientX, upEvent.clientY, marker);
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
  return true;
}

export function drawToneMarkers() {
  markerRects = [];
  if (!S.state) return;
  const lane = activeToneLane();
  if (!lane) return;
  const top = scroll.scrollTop + bandY();
  const left = scroll.scrollLeft, right = left + scroll.clientWidth;
  const presets = readAvailableSoundPresets();
  sctx.save();
  for (const normalized of normalizeToneMarkers(markers(lane))) {
    const marker = markers(lane).find((item) => item.id === normalized.id) || normalized;
    const x = xOf(normalized.t), text = tonePresetLabel(normalized.tone, normalized.toneData, presets);
    const problem = {id: 'marker.tone-preset-missing', target: `tone:${lane.id}:${marker.id}`};
    const issues = markerIssues(lane, marker.id);
    const missing = issues.length > 0 || (tonePresetMissing(normalized.tone, presets, normalized.toneData) && (showIgnored(lane) || !issueIgnored(lane, problem)));
    const ignored = issues.length ? issues.every(issue => issueIgnored(lane, issue)) : issueIgnored(lane, problem);
    // 11/700, the same as every other flag: three rails were drawing at 9, 10
    // and 11, all three in a font the app stopped loading in pass 1.
    sctx.font = stageUi(11, 600);
    const width = Math.max(52, Math.ceil(sctx.measureText(text).width) + 18 + (missing ? 14 : 0));
    const rect = { marker, lane, x0: x, x1: x + width, y0: top + 2, y1: top + TONE_MARK_H - 2 };
    markerRects.push(rect);
    if (rect.x0 > right || rect.x1 < left) continue;
    paintMarkerFlag(sctx, rect, PAINT.tone, { selected: isMarkerSelected("tone", marker.id) });
    const landing = dragGhostTime("tone", marker.id);
    if (landing != null) paintDragGhost(sctx, rect, xOf(landing) - xOf(marker.t));
    if (missing) {
      sctx.save(); if (ignored) sctx.globalAlpha = .35;
      paintWarningSymbol(sctx, x + 7, top + 6, 10); sctx.restore();
    }
    sctx.fillStyle = PAINT.text; sctx.textBaseline = "middle";
    sctx.fillText(text, x + 9 + (missing ? 14 : 0), top + TONE_MARK_H / 2);
  }
  sctx.restore();
}

function drawMinimapToneMarkers(at, mmctx = minimapCtx) {
  const lane = activeToneLane();
  if (!S.state || !lane) return;
  const presets = readAvailableSoundPresets();
  for (const marker of normalizeToneMarkers(markers(lane))) {
    const x = at(marker.t);
    const issues = markerIssues(lane, marker.id);
    const activeWarn = issues.some(issue => !issueIgnored(lane, issue))
      || (tonePresetMissing(marker.tone, presets, marker.toneData) && !issueIgnored(lane, {id: 'marker.tone-preset-missing', target: `tone:${lane.id}:${marker.id}`}));
    mmctx.fillStyle = activeWarn ? PAINT.warn : PAINT.tone;
    mmctx.fillRect(x - 1, 26, 3, 8);
  }
}

function refreshPresetCard(marker = editMarker) {
  const presets = readAvailableSoundPresets();
  const current = presets.find(preset => preset.id === marker?.tone);
  const carried = !current && marker?.toneData ? normalizeSound(marker.toneData, { allowOutOfRange: true }) : null;
  const shown = current || (carried && { tone: carried });
  const info = shown ? describePreset(shown) : null;
  const missing = marker && tonePresetMissing(marker.tone, presets, marker.toneData);
  document.getElementById("toneMarkerName").textContent = info?.title
    || (marker ? `${missing ? "\u26a0 Missing preset: " : ""}${tonePresetLabel(marker.tone, marker.toneData)}` : "");
  document.getElementById("toneMarkerArtist").textContent = info?.artist || "";
  document.getElementById("toneMarkerTags").replaceChildren(...tagPills(info?.tags || []));
  const editButton = document.getElementById('toneMarkerEditPreset');
  editButton.disabled = !current && !marker?.toneData;
  editButton.title = editButton.disabled ? 'Choose an available preset first' : 'Open Tone Designer';
}

// What the search shows without asking the server: your presets, the tone the project
// itself carries, and the shipped ones.
function localPresets() {
  const all = readAvailableSoundPresets();
  const yours = readSoundLibrary().map(entry => all.find(preset => preset.id === entry.id));
  const own = new Set(yours.map(entry => entry.id));
  const carried = editMarker?.toneData && !all.some(preset => preset.id === editMarker.tone)
    && normalizeSound(editMarker.toneData, { allowOutOfRange: true });
  return { yours, project: carried ? [{ id: editMarker.tone, tone: carried }] : [],
    presets: all.filter(preset => !own.has(preset.id) && !preset.id.startsWith("official:")) };
}

export function init_tone_markers() {
  document.getElementById('toneMarkerEditPreset').addEventListener('click', () => {
    const lane = editingLane();
    if (!lane || !editMarker) return;
    const detail = { laneId: lane.id, markerId: editMarker.id };
    closeToneMarkerPop();
    window.dispatchEvent(new CustomEvent('cw-open-tone-designer', { detail }));
  });
  window.addEventListener(STATE_RESTORED, closeToneMarkerPop);   // undo replaced the marker it holds
  window.addEventListener("cw-project-opened", closeToneMarkerPop);
  registerMarkerRail({
    id: "tone",
    height: TONE_MARK_H,
    count: () => (activeToneLane()?.toneMarkers || []).length,
    draw: drawToneMarkers,
    drawMinimap: drawMinimapToneMarkers,
    cursorAt: toneMarkerCursorAt,
    tipAt: (x, y) => {
      if (!S.state || !inBand(y - scroll.scrollTop)) return null;
      const hit = markerAt(x, y), lane = hit?.lane || activeToneLane();
      const issue = hit && markerIssues(lane, hit.marker.id)[0];
      return issue ? { title: issue.title, body: issue.help, tone: issue.tone, diagnostic: { lane, issue } } : null;
    },
    flags: () => markerRects.map((r) => ({ ...r, kind: "tone", key: r.marker.id, t: +r.marker.t })),
    mouseDown: toneMarkerMouseDown,
    menuLabel: "Add tone switch",
    addAt: addToneMarkerAtTime,
    contextMenu: event => {
      const [x, y] = toCanvas(event.clientX, event.clientY), hit = markerAt(x, y);
      if (!hit) return false;
      const lane = hit.lane || activeToneLane(), marker = hit.marker, issues = markerIssues(lane, marker.id);
      if (issues.length) {
        openIssueMenu(event.clientX, event.clientY, issues.map(issue => ({lane, issue})));
      } else if (tonePresetMissing(marker.tone, undefined, marker.toneData)) {
        openIssueMenu(event.clientX, event.clientY, [{lane, issue: {id: 'marker.tone-preset-missing', target: `tone:${lane.id}:${marker.id}`}}]);
      } else openToneMarkerPop(event.clientX, event.clientY, marker, lane);
      return true;
    },
  });
  registerLaneField("toneMarkers", { normalize: normalizeToneMarkers });
  const picker = presetPicker({ panel: document.getElementById("toneMarkerPicker"), groups: localPresets,
    selected: () => editMarker?.tone, onPick: applyPreset,
    place: panel => {   // beside the popover, on whichever side has room
      const pop = toneMarkerPop.getBoundingClientRect();
      const width = Math.min(420, innerWidth - 16), height = Math.min(480, innerHeight - 16);
      const left = pop.right + 8 + width <= innerWidth ? pop.right + 8 : Math.max(8, pop.left - 8 - width);
      const top = Math.max(8, Math.min(pop.top, innerHeight - height - 8));
      Object.assign(panel.style, { left: `${left}px`, top: `${top}px`, width: `${width}px`, height: `${height}px` });
    } });
  window.addEventListener("sound-presets-changed", () => { if (editMarker) refreshPresetCard(); picker.refresh(); draw(); });
  toneMarkerTime.addEventListener("change", applyTime);
  toneMarkerCopy.addEventListener("click", () => {
    if (!editMarker) return;
    const { id, ...rest } = editMarker;
    copyMarkerItem({ ...rest, kind: "tone", t: +editMarker.t });
    closeToneMarkerPop();
  });
  toneMarkerDelete.addEventListener("click", () => {
    if (!editMarker) return;
    const lane = editingLane();
    if (!lane) return;
    lane.toneMarkers = markers(lane).filter((marker) => marker !== editMarker);
    closeToneMarkerPop();
    changed(lane);
  });
  toneMarkerPopClose.addEventListener("click", closeToneMarkerPop);

  // Marker editors stay open until their close button is pressed.
}
