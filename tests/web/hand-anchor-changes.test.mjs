import assert from 'node:assert/strict';
import { voiceNotesFingered } from '../../web/voicing-core.js';
import { changedHandAnchor, handAnchorAt, initialHandAnchors, movedHandAnchor, nearestHandStart, normalizeHandAnchors } from '../../web/hand-anchor-state.js';
import { noteHandAnchors, pasteHandAnchors } from '../../web/clipboard-fingering.js';
import { handsFollowNotes, mirrorReferenceHands, noteHands, referenceHands } from '../../web/reference-hands.js';

const tuning = [64, 59, 55, 50, 45, 40];
const notes = [5, 5, 7].map((fret, i) => ({ id: `n${i}`, pitch: 64 + fret, start: [.13, .77, 1.49][i],
  end: [.6, 1.2, 2][i], pos: { string: 0, fret } }));
const raw = notes.map((n, i) => ({ id: `a${i}`, t: n.start, fret: [3, 3, 5][i] }));
const anchors = normalizeHandAnchors(notes, raw);
assert.deepEqual(anchors.map(h => [h.t, h.fret]), [[.13, 3], [1.49, 5]]);
const changed = changedHandAnchor(notes, anchors, .13, 4);
assert.deepEqual(notes.map(n => handAnchorAt(changed, n.start).fret), [4, 4, 5]);
const solve = holds => voiceNotesFingered(notes, tuning, Infinity, { holds, anchorChanges: true });
const found = solve(changed);
assert.deepEqual(notes.map(n => found.seats.get(n)), [4, 4, 5], 'a changed anchor owns the full range');
assert.deepEqual(notes.map(n => found.voiced.get(n)), notes.map(n => n.pos), 'hand edits never move placed notes');
assert.equal(found.handConflicts.size, 0);
assert.deepEqual(initialHandAnchors(notes, solve(anchors).seats, raw), anchors, 'migration captures only actual changes');
assert.deepEqual(normalizeHandAnchors(notes, JSON.parse(JSON.stringify(changed))), changed);

const removed = changedHandAnchor(notes, changed, 1.49, null);
assert.deepEqual(notes.map(n => handAnchorAt(removed, n.start).fret), [4, 4, 4]);
assert.deepEqual(changedHandAnchor(notes, removed, .13, null), removed, 'the initial value cannot be removed');
assert.deepEqual(movedHandAnchor(notes, changed, changed[0].id, 1.49), changed, 'the initial value cannot move');
assert.equal(nearestHandStart(notes, .83), .77, 'dragging uses actual off-grid onsets');
const moved = movedHandAnchor(notes, changed, changed[1].id, .83);
assert.deepEqual(moved.map(h => [h.t, h.fret]), [[.13, 4], [.77, 5]]);
assert.deepEqual(movedHandAnchor(notes, moved, moved[1].id, .13), moved, 'dragging cannot replace the initial value');
const occupied = [...anchors, { id: 'later', t: .77, fret: 2 }].sort((a, b) => a.t - b.t);
assert.deepEqual(movedHandAnchor(notes, occupied, 'a2', .77).map(h => [h.id, h.t, h.fret]),
  [['a0', .13, 3], ['a2', .77, 5]], 'a dragged flag replaces the occupied destination');
assert.deepEqual(normalizeHandAnchors([], anchors), []);
const duplicateIds = normalizeHandAnchors(notes, raw.map(h => ({ ...h, id: 'old-duplicate' })));
assert.equal(new Set(duplicateIds.map(h => h.id)).size, duplicateIds.length, 'legacy duplicate ids cannot make two flags move or delete together');
assert.deepEqual(normalizeHandAnchors(notes, duplicateIds), duplicateIds);

