import assert from 'node:assert/strict';
import { laneIssues, stackClusters } from '../../web/note-issues.js';

// One list, each problem tagged error or warning.
const BASS = [43, 38, 33, 28];
const note = (start, end, pitch, more = {}) => ({ id: `n${start}${pitch}`, start, end, pitch, ...more });
const kinds = (notes) => laneIssues({ notes }, BASS, 20).map((i) => [i.kind, i.tone]);
const grid = [{ t: 0, step: 1 }, { t: 2, step: 0.5 }];

assert.deepEqual(kinds([note(0, 1, 33, { fx: { dead: true } }), note(1, 2, 44)]), [], 'playable notes are fine');
// A note, not a warning: Rocksmith plays it at its time, so the export need not stop.
assert.deepEqual(laneIssues({ notes: [note(1.25, 2.25, 40)] }, BASS, 20, 0, grid)
  .map(({ kind, tone }) => [kind, tone]), [['offGrid', 'note']],
  'a grid-sized note shifted between grid lines is flagged');
assert.deepEqual(laneIssues({ notes: [note(1, 2.25, 40)] }, BASS, 20, 0, grid)
  .map(({ kind, tone }) => [kind, tone]), [['offGrid', 'note']],
  'an off-grid end is flagged even when the start is on a grid line');
assert.deepEqual(laneIssues({ notes: [note(1, 2, 40), note(2, 2.5, 41)] }, BASS, 20, 0, grid), [],
  'grid lines follow the active segment subdivision');
assert.deepEqual(laneIssues({ notes: [note(1.0002, 2.0002, 40)] }, BASS, 20, 0, grid), [],
  'a fraction of a millisecond off a line is on it');
assert.deepEqual(laneIssues({ notes: [note(1.002, 2.002, 40)] }, BASS, 20, 0, grid)
  .map(({ kind }) => kind), ['offGrid'], 'two milliseconds is not');
assert.deepEqual(laneIssues({ notes: [note(1.25, 2.25, 40, { preciseLength: true })] }, BASS, 20, 0, grid), [],
  'precise-length notes are exempt from the grid-fit warning');
const stretched = note(0, 1, 48, { pos: { string: 0, fret: 5 } });
assert.deepEqual(laneIssues({ notes: [stretched], handHolds: [{ t: 0, fret: 1 }] }, BASS, 20)
  .map(({ kind, tone }) => [kind, tone]), [['handStretch', 'note']], 'the allowed one-fret stretch is said as a note');
{
  // A slide-out leaves the hand where it ends: 4 slides up to 9, so fret 11 is in reach.
  const out = note(0, 1, 47, { pos: { string: 0, fret: 4 }, slide: 'outUp', slideFrets: 5 });
  const after = note(1, 2, 54, { pos: { string: 0, fret: 11 } });
  assert.deepEqual(laneIssues({ notes: [out, after], handHolds: [{ t: 0, fret: 4 }] }, BASS, 20)
    .filter(i => i.kind === 'handStretch'), [], 'a slide-out landing is the hand for later notes');
}
assert.deepEqual(laneIssues({ notes: [stretched], handHolds: [{ t: 0, fret: 2 }] }, BASS, 20), [],
  'a four-fret hand span is within the soft limit');
assert.deepEqual(kinds([note(0, 1, 20)]), [['outOfRange', 'warning']], 'said once, not also as a shape');
assert.deepEqual(kinds([note(0, 1, 40), note(0.5, 1.5, 40)]), [['stack', 'warning']]);
assert.deepEqual(kinds([note(0, 1, 40), note(1, 2, 40)]), [], 'touching notes are not a stack');
const placed = (start, end, string) => note(start, end, 40, { pos: { string, fret: 2 } });
const a = placed(0, 2, 0), b = placed(0.1, 3, 1), c = placed(0.5, 1, 0), d = placed(1, 2, 1);
assert.deepEqual(stackClusters([a, b, c, d]), [[a, c], [b, d]],
  'interleaved unisons on another string do not hide duplicate stacks');
assert.deepEqual(stackClusters([a, b]), [], 'separate strings can play the same pitch');
assert.deepEqual(stackClusters([placed(0, 1, 0), placed(0.5, 3, 1), placed(2, 4, 0)]), [],
  'a separate string cannot bridge a gap between notes');
const unplaced = note(0.75, 1.5, 40);
assert.deepEqual(stackClusters([a, b, unplaced]), [[a, b, unplaced]],
  'an unplaced note connects both overlapping string groups');
