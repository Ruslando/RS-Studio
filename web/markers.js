import { TEMPO_MARKER_HEIGHT as MARK_H } from "./constants.js";
import { paintMarkerFlag } from "./canvas-components.js";
import { placeFloating } from "./floating-position.js";
// Tempo/meter markers ("FMOD-style" flags pinned to the top of the spectrogram).
// Rendering + hit-testing + the little editor popover. The timing math and the
// data model (S.state.tempoMap) live in grid.js; this file is only the UI on top.
// A marker starts a new bar at its own tempo/meter, tiling forward to the next.

import { MM_HEAD, stageMono, stageUi } from "./constants.js";
import { bpmInput, markerBpm, markerCopyBtn, markerDeleteBtn, markerPop, markerPopClose, markerPopTitle, markerSubdiv, markerSubdivCustom, markerSubdivCustomWrap, markerTime, markerTsDen, markerTsNum, mmctx as minimapCtx, offsetInput, scroll, sctx, stage, tsDenInput, tsNumInput } from "./dom.js";
import { draw } from "./repaint.js";
import { STATE_RESTORED, commitStructure, snapshotEdit } from "./edit-history.js";
import { addMarker, removeMarker, retimeTempoSpan } from "./grid.js";
import { currentGridState, gridOffset, setSubdiv, setSubdivControls, subdivValue, syncSubdivControls } from "./grid-controls.js";
import { gridSegments, snap } from "./grid-read.js";
import { toast } from "./notify.js";
import { refreshTabIfOpen } from "./tablature.js";
import { timeAt, xOf } from "./geometry.js";
import { PAINT } from "./stage-paint.js";
import { S } from "./store.js";
import { projectStart } from "./project-position-core.js";
import { isMarkerSelected, railScale, railsHidden, timedLaneMarkers } from "./marker-rails.js";
import { copyMarkerItem } from "./marker-clipboard.js";
import { editLanes } from "./lanes.js";
import { onLiveTiming, sectionsOnLiveTempo, SONG, withTiming } from "./timing.js";
import { sectionMarkersChanged } from "./section-markers.js";
import { gridDivLabelFor } from "./grid-controls.js";
import { refreshSaveState } from "./save-state.js";
import { keyName, keyOf, mouseHeld } from "./keymap.js";
import { beginProjectShift } from "./project-position.js";



let markerRects = [];       // {seg, x0,x1,y0,y1} in world px, rebuilt each draw() for hit-testing
let editSeg = null;         // the segment currently open in the popover
let editTiming = null;
const inEditTiming = fn => (...args) => withTiming(editTiming || S.state.liveTiming || SONG, () => fn(...args));

// Editing in the popover is a session, not a keystroke: every character typed
// into the BPM field fires an input event, and all of them are one Ctrl+Z. Take
// the snapshot before the session's first mutation, commit when the popover
// closes, and drop it uncommitted when undo is what closed it.
let popSnapshot = null;
let popSeg = null;          // the segment as it was when the session began: its bpm is the old tempo
let popRiders = null;       // what a time edit carries along (spanRiders), taken at the session's first one
const beginPopEdit = () => { if (!popSnapshot) { popSnapshot = snapshotEdit(); popSeg = editSeg; } };
const endPopEditInTiming = inEditTiming(() => {
  const prev = popSnapshot, seg = popSeg;
  popSnapshot = popSeg = popRiders = null;
  if (!prev) return;
  retimeSession(seg);
  commitStructure(prev);
  refreshTabIfOpen();
});
const endPopEdit = () => { if (popSnapshot) endPopEditInTiming(); };

