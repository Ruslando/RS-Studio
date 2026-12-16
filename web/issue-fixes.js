// THE AUTO-FIXES: what the wand on an issue row does (rocksmith-check.js rowsFor).
// A row's fixes are [{ label, run, apply }]: `run` is one undo step, `apply` the
// change alone, for Fix all to put many in one step. Only issues with one right
// answer, or a few named choices, get one (agreed 2026-12-16). One the export already
// prevents gets none: if it shows, the export is wrong. One whose fix would only
// repeat what the export does is left to Ignore.

import { S } from './store.js';
import { commit, snapshotEdit } from './edit-history.js';
import { draw } from './repaint.js';
import { refreshTabIfOpen } from './tablature.js';
import { laneFretCount, laneFretTuning } from './lane-tuning.js';
import { chordColumns, columnShapeChoices, handForShape, handProfileForTuning, isChosenFinger,
  placeNote, placementFault, placementLimits } from './voicing-core.js';
import { gridLine } from './note-issues.js';
import { bendCurve } from './bend.js';
import { letRingEnd } from './articulations.js';
import { fxValue } from './note-effects.js';
import { HAND_ANCHOR_VERSION, changedHandAnchor, handAnchorAt, normalizeHandAnchors } from './hand-anchor-state.js';
import { timingData, timingIdOf, withTiming } from './timing.js';
import { gridAt, segBeatSec, segStep, snapBar, snapBeat, timingSegments } from './grid-read.js';
import { normalizeCrowdEvents, normalizePhraseBoundaries, normalizeSectionMarkers } from './section-marker-core.js';
import { normalizeToneMarkers } from './tone-marker-core.js';
import { syncPhraseNames } from './phrase-markers.js';
import { sectionMarkersChanged } from './section-markers.js';
import { shapeGroups } from './shapes.js';

const EPS = 1e-6, SAME_ONSET = 0.003;
const GP = ' (Guitar Pro export changes too)';
const RS_FRETS = 24;   // Rocksmith's last fret, from the nut (the export moves a note past it there)
const RS_BASS_STRINGS = 4;

const duration = () => Number(S.state?.duration) || Number(S.state?.scoreDuration) || Infinity;
const laneGrid = (lane) => timingSegments(timingData(timingIdOf(lane))).map(segment => ({ t: segment.t, step: segStep(segment) }));

function runFix(apply) {
  const prev = snapshotEdit();
  if (apply() === false) return;
  commit(prev);
  draw(); refreshTabIfOpen();
}
const choice = (label, apply) => ({ label, apply, run: () => runFix(apply) });

// Every occurrence of a kind with exactly one fix, worked out and applied one after
// another (an earlier fix can settle a later one), in one undo step.
export function fixAll(lane, rows) {
  runFix(() => {
    let any = false;
    for (const row of rows) {
      const fixes = issueFixes(lane, row);
      if (fixes.length === 1 && fixes[0].apply() !== false) any = true;
    }
    return any;
  });
}

// The kinds whose fix is one choice, so Fix all can apply it without asking.
export const FIX_ALL = new Set(['editor.note.offGrid', 'editor.note.position', 'editor.note.shapeGrip',
  'editor.shape.impossible', 'editor.note.stack', 'editor.note.bendStack', 'editor.import.leftTap',
  'editor.import.barVibrato', 'editor.import.deadSlapped', 'editor.import.pickSlide', 'editor.effect.staccato',
  'editor.effect.letRing', 'I36', 'export.fret', 'I14', 'I31', 'I27', 'I28', 'export.shape-hand', 'I10',
  'export.tone-outside-song', 'export.section-collision']);

// ---- what the fixes share ----

const columnsOf = (lane, notes) => {
  const set = new Set(notes);
  return chordColumns(lane.notes).filter(c => c.notes.some(n => set.has(n)));
};
const typed = (n) => isChosenFinger(n.finger ?? n.pos?.finger);

function clearFingers(notes) {
  for (const n of notes) {
    delete n.finger;
    if (n.pos && ('finger' in n.pos || 'fingerOnly' in n.pos)) { const { finger, fingerOnly, ...pos } = n.pos; n.pos = pos; }
  }
}

// Forget where the notes are, so the next solve places them again (as Recalculate
// position does): a finger typed for the old place goes with it.
function forgetPositions(notes) {
  for (const n of notes) { delete n.pos; delete n.finger; delete n.arrangement; delete n.written; }
}

