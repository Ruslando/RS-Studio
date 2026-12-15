import { heldKeys, mouseHeld } from "./keymap.js";
import { laneShown } from "./lane-state.js";
import { paintSplitPane } from "./split-view.js";
import { warningMarks } from './diagnostic-marks.js';
import { issueInstanceKey } from './issue-identity.js';
import { rowsFor } from './rocksmith-check.js';
import { issueIgnored, showIgnored, issueIgnoreActions } from './issue-state.js';
import { paintIntensity } from './spectrogram-intensity.js';
import { paintBarNumber, paintNoteRow } from './timeline-paint.js';
import { createOverview } from './overview.js';
import { ISSUE_TEXT } from "./note-issues.js";
import { scheduleTooltipHide, showTooltip } from "./tooltip.js";
import { rocksmithShapeProblems } from "./rocksmith-check.js";
import { paintRibbon } from "./note-style.js";
import { paintMarkerFlag, paintNoteBar, paintNoteGlow, paintNoteSelection, noteSelectionFill } from "./canvas-components.js";
import { renderArtifacts } from "./artifacts.js";
import { beginNoteMotionFrame, beginNotePlaybackFrame, noteMotion, noteMotionGhosts, notePlaybackGlow } from "./note-motion.js";
// Canvas rendering: the main spectrogram + notes draw loop, the overview minimap
// (whole-song strip with a viewport window), and the hover highlight / cursor line.

import { bendPeak } from "./bend.js";
import { BEND_HANDLE_R, RULER_W, STAGE_ANCHORED, STAGE_HEIGHT_MIN, TEMPO_MARKER_HEIGHT, stageMono, stageUi } from "./constants.js";
import { pitchCurve } from "./whammy.js";
import { curveHandles, effectStartHandles, collectStacks, stackedBendPoints, drawDetectRegion, drawGrid, drawNoteFx, drawRuler, drawStackBadges, overlapSpans, tiedTargets, exportTails, laneSlides, legatoTargets, noteRibbon, slideFretsHandle, regionEdgeAt, vibratoWaveSpan } from "./note-render.js";
import { editorEl, minimap, overviewRuler, ruler, rulerRight, scroll, sctx, stage, viewer } from "./dom.js";
import { draw, drawNow, setPainter } from "./repaint.js";
import { hideNoteMenu } from "./editor-menu.js";
import { drawFretboard, fretboardEditTargets } from "./fretboard.js";
import { drawMarkers, markerCursorAt, markerTipAt } from "./markers.js";
import { commentCursorAt, drawComments } from "./comments.js";
import { syncProjectStartHandle } from "./project-position.js";
import { syncAudioStartHandle } from "./audio-move.js";
import { markerRails, railBand, railScale, railsBottom } from "./marker-rails.js";
import { contentH, layout, pitchAt, pitchAtExact, stageRoom, timeAt, xOf, yOf } from "./geometry.js";
import { edgeOf } from "./interaction.js";
import { hoveredStageNote, localXY, pickNote, pickNoteEdge } from "./stage-hit-test.js";
import { activeLane, canEditLane, laneOf } from "./lanes.js";
import { auditionNote, playbackTime, transportPlaying } from "./playback.js";
import { syncPlayBar } from "./play-bar.js";
import { drawReferences, refBadgeAt, refBoxEdgeAt, refEdgeCursor, refLockAt } from "./references.js";
import { motifName } from "./motifs.js";
import { laneGroups } from "./artifact-names.js";
import { shapeGroups, shapeLabel, shapeLabelAt } from "./shapes.js";
import { laneChords } from "./chord-names.js";
import { drawEffectTags } from "./effect-tag-paint.js";
import { chordNameRanges, layoutChordName } from './chord-name-ranges.js';
import { beginZoneLabels, paintZoneFrame, paintZoneLabel, reserveZoneLabels, zoneFrameEdge, zoneLabelAt, ZONE_PADDING } from './zone-frame.js';
import { PAINT, WASH, halo, veil, wash } from "./stage-paint.js";
import { S } from "./store.js";
import { laneFretCount, laneFretTuning } from "./lane-tuning.js";
import { drawRepeats, renderRepeatNavigator } from "./repeats.js";
import { cancelHoverPreview, drawHeatThresholdOverlay, drawMatches, drawTracePath, drawTraceRange, matchAt, scheduleHoverMatchPreview, setPlaybackCursor } from "./tracing.js";
import { dpr, grayHex, hexA } from "./util.js";
import { moveViewportTo, followViewportTo } from "./viewport-motion.js";
import { addedArrangementNotes, omittedArrangementNotes, outOfFretboardRange } from "./voicing-core.js";
import { displayGridStep, gridAt, gridSegments, segBarSec, segBeatSec } from "./grid-read.js";
import { resolveNoteAppearance, spectrogramLabel, spectrogramLabelOptions } from "./spectrogram-labels.js";
import { audioEnd, imageX, shownStem, stemOffset } from "./audio-offset.js";

const omittedArrangementCache = new WeakMap();
const FLAT = [[0, 0], [1, 0]];   // a curve that stays on the note's row

const BEND_STACK_TIP = { title: ISSUE_TEXT.bendStack[0], body: ISSUE_TEXT.bendStack[1], tone: "warning" };

// A legacy `arrangement` both drops notes and adds them. Cross out what it drops,
// ghost what it adds — showing only the crosses made every swap read as a
// deletion. Applying now rewrites the notes instead, so nothing new lands here.
function arrangementMarksForLane(lane) {
  const cached = omittedArrangementCache.get(lane);
  if (cached?.revision === S.voicingRevision && cached.notes === lane.notes) return cached.marks;
  const arranged = lane.notes.some((note) => note.arrangement);
  const marks = {
    omitted: arranged ? omittedArrangementNotes(lane.notes) : new Set(),
    added: arranged ? addedArrangementNotes(lane.notes) : [],
  };
  omittedArrangementCache.set(lane, {
    revision: S.voicingRevision,
    notes: lane.notes,
    marks,
  });
  return marks;
}

// Draw after every note bar so an overlapping retained duplicate cannot cover
// the mark. The dark wash plus crossed diagonals remains legible on every lane
// color and makes it clear the annotation still exists but is not performed.
function drawOmittedNoteCrosses(items) {
  sctx.save();
  sctx.lineCap = "round";
  for (const { x, y, w, h, alpha } of items) {
    sctx.globalAlpha = alpha;
    sctx.fillStyle = veil(PAINT.ground);
    sctx.fillRect(x, y, w, h);
    // A line through the middle of the note, a little past both ends.
    const line = () => { sctx.beginPath(); sctx.moveTo(x - 3, y + h / 2); sctx.lineTo(x + w + 3, y + h / 2); sctx.stroke(); };
    sctx.lineWidth = 4; sctx.strokeStyle = halo(); line();
    sctx.lineWidth = 2; sctx.strokeStyle = PAINT.error; line();
  }
  sctx.restore();
}

// A hatched warning overlay, deliberately unlike the dark crossed-out wash that
// marks a note the arrangement drops on purpose: this one is not a choice, and
// it loses a note on export (note-issues.js).
function drawOutOfRangeNotes(items) {
  sctx.save();
  for (const { x, y, w, h, alpha } of items) {
    sctx.globalAlpha = alpha;
    sctx.save();
    sctx.beginPath(); sctx.rect(x, y, w, h); sctx.clip();
    sctx.fillStyle = hexA(PAINT.warn, 0.22);
    sctx.fillRect(x, y, w, h);
    sctx.lineWidth = 1.5; sctx.strokeStyle = hexA(PAINT.warn, 0.85);
    sctx.beginPath();
    for (let o = -h; o < w; o += 5) { sctx.moveTo(x + o, y + h); sctx.lineTo(x + o + h, y); }
    sctx.stroke();
    sctx.restore();
    sctx.lineWidth = 1.5; sctx.strokeStyle = PAINT.warn;
    sctx.strokeRect(x + 0.75, y + 0.75, w - 1.5, h - 1.5);
  }
  sctx.restore();
}

