import assert from 'node:assert/strict';
import { mockImport, mockEditor } from './mock-import.mjs';
import { applyNoteCounterpart } from '../../web/repeat-change-details.js';
const noop = () => {};
const lane = { id: 'edit', name: 'Bass', kind: 'edit', visible: true, notes: [
  { id: 'a', start: .31, end: 1, pitch: 40, motifId: 'motif_v2_1' },
  { id: 'b', start: 7.21, end: 8, pitch: 40, shapeId: 'shape_1', shapeKind: 'handshape' },
], refBoxes: { 1: { locked: true, anchors: [.31, 7.21] } } };
const S = { state: { job: 'test', duration: 10, stems: [], editLanes: [lane], lanes: [lane], metadata: {}, grid: {} },
  selection: new Set(), undoStack: [], redoStack: [], voicingRevision: 0 };
const globals = { window: globalThis.window, CustomEvent: globalThis.CustomEvent, fetch: globalThis.fetch };
try {
  globalThis.window = new EventTarget();
  globalThis.CustomEvent = class extends Event { constructor(type) { super(type); } };
  const edit = await mockEditor({
    './store.js': { S }, './dom.js': { undoMI: null, redoMI: null },
    './note-effects.js': { FX_KEYS: [] },
    './lanes.js': { activeLane: () => lane, editLanes: () => [lane], refreshCounts: noop, renderLanes: noop, applyLaneVolume: noop },
    "./grid-controls.js": { currentGridState: () => ({}), gridOffset: () => 0, restoreGridState: noop },
    './timing.js': { timingSnapshot: () => ({}), restoreTimingSnapshot: noop },
    './references.js': { lockedReferenceSnapshot: () => [{ lane: lane.id }], lockedReferenceFault: () => null, reconcileReferences: noop },
    './note-motion.js': { animateNoteChanges: noop, clearNoteMotion: noop },
    './tracing.js': { clearMatches: noop }, './repaint.js': { draw: noop },
    './save-state.js': { refreshSaveState: noop }, './tablature.js': { refreshTabIfOpen: noop },
  }, { './util.js': true });
  const original = structuredClone(lane.notes);
  const groups = [{ id: 'repeat_1', name: 'Verse', copies: [['a'], ['b']], phraseLength: 2, offsets: [0, .5],
    done: true, ignored: [0.5, 1.25],
    variationMode: 'manual', variations: [{ id: 'variation_1', name: 'Variation A', copies: ['a'] },
      { id: 'variation_2', name: 'Variation B', copies: ['b'] }] }];
  const prev = edit.snapshotEdit();
  lane.repeatGroups = structuredClone(groups);
  edit.commitStructure(prev, { preserveTiming: true });
  assert.deepEqual(lane.notes, original, 'annotating never snaps or mirrors reference contents');
  assert.equal(S.undoStack.length, 1);
  edit.undo(); assert.deepEqual(lane.repeatGroups, [], 'undo removes grouping');
  edit.redo(); assert.deepEqual(lane.repeatGroups, groups, 'redo restores grouping');
  const rename = edit.snapshotEdit();
  lane.repeatGroups[0].name = 'Chorus';
  lane.repeatMode = 'balanced';
  edit.commitStructure(rename, { preserveTiming: true });
  edit.undo(); assert.equal(lane.repeatGroups[0].name, 'Verse', 'nested group state is independently snapshotted');
  assert.equal(lane.repeatMode, undefined, 'undo restores the prior repeat mode');
  edit.redo(); assert.equal(lane.repeatMode, 'balanced', 'redo restores the chosen repeat mode');
  edit.undo();
  assert.deepEqual(lane.notes, original);

  const fieldEdit = edit.snapshotEdit();
  applyNoteCounterpart('fx.palmMute', { fx: { palmMute: true } }, lane.notes[1]);
  edit.commit(fieldEdit, undefined, null, { preserveTiming: true });
  assert.equal(lane.notes[1].fx.palmMute, true);
  edit.undo(); assert.equal(lane.notes[1].fx, undefined, 'undo restores one applied difference');
  edit.redo(); assert.equal(lane.notes[1].fx.palmMute, true, 'redo reapplies the individual difference');
  edit.undo();

  lane.notes[0].whammy = lane.notes[1].whammy = 'dip';
  lane.notes[0].whammyPoints = [[0, 0], [.4, -1], [1, 0]];
  lane.notes[1].whammyPoints = [[0, 0], [.7, -1], [1, 0]];
  const curveEdit = edit.snapshotEdit(), priorCurve = structuredClone(lane.notes[1].whammyPoints);
  applyNoteCounterpart('whammyPoints', lane.notes[0], lane.notes[1]);
  edit.commit(curveEdit, undefined, null, { preserveTiming: true });
  assert.deepEqual(lane.notes[1].whammyPoints, lane.notes[0].whammyPoints);
  edit.undo(); assert.deepEqual(lane.notes[1].whammyPoints, priorCurve, 'undo restores the individual curve points');
  edit.redo(); assert.deepEqual(lane.notes[1].whammyPoints, lane.notes[0].whammyPoints, 'redo reapplies the common curve');
  edit.undo();
  for (const note of lane.notes) { delete note.whammy; delete note.whammyPoints; }

  let payload;
  globalThis.fetch = async (_url, options) => { payload = JSON.parse(options.body); return { ok: true }; };
  const project = await mockImport(new URL('../../web/project.js', import.meta.url), {
    './icons.js': { icon: () => '' },
    './escape-stack.js': { ESC_DEPTH: {}, registerEscapeLayer: noop },
    './store.js': { S }, './constants.js': { instrKey: () => 'bass', INSTRUMENTS: { bass: { tuning: 'standard' } } },
    './split-view.js': { savedSplitView: () => ({ open: true, review: { lane: lane.id, group: 'repeat_1' } }) },
    './project-view.js': { beginProjectView: noop, currentView: () => ({}), initProjectView: noop,
      restoreView: noop, savedView: () => null },
    './dom.js': { speedSel: { value: '1' } },
    './metadata.js': { metadataPayload: x => x, projectName: () => 'Test' },
    './marker-rails.js': { normalizedLaneFields: () => ({}) },
    './timing.js': { SONG: 'song', timingIdOf: () => 'song', timingData: () => ({ grid: {} }), timingsForSave: () => ({}) },
    './section-marker-core.js': { normalizeSectionMarkers: () => [] },
    './comment-core.js': { normalizeComments: () => [] },
    './save-state.js': { configureSaveState: noop, markSaved: noop },
    './lane-fingering.js': { laneFingering: async lane => { lane.handAnchorVersion = 1; lane.handHolds ||= []; } },
    './volume.js': { normMix: () => ({}) },
    "./lane-tuning.js": { resolveTuning: saved => saved.tuning, laneFretTuning: () => [64, 59, 55, 50, 45, 40] },
    './layer-role.js': { inferTablatureEnabled: () => true },
    './tone-marker-core.js': { withStartTone: () => [] },
  }, { './util.js': true, './motifs.js': true, './repeats-core.js': true, './voicing-core.js': true, './hand-anchor-core.js': true });
  await project.saveToServer();
  assert.equal(payload.view.split.review.group, 'repeat_1', 'project files include the open comparison');
  assert.deepEqual(payload.editLanes[0].repeatGroups, groups, 'save payload includes group names and memberships');
  assert.equal('repeatMode' in payload.editLanes[0], false, 'default fine mode is omitted from saved projects');
  const reopened = project.mapLane(payload.editLanes[0]);
  assert.deepEqual(reopened.repeatGroups, groups, 'load retains saved groups');
  assert.equal(reopened.repeatMode, undefined, 'loading default mode keeps it omitted');
  lane.repeatMode = 'whole';
  await project.saveToServer();
  assert.equal(payload.editLanes[0].repeatMode, 'whole', 'non-default repeat mode is saved per layer');
  assert.equal(project.mapLane(payload.editLanes[0]).repeatMode, 'whole', 'load restores saved repeat mode');
  delete lane.repeatMode;
  assert.deepEqual(reopened.notes.map(n => [n.id, n.start, n.end, n.motifId, n.shapeId]),
    original.map(n => [n.id, n.start, n.end, n.motifId, n.shapeId]), 'load retains imported timing and existing markings');

  // Every project generation saves its current positions, never a hidden earlier chord.
  const oldChord = [{ id: 'discarded', pitch: 30, start: 0, end: 1 }];
  for (const notes of [
    [{ id: 'fresh', pitch: 45, start: 0, end: 1, pos: { string: 4, fret: 0 } }],
    [{ id: 'current', pitch: 52, start: 0, end: 1, pos: { string: 4, fret: 7 }, written: oldChord }],
    [{ id: 'old', pitch: 52, start: 0, end: 1, auto: { string: 3, fret: 2 }, written: oldChord }],
    [{ id: 'both', pitch: 52, start: 0, end: 1, pos: { string: 4, fret: 7 }, auto: { string: 3, fret: 2 } }],
    [{ id: 'overlay', pitch: 52, start: 0, end: 1, pos: { string: 3, fret: 2 },
      arrangement: { notes: [{ pitch: 52, string: 4, fret: 7 }, { pitch: 60, string: 2, fret: 5 }] }, written: oldChord }],
  ]) {
    const input = { ...lane, notes }, beforeLoad = structuredClone(input);
    const loaded = project.mapLane(input);
    assert.deepEqual(input, beforeLoad, 'loading leaves the source payload untouched');
    assert.ok(loaded.notes.every(n => n.pos && !('auto' in n) && !('written' in n) && !('arrangement' in n)));
    const expected = notes[0].arrangement?.notes.map(n => [n.pitch, n.string, n.fret])
      || notes.map(n => [n.pitch, (n.pos || n.auto).string, (n.pos || n.auto).fret]);
    const positions = l => l.notes.map(n => [n.pitch, n.pos.string, n.pos.fret]);
    assert.deepEqual(positions(loaded), expected, 'current positions take precedence over old data');
    S.state.editLanes = [loaded];
    await project.saveToServer();
    assert.deepEqual(payload.editLanes[0].notes, loaded.notes, 'saving writes the actual loaded positions');
    assert.deepEqual(project.mapLane(payload.editLanes[0]).notes, loaded.notes, 'migration happens once and survives reopening');
  }
} finally { Object.assign(globalThis, globals); }
console.log('Repeat groups: undo, redo, save and reopen passed');