// The place on a string `ok` allows nearest the note's own fret, or null.
function nearestPlace(n, tuning, ok) {
  const at = n.pos?.fret ?? 0;
  let best = null;
  tuning.forEach((open, string) => {
    const fret = n.pitch - open;
    if (fret >= 0 && ok(string, fret) && (!best || Math.abs(fret - at) < Math.abs(best.fret - at))) best = { string, fret };
  });
  return best;
}

// Pin every note in `notes` to a place `ok` allows; null when one has none.
function pinWhere(notes, tuning, ok) {
  const places = notes.map(n => nearestPlace(n, tuning, ok));
  if (places.some(p => !p)) return null;
  return () => notes.forEach((n, i) => placeNote(n, { ...places[i], scope: 'local', follow: 'guided' }));
}

function setHand(lane, t, fret) {
  if (lane.handAnchorVersion !== HAND_ANCHOR_VERSION) lane.handHolds = normalizeHandAnchors(lane.notes, lane.handHolds || []);
  lane.handHolds = changedHandAnchor(lane.notes, lane.handHolds || [], t, fret, `anchor_${Date.now()}`);
  lane.handAnchorVersion = HAND_ANCHOR_VERSION;
}

// The hand the column's fingers ask for, typed ones kept: { t, fret } or null when
// it is the hand already there or none can hold them.
function handForFingers(lane, column, tuning) {
  const shape = new Map(column.notes.filter(n => n.pos?.fret > 0 && !n.fx?.dead).map(n => [n, n.pos]));
  if (!shape.size) return null;
  const required = new Map([...shape.keys()].filter(typed).map(n => [n, n.finger ?? n.pos.finger]));
  const hand = handForShape(shape, null, handProfileForTuning(tuning), required);
  const now = handAnchorAt(lane._handAnchors || lane.handHolds || [], column.t0)?.fret;
  return hand.playable && Number.isFinite(hand.seat) && hand.seat !== now ? { t: column.t0, fret: hand.seat } : null;
}

const nextOnString = (lane, n) => lane.notes
  .filter(m => m !== n && m.pos?.string === n.pos?.string && m.start > n.start + EPS)
  .reduce((best, m) => (!best || m.start < best.start ? m : best), null);

// Spread bend points that share a millisecond to the next free ones, so the export
// keeps them all (it keeps only the first of a millisecond).
function spreadBend(n) {
  const dur = n.end - n.start, pts = bendCurve(n);
  if (!pts || !(dur > 0)) return;
  const ms = (f) => Math.round(f * dur * 1000);
  let last = -Infinity;
  n.bendPoints = pts.map(([f, v]) => {
    const at = ms(f) > last ? f : Math.min(1, (last + 1) / (dur * 1000));
    last = ms(at);
    return [at, v];
  });
}

const removeBend = (notes) => () => notes.forEach(n => { delete n.bend; delete n.bendPoints; });

// The beat at or before `t`, on the lane's own timing.
const beatAtOrBefore = (lane, t) => withTiming(timingIdOf(lane), () => {
  const beat = snapBeat(t);
  return beat > t + EPS ? Math.max(0, beat - segBeatSec(gridAt(t))) : beat;
});

function phraseOffTie(lane, row) {
  const at = row.time;
  const n = lane.notes.find(m => m.pos && m.start <= at + SAME_ONSET && at < m.end - EPS);
  if (!n) return [];
  // The tie chain round the note: back to its first note, on to its last one.
  let head = n;
  for (let p; (p = lane.notes.find(m => m.linkNext && m.pos?.string === head.pos.string && nextOnString(lane, m) === head));) head = p;
  let last = n;
  for (let next; last.linkNext && (next = nextOnString(lane, last));) last = next;
  const until = last === n ? n.end : last.start;
  const inside = (lane.phraseBoundaries || []).filter(b => b.t > at + EPS && b.t <= until + SAME_ONSET);
  if (!inside.length) return [];
  const t = beatAtOrBefore(lane, head.start);
  return [choice('Move the phrase boundary before the tie', () => {
    for (const b of inside) b.t = t;
    lane.phraseBoundaries = normalizePhraseBoundaries(lane.phraseBoundaries, duration());
    syncPhraseNames(lane);
  })];
}

