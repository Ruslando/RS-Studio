// What the hand-position rail's gestures do to the lane and its undo history, with no browser:
// a drag ends in moveHandAnchor, the menu's choices in setHandAnchor.
import assert from 'node:assert/strict';
import { mockEditor } from './mock-import.mjs';
const noop = () => {};
const lane = { id: 'test', visible: true, handAnchorVersion: 1,
  notes: [5, 5, 7].map((fret, i) => ({ id: `n${i}`, pitch: 64 + fret, start: [2.13, 3.77, 5.49][i], end: [2.6, 4.2, 6][i], pos: { string: 0, fret } })),
  handHolds: [{ id: 'a0', t: 2.13, fret: 3 }, { id: 'a2', t: 5.49, fret: 5 }] };
const S = { state: { editLanes: [lane], lanes: [lane], metadata: {}, grid: {} }, selection: new Set(),
  undoStack: [], redoStack: [], voicingRevision: 0 };
let uid = 0;
const saved = { window: globalThis.window, CustomEvent: globalThis.CustomEvent };
try {
  globalThis.window = new EventTarget(); globalThis.CustomEvent = class extends Event {};
  const edit = await mockEditor({
    './store.js': { S, setSelection: set => { S.selection = set; } }, './dom.js': { undoMI: null, redoMI: null },
    './lanes.js': { activeLane: () => lane, editLanes: () => [lane], canEditLane: l => !!l,
      laneOf: n => lane.notes.includes(n) ? lane : null, refreshCounts: noop, renderLanes: noop, applyLaneVolume: noop },
    './grid-controls.js': { currentGridState: () => ({}), gridOffset: () => 0, restoreGridState: noop },
    './grid-read.js': { snapStrayNotes: noop },
    './timing.js': { timingSnapshot: () => ({}), restoreTimingSnapshot: noop, eachTiming: (lanes, cb) => cb(lanes) },
    './references.js': { wholeBoxOf: () => null, lockedReferenceSnapshot: () => [], lockedReferenceFault: () => null, reconcileReferences: noop, dropFingering: noop },
    './note-motion.js': { animateNoteChanges: noop, clearNoteMotion: noop }, './tracing.js': { clearMatches: noop },
    './repaint.js': { draw: noop }, './save-state.js': { refreshSaveState: noop }, './tablature.js': { refreshTabIfOpen: noop },
    './ids.js': { nid: () => `h${++uid}` }, './notify.js': { toast: noop },
  }, { './util.js': true, './note-effects.js': true, './shapes.js': true, './clipboard-fingering.js': true });
  const anchors = () => lane.handHolds.map(h => [h.t, h.fret]);

  edit.setHandAnchor(lane, 2.13, 4);                       // the menu's "4" on the initial flag
  assert.deepEqual(anchors(), [[2.13, 4], [5.49, 5]]);
  const afterMenu = S.undoStack.length;

  edit.moveHandAnchor(lane, 'a2', 3.77);                   // a drag of the second flag
  assert.deepEqual(anchors(), [[2.13, 4], [3.77, 5]]);
  assert.equal(S.undoStack.length, afterMenu + 1, 'one drag is one undo step');
  edit.undo(); assert.deepEqual(anchors(), [[2.13, 4], [5.49, 5]]);
  edit.redo(); assert.deepEqual(anchors(), [[2.13, 4], [3.77, 5]]);

  edit.setHandAnchor(lane, 3.77, null);                    // "Delete hand position" / the Delete key
  assert.deepEqual(anchors(), [[2.13, 4]]);
  edit.undo(); assert.deepEqual(anchors(), [[2.13, 4], [3.77, 5]]);

  const count = S.undoStack.length;
  edit.setHandAnchor(lane, 2.13, null);                    // the initial value has no effect
  edit.moveHandAnchor(lane, 'a0', 3.77);
  assert.deepEqual(anchors(), [[2.13, 4], [3.77, 5]]);
  assert.equal(S.undoStack.length, count, 'a refused edit leaves no undo step');
} finally { Object.assign(globalThis, saved); }
console.log('hand anchor edits: menu, drag, delete, undo and redo passed');
