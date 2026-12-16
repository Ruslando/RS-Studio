import assert from 'node:assert/strict';
import { mockImport } from './mock-import.mjs';
import { stackedBends } from '../../web/note-issues.js';

// The auto-fixes against the real voicing, issue, bend and marker code: what each
// fix changes, when it is offered, and that one click (or Fix all) is one commit.
const GUITAR = [64, 59, 55, 50, 45, 40], BASS5 = [43, 38, 33, 28, 23];
let tuning = GUITAR, commits = 0;
const S = { state: { duration: 100, sectionMarkers: [] }, selection: new Set() };
const noop = () => {};
const { issueFixes, fixAll } = await mockImport(new URL('../../web/issue-fixes.js', import.meta.url), {
  './store.js': { S },
  './edit-history.js': { snapshotEdit: () => ({}), commit: () => { commits++; } },
  './repaint.js': { draw: noop }, './tablature.js': { refreshTabIfOpen: noop },
  './lane-tuning.js': { laneFretTuning: () => tuning, laneFretCount: () => 24 },
  './timing.js': { timingData: () => ({}), timingIdOf: () => 'song', withTiming: (id, fn) => fn() },
  // One beat a second, four to the bar, a quarter-beat grid.
  './grid-read.js': { gridAt: () => ({ t: 0, bpm: 60 }), segBeatSec: () => 1, segStep: () => .25,
    snapBeat: t => Math.round(t), snapBar: t => Math.round(t / 4) * 4, timingSegments: () => [{ t: 0 }] },
  './phrase-markers.js': { syncPhraseNames: noop }, './section-markers.js': { sectionMarkersChanged: noop },
}, { './voicing-core.js': true, './note-issues.js': true, './bend.js': true, './articulations.js': true,
  './note-effects.js': true, './section-marker-core.js': true, './tone-marker-core.js': true, './shapes.js': true });

const at = (id, start, end, s, f, extra = {}) => ({ id, start, end, pitch: tuning[s] + f, pos: { string: s, fret: f }, ...extra });
const fixesOf = (lane, row) => issueFixes(lane, { notes: [], ...row });
const only = (lane, row) => { const fixes = fixesOf(lane, row); assert.equal(fixes.length, 1, row.key || row.code); return fixes[0]; };
const run = (fix) => { const before = commits; fix.run(); assert.equal(commits, before + 1, `${fix.label} is one undo step`); };

// Off the grid: start and end onto the lane's grid.
{
  const n = at('a', 1.03, 2.02, 2, 5), lane = { notes: [n] };
  run(only(lane, { key: 'editor.note.offGrid', notes: [n] }));
  assert.deepEqual([n.start, n.end], [1, 2]);
}

// Overlapping unisons: a duplicate goes, an earlier note stops where the later starts.
{
  const a = at('a', 0, 2, 2, 5), b = at('b', 0, 1, 2, 5), c = at('c', 3, 5, 2, 5), d = at('d', 4, 6, 2, 5), lane = { notes: [a, b, c, d] };
  const twins = only(lane, { key: 'editor.note.stack', notes: [a, b] });
  assert.equal(twins.label, 'Delete the duplicate');
  run(twins);
  assert.deepEqual(lane.notes.map(n => n.id), ['a', 'c', 'd'], 'the shorter twin is deleted');
  const later = only(lane, { key: 'editor.note.stack', notes: [c, d] });
  assert.equal(later.label, 'Shorten the earlier note');
  run(later);
  assert.equal(c.end, 4);
}

// Bend points on one millisecond are spread, so the release survives the export.
{
  const n = at('a', 0, .004, 2, 7, { bend: 'full', bendPoints: [[0, 0], [.5, 2], [.6, 0]] }), lane = { notes: [n] };
  assert.equal(stackedBends(n).length, 1);
  run(only(lane, { key: 'editor.note.bendStack', notes: [n] }));
  assert.equal(stackedBends(n).length, 0);
  assert.equal(n.bendPoints.length, 3, 'no point is lost');
}

// A technique the open string cannot play: recalculated, since a fretted place exists.
{
  const n = at('a', 0, 1, 0, 0, { bend: 'full' }), lane = { notes: [n] };
  run(only(lane, { key: 'editor.note.position', notes: [n] }));
  assert.equal(n.pos, undefined, 'the next solve places it again');
}

// Bass: Rocksmith keeps the four lowest strings, so a five-string bass loses its G.
{
  tuning = BASS5;
  const n = at('a', 0, 1, 0, 2), lane = { notes: [n] };
  run(only(lane, { code: 'I36', notes: [n] }));
  assert.deepEqual([n.pos.string, n.pos.fret], [1, 7]);
  tuning = GUITAR;
}

// Past Rocksmith's 24th fret (from the nut): moved to a string that reaches it lower.
{
  const n = at('a', 0, 1, 1, 25), lane = { notes: [n], capo: 0 };
  run(only(lane, { code: 'fret', notes: [n] }));
  assert.deepEqual([n.pos.string, n.pos.fret], [0, 20]);
  const top = at('b', 0, 1, 0, 25);
  assert.equal(fixesOf({ notes: [top] }, { code: 'fret', notes: [top] }).length, 0, 'no string reaches it lower');
}