// Pitches with no backing note object: the ones a legacy `arrangement` plays.
// Dashed "ghost" bars, so a shape that trades one note for another reads as a
// trade rather than a deletion.
function drawGhostNotes(added) {
  if (!added?.length) return;
  const rowH = S.state.rowH;
  sctx.save();
  sctx.lineCap = "round";
  sctx.font = stageMono(STAGE_ANCHORED); sctx.textAlign = "left"; sctx.textBaseline = "middle";
  const labels = resolveNoteAppearance(spectrogramLabelOptions());
  for (const { pitch, start, end, alpha, pos, capo } of added) {
    sctx.globalAlpha = alpha ?? 1;
    const x = xOf(start), w = Math.max(2, xOf(end) - x), y = yOf(pitch);
    sctx.fillStyle = hexA(PAINT.ok, 0.28);
    sctx.fillRect(x, y, w, rowH);
    sctx.setLineDash([4, 3]);
    sctx.lineWidth = 2; sctx.strokeStyle = PAINT.ok;
    sctx.strokeRect(x + 1, y + 1, w - 2, rowH - 2);
    sctx.setLineDash([]);
    const text = spectrogramLabel({ pitch }, pos, labels.mode, [], labels.fromNut ? capo || 0 : 0);
    const label = text ? "+" + text : "";
    const tw = sctx.measureText(label).width;
    if (label && w >= tw + 6) {
      const ly = y + rowH / 2;
      sctx.lineWidth = 2.5; sctx.strokeStyle = halo();
      sctx.strokeText(label, x + 3, ly);
      sctx.lineWidth = 1; sctx.fillStyle = PAINT.ok;
      sctx.fillText(label, x + 3, ly);
    }
  }
  sctx.restore();
}

// Center-line of a bent note's audible pitch: a run through the curve's control
// points, eased between them so the bar reads as a bend rather than a staircase.
// Stroked with lineWidth = rowH this renders the note bar itself bending.
function traceBendPath(x, w, ym, pts, rowH) {
  const px = (t) => x + w * t, py = (v) => ym - v * rowH;
  sctx.moveTo(px(pts[0][0]), py(pts[0][1]));
  for (let i = 1; i < pts.length; i++) {
    const [t0, v0] = pts[i - 1], [t1, v1] = pts[i];
    if (v0 === v1) { sctx.lineTo(px(t1), py(v1)); continue; }
    const xm = (px(t0) + px(t1)) / 2;
    sctx.bezierCurveTo(xm, py(v0), xm, py(v1), px(t1), py(v1));
  }
}

// Screen positions of a note's bend control points, in world px. Shared with
// interaction.js, which hit-tests these to drag / add / remove them.
// Every curve shows its points, so a bend can be reshaped without selecting it
// first; the selection's slide and vibrato handles too.
function drawBendHandles(vx0, vx1) {
  const curved = S.state.lanes.filter(laneShown).flatMap((lane) => lane.notes.filter((n) =>
    (n.bend || n.whammy) && !S.selection.has(n) && xOf(n.end) >= vx0 && xOf(n.start) <= vx1));
  for (const n of [...curved, ...S.selection]) {
    // Where a slide leaves or vibrato sets in only moves in time: a stem from
    // the note to an upright grip beside it (note-render.js).
    for (const slide of effectStartHandles(n, laneOf(n))) {
      sctx.save();
      sctx.beginPath(); sctx.moveTo(slide.x, slide.bar); sctx.lineTo(slide.x, slide.y);
      sctx.lineWidth = 3; sctx.strokeStyle = halo(); sctx.stroke();
      sctx.lineWidth = 1.5; sctx.strokeStyle = PAINT.accent; sctx.stroke();
      sctx.lineWidth = 1.5; sctx.strokeStyle = halo(); sctx.fillStyle = PAINT.accent;
      sctx.beginPath(); sctx.roundRect(slide.x - 4, slide.y - 7, 8, 14, 4);
      sctx.fill(); sctx.stroke();
      sctx.restore();
    }
    // How far a slide into or out of the note reaches: a dot at its far end.
    const far = slideFretsHandle(n, laneOf(n));
    if (far) {
      sctx.save();
      sctx.lineWidth = 1.5; sctx.strokeStyle = halo(); sctx.fillStyle = PAINT.accent;
      sctx.beginPath(); sctx.arc(far.x, far.y, BEND_HANDLE_R, 0, Math.PI * 2);
      sctx.fill(); sctx.stroke();
      sctx.restore();
    }
    const handles = curveHandles(n), lane = laneOf(n);
    if (!handles.length) continue;
    sctx.save();
    if (!lane?.active || lane.locked) sctx.globalAlpha = 0.5;   // faded with its layer's notes
    sctx.lineWidth = 1.5; sctx.strokeStyle = halo(); sctx.fillStyle = PAINT.accent;
    // A bend's points are round, a whammy's square: on a note with both, which is which.
    for (const h of handles) {
      sctx.beginPath();
      if (h.kind === "whammy") sctx.rect(h.x - BEND_HANDLE_R, h.y - BEND_HANDLE_R, 2 * BEND_HANDLE_R, 2 * BEND_HANDLE_R);
      else sctx.arc(h.x, h.y, BEND_HANDLE_R, 0, Math.PI * 2);
      sctx.fill(); sctx.stroke();
    }
    // The value at every point, in semitones, above it: 0, +0.5, +1, +2 ...
    if (S.state.rowH >= 7) {
      sctx.font = stageMono(STAGE_ANCHORED, 600); sctx.textAlign = "center"; sctx.textBaseline = "middle";
      sctx.lineJoin = "round"; sctx.lineWidth = 3; sctx.strokeStyle = halo(); sctx.fillStyle = PAINT.text;
      for (const h of handles) {
        if (h.kind === "whammy") continue;
        const text = h.semi === 0 ? "0" : `${h.semi > 0 ? "+" : "−"}${+Math.abs(h.semi).toFixed(2)}`;
        sctx.strokeText(text, h.x, h.y - 11); sctx.fillText(text, h.x, h.y - 11);
      }
    }
    sctx.restore();
  }
}

// Outline the marked notes themselves. Unmarked notes between motif members
// must not look as though they belong to the motif's bounding rectangle.
function drawMotifs(vx0, vx1) {
  S.motifLabels = [];
  const active = activeLane();
  for (const lane of S.state.lanes) {
    if (!laneShown(lane)) continue;
    // Measure each group ONCE, then sort on the measurement. This used to sort
    // with `Math.min(...a.map(n => n.start))` in the comparator — a map and a
    // spread per comparison, so O(n log n) allocations every frame, on a path
    // that runs on every mousemove over the stage. Two of the four bounds were
    // then recomputed a third time inside the loop body.
    const instances = [...laneGroups(lane, "motif")].flatMap(([ref, list]) => {
      const title = motifName(ref, list);
      return list.map(instance => ({ ...instance, title }));
    });
    const groups = instances.map(({ id, notes, title }) => {
      let t0 = Infinity, t1 = -Infinity, pLo = Infinity, pHi = -Infinity;
      for (const n of notes) {
        if (n.start < t0) t0 = n.start;
        if (n.end > t1) t1 = n.end;
        if (n.pitch < pLo) pLo = n.pitch;
        if (n.pitch > pHi) pHi = n.pitch;
      }
      return { id, title, t0, t1, pLo, pHi };
    }).sort((a, b) => a.t0 - b.t0);
    groups.forEach(({ id, title, t0, t1, pLo, pHi }) => {
      const x0 = xOf(t0) - ZONE_PADDING;
      const x1 = xOf(t1) + ZONE_PADDING;
      if (x0 > vx1 || x1 < vx0) return;
      // yOf grows downward, so the highest pitch gives the smallest y.
      const y0 = yOf(pHi) - ZONE_PADDING;
      const y1 = yOf(pLo) + S.state.rowH + ZONE_PADDING;
      const hovered = !!zoneFrameEdge({ x: x0, y: y0, width: x1 - x0, height: y1 - y0 }, S.mouseX, S.mouseY);
      sctx.save();
      sctx.globalAlpha = hovered ? 1 : lane === active ? 0.95 : 0.55;
      paintZoneFrame(sctx, { x: x0, y: y0, width: x1 - x0, height: y1 - y0, color: PAINT.motif, emphasized: hovered });
      const label = paintZoneLabel(sctx, { title, x0, x1, y0, left: vx0, right: vx1,
        top: scroll.scrollTop + railsBottom() + 2, color: PAINT.motif, halo: halo() });
      if (label) S.motifLabels.push({ lane, id, ...label });
      sctx.restore();
    });
  }
}