assert.deepEqual(kinds([note(0, 1, 40, { bend: 'full', bendPoints: [[0, 0], [0.5, 1], [0.5, 2]] })]), [['bendStack', 'warning']]);
// Five notes at once on four strings: no shape plays them.
assert.deepEqual(kinds([28, 33, 38, 43, 48].map((p) => note(0, 1, p))), [['shape', 'warning']]);
const [bend] = laneIssues({ notes: [note(2, 4, 40, { bend: 'full', bendPoints: [[0, 0], [0.5, 1], [0.5, 2]] })] }, BASS, 20);
assert.equal(bend.time, 3, 'a bend stack sits at its points, not the note start');
// What the Rocksmith chart leaves out is a warning at the note; what it imitates
// (a ghost note shown, not scored) is not.
assert.deepEqual(kinds([note(0, 1, 33, { fx: { ghost: true, staccato: true, letRing: true } })]),
  [['ghost', 'note'], ['staccato', 'warning'], ['letRing', 'warning']]);
assert.deepEqual(kinds([note(0, 1, 33, { stroke: 'down' }), note(0, 1, 40, { stroke: 'down' })]), [], 'one per chord');
assert.deepEqual(kinds([note(0, 1, 33, { whammy: 'dip', trill: 'half', grace: 'half' })]), [['trill', 'note'], ['grace', 'note'], ['whammy', 'note']]);
// Positions stay where they are set, so what no longer fits them is said, with why.
// BASS strings: 0 G2 (43), 1 D2 (38), 2 A1 (33), 3 E1 (28).
assert.deepEqual(kinds([note(0, 1, 38, { pos: { string: 1, fret: 0 }, fx: { vibrato: true } })]), [['position', 'warning']],
  'an open string under vibrato, said once (not also as a chord)');
assert.deepEqual(kinds([note(0, 1, 33, { pos: { string: 2, fret: 0 }, slide: 'shift' }), note(1, 2, 45, { pos: { string: 0, fret: 2 } })]
  .map((n, i) => i ? n : { ...n, pos: { string: 2, fret: 0 } })), [['position', 'warning']], 'a slide, said once');
const shape = (more) => ({ shapeId: 's', shapeKind: 'arpeggio', ...more });
const [grip] = laneIssues({ notes: [note(0, 1, 33, shape({ pos: { string: 2, fret: 0 } })), note(1, 2, 36, shape({ pos: { string: 2, fret: 3 } }))] }, BASS, 20);
assert.equal(grip.kind, 'shapeGrip');
assert.match(grip.help, /use the same string/);
assert.deepEqual(kinds([note(0, 1, 33, shape({ pos: { string: 2, fret: 0 } })), note(1, 2, 38, shape({ pos: { string: 1, fret: 0 } }))]), [], 'one grip: fine');
{
  // Issues are cached per layer: an in-place move (a drag never bumps the revision) must show at once.
  const moving = note(1, 2, 40), lane = { notes: [moving] };
  assert.deepEqual(laneIssues(lane, BASS, 20, 0, grid), [], 'on the grid');
  assert.equal(laneIssues(lane, BASS, 20, 0, grid), laneIssues(lane, BASS, 20, 0, grid), 'unchanged layer reuses its answer');
  moving.start = 1.25; moving.end = 2.25;
  assert.deepEqual(laneIssues(lane, BASS, 20, 0, grid).map((i) => i.kind), ['offGrid'], 'moved in place: flagged');
  lane.notes = [{ ...moving, start: 1, end: 2 }];
  assert.deepEqual(laneIssues(lane, BASS, 20, 0, grid), [], 'replaced notes: recomputed');
  lane.handHolds = [{ t: 0, fret: 1 }]; lane.notes = [note(0, 1, 48, { pos: { string: 0, fret: 5 } })];
  assert.deepEqual(laneIssues(lane, BASS, 20).map((i) => i.kind), ['handStretch']);
  lane.handHolds = [{ t: 0, fret: 4 }];
  assert.deepEqual(laneIssues(lane, BASS, 20).map((i) => i.kind), [], 'a moved hand position clears it');
  const stack = [note(0, 2, 40), note(1, 3, 40)];
  assert.equal(stackClusters(stack).length, 1);
  stack[1].start = 2.5;
  assert.equal(stackClusters(stack).length, 0, 'stack clusters follow an in-place move');
  // A technique toggled in place (no revision bump) shows and clears at once.
  const played = note(0, 1, 40), fxLane = { notes: [played] };
  assert.deepEqual(laneIssues(fxLane, BASS, 20, 0, grid), []);
  played.whammy = true;
  assert.deepEqual(laneIssues(fxLane, BASS, 20, 0, grid).map((i) => i.kind), ['whammy'], 'whammy set in place');
  played.whammy = false; played.fx = { ghost: true };
  assert.deepEqual(laneIssues(fxLane, BASS, 20, 0, grid).map((i) => i.kind), ['ghost'], 'ghost set in place');
}
console.log('note issues passed');