// A BPM change re-times what sits under the marker, once, when the session ends —
// not per keystroke, where typing "1" on the way to "125" would mean 1 BPM.
function retimeSession(seg) {
  if (!seg || (!seg.seg0 && !S.state.tempoMap?.includes(seg.ref))) return;   // deleted: nothing to stretch
  const t0 = seg.seg0 ? gridOffset() : +seg.ref.t;
  const bpm = seg.seg0 ? parseFloat(bpmInput.value) : +seg.ref.bpm;
  const t1 = gridSegments().find((s) => s.t > t0 + 1e-6)?.t ?? Infinity;
  if (bpm === seg.bpm) return;
  const spilled = retimeTempoSpan(t0, t1, seg.bpm, bpm);
  sectionMarkersChanged();   // the retime moved section flags in place
  draw(); refreshTabIfOpen();   // the notes moved; nothing else repaints until the next mouse move
  if (spilled) toast(`${spilled} note${spilled === 1 ? "" : "s"} moved past the next tempo marker.`, 6000, "warn");
}

const fmtBpm = (b) => String(+(+b).toFixed(2));   // label only; the popup shows the exact value

const markerFields = (seg) => ([
  { value: `${fmtBpm(seg.bpm)} BPM`, font: stageMono(11, 500), color: PAINT.text },
  { value: `${seg.tsNum}/${seg.tsDen}`, font: stageMono(), color: PAINT.label },
  { value: `Grid ${gridDivLabelFor(seg.subdiv || 1)}`, font: stageUi(10), color: PAINT.label },
]);

// One line: tempo leads, meter and editing-grid division stay secondary.
function markerWidth(fields) {
  let w = 18;
  for (const field of fields) {
    sctx.font = field.font;
    w += Math.ceil(sctx.measureText(field.value).width);
  }
  return w + Math.max(0, fields.length - 1) * 14;
}

function toCanvas(cx, cy) {
  const r = stage.getBoundingClientRect();
  return [cx - r.left + scroll.scrollLeft, cy - r.top + scroll.scrollTop];
}

// Flags overlay the top of the stage. Drawn in draw()'s world transform, pinned
// to the viewport top by anchoring at scrollTop (like the detect-region chip).
export function drawMarkers() {
  markerRects = [];
  // Clearing the rects first is what takes the whole strip out of the hit tests
  // below, so hiding the layer needs nothing else from this file.
  if (!S.state || railScale() <= 0) return;
  const vy0 = scroll.scrollTop, vx0 = scroll.scrollLeft, vx1 = vx0 + scroll.clientWidth;
  const y = vy0 + 2, h = MARK_H - 4;
  sctx.save();
  sctx.textBaseline = "middle";
  for (const seg of gridSegments()) {
    const x = xOf(seg.t);
    const fields = markerFields(seg);
    const w = markerWidth(fields);
    const rect = { seg, x0: x, x1: x + w, y0: y, y1: y + h };
    markerRects.push(rect);
    if (x > vx1 + 4 || x + w < vx0 - 4) continue;   // off-screen: keep the rect (never hit), skip paint
    paintMarkerFlag(sctx, rect, seg.seg0 ? PAINT.markerIdle : PAINT.marker, { selected: isMarkerSelected("tempo", tempoKey(seg)) });

    let cx = x + 9;
    for (let i = 0; i < fields.length; i++) {
      const field = fields[i];
      sctx.font = field.font;
      sctx.fillStyle = field.color;
      sctx.fillText(field.value, cx, y + h / 2);
      cx += Math.ceil(sctx.measureText(field.value).width);
      if (i < fields.length - 1) {
        sctx.fillStyle = PAINT.label;
        sctx.beginPath(); sctx.arc(cx + 7, y + h / 2, .75, 0, Math.PI * 2); sctx.fill();
        cx += 14;
      }
    }
  }
  paintGrips();
  sctx.restore();
}

