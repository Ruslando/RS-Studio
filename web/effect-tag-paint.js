// Effect tags (Palm mute, Accent, Slap, ...) beside the notes, spelled out. They sit
// just below the lowest note they name, where chord names (above) and the marker rails
// (the top of the stage) never reach; a tag with no room below goes above. A run of
// the same effect shares one tag and one dotted line (effect-tags.js).
//
// Positions are laid out in world pixels from the notes alone, never from what is on
// screen, so scrolling, resizing the stage or hovering the fretboard cannot move a tag.
import { hammerDirections } from './articulations.js';
import { stageUi } from './constants.js';
import { sctx } from './dom.js';
import { effectTags } from './effect-tags.js';
import { hexA } from './util.js';
import { contentH, timeAt, xOf, yOf } from './geometry.js';
import { gridAt, segBeatSec } from './grid-read.js';
import { laneShown } from './lane-state.js';
import { noteTagWords, tagShort } from './note-effects.js';
import { noteRibbon } from './note-render.js';
import { edgeSlide, spectrogramLabelOptions } from './spectrogram-labels.js';
import { PAINT } from './stage-paint.js';
import { S } from './store.js';

const TAG_PX = 11, TAG_H = 13, STEP = TAG_H + 1, BRACKET_GAP = 3, LABEL_PAD = 9, CHIP_GAP = 3;
// A palm mute over several notes is one chip and one dotted line; a let ring or vibrato has the
// line to the end of its note. Every other effect is a chip of its own.
const RUN_NAMES = new Set(['Palm mute']), LINE_NAMES = new Set(['Let ring', 'Vibrato']);
// The chip's border by kind: how the note sounds (muted), how it is played, how loud.
const MUTES = new Set(['Palm mute', 'Dead note']), LOUDNESS = new Set(['Ghost note', 'Accent', 'Staccato']);
const chipColour = (word) => MUTES.has(word) ? PAINT.label : LOUDNESS.has(word) ? PAINT.warn : PAINT.accent;

const hit = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

// Every tag of a layer, placed. Tags avoid each other and the notes; chord names are
// above the notes, so a tag only meets them when it had to go above too.
function layoutLane(lane, measure) {
  const hammer = hammerDirections(lane.notes), rowH = S.state.rowH, bottom = contentH();
  const words = (n) => {
    const ribbon = noteRibbon(lane, n);
    return noteTagWords(n, { hammer: hammer.get(n), slide: !ribbon && !(n.slide && edgeSlide(n.slide)) });
  };
  // A run of one effect is one tag over its notes; a note's other effects are stacked as
  // one block right under it, so each tag reads as belonging to what it sits next to.
  const { runs, blocks } = effectTags(lane.notes, words, (time) => segBeatSec(gridAt(time)) / 2, undefined, RUN_NAMES);
  const entries = [
    ...runs.map((r) => ({ lines: [r.name], t0: r.t0, t1: r.t1, notes: r.notes, span: true })),
    ...blocks.map((b) => ({ lines: b.names, t0: b.t0, t1: b.t0, end: Math.max(...b.notes.map((n) => n.end)), notes: b.notes, span: false,
      held: b.names.some((name) => LINE_NAMES.has(name)) })),
  ].sort((a, b) => a.t0 - b.t0);
  const byStart = [...lane.notes].sort((a, b) => a.start - b.start);
  const longest = byStart.reduce((m, n) => Math.max(m, n.end - n.start), 0);
  const firstAfter = (t) => {
    let lo = 0, hi = byStart.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (byStart[mid].start <= t) lo = mid + 1; else hi = mid; }
    return lo;
  };
  const noteBoxes = (box) => {
    const out = [], t1 = timeAt(box.x + box.w);
    let lo = 0, hi = byStart.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (byStart[mid].start < t1) lo = mid + 1; else hi = mid; }
    for (let i = lo - 1; i >= 0 && byStart[i].start > timeAt(box.x) - longest; i--) {
      const n = byStart[i];
      out.push({ x: xOf(n.start), y: yOf(n.pitch), w: xOf(n.end) - xOf(n.start), h: rowH });
    }
    return out;
  };
  const placed = [], items = [];
  for (const range of entries) {
    const x0 = xOf(range.t0), x1 = Math.max(xOf(range.t1), x0), span = range.span;
    // The dotted line runs to the end of the run, or of the note for a let ring or vibrato.
    const lineTo = span ? x1 : range.held ? Math.max(xOf(range.end), x0) : x0;
    // A name is written out where it fits before the next attack (a run: within the run),
    // else in its short form. Chips side by side shrink together. Both depend on the
    // notes and the zoom only.
    const next = byStart[firstAfter(range.t1 + 1e-6)];
    const room = span ? x1 - x0 : next ? xOf(next.start) - x0 - 3 : Infinity;
    const across = (names) => names.reduce((sum, name) => sum + measure(name) + LABEL_PAD, 0) + CHIP_GAP * (names.length - 1);
    const lines = !span && across(range.lines) > room ? range.lines.map(tagShort) : range.lines;
    const chips = lines.map((line, i) => ({ text: line, w: measure(line) + LABEL_PAD, colour: chipColour(range.lines[i]) }));
    const width = across(lines), height = TAG_H;
    let lowY = -Infinity, highY = Infinity;
    for (const n of range.notes) { lowY = Math.max(lowY, yOf(n.pitch) + rowH); highY = Math.min(highY, yOf(n.pitch)); }
    // Boxes of one candidate position, `up` = above the notes; `shift` rows further out.
    const boxesAt = (up, shift) => {
      const edge = up ? highY - BRACKET_GAP - shift : lowY + BRACKET_GAP + shift;
      const labelY = up ? edge - height : edge;
      return { edge, labelY, label: { x: x0, y: labelY, w: width, h: height },
        bracket: lineTo > x0 + width ? { x: x0 + width, y: labelY, w: lineTo - x0 - width, h: height } : null };
    };
    const free = ({ label, bracket }) => ![...placed, ...noteBoxes(label)].some((box) => hit(label, box) || (bracket && hit(bracket, box)));
    let chosen = null;
    for (const up of [false, true]) {
      for (let shift = 0, tries = 0; tries < 6; shift += STEP, tries++) {
        const at = boxesAt(up, shift);
        const inside = up ? at.labelY >= 0 : at.labelY + height <= bottom;
        if (!inside) break;
        if (free(at)) { chosen = { ...at, up }; break; }
      }
      if (chosen) break;
    }
    // Crowded everywhere: keep the nearest spot below rather than lose the tag.
    if (!chosen) chosen = { ...boxesAt(false, 0), up: false };
    placed.push(chosen.label, ...(chosen.bracket ? [chosen.bracket] : []));
    items.push({ range, chips, x0, x1: lineTo, width, span, ...chosen });
  }
  return items;
}