// Rocksmith grip zones use the shared frame, with their type above the chord.
// A shape the export has
// a problem with (rocksmith-check.js) is framed in the warning colour, and its
// label says when it goes out as plain notes; the problem itself is listed under
// Warnings. The labels are kept for clicks: select the shape, double-click renames.
function drawShapes(vx0, vx1) {
  S.shapeLabels = [];
  const active = activeLane();
  for (const lane of S.state.lanes) {
    if (!laneShown(lane)) continue;
    const problems = rocksmithShapeProblems(lane);
    for (const [id, notes] of shapeGroups(lane.notes)) {
      const problem = problems.get(id);
      const color = problem ? PAINT.warn : notes[0].shapeKind === 'arpeggio' ? PAINT.arpeggio : PAINT.shape;
      let t0 = Infinity, t1 = -Infinity, pLo = Infinity, pHi = -Infinity;
      for (const n of notes) {
        t0 = Math.min(t0, n.start); t1 = Math.max(t1, n.end);
        pLo = Math.min(pLo, n.pitch); pHi = Math.max(pHi, n.pitch);
      }
      const x0 = xOf(t0) - ZONE_PADDING, x1 = xOf(t1) + ZONE_PADDING;
      if (x0 > vx1 || x1 < vx0) continue;
      const y0 = yOf(pHi) - ZONE_PADDING, y1 = yOf(pLo) + S.state.rowH + ZONE_PADDING;
      const hovered = !!zoneFrameEdge({ x: x0, y: y0, width: x1 - x0, height: y1 - y0 }, S.mouseX, S.mouseY);
      sctx.save();
      sctx.globalAlpha = hovered ? 1 : lane === active ? 0.95 : 0.55;
      paintZoneFrame(sctx, { x: x0, y: y0, width: x1 - x0, height: y1 - y0, color, emphasized: hovered });
      const title = shapeLabel(notes) + (problem?.plain ? " · exported as plain notes" : problem ? " · check hand" : "");
      const label = paintZoneLabel(sctx, { title, x0, x1, y0, left: vx0, right: vx1,
        top: scroll.scrollTop + railsBottom() + 2, color, halo: halo() });
      if (label) S.shapeLabels.push({ lane, id, ...label });
      sctx.restore();
    }
  }
}

// Consecutive repetitions share a name and a time bracket. Text stays inside
// its visible range, including when its beginning is outside the viewport.
const CHORD_NAME_PX = 11;
function drawChordNames(vx0, vx1) {
  S.chordLabels = [];
  const active = activeLane();
  const taken = [
    ...warningMarks.map((m) => ({ x: m.x0, y: m.y0, w: m.x1 - m.x0, h: m.y1 - m.y0 })),
  ];
  beginZoneLabels(sctx, taken);
  sctx.save();
  sctx.font = stageUi(CHORD_NAME_PX, 600); sctx.textAlign = "left"; sctx.textBaseline = "bottom";
  sctx.lineJoin = "round";
  for (const lane of S.state.lanes) {
    if (!laneShown(lane) || !lane.notes?.length) continue;
    const chords = laneChords(lane);
    for (const chord of chordNameRanges(chords, lane.notes, time => segBeatSec(gridAt(time)) / 2)) {
      const start = xOf(chord.t0), end = xOf(chord.t1);
      if (start > vx1) break;
      if (end < vx0) continue;
      const left = Math.max(start, vx0), rangeRight = Math.min(end, vx1);
      if (rangeRight <= left) continue;
      // A lone chord name may use the quiet timeline until the next attack.
      // Its frame (for repeated chords) remains tied to its musical range.
      const next = chords.find(candidate => candidate.t0 > chord.t0 + 1e-6);
      const right = chord.chords.length === 1
        ? Math.max(rangeRight, Math.min(next ? xOf(next.t0) - 3 : vx1, vx1))
        : rangeRight;
      const placement = layoutChordName(chord, {
        left, right, y: yOf(Math.max(...chord.notes.map(note => note.pitch))) - 5,
        top: scroll.scrollTop + railsBottom() + 2, rangeRight,
      }, text => sctx.measureText(text).width, taken);
      if (!placement) continue;
      const { name, labelBox, rangeBox, bracketY, x, y } = placement;
      sctx.globalAlpha = lane === active ? 1 : 0.55;
      if (rangeBox) {
        sctx.strokeStyle = lane.color; sctx.lineWidth = 1;
        sctx.beginPath();
        sctx.moveTo(left, bracketY); sctx.lineTo(rangeRight, bracketY);
        if (start >= vx0) { sctx.moveTo(start, bracketY); sctx.lineTo(start, bracketY + 3); }
        if (end <= vx1) { sctx.moveTo(rangeRight, bracketY); sctx.lineTo(rangeRight, bracketY + 3); }
        sctx.stroke();
      }
      if (name) {
        // A chip, like the effect tags: the name in the text colour, the layer's colour on its border.
        const width = sctx.measureText(name).width, top = y - CHORD_NAME_PX - 1;
        sctx.beginPath(); sctx.roundRect(x - 3.5, top, width + 7, CHORD_NAME_PX + 3, 3);
        sctx.fillStyle = hexA(PAINT.chrome, 0.88); sctx.fill();
        sctx.beginPath(); sctx.roundRect(x - 3, top + .5, width + 6, CHORD_NAME_PX + 2, 3);
        sctx.lineWidth = 1; sctx.strokeStyle = hexA(lane.color, 0.8); sctx.stroke();
        sctx.fillStyle = PAINT.text; sctx.fillText(name, x, y);
      }
      S.chordLabels.push({ lane, chord, rangeBox, ...(labelBox || rangeBox) });
      if (labelBox) taken.push(labelBox);
      if (rangeBox) taken.push(rangeBox);
      reserveZoneLabels(sctx, [labelBox, rangeBox]);
    }
  }
  sctx.restore();
}

// A reference or motif being dragged in from the artifact pane: its notes as
// ghosts where the drop would put them, framed as it will be (solid or dashed).
function drawDropPreview() {
  const preview = S.dropPreview;
  if (!preview || preview.marker) return;
  const h = S.state.rowH;
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  sctx.save();
  for (const n of preview.notes) {
    const x = xOf(n.start), w = Math.max(1, xOf(n.end) - x), y = yOf(n.pitch);
    sctx.globalAlpha = preview.blocked ? 0.4 : 1;
    sctx.fillStyle = hexA(preview.color, WASH * 3); sctx.fillRect(x, y, w, h);
    sctx.strokeStyle = preview.color; sctx.lineWidth = 1; sctx.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
    x0 = Math.min(x0, x); x1 = Math.max(x1, x + w); y0 = Math.min(y0, y); y1 = Math.max(y1, y + h);
  }
  if (preview.box) {   // a reference: its own box shape, as the stage will draw it
    x0 = xOf(preview.box.t0); x1 = xOf(preview.box.t1); y0 = yOf(preview.box.pHi); y1 = yOf(preview.box.pLo) + h;
  }
  const mark = { motif: PAINT.motif, arpeggio: PAINT.arpeggio, handshape: PAINT.shape }[preview.kind], pad = mark ? 4 : 0;
  // Over another reference the drop is refused, and the frame says so.
  sctx.strokeStyle = preview.blocked ? PAINT.error : mark || PAINT.ref; sctx.lineWidth = 2;
  sctx.globalAlpha = 1;
  if (preview.kind === "motif") sctx.setLineDash([6, 4]);
  sctx.strokeRect(x0 - pad, y0 - pad, x1 - x0 + 2 * pad, y1 - y0 + 2 * pad);
  sctx.restore();
}

// A marker flag or comment being dragged in from the artifact pane: a dashed
// flag where it would land, plus a vertical hairline for time flags.
function drawMarkerDropPreview() {
  const preview = S.dropPreview;
  if (!preview?.marker) return;
  const x = xOf(preview.t);
  const color = preview.blocked
    ? PAINT.error
    : { tempo: PAINT.marker, section: PAINT.section, phrase: PAINT.phrase, tone: PAINT.tone, comment: PAINT.comment }[preview.kind] || PAINT.marker;
  const MAX_W = 220;
  sctx.save();
  sctx.font = stageUi(11, 600);
  sctx.textBaseline = "middle";
  let label = preview.label || "";
  const fits = (s) => sctx.measureText(s).width + 18 <= MAX_W;
  if (!fits(label)) { while (label && !fits(label + "…")) label = label.slice(0, -1); label += "…"; }
  const w = Math.max(24, Math.ceil(sctx.measureText(label).width) + 18);
  let y, h;
  if (preview.kind === "comment") {
    h = 20;
    y = yOf(preview.pitch) + S.state.rowH / 2 - h / 2;
  } else if (preview.kind === "tempo") {
    y = scroll.scrollTop + 2;
    h = TEMPO_MARKER_HEIGHT - 4;
  } else {
    const band = railBand(preview.kind);
    if (band.h > 0) {
      y = scroll.scrollTop + band.y + 2;
      h = band.h - 4;
    } else {
      y = scroll.scrollTop + (railScale() > 0 ? railsBottom() : 0) + 2;
      h = 20;
    }
  }
  if (preview.kind !== "comment") {
    sctx.save();
    sctx.strokeStyle = hexA(color, 0.55);
    sctx.lineWidth = 1;
    sctx.setLineDash([4, 3]);
    sctx.beginPath();
    sctx.moveTo(x + 0.5, y + h);
    sctx.lineTo(x + 0.5, scroll.scrollTop + S.stageHeight);
    sctx.stroke();
    sctx.restore();
  }
  sctx.globalAlpha = preview.blocked ? 0.55 : 0.92;
  paintMarkerFlag(sctx, { x0: x, y0: y, x1: x + w, y1: y + h }, color, { dashed: true });
  sctx.fillStyle = PAINT.text;
  sctx.fillText(label, x + 9, y + h / 2);
  sctx.restore();
}