// Hovering a flag attaches two flush move grips to its edge, in its own rail
// (the rail below holds section flags): move this flag alone, or carry every
// later flag and note with it. A padded hover zone spans the flag and both
// grips with no gap so reaching for either button never dismisses them.
const GRIP_W = 22;
let hoverKey = null;   // the flag whose grips show
const gripRects = (r) => {
  const vx1 = scroll.scrollLeft + scroll.clientWidth;
  const flip = r.x1 + 2 * GRIP_W > vx1 && r.x0 - 2 * GRIP_W >= scroll.scrollLeft;
  const base = flip ? r.x0 - 2 * GRIP_W : r.x1;
  return ["move", "ripple"].map((kind, i) => ({
    kind, rect: r, x0: base + i * GRIP_W, x1: base + (i + 1) * GRIP_W, y0: r.y0, y1: r.y1,
  }));
};
const inGrip = (g, x, y) => x >= g.x0 && x <= g.x1 && y >= g.y0 - 2 && y <= g.y1 + 4;
function inGripZone(r, x, y) {
  const gs = gripRects(r);
  const x0 = Math.min(r.x0, gs[0].x0) - 2, x1 = Math.max(r.x1, gs[1].x1) + 4;
  return x >= x0 && x <= x1 && y >= r.y0 - 4 && y <= r.y1 + 6;
}
function gripAt(x, y) {
  const r = hoverKey != null && markerRects.find((rect) => tempoKey(rect.seg) === hoverKey);
  return (r && gripRects(r).find((g) => inGrip(g, x, y))) || null;
}

function paintGrips() {
  const x = S.mouseX, y = S.mouseY;
  const over = !S.drag && x != null && !railsHidden() && railScale() >= 1 && y - scroll.scrollTop <= MARK_H + 6;
  const active = over && hoverKey != null ? markerRects.find((r) => tempoKey(r.seg) === hoverKey) : null;
  // Keep the active flag's grips while the pointer travels across the flag and onto
  // either button, even over an adjacent flag.
  const rect = over ? ((active && inGripZone(active, x, y) ? active : null) || markerAt(x, y)) : null;
  hoverKey = rect ? tempoKey(rect.seg) : null;
  if (!rect) return;
  const gs = gripRects(rect);
  const boxX = gs[0].x0, boxY = rect.y0, boxW = gs[1].x1 - gs[0].x0, boxH = rect.y1 - rect.y0;
  sctx.save();
  sctx.fillStyle = PAINT.chrome;
  sctx.globalAlpha = 0.96;
  sctx.beginPath();
  if (sctx.roundRect) sctx.roundRect(boxX, boxY, boxW, boxH, 3);
  else sctx.rect(boxX, boxY, boxW, boxH);
  sctx.fill();
  for (const g of gs) {
    const hot = inGrip(g, x, y);
    if (hot) {
      sctx.fillStyle = PAINT.marker;
      sctx.globalAlpha = 0.3;
      sctx.fillRect(g.x0 + 1, g.y0 + 1, g.x1 - g.x0 - 2, g.y1 - g.y0 - 2);
    }
    const cx = (g.x0 + g.x1) / 2, cy = (g.y0 + g.y1) / 2;
    sctx.globalAlpha = 1;
    sctx.strokeStyle = hot ? PAINT.text : PAINT.label;
    sctx.lineWidth = 1.3;
    sctx.beginPath();
    if (g.kind === "move") {   // ↔
      sctx.moveTo(cx - 5.5, cy); sctx.lineTo(cx + 5.5, cy);
      sctx.moveTo(cx - 3, cy - 2.5); sctx.lineTo(cx - 5.5, cy); sctx.lineTo(cx - 3, cy + 2.5);
      sctx.moveTo(cx + 3, cy - 2.5); sctx.lineTo(cx + 5.5, cy); sctx.lineTo(cx + 3, cy + 2.5);
    } else {                   // |» : from here on
      sctx.moveTo(cx - 5.5, cy - 3.5); sctx.lineTo(cx - 5.5, cy + 3.5);
      sctx.moveTo(cx - 2, cy - 3); sctx.lineTo(cx + 1, cy); sctx.lineTo(cx - 2, cy + 3);
      sctx.moveTo(cx + 2, cy - 3); sctx.lineTo(cx + 5, cy); sctx.lineTo(cx + 2, cy + 3);
    }
    sctx.stroke();
  }
  sctx.globalAlpha = 0.45;
  sctx.strokeStyle = PAINT.marker;
  sctx.lineWidth = 1;
  sctx.beginPath();
  if (sctx.roundRect) sctx.roundRect(boxX + 0.5, boxY + 0.5, boxW - 1, boxH - 1, 3);
  else sctx.rect(boxX + 0.5, boxY + 0.5, boxW - 1, boxH - 1);
  sctx.moveTo(gs[1].x0 + 0.5, boxY + 3); sctx.lineTo(gs[1].x0 + 0.5, boxY + boxH - 3);
  sctx.stroke();
  sctx.restore();
}