// The layout is kept while nothing it reads changes. A drag moves notes without a
// revision, so it is laid out afresh each frame.
const cache = new WeakMap();
function laneTags(lane, measure) {
  const key = [lane.notes, lane.notes.length, S.voicingRevision, S.pxPerSec, S.state.rowH, yOf(0), contentH()];
  const kept = cache.get(lane);
  if (!S.drag && kept && kept.key.every((value, i) => value === key[i])) return kept.items;
  const items = layoutLane(lane, measure);
  cache.set(lane, { key, items });
  return items;
}

export function drawEffectTags(vx0, vx1) {
  const options = spectrogramLabelOptions();
  if (options.effects === 'off' || !S.state) return;
  sctx.save();
  sctx.font = stageUi(TAG_PX, 600); sctx.textAlign = 'center'; sctx.textBaseline = 'middle'; sctx.lineJoin = 'round';
  const measure = (text) => sctx.measureText(text).width;
  for (const lane of S.state.lanes) {
    if (!laneShown(lane) || !lane.notes?.length) continue;
    sctx.globalAlpha = lane.active && !lane.locked ? 1 : 0.55;
    for (const item of laneTags(lane, measure)) {
      const { range, chips, x0, x1, width, up, labelY, bracket } = item;
      if (x0 > vx1 || Math.max(x1, x0 + width) < vx0) continue;
      if (options.effects === 'hover' && !range.notes.includes(S.hoverNote)) continue;
      // A long run's chip stays in view while any of it is.
      let x = item.span ? Math.min(Math.max(x0, vx0 + 3), Math.max(x0, x1 - width)) : x0;
      const mid = labelY + TAG_H / 2;
      for (const chip of chips) {
        sctx.beginPath(); sctx.roundRect(x, labelY, chip.w, TAG_H, 3);
        sctx.fillStyle = hexA(PAINT.chrome, 0.88); sctx.fill();
        sctx.beginPath(); sctx.roundRect(x + .5, labelY + .5, chip.w - 1, TAG_H - 1, 3);
        sctx.lineWidth = 1; sctx.strokeStyle = hexA(chip.colour, 0.8); sctx.stroke();
        sctx.fillStyle = PAINT.text; sctx.fillText(chip.text, x + chip.w / 2, mid + .5);
        x += chip.w + CHIP_GAP;
      }
      if (bracket) {
        // Round dots to the end of the run or note, and a short tick up toward the notes.
        const from = Math.max(x, vx0), to = Math.min(x1, vx1);
        if (to > from) {
          sctx.save(); sctx.lineCap = 'round'; sctx.setLineDash([0.1, 4.2]);
          sctx.beginPath(); sctx.moveTo(from, mid); sctx.lineTo(to, mid);
          sctx.lineWidth = 4.2; sctx.strokeStyle = hexA(PAINT.ink, 0.8); sctx.stroke();
          sctx.lineWidth = 2; sctx.strokeStyle = PAINT.text; sctx.stroke();
          sctx.restore();
          if (x1 <= vx1) {
            const tick = up ? 6 : -6;
            sctx.strokeStyle = PAINT.text; sctx.lineWidth = 1.2;
            sctx.beginPath(); sctx.moveTo(x1, mid); sctx.lineTo(x1, mid + tick); sctx.stroke();
          }
        }
      }
    }
  }
  sctx.restore();
}