// Bar numbers along the bottom of the view, on the thick bar lines of the tempo
// grid (note-render.js drawGrid): each tempo marker starts a new bar, as there.
// Counted up from the grid's start; the lead-in before it has none. A bar line
// the zoomed-out grid does not draw, or one too close to the last label, gets none.
function drawBarNumbers(vx0, vx1) {
  const segs = gridSegments(), dur = S.state.duration;
  const y = scroll.scrollTop + S.stageHeight - 3;
  let bar = 0, freeFrom = -Infinity;
  for (let si = 0; si < segs.length; si++) {
    const seg = segs[si], len = segBarSec(seg), step = displayGridStep(seg);
    if (!(len > 0)) continue;
    const segEnd = si + 1 < segs.length ? segs[si + 1].t : dur + 1e-6;
    for (let k = 0; seg.t + k * len < segEnd - 1e-6 && seg.t + k * len <= dur + 1e-6; k++) {
      bar++;
      const t = seg.t + k * len, x = xOf(t);
      if (x > vx1) return;
      const cells = (t - seg.t) / step;
      if (x < vx0 - 40 || x < freeFrom || !(step > 0) || Math.abs(cells - Math.round(cells)) > 1e-6) continue;
      freeFrom = paintBarNumber(sctx, x, y, String(bar));
    }
  }
}

function paintStageBackground(vx0, vx1, vy0) {
  if (S.spectImg) {
    // Draw only the visible time-slice of the spectrogram, not the whole image.
    const iw = S.spectImg.width;
    // The shown layer may start later or end earlier than the song (audio-offset.js).
    const stem = shownStem(S.state);
    const t0 = Math.max(timeAt(vx0), stemOffset(stem)), t1 = Math.min(audioEnd(stem, S.state), timeAt(vx1));
    if (t1 > t0) {
      const sx = imageX(t0, iw, S.state);
      paintIntensity(sctx, S.spectImg,
        sx, 0, imageX(t1, iw, S.state) - sx, S.spectImg.height,
        xOf(t0), 0, (t1 - t0) * S.pxPerSec, contentH(), ...(S.state.viewIntensity || [0, 100]));
    }
  }
  drawLeadSilence(vy0);
  drawRuler();   // depends on rowH + vertical scroll, so repaint alongside the stage
  drawHeatThresholdOverlay();

  sctx.strokeStyle = PAINT.gridSub;
  for (let p = S.state.spec.midi_low; p <= S.state.spec.midi_high; p++) {
    if (p % 12 !== 0) continue;
    const y = yOf(p) + S.state.rowH;
    sctx.beginPath(); sctx.moveTo(vx0, y); sctx.lineTo(vx1, y); sctx.stroke();
  }
  drawGrid();
  if (S.detectRegion) drawDetectRegion(vx0, vx1);
  if (S.drag && S.drag.mode === "trace") drawTraceRange(S.drag.points);
  else if ((S.toolMode === "trace" || S.traceHeld || S.heatPreview) && S.mouseX != null && S.mouseY != null) drawTraceRange([[S.mouseX, S.mouseY]]);
}

function collectFrameDiagnostics() {
  // Overlap stacks (same pitch + overlapping time inside one edit lane) are no
  // longer merged — flag them with a hot color + a count badge instead.
  const frameIssues = new Map(S.state.lanes.filter(laneShown).map(lane => [lane, rowsFor(lane)]));
  const stackCount = new Map();   // note -> how many notes share its overlap cluster (>=2)
  const ignoredStackNotes = new Set();
  const stackBadges = [];         // one badge per cluster, drawn on top of the notes
  for (const lane of S.state.lanes) {
    if (!laneShown(lane)) continue;
    const counts = new Map(), badges = [];
    collectStacks(lane, counts, badges);
    const ignored = frameIssues.get(lane).filter(i => i.kind === 'stack' && issueIgnored(lane, i));
    for (const issue of ignored) for (const note of issue.notes) ignoredStackNotes.add(note);
    for (const [note, count] of counts) if (showIgnored(lane) || !ignoredStackNotes.has(note)) stackCount.set(note, count);
    // Ignoring the warning suppresses its warning color and tooltip, but the
    // count still tells the editor that more than one note occupies this bar.
    stackBadges.push(...badges.map(b => ({...b, ignored: !counts.has(b.note) || ignoredStackNotes.has(b.note)})));
  }
  return { frameIssues, stackCount, ignoredStackNotes, stackBadges };
}

// A note the export gives a tail carries a thin stripe along its bottom edge, as
// far as the tail goes; a note without one stays plain.
// `wave` is the stretch a vibrato wave covers: it stands for the tail there.
function paintTailStripe(tail, { x, y, w, rowH, curve }, wave) {
  if (!tail.length) return;
  const from = x + 2, to = Math.min(x + w, xOf(tail.end)) - 2, bottom = y + rowH - 3;
  for (const [a, b] of wave ? [[from, Math.min(to, wave[0])], [Math.max(from, wave[1]), to]] : [[from, to]]) {
    if (b <= a) continue;
    sctx.save();
    // A curve's points are fractions of the whole note: trace it all and clip to the stretch.
    sctx.beginPath(); sctx.rect(a, y - 50 * rowH, b - a, 100 * rowH); sctx.clip();
    sctx.beginPath();
    if (curve) traceBendPath(x, w, bottom, curve, rowH);
    else { sctx.moveTo(x, bottom); sctx.lineTo(x + w, bottom); }
    sctx.lineCap = "butt"; sctx.lineWidth = 2; sctx.setLineDash([2, 2]); sctx.strokeStyle = PAINT.text; sctx.stroke();
    sctx.restore();
  }
}

function paintTieChevron(x, cy) {
  sctx.save(); sctx.lineJoin = "round"; sctx.lineCap = "round";
  sctx.beginPath(); sctx.moveTo(x + 4, cy - 3.5); sctx.lineTo(x + 8, cy); sctx.lineTo(x + 4, cy + 3.5);
  sctx.lineWidth = 3.5; sctx.strokeStyle = halo(); sctx.stroke();
  sctx.lineWidth = 1.6; sctx.strokeStyle = PAINT.text; sctx.stroke();
  sctx.restore();
}