/** Tooltip for a hover grip. */
export function markerTipAt(x, y) {
  const g = gripAt(x, y);
  if (!g) return null;
  if (g.kind === "move") return { title: "Move this flag", body: "Its notes move with it. Later flags stay." };
  const key = keyName(keyOf("mouse.ripple"));
  return { title: "Move this flag and everything after it",
    body: `${g.rect.seg.seg0 ? "On the start flag this moves the whole chart, as the grid line does." : "Later flags and their notes move with it."}${key ? ` Or ${key}+drag the flag.` : ""}` };
}

// A tempo flag's selection key: its time, or "start" for the grid start.
const tempoKey = (seg) => (seg.seg0 ? "start" : (+seg.t).toFixed(4));
// The flags as drawn, for marker selection (marker-clipboard.js).
export const tempoFlags = () => markerRects.map((r) => ({ ...r, kind: "tempo", key: tempoKey(r.seg), t: r.seg.t }));

function markerAt(x, y) {
  if (railsHidden() || railScale() < 1) return null;
  // A later flag is painted over an earlier one it overlaps: the one on top is hit.
  for (let i = markerRects.length - 1; i >= 0; i--) {
    const r = markerRects[i];
    if (x >= r.x0 && x <= r.x1 && y >= r.y0 && y <= r.y1) return r;
  }
  return null;
}

/** Viewport box of the first tempo flag, for the walkthrough's click target. */
export function firstMarkerViewportRect() {
  const marker = markerRects.find((rect) => rect.seg.seg0);
  if (!marker || railsHidden()) return null;
  const box = stage.getBoundingClientRect();
  return {
    left: box.left + marker.x0 - scroll.scrollLeft,
    top: box.top + marker.y0 - scroll.scrollTop,
    width: marker.x1 - marker.x0,
    height: marker.y1 - marker.y0,
  };
}

// Cursor hint for draw()'s hover cascade: over a flag → "grab".
export function markerCursorAt(x, y) {
  if (!S.state || !markerRects.length) return null;
  if (y - scroll.scrollTop <= MARK_H + 6 && (gripAt(x, y) || markerAt(x, y))) return "grab";
  return null;
}

// Everything from a tempo flag up to the next one — notes, hand holds, reference
// boxes and section/phrase/tone markers — as closures that put it at its original
// time plus `delta`. Content past the next flag belongs to that one and stays put.
// Where the start flag may sit: not past the first tempo marker, which the grid would drop
// and whose span the start flag's notes would otherwise ride into.
const clampStart = (t) => {
  const next = Math.min(Infinity, ...(S.state.tempoMap || []).map((m) => +m.t).filter(Number.isFinite));
  return Math.max(projectStart(S.state), Math.min(S.state.duration - 1e-3, next - 1e-3, t));
};