const unreachable = changedHandAnchor(notes, anchors, .13, 15);
const invalid = solve(unreachable);
assert.deepEqual(notes.map(n => invalid.seats.get(n)), [15, 15, 5], 'an unreachable hand cannot silently choose another anchor');
assert.equal(invalid.handConflicts.size, 2);
const longReach = { ...notes[0], pitch: tuning[0] + 10, pos: { string: 0, fret: 10 } };
const extended = voiceNotesFingered([longReach], tuning, Infinity, {
  holds: [{ t: longReach.start, fret: 1 }], anchorChanges: true,
});
assert.equal(extended.seats.get(longReach), 1, 'a reach beyond six frets preserves the chosen hand');
assert.equal(extended.handConflicts.size, 0, 'long reaches are no longer rejected by the six-fret policy');
notes[0].finger = 4;
const typed = solve(changed);
assert.equal(typed.seats.get(notes[0]), 4);
assert.equal(typed.fingers.get(notes[0]), 4);
assert.ok(typed.handConflicts.has(notes[0]), 'an explicit incompatible finger is reported');
notes[0].finger = 1;
const indexed = solve(changed);
assert.deepEqual(notes.map(n => indexed.seats.get(n)), [5, 5, 5], 'a placed index finger moves the hand until the next change');
assert.equal(indexed.handConflicts.size, 0);
delete notes[0].finger;
const open = { id: 'open', start: .77, end: 1.2, pitch: 64, pos: { string: 0, fret: 0 } };
const openFound = voiceNotesFingered([notes[0], open, notes[2]], tuning, Infinity, { holds: changed, anchorChanges: true });
assert.equal(openFound.seats.get(open), 4, 'open strings retain the active hand');

assert.deepEqual([...noteHandAnchors(notes, anchors, true).values()], [3, 3, 5], 'copies capture inherited hand values');
const target = { handAnchorVersion: 1, notes: [...notes, { ...notes[2], id: 'tail', start: 3, end: 4 }], handHolds: anchors };
let uid = 0;
pasteHandAnchors(target, [{ handAnchor: 6 }], [{ start: .77, end: 1.2 }], () => `p${++uid}`);
assert.deepEqual(target.handHolds.map(h => [h.t, h.fret]), [[.13, 3], [.77, 6], [1.49, 5]], 'pasting preserves later changes');
const within = { handAnchorVersion: 1, notes: target.notes, handHolds: [anchors[0]] };
pasteHandAnchors(within, [{ handAnchor: 4 }], [{ start: .77, end: 1.2 }], () => `p${++uid}`);
assert.deepEqual(within.handHolds.map(h => [h.t, h.fret]), [[.13, 3], [.77, 4], [1.49, 3]], 'the previous target hand resumes after a pasted range');

const clock = { beatAt: t => t, timeAt: t => t };
const lane = { handAnchorVersion: 1, notes: [0, 4, 8].map((start, i) => ({ id: `r${i}`, start, end: start + .8, pitch: 69 })),
  handHolds: [{ id: 'start', t: 0, fret: 3 }, { id: 'source', t: 4, fret: 5 }] };
const box = { t0: 8, t1: 9, pLo: 69, pHi: 69 };
const pattern = referenceHands(lane.notes, lane.handHolds, box, 8, clock, .1, true);
assert.equal(pattern[0].fret, 5);
assert.equal(pattern[0].inherited, true, 'a reference carries the hand active at its first note');
const group = { rt0: 0, rt1: 1, pLo: 69, pHi: 69, anchors: [0, 8] };
mirrorReferenceHands(lane, group, 1, [{ dt: 0, fret: 4 }], clock, .1, () => `r${++uid}`);
assert.equal(handAnchorAt(lane.handHolds, 8).fret, 4);
assert.equal(handAnchorAt(lane.handHolds, 4).fret, 5, 'editing an inherited reference value does not delete the preceding change');
// Off-grid copies: the source's note sits 178 µs later than the copy's. The change
// lands on the copy's same note, not on the one after it.
const offGrid = { handAnchorVersion: 1, notes: [0, .5, 10, 10.4998].map((start, i) => ({ id: `o${i}`, start, end: start + .2, pitch: 69 })),
  handHolds: [{ id: 'o-start', t: 0, fret: 3 }] };