function paintLaneNote(n, context) {
  const { lane, vx0, vx1, tuning, laneAlpha, laneColor, slurred,
    stackCount, ignoredStackNotes, editTargets, edgeKey, reattackEdges, omittedNotes, omittedCrosses, outOfRange, tiedNotes } = context;
  const motion = noteMotion(lane, n);
  const ribbon = noteRibbon(lane, n);
  const x = xOf(motion.start), w = Math.max(2, xOf(ribbon?.end ?? motion.end) - x), y = yOf(n.pitch);
  if (x > vx1 || x + w < vx0) return; // off-screen
  const rowH = S.state.rowH;
  const fill = laneColor;  // an overlap is hatched where it is (note-render.js), not recoloured
  sctx.save();
  sctx.translate(x + w / 2, y + rowH / 2);
  sctx.scale(motion.scaleX, motion.scale);
  sctx.translate(-x - w / 2, -y - rowH / 2);
  // Bent notes draw as a ribbon following the audible pitch — the bar itself
  // traces the bend curve instead of staying a flat rect with a glyph on top,
  // so the drawn pitch always matches what's exported. A prebend's bar sits
  // flat but *above* the fretted row, which is what it actually sounds.
  // A note a legato slide lands on is not picked: drawn flat, as the slide's ribbon goes on.
  const curve = pitchCurve(n) || ribbon?.points || (slurred.has(n) ? FLAT : null);
  const active = editTargets.has(n);
  const glow = notePlaybackGlow(lane, n);
  const tied = tiedNotes.has(n);
  paintNoteBody(n, { x, y, w, rowH, curve, active, glow, laneAlpha, motion, fill, tied });
  if (tied) paintTieChevron(x, y + rowH / 2);
  const tail = context.tailOf?.(n);
  if (tail) {
    const waved = n.fx?.vibrato && resolveNoteAppearance(spectrogramLabelOptions(), n === S.hoverNote).effects;
    paintTailStripe(tail, { x, y, w, rowH, curve }, waved ? vibratoWaveSpan(n) : null);
  }
  // Curve extent positions the omission and range decorations.
  const drop = curve ? bendPeak(curve) * rowH : 0, dip = curve ? Math.max(0, -Math.min(...curve.map(([, v]) => v))) * rowH : 0;
  if (motion.cut > 0) {
    sctx.save();
    sctx.strokeStyle = hexA(PAINT.text, motion.cut); sctx.lineWidth = 2;
    sctx.beginPath(); sctx.moveTo(x, y - 2 * motion.cut); sctx.lineTo(x, y + rowH + 2 * motion.cut); sctx.stroke();
    sctx.restore();
  }
  if (reattackEdges.has(edgeKey(n.pitch, n.start))) {
    sctx.save();
    sctx.globalAlpha = laneAlpha;
    sctx.strokeStyle = PAINT.text; sctx.lineWidth = 1.5;
    sctx.beginPath(); sctx.moveTo(x + 0.5, y + 2); sctx.lineTo(x + 0.5, y + rowH - 2); sctx.stroke();
    sctx.restore();
  }
  if (omittedNotes.has(n)) {
    const crossY = drop ? y - drop : y;
    omittedCrosses.push({ x, y: crossY, w, h: rowH + drop + dip, alpha: laneAlpha });
  }
  if (outOfFretboardRange(n.pitch, tuning, laneFretCount(lane)) && (showIgnored(lane) || !issueIgnored(lane, {id: 'editor.note.outOfRange', notes: [n]})))
    outOfRange.push({ x, y: drop ? y - drop : y, w, h: rowH + drop + dip, alpha: laneAlpha * (issueIgnored(lane, {id: 'editor.note.outOfRange', notes: [n]}) ? .35 : 1) });
  sctx.restore();
}

function paintLaneNotes(vx0, vx1, stackCount, ignoredStackNotes) {
  // Note-name labels show at every pitch-zoom level (the rows can be a touch
  // shorter than the font at the lowest zoom, but the text stays legible); each
  // note still has to be wide enough or it's skipped, so labels never overflow
  // their note horizontally. A pitch sorts, so mono — which is wider per glyph
  // than the sans this used to be, and that width is spent out of the same
  // budget as the skip test above: a few narrow notes lose their name. Worth it
  // for octave digits that line up down a column.
  sctx.font = stageMono(STAGE_ANCHORED); sctx.textAlign = "left"; sctx.textBaseline = "middle";
  const actLane = activeLane();
  const editTargets = fretboardEditTargets();
  const omittedCrosses = [];
  const outOfRange = [];
  const ghostNotes = [];
  for (const lane of S.state.lanes) {
    if (!laneShown(lane)) continue;
    const { omitted: omittedNotes, added: addedNotes } = arrangementMarksForLane(lane);
    // Every lane has a tuning and the fretboard will voice against it, whether
    // or not the tab view happens to render this lane — so the range warning is
    // not conditional on tablatureEnabled.
    const tuning = laneFretTuning(lane);
    // Non-active and locked lanes are read-only reference: gray and half transparent,
    // notes and their labels (drawNoteFx), so the layer being edited stands out.
    const dimmed = lane !== actLane || lane.locked;
    const laneAlpha = dimmed ? 0.5 : 1, laneColor = dimmed ? grayHex(lane.color) : lane.color;
    for (const ghost of addedNotes) ghostNotes.push({ ...ghost, alpha: laneAlpha, capo: Number(lane.capo) || 0 });
    // Adjacent written attacks otherwise fuse into one solid bar. Indexing their
    // shared edges makes sliced sustains (and other re-attacks) explicit without
    // turning the draw loop into a quadratic search on imported arrangements.
    const edgeKey = (pitch, time) => `${pitch}|${Number(time).toFixed(5)}`;
    const reattackEdges = new Set(lane.notes.map((note) => edgeKey(note.pitch, note.end)));
    sctx.globalAlpha = laneAlpha;
    const slurred = legatoTargets(lane);
    const context = { lane, vx0, vx1, tuning, laneAlpha, laneColor, slurred,
      stackCount, ignoredStackNotes, editTargets, edgeKey, reattackEdges, omittedNotes, omittedCrosses, outOfRange,
      tiedNotes: tiedTargets(lane.notes),
      tailOf: spectrogramLabelOptions().tails === 'on' ? exportTails(lane) : null };
    for (const n of lane.notes) paintLaneNote(n, context);
  }
  return { omittedCrosses, outOfRange, ghostNotes };
}

function paintMotionGhosts(vx0, vx1) {
  // Removed notes and brief drag trails are visual remnants only. They never
  // enter the selection, hit tests, minimap, playback or export.
  const motionLabels = resolveNoteAppearance(spectrogramLabelOptions());
  for (const { lane, note, alpha, shrink } of noteMotionGhosts()) {
    const x = xOf(note.start), y = yOf(note.pitch), w = Math.max(2, xOf(note.end) - x);
    if (x > vx1 || x + w < vx0) continue;
    const h = S.state.rowH, inset = Math.min(2, h * .12) * shrink;
    sctx.save(); sctx.globalAlpha = alpha;
    const curve = pitchCurve(note);
    if (curve) {
      paintRibbon(sctx, x, w, y + h / 2, curve, Math.max(1, h - 2 * inset), lane.color);
    } else paintNoteBar(sctx, x, y + inset, w, h - 2 * inset, lane.color);
    const label = spectrogramLabel(note, note.pos, motionLabels.mode, [], motionLabels.fromNut ? Number(lane.capo) || 0 : 0);
    if (label && w >= sctx.measureText(label).width + 6) {
      sctx.fillStyle = PAINT.text; sctx.fillText(label, x + 3, y + h / 2);
    }
    sctx.restore();
  }
}

// tip: { title, body, tone } with tone "error", "warning" or "note", which sets the colour.
const toneColour = tip => tip.tone === "error" ? PAINT.error : tip.tone === "note" ? PAINT.accent : PAINT.warn;
// The spectrogram runs from black to near white, so a mark rides on an underlay of
// the opposite brightness to its own colour.
const underlay = colour => parseInt((grayHex(colour) || "#000000").slice(1, 3), 16) > 128 ? "rgba(0,0,0,0.7)" : "rgba(255,255,255,0.8)";
// The ⚠ / ⓘ chip with its bottom-left at (x, y), hoverable for its tip and menu.
function paintIssueGlyph(x, y, tip) {
  const glyph = tip.tone === "note" ? "ⓘ" : "⚠", colour = toneColour(tip);
  sctx.save();
  sctx.beginPath(); sctx.roundRect(x, y - 13, 18, 13, 3);
  sctx.fillStyle = veil(PAINT.ground); sctx.fill();
  sctx.lineWidth = 1; sctx.strokeStyle = colour; sctx.stroke();
  sctx.font = stageUi(11, 600); sctx.textAlign = "center"; sctx.textBaseline = "middle";
  sctx.fillStyle = colour; sctx.fillText(glyph, x + 9, y - 6.5);
  sctx.restore();
  warningMarks.push({ x0: x - 3, x1: x + 21, y0: y - 16, y1: y + 3, tip });
}

// A reference occurrence's problem (its box misses the grid) has no notes to frame:
// its glyph stands left of the occurrence's label. After drawReferences, which
// places the labels.
function paintReferenceMarks(frameIssues) {
  for (const [lane, issues] of frameIssues) for (const issue of issues) {
    const [, laneId, ref, i] = String(issue.target || "").split(":");
    if (!issue.target?.startsWith("reference:") || laneId !== lane.id) continue;
    const ignored = issueIgnored(lane, issue);
    if (ignored && !showIgnored(lane)) continue;
    const badge = S.refBadges?.find(b => b.lane === lane && String(b.ref) === ref && String(b.i) === i);
    if (!badge) continue;
    sctx.save(); if (ignored) sctx.globalAlpha = .35;
    paintIssueGlyph(badge.x - 16, badge.baseline + 1, { title: issue.title, body: issue.help, tone: issue.tone, diagnostic: {lane, issue}, ignored });
    sctx.restore();
  }
}