// A same-fret hammer-on loses it; a note that also starts one keeps that role.
{
  const a = at('a', 0, 1, 2, 5, { fx: { hammer: 'dest' } }), b = at('b', 1, 2, 2, 5, { fx: { hammer: 'both' } }), lane = { notes: [a, b] };
  run(only(lane, { code: 'I31', notes: [a, b] }));
  assert.equal(a.fx.hammer, undefined);
  assert.equal(b.fx.hammer, 'origin');
}

// A typed finger the hand cannot hold: remove it, or move the hand to it.
{
  const n = at('a', 0, 1, 2, 5, { finger: 2 }), lane = { notes: [n], handHolds: [{ id: 'h', t: 0, fret: 5 }], handAnchorVersion: 1 };
  lane._handAnchors = lane.handHolds;
  const fixes = fixesOf(lane, { key: 'marker.anchor-out-of-reach', notes: [n] });
  assert.deepEqual(fixes.map(f => f.label), ['Remove the typed fingers', 'Move the hand to fret 4']);
  run(fixes[1]);
  assert.deepEqual(lane.handHolds.map(h => [h.t, h.fret]), [[0, 4]]);
  run(fixes[0]);
  assert.equal(n.finger, undefined);
}

// Two sections on one bar: the export keeps the last, so the other is deleted.
{
  S.state.sectionMarkers = [{ id: 's1', t: 3.9, text: 'Verse', sectionType: 'verse' }, { id: 's2', t: 4.1, text: 'Chorus', sectionType: 'chorus' }];
  run(only({ notes: [] }, { key: 'export.section-collision', target: 'marker:s2' }));
  assert.deepEqual(S.state.sectionMarkers.map(m => m.id), ['s2']);
}

// Intro applause without its end: at the first note, or before a crowd event first.
{
  const lane = { notes: [at('a', 2, 3, 2, 5)], crowdEvents: [{ id: 'c1', t: 0, code: 'E3' }] };
  run(only(lane, { code: 'I01', time: 0 }));
  assert.deepEqual(lane.crowdEvents.map(e => [e.code, e.t]), [['E3', 0], ['E13', 2]]);
  const crowded = { notes: [at('a', 2, 3, 2, 5)], crowdEvents: [{ id: 'c1', t: 0, code: 'E3' }, { id: 'c2', t: 1, code: 'e1' }] };
  run(only(crowded, { code: 'I01', time: 0 }));
  assert.ok(crowded.crowdEvents.some(e => e.code === 'E13' && Math.abs(e.t - .99) < 1e-9));
}

// A phrase boundary on a tie moves to the beat the tie starts on.
{
  const a = at('a', 1.5, 2, 2, 5, { linkNext: true }), b = at('b', 2, 3, 2, 5);
  const lane = { notes: [a, b], phraseBoundaries: [{ id: 'p', t: 2 }] };
  run(only(lane, { code: 'I10', time: 1.5 }));
  assert.equal(lane.phraseBoundaries[0].t, 1);
}

// Staccato and let ring become the length playback gives them.
{
  const s = at('a', 0, 1, 2, 5, { fx: { staccato: true } }), r = at('b', 2, 2.5, 2, 5, { fx: { letRing: true } }), next = at('c', 4, 5, 2, 7);
  const lane = { notes: [s, r, next] };
  run(only(lane, { key: 'editor.effect.staccato', notes: [s] }));
  assert.deepEqual([s.end, s.preciseLength, s.fx.staccato], [.18, true, undefined]);
  run(only(lane, { key: 'editor.effect.letRing', notes: [r] }));
  assert.deepEqual([r.end, r.fx.letRing], [4, undefined]);
}

// A note inside a shape: join it, or end the shape before it.
{
  const notes = [at('a', 0, 1, 1, 5, { shapeId: 'x', shapeKind: 'arpeggio' }), at('b', 1, 2, 3, 7),
    at('c', .5, 1, 2, 6, { shapeId: 'x', shapeKind: 'arpeggio' }), at('d', 2, 3, 0, 5, { shapeId: 'x', shapeKind: 'arpeggio' })];
  const lane = { notes }, fixes = fixesOf(lane, { code: 'shape-mixed', time: 0 });
  assert.deepEqual(fixes.map(f => f.label), ['Add the note to the shape', 'End the shape before it']);
  run(fixes[1]);
  assert.equal(notes[3].shapeId, undefined, 'the shape ends before the note');
  assert.equal(notes[2].shapeId, 'x');
}

// A tone switch outside the song: before it, to its start; after it, deleted.
{
  const lane = { notes: [], toneMarkers: [{ id: 't1', t: -1, tone: 'a' }, { id: 't2', t: 200, tone: 'b' }] };
  run(only(lane, { key: 'export.tone-outside-song', target: 'marker:t1' }));
  run(only(lane, { key: 'export.tone-outside-song', target: 'marker:t2' }));
  assert.deepEqual(lane.toneMarkers.map(m => [m.id, m.t]), [['t1', 0]]);
}

// Fix all: every occurrence, in one undo step.
{
  const a = at('a', 1.03, 2, 2, 5), b = at('b', 3.1, 4, 2, 5), lane = { notes: [a, b] }, before = commits;
  fixAll(lane, [{ key: 'editor.note.offGrid', notes: [a] }, { key: 'editor.note.offGrid', notes: [b] }]);
  assert.equal(commits, before + 1);
  assert.deepEqual([a.start, b.start], [1, 3]);
}

// No fix where there is no right answer here.
assert.deepEqual(fixesOf({ notes: [] }, { code: 'I16' }), []);
console.log('issue fixes passed');