// `ripple`: the span runs to the end, and the later tempo flags ride too.
// `riders.last`: the latest time that rides, so a ripple stops before the song's end.
function spanRiders(seg, ripple = false) {
  const later = gridSegments().filter((s) => s.t > seg.t + 1e-6);
  const t1 = ripple ? Infinity : later[0]?.t ?? Infinity;
  const inSpan = (t) => t >= seg.t - 1e-6 && t < t1 - 1e-6;
  const dur = S.state.duration, clamp = (t) => Math.max(projectStart(S.state), Math.min(dur, t));
  const lanes = editLanes().filter(onLiveTiming), riders = [];   // a layer with its own timing stays
  const sections = sectionsOnLiveTempo().filter(marker => !S.state.stems?.length || marker.sectionType !== 'end');
  const marks = [...sections, ...timedLaneMarkers(lanes), ...lanes.flatMap((l) => l.handHolds || [])];
  riders.last = seg.t;
  for (const m of marks) {
    const t = +m.t;
    if (inSpan(t)) riders.push((d) => { m.t = clamp(t + d); });
  }
  if (ripple) for (const s of later) {
    const t = +s.ref.t;
    if (inSpan(t)) { riders.push((d) => { s.ref.t = clamp(t + d); }); riders.last = Math.max(riders.last, t); }
  }
  for (const lane of lanes) {
    for (const n of lane.notes) {
      const { start, end } = n;
      if (inSpan(start)) { riders.push((d) => { n.start = clamp(start + d); n.end = clamp(end + d); }); riders.last = Math.max(riders.last, end); }
    }
    // Each box with its own notes: one in another flag's span stays with those.
    for (const g of Object.values(lane.refBoxes || {})) {
      const anchors = g?.anchors;
      if (Array.isArray(anchors) && anchors.some(inSpan)) riders.push((d) => { g.anchors = anchors.map((a) => inSpan(a) ? a + d : a); });
    }
  }
  return riders;
}

// Called first from the stage mousedown. Only the flag (top rail) is a handle, so
// clicks below it fall through to the normal playhead/note editing. Drag a flag to
// move it, carrying its span along (see spanRiders) — the start flag drags the grid
// origin (offset); a plain click opens the editor. Set a marker's exact time in that editor instead.
// A ripple drag (its grip, or the mouse.ripple key) carries every later flag and note
// too; on the start flag that is the whole chart, the same move as the grid line (project-position.js).
export function markerMouseDown(e) {
  if (!S.state || e.button !== 0) return false;
  const [x, y] = toCanvas(e.clientX, e.clientY);
  if (y - scroll.scrollTop > MARK_H + 6) return false;    // only the flag rail grabs
  const grip = gripAt(x, y);
  const hit = grip?.rect || markerAt(x, y);
  if (!hit) return false;                                 // empty rail → fall through; dbl-click adds
  e.preventDefault();
  const seg = hit.seg;
  const ripple = grip ? grip.kind === "ripple" : mouseHeld(e, "mouse.ripple");
  const song = ripple && seg.seg0;
  const grabDT = timeAt(x) - seg.t;
  // Without the flag's own span, which moves with it: the flag lands on a line of
  // the tempo before it, so that tempo's last bar stays whole. A ripple takes every later span along.
  const dragGrid = gridSegments().filter(segment => seg.seg0 || (ripple ? segment.t < seg.t - 1e-6 : segment.ref !== seg.ref))
    .map(segment => ({ ...segment }));
  let moved = null;   // the pre-drag snapshot, taken lazily: a click must not pay for one
  let riders = null;  // (delta) => void, one per thing inside this tempo span: it moves with the flag
  // This flag's popover is open: the drag is that session typing into its
  // Position field — live readout, one undo step at close, revert still works.
  const viaPop = !ripple && !markerPop.hidden && editSeg && (seg.seg0 ? editSeg.seg0 : editSeg.ref === seg.ref);
  const onMove = (ev) => {
    const [mx] = toCanvas(ev.clientX, ev.clientY);
    // The start flag defines the grid, so it never snaps to it (that pinned it to its own lines).
    const nt = seg.seg0 ? timeAt(mx) - grabDT : snap(timeAt(mx) - grabDT, dragGrid);
    if (viaPop) {
      moved = true;
      markerTime.value = Math.max(0, nt).toFixed(3);
      applyMarkerTime(Math.max(0, nt)); syncReverts();
      return;
    }
    if (!moved) {
      if (ripple) closeMarkerPop(); else endPopEdit();   // an open session ends before this edit; a ripple may move its flag
      if (song) moved = beginProjectShift();
      else {
        moved = snapshotEdit();   // before the first write, so it captures the original time
        riders = spanRiders(seg, ripple);
      }
    }
    if (song) { moved.move(Math.round((nt - seg.t) * 1000) / 1000); return; }
    if (seg.seg0)   // dragging the start flag moves the grid origin (the offset)
      offsetInput.value = clampStart(nt).toFixed(3);
    else
      seg.ref.t = Math.max(gridOffset() + 1e-3, Math.min(S.state.duration - 1e-3,
        ripple ? seg.t + S.state.duration - riders.last : Infinity, nt));
    const delta = (seg.seg0 ? gridOffset() : seg.ref.t) - seg.t;
    for (const ride of riders) ride(delta);
    sectionMarkersChanged();
    draw();
  };
  const onUp = (ev) => {
    window.removeEventListener("mousemove", onMove);
    window.removeEventListener("mouseup", onUp);
    if (!moved) { if (!grip) openMarkerPop(ev.clientX, ev.clientY, seg); return; }   // a click on the flag edits
    if (viaPop) { refreshTabIfOpen(); return; }   // the popover session commits when it closes
    if (song) { moved.end(); return; }
    // The notes already rode along, so the offset's own change handler (which
    // shifts every note in the song) must not run — just re-baseline it.
    if (seg.seg0) {
      S.appliedOffset = gridOffset();
      if (S.appliedGrid) S.appliedGrid.offset = S.appliedOffset;
    }
    commitStructure(moved); draw(); refreshTabIfOpen(); refreshSaveState();
  };
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
  return true;
}