function paintDiagnosticMarks(vx0, vx1, frameIssues) {
  sctx.save();
  sctx.lineWidth = 1.5;
  warningMarks.length = 0;
  const frameWarning = (notes, tip) => {
    const colour = toneColour(tip), under = underlay(colour);
    const left = xOf(Math.min(...notes.map(n => n.start))) - 3;
    const right = xOf(Math.max(...notes.map(n => n.end))) + 3;
    if (left > vx1 || right < vx0) return;
    const top = Math.min(...notes.map(n => yOf(n.pitch))) - 4;
    const bottom = Math.max(...notes.map(n => yOf(n.pitch))) + S.state.rowH + 4;
    sctx.strokeStyle = under; sctx.lineWidth = 3.5;
    sctx.strokeRect(left, top, right - left, bottom - top);
    sctx.strokeStyle = sctx.fillStyle = colour; sctx.lineWidth = 1.5;
    sctx.setLineDash([4, 3]); sctx.strokeRect(left, top, right - left, bottom - top);
    sctx.setLineDash([]);
    paintIssueGlyph(Math.max(left, vx0 + 4), top - 2, tip);
  };
  const frames = [];
  const hoverMark = (x, y, w, h, tip) => warningMarks.push({ x0: x, x1: x + w, y0: y, y1: y + h, tip });
  for (const lane of S.state.lanes) {
    if (!laneShown(lane)) continue;
    for (const issue of frameIssues.get(lane)) {
      if (!issue.notes?.length || (!showIgnored(lane) && issueIgnored(lane, issue))) continue;
      const ignored = issueIgnored(lane, issue);
      const tip = { title: issue.title, body: issue.help, tone: issue.tone, diagnostic: {lane, issue}, ignored };
      const n = issue.notes[0];
      if (issue.kind === 'outOfRange') hoverMark(xOf(n.start), yOf(n.pitch), Math.max(2, xOf(n.end) - xOf(n.start)), S.state.rowH, tip);
      else if (issue.kind === 'stack') {
        if (xOf(n.start) <= vx1 && issue.notes.some(note => xOf(note.end) >= vx0)) {
          const [first] = overlapSpans(issue.notes);   // where the ×N chip sits (note-render.js)
          hoverMark(Math.max(first ? xOf(first[0]) : xOf(n.start), vx0), yOf(n.pitch) + S.state.rowH / 2 - 6.5, 26, 13, tip);
        }
      }
      else if (issue.kind === 'bendStack') hoverMark(xOf(n.start), yOf(n.pitch), 18, S.state.rowH, tip);
      else frames.push([issue.code === 'slide' ? [...issue.notes, ...issue.notes.map(n => laneSlides(lane).get(n)).filter(Boolean)] : issue.notes, tip]);
    }
  }
  // Errors last, so a frame that is both shows red.
  for (const [notes, tip] of frames.sort((a, b) => (a[1].tone === "error") - (b[1].tone === "error"))) { sctx.save(); if (tip.ignored) sctx.globalAlpha = .35; frameWarning(notes, tip); sctx.restore(); }
  // Bend points stacked on one moment: a count like an overlap stack's, in --warn
  // because the export resolves it, up and right of the point so its handle stays free.
  sctx.font = stageMono(STAGE_ANCHORED, 600); sctx.textAlign = "center"; sctx.textBaseline = "middle";
  for (const lane of S.state.lanes) {
    if (!laneShown(lane)) continue;
    for (const note of lane.notes) {
      if (!note.bend || xOf(note.end) < vx0 || xOf(note.start) > vx1) continue;
      for (const [slot, { x, y, count }] of stackedBendPoints(note).entries()) {
        const diagnostic = frameIssues.get(lane).find(i => i.kind === 'bendStack' && i.notes.includes(note) && (i.slot || 0) === slot);
        if (diagnostic && !showIgnored(lane) && issueIgnored(lane, diagnostic)) continue;
        sctx.save(); if (diagnostic && issueIgnored(lane, diagnostic)) sctx.globalAlpha *= .35;
        const cx = x + 10, cy = y - 10;
        sctx.beginPath(); sctx.arc(cx, cy, 7.5, 0, Math.PI * 2);
        sctx.fillStyle = veil(PAINT.ground); sctx.fill();
        sctx.lineWidth = 2; sctx.strokeStyle = PAINT.warn; sctx.stroke();
        sctx.fillStyle = PAINT.text; sctx.fillText(String(count), cx, cy + 0.5);
        warningMarks.push({ x0: cx - 9, x1: cx + 9, y0: cy - 9, y1: cy + 9, tip: diagnostic ? {...BEND_STACK_TIP, diagnostic: {lane, issue: diagnostic}} : BEND_STACK_TIP });
        sctx.restore();
      }
    }
  }
  sctx.restore();
}

function paintInteractionOverlays() {
  if (S.drag && S.drag.mode === "trace") drawTracePath(S.drag.points);
  if (S.marquee) {
    const x = Math.min(S.marquee.x0, S.marquee.x1), y = Math.min(S.marquee.y0, S.marquee.y1);
    const w = Math.abs(S.marquee.x1 - S.marquee.x0), h = Math.abs(S.marquee.y1 - S.marquee.y0);
    sctx.fillStyle = wash(PAINT.accent);
    sctx.fillRect(x, y, w, h);
    sctx.strokeStyle = PAINT.accent;
    sctx.strokeRect(x + 0.5, y + 0.5, w, h);
  }
  if (S.drag?.mode === "slice") {
    const line = S.drag;
    sctx.save();
    sctx.strokeStyle = PAINT.warn; sctx.lineWidth = 2; sctx.setLineDash([5, 3]);
    sctx.beginPath(); sctx.moveTo(line.x0, line.y0); sctx.lineTo(line.x1, line.y1); sctx.stroke();
    sctx.setLineDash([]); sctx.fillStyle = PAINT.text;
    for (const [x, y] of [[line.x0, line.y0], [line.x1, line.y1]]) {
      sctx.beginPath(); sctx.arc(x, y, 3, 0, Math.PI * 2); sctx.fill();
    }
    sctx.restore();
  }

  if (S.mouseX != null) {
    // --hint, not --line: this tracks the cursor, so it is the quietest thing
    // that still has to be findable, which is what --hint is for. --line would
    // put it at the weight of a divider and lose it over a bright partial.
    sctx.strokeStyle = PAINT.hint;
    sctx.setLineDash([4, 4]);
    sctx.beginPath(); sctx.moveTo(S.mouseX, 0); sctx.lineTo(S.mouseX, contentH()); sctx.stroke();
    sctx.setLineDash([]);
  }
}

function paintMarkerRails(vx0, vx1) {
  sctx.save();
  const reveal = railScale();
  sctx.beginPath();
  sctx.rect(vx0, scroll.scrollTop, vx1 - vx0, railsBottom() * reveal);
  sctx.clip();
  drawMarkers();   // tempo/meter flags, pinned to the top of the viewport
  const rails = markerRails(), folding = rails.filter(rail => !rail.staysWhenHidden);
  // Full-size flags stay within their overlay, including when vertically scrolled.
  if (folding.length) {
    sctx.save();
    sctx.beginPath();
    sctx.rect(vx0, scroll.scrollTop, vx1 - vx0, railsBottom());
    sctx.clip();
    for (const rail of folding) rail.draw?.();  // sections, phrases, tones
    sctx.restore();
  }
  sctx.restore();
  // Hand anchors are no song marker: they stay while the marker layer hides.
  for (const rail of rails) {
    if (!rail.staysWhenHidden) continue;
    const band = railBand(rail.id);
    sctx.save();
    sctx.beginPath();
    sctx.rect(vx0, scroll.scrollTop + band.y, vx1 - vx0, band.h);
    sctx.clip();
    rail.draw?.();
    sctx.restore();
  }
}

