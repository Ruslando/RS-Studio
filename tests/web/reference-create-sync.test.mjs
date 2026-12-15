import assert from 'node:assert/strict';
import { mockImport } from './mock-import.mjs';
import { configureEditHistory, undo } from '../../web/edit-history.js';
import { EFFECT_FIELDS, copyEffects } from '../../web/note-effects.js';
import { beatShape, effectSig, inRefBox, occurrenceBox, shiftOf, spanAt } from '../../web/reference-core.js';
import { referenceHands, referenceHandSig, mirrorReferenceHands, handsFollowNotes } from '../../web/reference-hands.js';

const noop = () => {};
const clock = { beatAt: t => t, timeAt: t => t };
let uid = 0;
let choice = 'confirm';

const lane = {
  id: 'guitar',
  visible: true,
  handAnchorVersion: 1,
  handHolds: [
    { id: 'h0', t: 0, fret: 2 },
    { id: 'h2', t: 4, fret: 7 },
  ],
  notes: [
    // Occurrence 0 (fret 2, pos string 4 / fret 2, finger 1)
    { id: 'a1', start: 0, end: 0.8, pitch: 52, pos: { string: 4, fret: 2 }, finger: 1 },
    { id: 'a2', start: 0, end: 0.8, pitch: 59, pos: { string: 3, fret: 4 }, finger: 3 },
    // Unrelated note between occurrences (should keep fret 2)
    { id: 'mid', start: 2, end: 2.8, pitch: 50, pos: { string: 4, fret: 0 } },
    // Occurrence 1 (selected: fret 7, pos string 5 / fret 7, finger 1)
    { id: 'b1', start: 4, end: 4.8, pitch: 52, pos: { string: 5, fret: 7 }, finger: 1 },
    { id: 'b2', start: 4, end: 4.8, pitch: 59, pos: { string: 4, fret: 9 }, finger: 3 },
  ],
  refBoxes: {},
};

const S = {
  state: {
    duration: 16,
    spec: { midi_low: 36, midi_high: 84 },
    editLanes: [lane],
    lanes: [lane],
    metadata: {},
    grid: {},
  },
  selection: new Set([lane.notes[3], lane.notes[4]]),
  undoStack: [],
  redoStack: [],
  voicingRevision: 0,
};

const refs = await mockImport(new URL('../../web/references.js', import.meta.url), {
  './lane-state.js': { canEditLane: () => true, laneShown: () => true },
  './reference-clock.js': { laneClock: () => clock, boxMinIn: () => 0.1 },
  './constants.js': { stageUi: () => '' },
  './dom.js': { scroll: null, sctx: null },
  './dialog.js': { confirmChoice: async () => choice },
  './repaint.js': { draw: noop },
  './icons.js': { stageIcon: () => ({}) },
  './geometry.js': { pitchAt: () => 0, timeAt: () => 0, xOf: () => 0, yOf: () => 0 },
  './grid-read.js': { segStep: () => 0.25, snap: t => t, timingSegments: () => [] },
  './timing.js': { timingData: () => ({}), timingIdOf: () => 'main' },
  './note-issues.js': { gridLine: t => t, offGrid: () => false },
  './ids.js': { nid: () => `id_${++uid}` },
  './lanes.js': { editLanes: () => [lane], laneOf: n => (lane.notes.includes(n) ? lane : null), refreshCounts: noop },
  './note-effects.js': { EFFECT_FIELDS, copyEffects },
  './lane-fingering.js': { laneFingering: async () => {} },
  './reference-hands.js': { referenceHands, referenceHandSig, mirrorReferenceHands, handsFollowNotes },
  './notify.js': { toast: noop },
  './reference-core.js': { beatShape, effectSig, inRefBox, occurrenceBox, shiftOf, spanAt },
  './stage-paint.js': { PAINT: { ref: '#fff', hint: '#888' }, WASH: 0.1, halo: () => '#000' },
  './store.js': { S },
  './util.js': { clamp: v => v, hexA: v => v },
  './zone-frame.js': { paintZoneFrame: noop, paintZoneLabel: noop, reserveZoneLabels: noop, zoneFrameEdge: noop },
  './marker-rails.js': { railsBottom: () => 0 },
});

const saved = { window: globalThis.window, CustomEvent: globalThis.CustomEvent };
try {
  globalThis.window = new EventTarget();
  globalThis.CustomEvent = class extends Event {};
  configureEditHistory({
    S,
    activeLane: () => lane,
    editLanes: () => [lane],
    currentGridState: () => ({}),
    gridOffset: () => 0,
    timingSnapshot: () => ({}),
    restoreTimingSnapshot: noop,
    restoreGridState: noop,
    eachTiming: (lanes, cb) => cb(lanes),
    snapStrayNotes: noop,
    lockedReferenceSnapshot: () => refs.lockedReferenceSnapshot(),
    lockedReferenceFault: (...args) => refs.lockedReferenceFault(...args),
    reconcileReferences: (...args) => refs.reconcileReferences(...args),
    animateNoteChanges: noop,
    clearNoteMotion: noop,
    clearMatches: noop,
    normLayerVolume: () => 1,
    applyLaneVolume: noop,
    releaseLaneSynth: noop,
    refreshCounts: noop,
    renderLanes: noop,
    refreshTabIfOpen: noop,
    refreshSaveState: noop,
    draw: noop,
    undoMI: null,
    redoMI: null,
  });

  // Link all occurrences from the 2nd (selected) occurrence.
  choice = 'confirm';
  const entry = refs.refMenuEntry([...S.selection]);
  assert.ok(entry);
  await entry.fn();

  assert.equal(lane.refBoxes[1].anchors.length, 2, 'both occurrences are linked');
  assert.deepEqual(lane.notes[0].pos, { string: 5, fret: 7 }, 'first occurrence syncs string/fret from selected copy immediately');
  assert.deepEqual(lane.notes[1].pos, { string: 4, fret: 9 }, 'chord upper note syncs string/fret immediately');
  assert.deepEqual(
    lane.handHolds.map(h => [h.t, h.fret]),
    [[0, 7], [2, 2], [4, 7]],
    'first occurrence immediately gets selected hand position while intervening notes resume fret 2',
  );

  // Undo restores the unlinked state and original fingering/hands atomically.
  undo();
  assert.deepEqual(lane.refBoxes, {});
  assert.deepEqual(lane.notes[0].pos, { string: 4, fret: 2 });
  assert.deepEqual(lane.handHolds.map(h => [h.t, h.fret]), [[0, 2], [4, 7]]);

  // Choosing "Only the selection" leaves the other occurrence untouched.
  choice = 'alternative';
  S.selection = new Set([lane.notes[3], lane.notes[4]]);
  await refs.refMenuEntry([...S.selection]).fn();
  assert.equal(lane.refBoxes[1].anchors.length, 1);
  assert.deepEqual(lane.notes[0].pos, { string: 4, fret: 2 }, 'unlinked occurrence keeps its own fingering');
  assert.deepEqual(lane.handHolds.map(h => [h.t, h.fret]), [[0, 2], [4, 7]], 'unlinked occurrence keeps its own hand position');
} finally {
  Object.assign(globalThis, saved);
}

console.log('Reference creation immediately syncs fingering and hand position across linked copies');