function applauseEnd(lane, row) {
  const start = (lane.crowdEvents || []).find(e => e.code === 'E3' && Math.abs(e.t - row.time) < SAME_ONSET);
  const first = lane.notes.filter(n => n.start > (start?.t ?? Infinity)).reduce((a, n) => Math.min(a, n.start), Infinity);
  if (!start || !Number.isFinite(first)) return [];
  // Nothing of the crowd's may sit between the applause and its end (I02).
  const between = (lane.crowdEvents || []).filter(e => e !== start && e.t > start.t && e.t < first);
  const t = between.length ? Math.max(start.t + 0.01, Math.min(...between.map(e => e.t)) - 0.01) : first;
  return [choice(between.length ? 'Add Applause end before the next crowd event' : 'Add Applause end at the first note', () => {
    (lane.crowdEvents ||= []).push({ id: `crowd_${Date.now()}_E13_${Math.round(t * 1000)}`, t, code: 'E13' });
    lane.crowdEvents = normalizeCrowdEvents(lane.crowdEvents, duration());
  })];
}

function shapeIntruded(lane, row) {
  const shape = [...shapeGroups(lane.notes)].map(([id, members]) => ({ id, members,
    first: Math.min(...members.map(n => n.start)), last: Math.max(...members.map(n => n.start)) }))
    .find(s => Math.abs(s.first - row.time) < SAME_ONSET);
  if (!shape) return [];
  // As the export reads it (chart.py): any note played while the shape is held.
  const intruders = lane.notes.filter(n => n.shapeId !== shape.id && !n.gripOnly
    && n.start > shape.first - 0.001 && n.start < shape.last + 0.001);
  if (!intruders.length) return [];
  const out = [];
  const [first] = shape.members, name = shape.members.find(n => n.shapeName)?.shapeName;
  if (intruders.every(n => !n.shapeId)) out.push(choice(intruders.length > 1 ? 'Add the notes to the shape' : 'Add the note to the shape', () => {
    for (const n of intruders) { n.shapeId = first.shapeId; n.shapeKind = first.shapeKind; if (name) n.shapeName = name; }
  }));
  const cut = Math.min(...intruders.map(n => n.start));
  const after = shape.members.filter(n => n.start >= cut - 0.001);
  if (shape.members.length - after.length >= 2) out.push(choice('End the shape before it', () => {
    for (const n of after) { delete n.shapeId; delete n.shapeKind; delete n.shapeName; }
  }));
  return out;
}

// ---- the fixes, by issue kind ----