// Right-click menu entry point: drop a marker at a chosen time and open its editor.
export function addMarkerAtTime(t, clientX, clientY) {
  if (!Number.isFinite(t)) return;
  endPopEdit();   // a popover can be open over the rail; that edit ends here
  const prev = snapshotEdit();
  const m = addMarker(t);
  if (!m) return;   // rejected (duplicate time / past the end) — nothing to undo
  commitStructure(prev);   // the add is its own step; the popover edits are the next
  draw();
  refreshSaveState();
  const seg = gridSegments().find((s) => s.ref === m);
  if (seg) openMarkerPop(clientX, clientY, seg);
}

// Little flags in the minimap headroom so tempo/meter changes show at a glance.
export function drawMinimapMarkers(at, mmctx = minimapCtx) {
  if (!S.state) return;
  for (const seg of gridSegments()) {
    const x = at(seg.t);
    mmctx.fillStyle = seg.seg0 ? PAINT.markerIdle : PAINT.marker;
    mmctx.beginPath();
    mmctx.moveTo(x, 1); mmctx.lineTo(x + 5, 1); mmctx.lineTo(x, MM_HEAD - 2); mmctx.closePath();
    mmctx.fill();
  }
}

// `only` ("bpm", "ts" or "subdiv"): the top bar asks for one field of the marker.
export function openMarkerPop(clientX, clientY, seg, timing = S.state.liveTiming || SONG, only = "") {
  if (only) markerPop.dataset.only = only; else delete markerPop.dataset.only;
  endPopEdit();   // opening a popover starts a session, so close whichever was open
  editTiming = timing;
  editSeg = seg;
  S.taps = [];
  document.getElementById("tapInfo").hidden = true;
  markerPopTitle.textContent = seg.seg0 ? "Tempo (start)" : "Tempo marker";
  markerBpm.value = String(seg.bpm);   // exact: applyPop reads it back
  markerTsNum.value = seg.tsNum;
  markerTsDen.value = seg.tsDen;
  setSubdivControls(markerSubdiv, markerSubdivCustom, markerSubdivCustomWrap, seg.subdiv || 1);
  markerTime.value = String(+seg.t.toFixed(3));   // exact seconds, not a rounded m:ss
  markerDeleteBtn.hidden = !!seg.seg0;   // the anchor can't be deleted (it's the base grid)
  markerPop.hidden = false;
  syncReverts();
  placeFloating(markerPop, clientX, clientY);
}