function paintNoteBody(n, { x, y, w, rowH, curve, active, glow, laneAlpha, motion, fill, tied }) {
  if (glow > 0) {
    sctx.beginPath();
    if (curve) traceBendPath(x, w, y + rowH / 2, curve, rowH);
    else sctx.roundRect(x, y, w, rowH, Math.min(2, w / 2, rowH / 2));
    paintNoteGlow(sctx, glow, curve ? rowH : 0);
  }
  // Selection uses an opaque, patterned body, including on curved notes.
  sctx.globalAlpha = S.selection.has(n) ? 1 : laneAlpha * motion.alpha;
  // Dashed outer frames mark edit recipients, including distant occurrences
  // in a shared selection. Playback retains its separate soft glow.
  if (active && curve) {
    sctx.save();
    sctx.globalAlpha = 1;
    sctx.lineCap = "butt"; sctx.lineJoin = "round";
    sctx.beginPath(); traceBendPath(x, w, y + rowH / 2, curve, rowH);
    sctx.lineWidth = rowH + 7; sctx.strokeStyle = PAINT.ink; sctx.stroke();
    sctx.setLineDash([5, 3]);
    sctx.lineWidth = rowH + 4; sctx.strokeStyle = PAINT.accent; sctx.stroke();
    sctx.restore();
  }
  if (curve) {
    if (S.selection.has(n)) {
      sctx.lineCap = "butt"; sctx.lineJoin = "round";
      sctx.beginPath(); traceBendPath(x, w, y + rowH / 2, curve, rowH);
      const selectionHeight = Math.max(6, rowH);
      paintNoteSelection(sctx, selectionHeight);
      sctx.lineWidth = selectionHeight - 2; sctx.strokeStyle = noteSelectionFill(sctx); sctx.stroke();
      sctx.lineWidth = 1; sctx.lineCap = "round";
    } else paintRibbon(sctx, x, w, y + rowH / 2, curve, rowH, fill, n === S.hoverNote, motion.emphasis);
  } else if (n.gripOnly) {
    // Shown in the grip, never played: a faint body with a dashed rim.
    sctx.save();
    sctx.globalAlpha *= 0.35;
    paintNoteRow(sctx, x, y, w, rowH, fill, S.selection.has(n), n === S.hoverNote, motion.emphasis, motion.reveal);
    sctx.restore();
    sctx.save();
    sctx.setLineDash([3, 2]); sctx.lineWidth = 1; sctx.strokeStyle = fill;
    sctx.beginPath(); sctx.roundRect(x + 0.5, y + 0.5, Math.max(1, w - 1), rowH - 1, 3); sctx.stroke();
    sctx.restore();
  } else {
    paintNoteRow(sctx, x, y, w, rowH, fill, S.selection.has(n), n === S.hoverNote, motion.emphasis, motion.reveal, !tied);
  }
  if (active && !curve) {
    sctx.save();
    sctx.globalAlpha = 1;
    sctx.beginPath(); sctx.roundRect(x - 3, y - 3, w + 6, rowH + 6, 4);
    sctx.lineWidth = 4; sctx.strokeStyle = PAINT.ink; sctx.stroke();
    sctx.setLineDash([5, 3]);
    sctx.lineWidth = 2; sctx.strokeStyle = PAINT.accent; sctx.stroke();
    sctx.restore();
  }
}

// The frame itself. Registered with repaint.js at boot; everything else asks for
// a paint through draw()/drawNow() there and never imports this module.
function paintFrame({ panels = true } = {}) {
  syncPlayBar(playbackTime());
  renderRepeatNavigator();
  if (panels) renderArtifacts();
  beginNoteMotionFrame(S.state, S.drag);
  beginNotePlaybackFrame(S.state, playbackTime(), transportPlaying());
  // The fretboard is its own canvas below the stage, and it is painted here so
  // that every existing repaint trigger — the playback loop above all — moves the
  // hand too. Ahead of the guards below because the neck is drawn with or without
  // a project, and it has its own.
  drawFretboard();
  if (!S.state || !S.state.spec) {
    overview?.draw();
    return;
  }
  // The split view's other pane first: the live stage paints last, so the hit
  // targets a frame leaves behind (badges, labels, warning marks) are its own.
  // It repaints on requested frames, and on every frame while its playhead moves.
  // ponytail: no cache of its own; add one if a split ever lags.
  paintSplitPane(paintStage, panels);
  if (!paintStage()) return;
  syncProjectStartHandle();
  syncAudioStartHandle();
  overview?.draw();
}

// One spectrogram view: whichever elements dom.js has bound (split-view.js).
function paintStage() {
  if (editorEl.hidden || viewer.clientWidth <= RULER_W || viewer.clientHeight < 1) return false;
  const playheadTime = playbackTime();
  if (!S.drag) S.hoverNote = hoveredStageNote();
  // layout() primes the fixed ruler width before measuring #scroll. This is a
  // last-resort recovery if stylesheet loading or a future CSS change ever lets
  // the ruler consume the row again.
  if (scroll.clientWidth < 1) layout();
  if (scroll.clientWidth < 1) return false; // hidden/zero viewport must not clear or shrink the canvas
  // Project loading can reveal the app before its flex layout has reached the
  // final size. Keep both canvas axes tied to the live parent viewport: a stale
  // height compresses/clips the spectrogram just as badly as a stale width. The
  // mismatch branch is cheap and layout() only rewrites canvas backing stores
  // when their dimensions actually changed.
  const dp = dpr();
  const liveH = Math.max(STAGE_HEIGHT_MIN, stageRoom());
  if (stage.width !== Math.round(scroll.clientWidth * dp) ||
      stage.height !== Math.round(liveH * dp) || S.stageHeight !== liveH) layout();
  const vx0 = scroll.scrollLeft, vx1 = vx0 + scroll.clientWidth; // visible range (world px)
  const vy0 = scroll.scrollTop;                                  // vertical scroll (pitch-zoom)
  // Clear the small canvas in device space, then shift into world space so all
  // the drawing below stays in absolute song px (x = time * pxPerSec, y from the top
  // of the full pitch range), offset by the scroll position on both axes. The dp
  // scale maps those CSS-px coordinates onto the HiDPI backing store.
  sctx.setTransform(1, 0, 0, 1, 0, 0);
  sctx.clearRect(0, 0, stage.width, stage.height);
  sctx.fillStyle = PAINT.ground;
  sctx.fillRect(0, 0, stage.width, stage.height);
  sctx.setTransform(dp, 0, 0, dp, -vx0 * dp, -vy0 * dp);
  paintStageBackground(vx0, vx1, vy0);
  const { frameIssues, stackCount, ignoredStackNotes, stackBadges } = collectFrameDiagnostics();
  const { omittedCrosses, outOfRange, ghostNotes } = paintLaneNotes(vx0, vx1, stackCount, ignoredStackNotes);
  paintMotionGhosts(vx0, vx1);
  sctx.globalAlpha = 1;
  sctx.textBaseline = "alphabetic";
  drawDropPreview();
  drawNoteFx();
  drawBendHandles(vx0, vx1);   // over the names, which would hide them
  drawOmittedNoteCrosses(omittedCrosses);
  drawOutOfRangeNotes(outOfRange);
  // Counts stay readable over note labels and diagnostic decorations.
  drawStackBadges(stackBadges, vx0, vx1);
  paintDiagnosticMarks(vx0, vx1, frameIssues);
  drawGhostNotes(ghostNotes);
  drawChordNames(vx0, vx1);
  drawEffectTags(vx0, vx1);
  drawMotifs(vx0, vx1);
  drawShapes(vx0, vx1);
  drawReferences();
  paintReferenceMarks(frameIssues);
  drawMatches();
  drawRepeats();

  paintInteractionOverlays();
  const px = xOf(playheadTime);
  sctx.strokeStyle = PAINT.accent; sctx.lineWidth = 2;   // rule 7: the playhead is one of accent's four uses
  sctx.beginPath(); sctx.moveTo(px, 0); sctx.lineTo(px, contentH()); sctx.stroke();
  sctx.lineWidth = 1;
  drawBarNumbers(vx0, vx1);
  drawComments();
  paintMarkerRails(vx0, vx1);
  drawMarkerDropPreview();
  return true;
}

// The export's leading silence, before the song (S.leadView, lead-view.js):
// no audio there, only the grid the export runs back into it.
function drawLeadSilence(vy0) {
  const x = xOf(0);
  if (!S.leadView || x <= 0) return;
  sctx.fillStyle = veil(); sctx.fillRect(0, vy0, x, S.stageHeight);
  sctx.strokeStyle = PAINT.line; sctx.lineWidth = 1;
  sctx.beginPath(); sctx.moveTo(x - .5, vy0); sctx.lineTo(x - .5, vy0 + S.stageHeight); sctx.stroke();
  sctx.font = stageUi(11); sctx.fillStyle = PAINT.hint; sctx.textAlign = "left"; sctx.textBaseline = "bottom";
  sctx.fillText(`Leading silence ${+S.leadView.toFixed(2)} s`, 8, vy0 + S.stageHeight - 8, Math.max(0, x - 16));
  sctx.textBaseline = "alphabetic";
}

// ---- overview: the whole song with the visible frame as its window ----
// Its body drag recenters the main viewport; ruler and headroom scrub.
let overview = null;