const offGroup = { rt0: 0, rt1: 1, pLo: 69, pHi: 69, anchors: [0, 10] };
mirrorReferenceHands(offGrid, offGroup, 1, [{ dt: .500178, fret: 7 }], clock, .1, () => `o${++uid}`);
assert.equal(offGrid.handHolds.find(h => h.fret === 7)?.t, 10.4998, 'a mirrored change sits on the copy\'s own attack');
// 5, slide landing on 7, 5 again: the second 5 survives while a slide note has no position yet.
const slid = [5, 7, 5].map((f, i) => ({ id: `s${i}`, pitch: 64 + f, start: i, end: i + .5, pos: { string: 0, fret: f } }));
slid[0].slide = 'shift';
const back = [{ id: 'first', t: 0, fret: 5 }, { id: 'again', t: 1, fret: 5 }];
for (const i of [null, 0, 1]) {
  const edited = slid.map((n, j) => j === i ? { ...n, pos: undefined } : n);
  assert.equal(normalizeHandAnchors(edited, back).length, 2, `note ${i} unplaced`);
}
// Moving any note rebuilds the changes; one back to 5 on or after the landing survives.
for (const t of [1, 2]) {
  const moving = { notes: [...slid, { id: 's3', pitch: 67, start: 3, end: 3.5, pos: { string: 0, fret: 3 } }],
    handHolds: [back[0], { ...back[1], t }] };
  const hands = noteHands(moving);
  moving.notes[3].start += .1;
  assert.deepEqual(normalizeHandAnchors(moving.notes, handsFollowNotes(moving, hands, () => 'x')).map(h => [h.t, h.fret]),
    [[0, 5], [t, 5]], `moving a note keeps the change back to 5 at ${t}`);
}
// A slide's landing moves with the hand before it: a later change equal to the
// landing, but not to the previous change, survives edits before the slide.
const climb = [5, 7, 9].map((f, i) => ({ id: `c${i}`, pitch: 64 + f, start: i, end: i + .5, pos: { string: 0, fret: f } }));
climb[0].slide = 'shift';
let climbHands = normalizeHandAnchors(climb, [{ id: 'a', t: 0, fret: 5 }, { id: 'b', t: 1, fret: 6 }]);
climbHands = changedHandAnchor(climb, climbHands, 0, 4);
assert.deepEqual(changedHandAnchor(climb, climbHands, 0, 5).map(h => [h.t, h.fret]), [[0, 5], [1, 6]],
  'a change equal to the shifted landing is kept');
// Any change after a slide stays, even when two slides bring the hand back to it.
const twice = [5, 7, 5, 5].map((f, i) => ({ id: `t${i}`, pitch: 64 + f, start: i, end: i + .5, pos: { string: 0, fret: f } }));
twice[0].slide = twice[1].slide = 'shift';
assert.deepEqual(normalizeHandAnchors(twice, [{ t: 0, fret: 5 }, { t: 3, fret: 5 }]).map(h => [h.t, h.fret]), [[0, 5], [3, 5]],
  'a change after two slides is kept');
// The first capture takes a slide's landing as the hand, not as a change of its own.
assert.deepEqual(initialHandAnchors(climb, new Map(climb.map((n, i) => [n, [5, 7, 7][i]]))).map(h => [h.t, h.fret]), [[0, 5]],
  'a landing is no captured change');
// A note just before an anchored chord is its own column; the chord keeps its change.
const early = [{ id: 'e0', pitch: 67, start: 0, end: .5 }, { id: 'e1', pitch: 69, start: 1, end: 1.5 },
  { id: 'e1b', pitch: 64, start: 1, end: 1.5 }, { id: 'e2', pitch: 72, start: 2, end: 2.5 },
  { id: 'eg', pitch: 74, start: .99, end: 1.5 }];
assert.deepEqual(normalizeHandAnchors(early, [{ t: 0, fret: 3 }, { t: 1, fret: 5 }, { t: 2, fret: 8 }]).map(h => [h.t, h.fret]),
  [[0, 3], [1, 5], [2, 8]], 'an earlier note does not push a change onto the next chord');
console.log('hand changes: ranges, migration, off-grid moves, protected initial value, conflicts, clipboard and references passed');
