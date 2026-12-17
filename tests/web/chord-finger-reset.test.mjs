import assert from 'node:assert/strict';
import { mockImport, mockEditor } from './mock-import.mjs';
import {
  applyHandAnchors, arrangedNotes, chordColumns, clearChangedChordFingers, handAnchorsInForce, handProfileForTuning,
  isChosenFinger, keepVoicing, normalizeOverrideInfluence, overrideFlow, placeNote, voiceNotesFingered,
} from '../../web/voicing-core.js';

const tuning = [64, 59, 55, 50, 45, 40]; // 0=e, 1=B, 2=G, 3=D, 4=A, 5=E
const mk = (id, s, f, extra = {}) => ({
  id, start: 0, end: 1, pitch: tuning[s] + f,
  pos: { string: s, fret: f },
  ...extra,
});
const snap = (notes) => notes.map((n) => ({ ...n }));

// 1. Adding a note to a chord with saved fingers drops the stale fingers so the
//    new chord gets its default fingering (e.g. Em + G1 -> E major: 2-3-1, not 1-2-1).
{
  const a = mk('a', 4, 2, { finger: 1 });
  const b = mk('b', 3, 2, { finger: 2 });
  const prev = snap([a, b]);
  const c = mk('c', 2, 1);
  const curr = [a, b, c];
  assert.equal(clearChangedChordFingers(prev, curr), true);
  assert.equal(a.finger, undefined);
  assert.equal(b.finger, undefined);
  assert.equal(c.finger, undefined);
  const solved = voiceNotesFingered(curr, tuning, Infinity, {
    instrument: 'electric',
    holds: [{ id: 'h0', t: 0, fret: 2 }],
    anchorChanges: true,
  });
  assert.deepEqual(
    [solved.fingers.get(a), solved.fingers.get(b), solved.fingers.get(c)],
    [2, 3, 1],
    'E major gets its default 2-3-1 fingering instead of keeping Em 1-2 + 1',
  );
}

// 2. Partial C major (A3=F2, D2=F1) + B1 -> default C major fingering (3-2-1).
{
  const a = mk('a', 4, 3, { finger: 2 });
  const b = mk('b', 3, 2, { finger: 1 });
  const prev = snap([a, b]);
  const c = mk('c', 1, 1);
  assert.equal(clearChangedChordFingers(prev, [a, b, c]), true);
  const solved = voiceNotesFingered([a, b, c], tuning, Infinity, { instrument: 'electric' });
  assert.deepEqual([solved.fingers.get(a), solved.fingers.get(b), solved.fingers.get(c)], [3, 2, 1]);
}

// 3. Clearing pos.finger / pos.fingerOnly replaces pos without mutating the snapshot.
{
  const a = mk('a', 4, 2, { pos: { string: 4, fret: 2, scope: 'local', finger: 1, fingerOnly: true } });
  const b = mk('b', 3, 2, { pos: { string: 3, fret: 2, scope: 'local', finger: 2 } });
  const prev = snap([a, b]);
  const prevPosA = prev[0].pos;
  const c = mk('c', 2, 1);
  assert.equal(clearChangedChordFingers(prev, [a, b, c]), true);
  assert.equal('finger' in a.pos, false);
  assert.equal('fingerOnly' in a.pos, false);
  assert.equal('finger' in b.pos, false);
  assert.equal(prevPosA.finger, 1, 'undo snapshot pos object is not mutated');
}

// 4. Removing a note from a chord clears fingers on the remaining notes.
{
  const a = mk('a', 4, 2, { finger: 2 });
  const b = mk('b', 3, 2, { finger: 3 });
  const c = mk('c', 2, 1, { finger: 1 });
  const prev = snap([a, b, c]);
  assert.equal(clearChangedChordFingers(prev, [a, b]), true);
  assert.equal(a.finger, undefined);
  assert.equal(b.finger, undefined);
}

// 5. Repitching or moving a note in a chord clears fingers on the whole chord.
{
  const a = mk('a', 4, 2, { finger: 1 });
  const b = mk('b', 3, 2, { finger: 2 });
  const prev = snap([a, b]);
  b.pos = { string: 3, fret: 3 };
  b.pitch = tuning[3] + 3;
  assert.equal(clearChangedChordFingers(prev, [a, b]), true);
  assert.equal(a.finger, undefined, 'untouched chord member also loses stale finger');
  assert.equal(b.finger, undefined);
}

// 6. Unchanged chords (typing a finger, moving in time, resizing) keep fingers.
{
  const a = mk('a', 4, 2, { finger: 1 });
  const b = mk('b', 3, 2, { finger: 2 });
  const prev = snap([a, b]);
  a.start = 2; a.end = 3.5;
  b.start = 2; b.end = 3.5;
  a.finger = 3;
  assert.equal(clearChangedChordFingers(prev, [a, b]), false);
  assert.equal(a.finger, 3);
  assert.equal(b.finger, 2);
}

// 7. Brand-new pasted chord in empty space keeps its fingers; a note pasted onto
//    an existing chord clears fingers on the merged chord.
{
  const existing = mk('e', 4, 2, { finger: 1 });
  const prev = snap([existing]);
  const freshA = mk('f1', 4, 5, { start: 4, end: 5, finger: 1 });
  const freshB = mk('f2', 3, 7, { start: 4, end: 5, finger: 3 });
  const merged = mk('m', 2, 1, { start: 0, end: 1, finger: 2 });
  assert.equal(clearChangedChordFingers(prev, [existing, merged, freshA, freshB]), true);
  assert.equal(freshA.finger, 1, 'brand-new chord keeps its pasted fingers');
  assert.equal(freshB.finger, 3);
  assert.equal(existing.finger, undefined, 'merged chord clears existing finger');
  assert.equal(merged.finger, undefined, 'merged chord clears added finger');
}