function createEditorOverview() {
  const follow = (t) => followViewportTo(xOf(t) - scroll.clientWidth / 2);
  return createOverview({
    ruler: overviewRuler, map: minimap,
    time: { root: document.getElementById('overviewTime'), button: document.getElementById('overviewTimeLabel'),
      input: document.getElementById('overviewTimeInput') },
    getTime: playbackTime, getLead: () => S.leadView,
    seek: (t, phase) => {
      if (phase === "end") return;
      setPlaybackCursor(t);
      if (phase === "jump") moveViewportTo(xOf(t) - scroll.clientWidth / 2);
      else follow(t);
      draw();
    },
    frame: () => {
      const t0 = scroll.scrollLeft / S.pxPerSec - S.leadView, y0 = scroll.scrollTop / contentH();
      return { t0, t1: t0 + scroll.clientWidth / S.pxPerSec, y0, y1: y0 + S.stageHeight / contentH() };
    },
    bodyDown: (t) => {
      const go = (time) => {
        const max = scroll.scrollWidth - scroll.clientWidth;
        followViewportTo(Math.max(0, Math.min(max, xOf(time) - scroll.clientWidth / 2)));
      };
      go(t);
      return { move: go, up: () => {} };
    },
    onDrag: (seeking, dragging) => { S.mmSeeking = seeking; S.mmDragging = dragging; },
  });
}

// The pitch ruler doubles as a click-to-preview keyboard: clicking a row plays
// that pitch through the active edit lane's voice (a synthetic 0.6s note), so you
// can hear what a row sounds like without placing a note. The ruler is fixed, so
// a click's world y is its screen offset plus the current vertical scroll.
function rulerPitchAt(clientY) {
  const r = ruler.getBoundingClientRect();
  return pitchAt(clientY - r.top + scroll.scrollTop);
}

export function init_draw() {
  overview = createEditorOverview();
  setPainter(paintFrame);
  // A canvas draws with whatever is loaded the instant fillText runs, and unlike
  // the DOM it is never re-laid-out when a webfont arrives. Both families are
  // fetched with display=swap, so a stage painted during that swap keeps the
  // fallback metrics until something else happens to request a frame. One
  // repaint when the fonts settle costs nothing and removes the whole class of
  // "the first frame is in Segoe UI" bug.
  document.fonts?.ready.then(draw);
  // Re-size + repaint whenever the parent viewport changes. Watching #viewer is
  // important: layout() writes an explicit height to #scroll, so observing the
  // child could miss a later startup height once an early measurement had locked
  // that child to the wrong size. The parent is flex-sized and isn't mutated by
  // layout(), so this also avoids an observer loop.
  new ResizeObserver(() => {
    if (!S.state || editorEl.hidden || viewer.clientWidth <= RULER_W || viewer.clientHeight < 1) return;
    // Resizing a canvas clears it. Repaint synchronously in the observer callback
    // so the browser never presents that cleared backing store as a black frame.
    layout(); drawNow();
  }).observe(viewer);
  // ---- hover highlight + cursor line ----
  stage.addEventListener("mousemove", (e) => {
    S.pitchHoverClientY = e.clientY;
    S.lastPointerX = e.clientX; S.lastPointerY = e.clientY;
    if (S.drag || !S.state) return;
    const [x, y] = localXY(e);
    const t = timeAt(x), pitch = pitchAt(y);
    const edgeHit = !S.sliceHeld && (mouseHeld(e, "mouse.freeResize")
      || (!heldKeys(e) && ['pan', 'select', 'trace'].includes(S.toolMode))) ? pickNoteEdge(x, y) : null;
    const hit = edgeHit || pickNote(t, pitch, pitchAtExact(y));
    const mi = S.matches.length && !e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey ? matchAt(x, y) : -1;
    const prevMatchHover = S.matchHover;
    S.matchHover = mi;
    if (mi !== prevMatchHover) {
      if (mi >= 0) scheduleHoverMatchPreview(mi);
      else cancelHoverPreview();
    }
    let cur, rbe;
    // Rails occupy disjoint y bands, so probe order only decides which reports
    // first; go bottom-up to match the mouseDown chain in interaction.js.
    let mkCur = null;
    for (let i = markerRails().length - 1; i >= 0 && !mkCur; i--)
      mkCur = markerRails()[i].cursorAt?.(x, y) || null;
    mkCur = mkCur || markerCursorAt(x, y) || commentCursorAt(x, y);
    if (mouseHeld(e, "mouse.add")) cur = "crosshair";        // drag draws; click toggles selection
    else if (mkCur) cur = mkCur;                             // over a timing or section flag
    else if (edgeHit) cur = edgeHit.lane === activeLane() ? 'ew-resize' : 'pointer';
    else if (!mouseHeld(e, "mouse.range") && !S.sliceHeld && regionEdgeAt(x)) cur = "ew-resize";
    else if (mi >= 0) cur = "pointer";                       // hovering a suggestion
    else if (!e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && refLockAt(x, y)) cur = "pointer";   // pitch lock toggle
    else if (!e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && shapeLabelAt(S.shapeLabels, x, y)) cur = "pointer"; // shape name: click selects
    else if (!e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && refBadgeAt(x, y)) cur = "grab"; // reference badge (click = select, drag = move)
    else if (!e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && (rbe = refBoxEdgeAt(x, y)))
      cur = refEdgeCursor(rbe.edge);                         // reference box edge or corner
    else if (S.sliceHeld) cur = "crosshair";                 // slice key held = temporary Slice line
    else if (mouseHeld(e, "mouse.loop")) cur = "col-resize"; // detect-frame band
    else if (hit && hit.lane !== activeLane()) cur = "pointer";  // click switches the edit target to this layer
    else if (hit) cur = edgeOf(hit.note, x) ? "ew-resize" : "move";
    else cur = "grab";                                       // empty = pan; a click still seeks
    stage.style.cursor = cur;
    // A warning mark explains itself in a tooltip at the pointer.
    // A warning mark explains itself; otherwise a rail flag may say what it is.
    const tips = warningMarks.filter(m => x >= m.x0 && x <= m.x1 && y >= m.y0 && y <= m.y1).map(m => m.tip)
      .sort((a, b) => (b.tone === "error") - (a.tone === "error"));
    const railTip = !tips.length && (markerRails().map(rail => rail.tipAt?.(x, y)).find(Boolean) || markerTipAt(x, y));
    const chordTip = !tips.length && !railTip && S.chordLabels.find(label =>
      [label, label.rangeBox].some(box => box && x >= box.x && x <= box.x + box.w && y >= box.y && y <= box.y + box.h));
    const zoneTip = !tips.length && !railTip && !chordTip && zoneLabelAt(sctx, x, y);
    const blocks = (railTip ? [railTip] : chordTip ? [{ title: chordTip.chord.name }] : zoneTip ? [{ title: zoneTip.title }] : tips).map(tip => tip.diagnostic ? {
      ...tip, actionKey: issueInstanceKey(tip.diagnostic.lane, tip.diagnostic.issue),
      actions: issueIgnoreActions(tip.diagnostic.lane, tip.diagnostic.issue),
    } : tip);
    showTooltip(blocks, e.clientX, e.clientY);
    S.refEdgeHover = rbe && canEditLane(rbe.lane) ? rbe : null;
    S.refLockHover = edgeHit ? null : refLockAt(x, y);
    S.mouseX = x;
    S.mouseY = y;
    S.hoverNote = hit ? hit.note : null;
    draw();
  });
  stage.addEventListener("mouseleave", () => {
    S.pitchHoverClientY = null;
    stage.style.cursor = "default";
    scheduleTooltipHide();
    cancelHoverPreview();
    S.mouseX = null; S.mouseY = null; S.hoverNote = null; S.matchHover = -1; S.refEdgeHover = null; S.refLockHover = null; draw();
  });
  for (const scale of [ruler, rulerRight]) {
  scale.addEventListener("mousedown", (e) => {
    if (!S.state || !S.state.spec || e.button !== 0) return;
    e.preventDefault();
    const pitch = rulerPitchAt(e.clientY);
    auditionNote({ pitch, start: 0, end: 0.6 });
  });
  scale.addEventListener("mousemove", (e) => {
    if (!S.state || !S.state.spec) return;
    const pitch = rulerPitchAt(e.clientY);
    if (pitch !== S.rulerHover) { S.rulerHover = pitch; drawRuler(); }
  });
  scale.addEventListener("mouseleave", () => {
    if (S.rulerHover != null) { S.rulerHover = null; drawRuler(); }
  });
  }
  // draw() only paints the visible time-slice of the full-width canvas, so
  // panning the viewport reveals unpainted (dark) regions — repaint on scroll
  // (already one-per-frame via draw()'s coalescing).
  scroll.addEventListener("scroll", () => {
    hideNoteMenu({ scroll: true });
    draw();
  }, { passive: true });
}
