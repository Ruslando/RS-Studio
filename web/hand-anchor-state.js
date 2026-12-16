// The saved hand is a sequence of changes, shared by editing, loading and export.
import { chordColumns, slideLanding } from './voicing-core.js';

export const HAND_ANCHOR_VERSION = 1;
const EPS = 1e-6;

export function handAnchorAt(holds, time) {
  let active = null;
  for (const hold of holds || []) if (hold.t <= time + EPS && (!active || hold.t >= active.t)) active = hold;
  return active;
}

export function nearestHandStart(notes, time) {
  const starts = chordColumns(notes).map(c => c.t0);
  return starts.reduce((best, t) => best == null || Math.abs(t - time) < Math.abs(best - time) ? t : best, null);
}

// `moves`: where the engine itself moves the hand (engineHandMoves). The hand is one
// value at a time: a saved change where the engine moves the hand takes the engine's
// value, and the engine's move counts as the hand in force for the changes after it.
export function normalizeHandAnchors(notes, holds = [], initial = null, moves = null) {
  const columns = chordColumns(notes), starts = columns.map(c => c.t0);
  if (!starts.length) return [];
  const ordered = (Array.isArray(holds) ? holds : []).filter(h => h && typeof h === 'object')
    .sort((a, b) => Number(a.t) - Number(b.t));
  const byTime = new Map();
  for (const hold of ordered) {
    if (!Number.isFinite(Number(hold.t)) || !Number.isInteger(Number(hold.fret)) || Number(hold.fret) < 1) continue;
    const t = starts.find(t => t >= Number(hold.t) - EPS);
    if (t == null) continue;
    byTime.set(t, { ...hold, id: hold.id || `anchor_${t}`, t, fret: Number(hold.fret) });
  }
  if (!byTime.has(starts[0])) byTime.set(starts[0], {
    id: `anchor_start_${notes.find(n => n.start === starts[0])?.id || starts[0]}`,
    t: starts[0], fret: Math.max(1, Math.round(initial ?? ordered.find(h => Number.isInteger(Number(h.fret)) && Number(h.fret) > 0)?.fret ?? 1) || 1),
  });
  // A change is redundant when it repeats the hand in force there, unless a slide
  // moved the hand since the previous change. Dropping is permanent, and a slide's
  // landing moves with the hand before it (or is unknown while a note it slides
  // through has no position yet), so an edit there could make it a real change again.
  const out = [], ids = new Set();
  let fret = null, landing = null, slid = false;
  columns.forEach((column, i) => {
    const hold = byTime.get(column.t0), inForce = landing ?? fret, move = moves?.get(column.t0);
    fret = inForce;
    // A `stay` is kept as it is a choice, not a change: it holds the hand in force.
    if (hold?.stay) hold.fret = inForce ?? hold.fret;
    else if (hold && move != null) hold.fret = move;
    if (hold && (hold.stay || slid || hold.fret !== inForce)) {
      const base = String(hold.id);
      let id = base, suffix = 1;
      while (ids.has(id)) id = `${base}_${suffix++}`;
      hold.id = id; ids.add(id); out.push(hold); fret = hold.fret; slid = false;
    } else if (move != null) { fret = move; slid = false; }
    const single = column.notes.length === 1 ? column.notes[0] : null;
    landing = single && fret != null ? slideLanding(single, columns[i + 1], fret, n => n.pos) : null;
    if (landing != null || (single?.slide && (!single.pos || columns[i + 1]?.notes.some(n => !n.pos)))) slid = true;
  });
  return out;
}

// Capture the current answer once. Slide travel is an animation of this hand,
// not an extra draggable change in the middle of a note.
export function initialHandAnchors(notes, seats, existing = []) {
  const changes = [], columns = chordColumns(notes);
  // Against the hand in force, a slide's landing included: a landing is no change.
  let hand = null, landing = null;
  columns.forEach((column, i) => {
    const inForce = landing ?? hand;
    const seat = column.notes.map(n => seats.get(n)).find(Number.isFinite);
    const fret = seat == null ? inForce ?? 1 : Math.max(1, Math.round(seat));
    hand = fret;
    const single = column.notes.length === 1 ? column.notes[0] : null;
    landing = single ? slideLanding(single, columns[i + 1], fret, n => n.pos) : null;
    if (fret !== inForce) changes.push({ id: existing.find(h => Math.abs(h.t - column.t0) < EPS)?.id
      || `anchor_${column.notes[0].id || column.t0}`, t: column.t0, fret });
  });
  return normalizeHandAnchors(notes, changes);
}

// The engine's own hand moves in `inForce` (handAnchorsInForce): a typed index finger
// or a grip the hand cannot play. Slide landings are normalizeHandAnchors' own.
export const engineHandMoves = (inForce = []) =>
  new Map(inForce.filter(h => h.implicit && !String(h.id).startsWith('slide_')).map(h => [h.t, h.fret]));

export function changedHandAnchor(notes, holds, time, fret, id) {
  const current = normalizeHandAnchors(notes, holds);
  const t = nearestHandStart(notes, time);
  if (t == null) return current;
  const existing = current.find(h => Math.abs(h.t - t) < EPS);
  if (fret == null && existing === current[0]) return current;
  const next = current.filter(h => Math.abs(h.t - t) >= EPS);
  if (fret != null) next.push({ id: existing?.id || id || `anchor_${t}`, t, fret });
  return normalizeHandAnchors(notes, next, current[0]?.fret);
}

// Removing the hand change on a column: the hand before it stays, even where a grip
// or a typed index finger would move it (a `stay`); the notes then report a conflict.
// The start position cannot be removed.
export function stayedHandAnchor(notes, holds, time, id) {
  const current = normalizeHandAnchors(notes, holds);
  const t = nearestHandStart(notes, time);
  if (t == null || !current.length || t <= current[0].t + EPS) return current;
  const before = handAnchorAt(current.filter(h => h.t < t - EPS), t);
  const existing = current.find(h => Math.abs(h.t - t) < EPS);
  return normalizeHandAnchors(notes, [...current.filter(h => h !== existing),
    { id: existing?.id || id || `anchor_${t}`, t, fret: before.fret, stay: true }], current[0].fret);
}

export function movedHandAnchor(notes, holds, id, time) {
  const current = normalizeHandAnchors(notes, holds);
  const hold = current.find(h => h.id === id);
  if (!hold || hold === current[0]) return current;
  const t = nearestHandStart(notes, time);
  // The initial value stays visible and cannot be replaced by dragging another flag.
  if (t == null || t <= current[0].t + EPS) return current;
  return normalizeHandAnchors(notes, [...current.filter(h => h.id !== id && Math.abs(h.t - t) >= EPS), { ...hold, t }], current[0].fret);
}