const BY_KEY = {
  'editor.note.offGrid': ({ notes, lane }) => {
    const grid = laneGrid(lane);
    if (!grid.length) return [];
    const stepAt = (t) => [...grid].reverse().find(g => g.t <= t + EPS)?.step || grid[0].step;
    return [choice('Snap to grid', () => notes.forEach(n => {
      const start = gridLine(n.start, grid);
      let end = gridLine(n.end, grid);
      if (end <= start + EPS) end = start + stepAt(start);
      n.start = start; n.end = end;
    }))];
  },
  // Recalculate only where a position the technique allows exists (as the warning reads it).
  'editor.note.position': ({ lane, notes, tuning, maxFret }) => {
    const columns = chordColumns(lane.notes), i = columns.findIndex(c => c.notes.includes(notes[0]));
    const limit = i < 0 ? null : placementLimits(columns, i, tuning, m => m.pos, maxFret).get(notes[0]);
    const fits = limit && tuning.some((open, string) => {
      const fret = notes[0].pitch - open;
      return fret >= 0 && fret <= maxFret && !placementFault({ ...limit, from: null }, notes[0].pitch, string, tuning, maxFret);
    });
    return fits ? [choice('Recalculate position', () => forgetPositions(columns[i].notes))] : [];
  },
  // Only reported when a recalculation can make one grip (shapeGripFault).
  'editor.note.shapeGrip': ({ lane, notes }) =>
    [choice('Recalculate positions', () => forgetPositions(columnsOf(lane, notes).flatMap(c => c.notes)))],
  'editor.shape.impossible': ({ lane, notes, tuning }) => columnShapeChoices(notes, tuning, 1).length
    ? [choice('Recalculate position', () => forgetPositions(columnsOf(lane, notes).flatMap(c => c.notes)))] : [],
  // Same start: the shorter is a duplicate. Later start: the earlier stops there.
  'editor.note.stack': ({ lane, notes }) => {
    const sorted = [...notes].sort((a, b) => a.start - b.start || b.end - a.end);
    const twins = sorted.slice(1).every(n => Math.abs(n.start - sorted[0].start) < SAME_ONSET);
    return [choice(twins ? 'Delete the duplicate' : 'Shorten the earlier note', () => {
      const gone = new Set();
      let held = sorted[0];
      for (const n of sorted.slice(1)) {
        if (Math.abs(n.start - held.start) < SAME_ONSET) { gone.add(n); continue; }
        if (held.end > n.start) held.end = n.start;
        held = n;
      }
      if (!gone.size) return;
      lane.notes = lane.notes.filter(n => !gone.has(n));
      for (const n of gone) S.selection?.delete(n);
    })];
  },
  'editor.note.bendStack': ({ notes }) => [choice('Spread the bend points', () => notes.forEach(spreadBend))],
  'editor.import.leftTap': ({ notes }) => [choice(`Use Tapping${GP}`, () => notes.forEach(n => { n.slap = 'tap'; }))],
  'editor.import.barVibrato': ({ notes }) => [choice(`Use Vibrato${GP}`, () => notes.forEach(n => { n.fx = { ...n.fx, vibrato: true }; }))],
  'editor.import.deadSlapped': ({ notes }) =>
    [choice(`Use Slapping and Dead note${GP}`, () => notes.forEach(n => { n.slap = 'slap'; n.fx = { ...n.fx, dead: true }; }))],
  'editor.import.pickSlide': ({ notes }) => {
    const kind = (n) => {
      const type = [n.gp, ...(n.gp?.tieSegments || [])].findLast(p => p?.slideOutType === 5 || p?.slideOutType === 6)?.slideOutType;
      return type === 5 ? 'pickDown' : type === 6 ? 'pickUp' : null;
    };
    return notes.every(kind) ? [choice(`Use a pick slide${GP}`, () => notes.forEach(n => { n.slide = kind(n); }))] : [];
  },
  'editor.import.harmonic': ({ notes }) => [
    choice(`Use Natural harmonic${GP}`, () => notes.forEach(n => { n.harmonic = 'natural'; })),
    choice(`Use Pinch harmonic${GP}`, () => notes.forEach(n => { n.harmonic = 'pinch'; })),
  ],
  // As playback plays it (playback-effects.js), and a length chosen, not a grid one.
  'editor.effect.staccato': ({ notes }) => [choice(`Shorten the note${GP}`, () => notes.forEach(n => {
    n.end = n.start + Math.min((n.end - n.start) * 0.45, 0.18);
    n.preciseLength = true;
    delete n.fx.staccato;
  }))],
  // To the next note on its string, as playback rings it (articulations.js).
  'editor.effect.letRing': ({ lane, notes }) => {
    const grid = laneGrid(lane);
    return [choice(`Extend the note${GP}`, () => notes.forEach(n => {
      const end = letRingEnd(n, nextOnString(lane, n)?.start ?? Infinity, duration());
      n.end = Math.max(n.end, grid.length ? Math.min(gridLine(end, grid), end) : end);
      delete n.fx.letRing;
    }))];
  },
  'marker.anchor-out-of-reach': ({ lane, notes, tuning }) => {
    const out = [];
    if (notes.some(typed)) out.push(choice('Remove the typed fingers', () => clearFingers(notes)));
    const columns = columnsOf(lane, notes), hand = columns.length === 1 ? handForFingers(lane, columns[0], tuning) : null;
    if (hand) out.push(choice(`Move the hand to fret ${hand.fret}`, () => setHand(lane, hand.t, hand.fret)));
    return out;
  },
  'export.tone-outside-song': ({ lane, row }) => {
    const id = row.target?.startsWith('marker:') ? row.target.slice(7) : null;
    const marker = (lane.toneMarkers || []).find(m => m.id === id);
    if (!marker) return [];
    const before = marker.t < 0;
    return [choice(before ? 'Move the tone switch to the song start' : 'Delete the tone switch', () => {
      lane.toneMarkers = before ? lane.toneMarkers.map(m => (m === marker ? { ...m, t: 0 } : m))
        : lane.toneMarkers.filter(m => m !== marker);
      lane.toneMarkers = normalizeToneMarkers(lane.toneMarkers, duration());
    })];
  },
  // The export keeps the last section on a bar; the others there are never exported.
  'export.section-collision': ({ lane, row }) => {
    const id = row.target?.startsWith('marker:') ? row.target.slice(7) : null;
    const markers = S.state?.sectionMarkers || [], kept = markers.find(m => m.id === id);
    if (!kept) return [];
    const bar = (t) => withTiming(timingIdOf(lane), () => snapBar(t));
    const others = markers.filter(m => m !== kept && m.sectionType !== 'end' && Math.abs(bar(m.t) - bar(kept.t)) < EPS);
    if (!others.length) return [];
    return [choice(others.length > 1 ? 'Delete the other sections on this bar' : 'Delete the other section on this bar', () => {
      S.state.sectionMarkers = normalizeSectionMarkers(markers.filter(m => !others.includes(m)), duration());
      sectionMarkersChanged();
    })];
  },
};