// Each field offers to go back to what it held when the popover opened. editSeg is
// that snapshot: edits land on editSeg.ref (or the grid inputs), never on editSeg.
const revertBtns = () => markerPop.querySelectorAll(".field-revert");
const popValues = {
  bpm: () => parseFloat(markerBpm.value),
  ts: () => `${parseInt(markerTsNum.value, 10)}/${parseInt(markerTsDen.value, 10)}`,
  subdiv: () => subdivValue(markerSubdiv, markerSubdivCustom),
  time: () => +(+markerTime.value).toFixed(3),
};
const origValues = (seg) => ({ bpm: seg.bpm, ts: `${seg.tsNum}/${seg.tsDen}`, subdiv: seg.subdiv || 1, time: +seg.t.toFixed(3) });
const origLabel = (seg, k) => ({ bpm: `${seg.bpm} BPM`, ts: `${seg.tsNum}/${seg.tsDen}`,
  subdiv: gridDivLabelFor(seg.subdiv || 1), time: `${+seg.t.toFixed(3)} s` })[k];

function syncReverts() {
  if (!editSeg) return;
  const orig = origValues(editSeg);
  for (const b of revertBtns()) {
    const k = b.dataset.revert;
    b.hidden = popValues[k]() === orig[k];
    b.title = `Revert to ${origLabel(editSeg, k)}`;
  }
}

function revertField(k) {
  if (!editSeg) return;
  const seg = editSeg;
  if (k === "bpm") markerBpm.value = String(seg.bpm);
  if (k === "ts") { markerTsNum.value = seg.tsNum; markerTsDen.value = seg.tsDen; }
  if (k === "subdiv") setSubdivControls(markerSubdiv, markerSubdivCustom, markerSubdivCustomWrap, seg.subdiv || 1);
  if (k === "time") { markerTime.value = String(+seg.t.toFixed(3)); applyMarkerTime(seg.t); }
  else applyPop();
  syncReverts();
}

/** Reopen the first marker when the walkthrough pages back to its settings. */
export function openFirstMarkerPop() {
  const seg = gridSegments()[0];
  if (!seg) return;
  const rect = firstMarkerViewportRect();
  const box = stage.getBoundingClientRect();
  openMarkerPop(rect?.left ?? box.left + 16, rect ? rect.top + rect.height : box.top + MARK_H, seg);
}

export function closeMarkerPop() {
  markerPop.hidden = true;
  editSeg = null;
  endPopEdit();
}

function applyPop() {
  if (!editSeg) return;
  const bpm = parseFloat(markerBpm.value) || editSeg.bpm;
  const tsNum = parseInt(markerTsNum.value, 10) || editSeg.tsNum;
  const tsDen = parseInt(markerTsDen.value, 10) || editSeg.tsDen;
  const subdiv = subdivValue(markerSubdiv, markerSubdivCustom) || editSeg.subdiv || 1;
  beginPopEdit();
  if (editSeg.seg0) {
    // The anchor is the hidden base marker. Updating it moves the grid, not
    // authored audio notes; offset changes are handled separately by marker time.
    bpmInput.value = bpm; tsNumInput.value = tsNum; tsDenInput.value = String(tsDen);
    setSubdiv(subdiv);
    S.appliedGrid = currentGridState();
    draw();
  } else {
    editSeg.ref.bpm = bpm; editSeg.ref.tsNum = tsNum; editSeg.ref.tsDen = tsDen; editSeg.ref.subdiv = subdiv;
    draw();
  }
  refreshSaveState();
}