// 8. End-to-end through edit.js (addNoteOnBoard + doDelete + undo).
const noop = () => {};
const lane = {
  id: 'guitar', instrument: 'electric', tuning: 'standard', visible: true,
  handAnchorVersion: 1,
  handHolds: [{ id: 'h0', t: 0, fret: 2 }],
  notes: [
    mk('a', 4, 2, { finger: 1 }),
    mk('b', 3, 2, { finger: 2 }),
  ],
};
const lanes = [lane];
const S = {
  state: { editLanes: lanes, lanes, metadata: {}, grid: {}, duration: 10 },
  selection: new Set(), clipboard: [], clipboardSrc: [], undoStack: [], redoStack: [], voicingRevision: 0,
};
let id = 0;
const saved = { window: globalThis.window, CustomEvent: globalThis.CustomEvent };
try {
  globalThis.window = new EventTarget();
  globalThis.CustomEvent = class extends Event {};
  const tab = await mockImport(new URL('../../web/lane-fingering.js', import.meta.url), {
    './store.js': { S },
    './song-bars.js': { songBarStarts: () => [0, 4, 8] },
    './timing.js': { onLiveTiming: () => true },
    './grid-read.js': { minDur: () => 0.1 },
    './save-state.js': { withoutDirtying: (write) => write(noop) },
    './voicing-core.js': { applyHandAnchors, arrangedNotes, chordColumns, handAnchorsInForce, handProfileForTuning, isChosenFinger, keepVoicing, voiceNotesFingered },
  }, { './lane-tuning.js': true, './constants.js': true, './tunings.js': true, './util.js': true, './fretboard-cache.js': true });

  const edit = await mockEditor({
    './store.js': { S, setSelection: (set) => { S.selection = set; } },
    './dom.js': { undoMI: null, redoMI: null },
    './lane-fingering.js': tab,
    './tablature.js': { refreshTabIfOpen: noop },
    './song-bars.js': { songBarStarts: () => [0, 4, 8] },
    './lanes.js': {
      editLanes: () => lanes, activeLane: () => lane, targetLane: () => lane,
      canEditLane: () => true, laneOf: (n) => lanes.find((l) => l.notes.includes(n)),
      renderLanes: noop, refreshCounts: noop, applyLaneVolume: noop,
    },
    './grid-controls.js': { currentGridState: () => ({}), gridOffset: () => 0, restoreGridState: noop },
    './grid-read.js': { snap: (t) => t, snapStrayNotes: noop },
    './timing.js': { timingSnapshot: () => ({}), restoreTimingSnapshot: noop, eachTiming: (ls, cb) => cb(ls) },
    './references.js': {
      wholeBoxOf: () => null, lockedReferenceSnapshot: () => [], lockedReferenceFault: () => null,
      reconcileReferences: noop, dropFingering: (n) => { delete n.pos; delete n.arrangement; delete n.finger; },
    },
    './marker-clipboard.js': { hasMarkerSelection: () => false, hasMarkerClip: () => false, forgetMarkerClip: noop, clearMarkerSelection: noop, deleteMarkers: () => false },
    './note-motion.js': { animateNoteChanges: noop, clearNoteMotion: noop },
    './tracing.js': { clearMatches: noop },
    './repaint.js': { draw: noop },
    './save-state.js': { refreshSaveState: noop },
    './voicing.js': { chordColumns, normalizeOverrideInfluence, overrideFlow, placeNote, voiceNotesFingered },
    './ids.js': { nid: () => `new${++id}` },
    './notify.js': { toast: noop },
  }, {
    './util.js': true, './note-effects.js': true, './shapes.js': true,
    './lane-tuning.js': true, './constants.js': true, './tunings.js': true,
    './voicing-core.js': true,
  });

  const added = edit.addNoteOnBoard(lane, 2, 1, 0, 1);
  assert.ok(added);
  assert.ok(lane.notes.every((n) => n.finger == null), 'adding a note on the board clears stale chord fingers');
  const afterAdd = await tab.laneFingering(lane);
  const byString = new Map(lane.notes.map((n) => [afterAdd.voiced.get(n).string, afterAdd.fingers.get(n)]));
  assert.deepEqual([byString.get(4), byString.get(3), byString.get(2)], [2, 3, 1], 'E major gets default 2-3-1 fingering');

  // Undo restores the original chord and its fingers.
  edit.undo();
  assert.equal(lane.notes.length, 2);
  assert.deepEqual(lane.notes.map((n) => n.finger), [1, 2], 'undo restores original chord fingers');

  // Redo, then delete the added note -> remaining Em chord clears any fingers too.
  edit.redo();
  lane.notes[0].finger = 2; lane.notes[1].finger = 3; lane.notes[2].finger = 1;
  S.selection = new Set([lane.notes[2]]);
  edit.doDelete();
  assert.equal(lane.notes.length, 2);
  assert.ok(lane.notes.every((n) => n.finger == null), 'deleting a note from a chord clears stale fingers');
  const afterDel = await tab.laneFingering(lane);
  // The E major moved the hand to 1 and that hand stays until the next change, so the
  // Em left behind is fingered from 1.
  assert.deepEqual(lane.handHolds.map(h => h.fret), [1], 'the hand the E major set stays');
  assert.deepEqual(lane.notes.map((n) => afterDel.fingers.get(n)), [2, 3], 'remaining Em chord gets the default fingering from that hand');
} finally {
  Object.assign(globalThis, saved);
}

console.log('chord-finger-reset: ok');