const BY_CODE = {
  // Rocksmith counts strings from the lowest: a five-string bass loses its highest.
  I36: ({ notes, tuning, maxFret }) => {
    const pin = pinWhere(notes, tuning, (s, f) => tuning.length - 1 - s < RS_BASS_STRINGS && f <= maxFret);
    return pin ? [choice('Move onto the four lowest strings', pin)] : [];
  },
  // Frets count from the nut there, from the capo here.
  fret: ({ lane, notes, tuning }) => {
    const capo = Number(lane.capo) || 0, high = notes.filter(n => n.pos && n.pos.fret + capo > RS_FRETS);
    const pin = high.length ? pinWhere(high, tuning, (s, f) => f + capo <= RS_FRETS) : null;
    return pin ? [choice(`Move to fret ${RS_FRETS} or lower`, pin)] : [];
  },
  I14: ({ notes }) => {
    const flat = notes.filter(n => n.bend && (bendCurve(n) || []).every(([, v]) => v === 0));
    return flat.length ? [choice('Remove Bend', removeBend(flat))] : [];
  },
  I35: ({ notes }) => {
    const both = notes.filter(n => n.bend && n.harmonic === 'natural');
    return both.length ? [choice('Remove Bend', removeBend(both)),
      choice('Make it a pinch harmonic', () => both.forEach(n => { n.harmonic = 'pinch'; }))] : [];
  },
  I31: ({ notes }) => {
    const legato = notes.filter(n => n.fx?.hammer && n.fx.hammer !== 'origin');
    return legato.length ? [choice('Remove the hammer-on / pull-off', () => legato.forEach(n => {
      const value = fxValue(n, 'hammer', false);
      if (value) n.fx.hammer = value; else delete n.fx.hammer;
    }))] : [];
  },
  I27: ({ lane, notes }) => notes.some(typed) ? [choice('Reset fingering', () => clearFingers(columnsOf(lane, notes).flatMap(c => c.notes)))] : [],
  I28: ({ lane, notes }) => notes.some(typed) ? [choice('Reset fingering', () => clearFingers(columnsOf(lane, notes).flatMap(c => c.notes)))] : [],
  I20: ({ lane, notes, tuning }) => {
    const columns = columnsOf(lane, notes), out = [];
    if (notes.some(typed)) out.push(choice('Reset fingering', () => clearFingers(columns.flatMap(c => c.notes))));
    const hand = columns.length === 1 ? handForFingers(lane, columns[0], tuning) : null;
    if (hand) out.push(choice(`Move the hand to fret ${hand.fret}`, () => setHand(lane, hand.t, hand.fret)));
    return out;
  },
  // A shape is one grip, so a hand change inside it is always wrong: only a saved
  // one can be deleted (the export dropped it already).
  'shape-hand': ({ lane, row }) => {
    const hold = (lane.handHolds || []).find(h => Math.abs(h.t - row.time) < SAME_ONSET);
    return hold ? [choice('Delete the hand change', () => setHand(lane, hold.t, null))] : [];
  },
  'shape-mixed': ({ lane, row }) => shapeIntruded(lane, row),
  I10: ({ lane, row }) => phraseOffTie(lane, row),
  I01: ({ lane, row }) => applauseEnd(lane, row),
};

// The fixes of one issue row, [] when it has none here.
export function issueFixes(lane, row) {
  const make = BY_KEY[row.key] || (row.code && BY_CODE[row.code]);
  if (!make || !lane?.notes) return [];
  const notes = (row.notes || []).filter(n => lane.notes.includes(n));
  const needsNotes = !['export.tone-outside-song', 'export.section-collision'].includes(row.key)
    && !['shape-hand', 'shape-mixed', 'I10', 'I01'].includes(row.code);
  if (needsNotes && !notes.length) return [];
  return make({ lane, row, notes, tuning: laneFretTuning(lane), maxFret: laneFretCount(lane) });
}