// Set a marker's exact time from the popover — the same move as dragging its flag:
// what sits in its span rides along (spanRiders), live while typing. Every value
// is measured from where the session began, so "1" on the way to "1.5" is harmless.
// `exact`: the time itself when the field only shows it rounded (a drag, a revert).
function applyMarkerTime(exact) {
  if (!editSeg) return;
  const t = Number.isFinite(exact) ? exact : parseFloat(markerTime.value);
  if (!Number.isFinite(t)) return;
  beginPopEdit();
  if (!popRiders) popRiders = spanRiders(editSeg);
  if (editSeg.seg0) {
    offsetInput.value = clampStart(t).toFixed(3);
    // The notes ride here, so the offset's own change handler (which shifts every
    // note in the song) must see nothing left to do.
    S.appliedOffset = gridOffset();
    if (S.appliedGrid) S.appliedGrid.offset = S.appliedOffset;
  } else {
    editSeg.ref.t = Math.max(gridOffset() + 1e-3, Math.min(S.state.duration - 1e-3, t));
  }
  const delta = (editSeg.seg0 ? gridOffset() : editSeg.ref.t) - editSeg.t;
  for (const ride of popRiders) ride(delta);
  sectionMarkersChanged();
  draw();
  refreshSaveState();
}

// DAW-style scrub: press on a number field and drag sideways to change it —
// 10 ms per pixel, 1 ms with Shift. A press without a drag still focuses it for typing,
// and once focused a drag selects text instead.
export function scrubField(input, apply, { step = 0.01, min = 0, max = Infinity, decimals = 3, done = null } = {}) {
  input.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || document.activeElement === input) return;
    const x0 = e.clientX, v0 = parseFloat(input.value) || 0;
    let scrubbing = false;
    const onMove = (ev) => {
      if (!scrubbing) {
        if (Math.abs(ev.clientX - x0) < 3) return;
        scrubbing = true;
        input.blur();
        document.body.classList.add("scrubbing");
      }
      const v = Math.max(min, Math.min(max, v0 + (ev.clientX - x0) * step * (ev.shiftKey ? 0.1 : 1)));
      input.value = v.toFixed(decimals);
      apply();
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      document.body.classList.remove("scrubbing");
      if (scrubbing) done?.();
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  });
}

export function init_markers() {
  [markerBpm, markerTsNum, markerTsDen].forEach((el) => el.addEventListener("input", inEditTiming(applyPop)));
  markerSubdiv.addEventListener("change", inEditTiming(() => { syncSubdivControls(markerSubdiv, markerSubdivCustom, markerSubdivCustomWrap); applyPop(); }));
  markerSubdivCustom.addEventListener("input", inEditTiming(applyPop));
  markerTime.addEventListener("input", inEditTiming(() => applyMarkerTime()));
  scrubField(markerTime, inEditTiming(() => { applyMarkerTime(); syncReverts(); }));
  scrubField(markerBpm, inEditTiming(() => { applyPop(); syncReverts(); }),
    { step: 0.1, min: 20, max: 320, decimals: 2 });
  markerPop.addEventListener("input", syncReverts);
  markerPop.addEventListener("change", syncReverts);
  for (const b of revertBtns()) b.addEventListener("click", inEditTiming((e) => { e.preventDefault(); revertField(b.dataset.revert); }));
  markerCopyBtn.addEventListener("click", inEditTiming(() => {
    if (!editSeg) return;
    const live = editSeg.seg0 ? { ...currentGridState(), t: gridOffset() } : editSeg.ref;
    if (!live) return;
    copyMarkerItem({ kind: "tempo", t: +live.t, bpm: +live.bpm, tsNum: +live.tsNum, tsDen: +live.tsDen, subdiv: live.subdiv || 1 });
    closeMarkerPop();
  }));
  markerDeleteBtn.addEventListener("click", inEditTiming(() => { if (editSeg && editSeg.ref) { beginPopEdit(); removeMarker(editSeg.ref); closeMarkerPop(); draw(); refreshSaveState(); } }));
  markerPopClose.addEventListener("click", closeMarkerPop);
  // Undo replaced S.state.tempoMap, so editSeg.ref points at an object no longer
  // in it. Drop the session without committing and shut the popover.
  window.addEventListener(STATE_RESTORED, () => { popSnapshot = popRiders = null; closeMarkerPop(); });
  // Marker editors stay open until their close button is pressed.
}
