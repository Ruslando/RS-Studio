import assert from 'node:assert/strict';
import { seatChanges, slideHandChanges } from '../../web/hand-anchor-core.js';

// The rail flags every seat change, automatic or chosen; open strings keep the hand.
const notes = [0, 1, 2, 3, 4].map(t => ({ start: t }));
const seats = new Map([[notes[0], 5], [notes[1], 5], [notes[3], 7], [notes[4], 5]]);
assert.deepEqual(seatChanges(notes, seats), [{ t: 0, fret: 5 }, { t: 3, fret: 7 }, { t: 4, fret: 5 }]);

// A slide-in's solved seat belongs to its landing, not its earlier start.
for (const [slide, fret, seat, startSeat] of [
  ['inBelow', 9, 9, 5], ['inAbove', 5, 5, 9], ['inBelow', 9, 7, 3],
]) {
  const n = { start: 1, end: 3, slide, slideFrets: 4 };
  const positions = new Map([[n, { string: 0, fret }]]);
  assert.deepEqual(seatChanges([n], new Map([[n, seat]]), positions),
    [{ t: 1, fret: startSeat }, { t: 1.25, fret: seat }]);
  assert.deepEqual(slideHandChanges([n], new Map([[n, seat]]), positions),
    [{ id: `slide_${n.id || n.start}_start`, t: 1, fret: startSeat },
      { id: `slide_${n.id || n.start}_end`, t: 1.25, fret: seat }]);
  assert.deepEqual(seatChanges([n], new Map([[n, seat]]), positions, () => .5),
    [{ t: 1, fret: startSeat }, { t: 1.5, fret: seat }]);
  assert.deepEqual(slideHandChanges([n], new Map([[n, seat]]), positions, () => .5).map(({ t, fret }) => [t, fret]),
    [[1, startSeat], [1.5, seat]]);
  n.slideEnd = .4;
  assert.deepEqual(seatChanges([n], new Map([[n, seat]]), positions),
    [{ t: 1, fret: startSeat }, { t: 1.8, fret: seat }]);
}

const slideIn = { id: 'slide-in', start: 4, end: 6, slideIn: 'inBelow', slideFrets: 4, slideEnd: .5 };
assert.deepEqual(slideHandChanges([slideIn], new Map([[slideIn, 6]]),
  new Map([[slideIn, { string: 0, fret: 6 }]])), [
  { id: 'slide_slide-in_start', t: 4, fret: 2 },
  { id: 'slide_slide-in_end', t: 5, fret: 6 },
], 'the rail shows the slide hand at its start and landing without adding saved hand changes');

// Implicit anchors: a slide's landing holds like a saved anchor until the next saved one.
{
  const { applyHandAnchors, chordColumns, handAnchorsInForce } = await import('../../web/voicing-core.js');
  const BASS = [28, 33, 38, 43];
  const seatsOf = (notes, holds) => {
    const found = { voiced: new Map(), fingers: new Map(), seats: new Map() };
    applyHandAnchors(notes, found, BASS, holds);
    return { seats: notes.map(n => found.seats.get(n)), anchors: found.handAnchors };
  };
  const tail = () => [{ id: 'b', start: 1, end: 2, pos: { string: 0, fret: 11 } },
    { id: 'c', start: 2, end: 3 }, { id: 'd', start: 3, end: 4 }];

  // Slide-out: 4 slides up 5 frets to 9.
  const out = [{ id: 'a', start: 0, end: 1, slide: 'outUp', slideFrets: 5, pos: { string: 0, fret: 4 } }, ...tail()];
  const holds = [{ id: 'h0', t: 0, fret: 4 }, { id: 'h1', t: 3, fret: 2 }];
  const got = seatsOf(out, holds);
  assert.deepEqual(got.seats, [4, 9, 9, 2]);
  assert.deepEqual(got.anchors.map(({ t, fret, implicit }) => [t, fret, !!implicit]),
    [[0, 4, false], [1, 9, true], [3, 2, false]], 'the landing is an anchor in force, marked implicit');
  assert.deepEqual(handAnchorsInForce(chordColumns(out), holds), got.anchors, 'one answer for every reader');

  // Shift slide: the hand moves by the frets the finger travels (4 -> 11 is +7).
  const shift = [{ id: 'a', start: 0, end: 1, slide: 'shift', pos: { string: 0, fret: 4 } }, ...tail()];
  assert.deepEqual(seatsOf(shift, holds).seats, [4, 11, 11, 2]);

  // A saved anchor on the landing column wins.
  assert.deepEqual(seatsOf(out, [{ id: 'h0', t: 0, fret: 4 }, { id: 'h1', t: 1, fret: 7 }]).seats, [4, 7, 7, 7]);

  // Pick slides move the picking hand, not the fretting hand: no landing at 9, only
  // the pinky reaching the 11 that follows (hand 8).
  out[0].slide = 'pickUp';
  assert.deepEqual(seatsOf(out, [{ id: 'h0', t: 0, fret: 4 }]).seats, [4, 8, 8, 8]);
}

// Overriding a landing: the user's 4 right after a 4->9 slide-out repeats the saved
// fret but not the hand in force, so saving it must keep it (and keep it on later notes).
{
  const { changedHandAnchor } = await import('../../web/hand-anchor-state.js');
  const notes = [{ id: 'a', start: 0, end: 1, slide: 'outUp', slideFrets: 5, pos: { string: 0, fret: 4 } },
    { id: 'b', start: 1, end: 2, pos: { string: 0, fret: 6 } }, { id: 'c', start: 2, end: 3 }];
  const holds = [{ id: 'h0', t: 0, fret: 4 }];
  for (const t of [1, 2])
    assert.deepEqual(changedHandAnchor(notes, holds, t, 4, 'x').map(h => [h.t, h.fret]), [[0, 4], [t, 4]]);
  // Repeating the landing but not the previous change is kept: the landing moves
  // with the hand before the slide.
  assert.deepEqual(changedHandAnchor(notes, holds, 1, 9, 'x').map(h => [h.t, h.fret]), [[0, 4], [1, 9]]);
}

// A placed index finger puts the hand on its fret, beats a saved change at the same
// chord, and the hand stays there until the next saved change or placed index.
{
  const { applyHandAnchors, handAnchorsInForce, chordColumns } = await import('../../web/voicing-core.js');
  const tuning = [64, 59, 55, 50, 45, 40];
  const at = (id, t, s, f, extra = {}) => ({ id, start: t, end: t + 1, pitch: tuning[s] + f, pos: { string: s, fret: f }, ...extra });
  const notes = [
    at('a', 0, 3, 3),
    at('b', 1, 4, 5, { finger: 1 }), at('c', 1, 3, 7),  // index at 5
    at('d', 2, 3, 6),                                     // stays at 5
    at('e', 3, 2, 3),                                     // saved change to 3
    at('f', 4, 2, 8, { pos: { string: 2, fret: 8, finger: 1 } }), // index at 8 over a saved 3
    at('g', 5, 1, 1, { finger: 1, fx: { dead: true } }),  // muted: no effect
  ];
  const holds = [{ id: 'h0', t: 0, fret: 3 }, { id: 'h1', t: 3, fret: 3 }, { id: 'h2', t: 4, fret: 3 }];
  const forced = handAnchorsInForce(chordColumns(notes), holds);
  assert.deepEqual(forced.filter(h => h.implicit).map(h => [h.id, h.t, h.fret]), [['finger_b', 1, 5], ['finger_f', 4, 8]]);
  const found = { voiced: new Map(notes.map(n => [n, n.pos])), fingers: new Map(), seats: new Map() };
  applyHandAnchors(notes, found, tuning, holds);
  assert.deepEqual(notes.map(n => found.seats.get(n)), [3, 5, 5, 5, 3, 8, 8]);
  assert.equal(found.handConflicts.has(notes[1]), false, 'the chord the index placed fits its hand');
  delete notes[1].finger;
  assert.deepEqual(handAnchorsInForce(chordColumns(notes), holds).some(h => h.id === 'finger_b'), false, 'clearing the 1 removes it');
}

// A placed column the hand cannot play moves the hand, typed finger or not: a chord to
// its own index, a single note just far enough. What fits keeps the hand.
{
  const { applyHandAnchors, chordColumns } = await import('../../web/voicing-core.js');
  const tuning = [64, 59, 55, 50, 45, 40];
  const at = (id, t, s, f) => ({ id, start: t, end: t + 1, pitch: tuning[s] + f, pos: { string: s, fret: f } });
  const notes = [
    at('a', 0, 4, 2),
    at('b', 1, 3, 3), at('c', 1, 2, 4),                    // chord inside 2-5: stays at 2
    at('d', 2, 2, 6),                                      // the stretch: stays at 2
    at('e', 3, 2, 9),                                      // pinky on 9: hand to 6
    at('f', 4, 4, 2),                                      // below the hand: index on 2
    at('g', 5, 4, 10), at('h', 5, 3, 9), at('i', 5, 2, 10), at('j', 5, 1, 10), // G9 at 9, over a saved 2
  ];
  const holds = [{ id: 'h0', t: 0, fret: 2 }, { id: 'h1', t: 5, fret: 2 }];
  const found = { voiced: new Map(notes.map(n => [n, n.pos])), fingers: new Map(), seats: new Map() };
  applyHandAnchors(notes, found, tuning, holds);
  assert.deepEqual(notes.map(n => found.seats.get(n)), [2, 2, 2, 2, 6, 2, 9, 9, 9, 9]);
  assert.equal(found.fingers.get(notes[7]), 1, 'the index is on the G9\'s 9th fret');
  assert.equal(notes.some(n => found.handConflicts.has(n)), false);
}

// The hand never shifts in a legato run: it moves on the picked note for the whole
// run (DLC Builder's I33), for a pull-off below the hand and a hammer-on past it.
{
  const { handAnchorsInForce, chordColumns, handProfileForTuning } = await import('../../web/voicing-core.js');
  const tuning = [64, 59, 55, 50, 45, 40];
  const at = (id, t, f, hammer) => ({ id, start: t, end: t + 1, pitch: tuning[2] + f, pos: { string: 2, fret: f }, ...(hammer ? { fx: { hammer } } : {}) });
  const changes = (notes, fret) => handAnchorsInForce(chordColumns(notes), [{ id: 'h', t: 0, fret }], undefined, handProfileForTuning(tuning))
    .filter(h => h.implicit).map(h => [h.id, h.fret]);
  assert.deepEqual(changes([at('a', 0, 7), at('b', 1, 9, 'origin'), at('c', 2, 5, 'dest')], 7), [['grip_b', 5]], 'pull-off: the hand moves on the 9');
  assert.deepEqual(changes([at('a', 0, 2), at('b', 1, 5, 'origin'), at('c', 2, 7, 'dest')], 2), [['grip_b', 4]], 'hammer-on: the hand moves on the 5');
  assert.deepEqual(changes([at('a', 0, 2), at('b', 1, 5, 'origin'), at('c', 2, 7, 'both'), at('d', 3, 9, 'dest')], 2), [['grip_b', 5]], 'a longer run is one hand');

  // The planner placing a run itself shifts before it, not inside it.
  const { voiceNotesFingered } = await import('../../web/voicing-core.js');
  for (const [o, d] of [[9, 5], [12, 8]]) {
    const pin = (id, f, start) => ({ id, start, end: start + .1, pitch: tuning[2] + f, pos: { string: 2, fret: f } });
    const notes = [pin('a', o, 0), pin('b', o + 1, .1), pin('c', o, .2),
      { id: 'o', start: .3, end: .4, pitch: tuning[2] + o, fx: { hammer: 'origin' } },
      { id: 'd', start: .4, end: .5, pitch: tuning[2] + d, fx: { hammer: 'dest' } }, pin('e', d, .6)];
    const found = voiceNotesFingered(notes, tuning, Infinity, {});
    assert.equal(found.seats.get(notes[3]), found.seats.get(notes[4]), `no shift inside the ${o} -> ${d} pull-off`);
  }
}

// The rail and the fretboard agree: every anchor the solver obeys is a flag on the
// rail, saved or derived. A typed index finger and a grip the hand cannot play
// move the hand with no saved change, so they are derived flags.
{
  const { applyHandAnchors } = await import('../../web/voicing-core.js');
  const { derivedHandChanges } = await import('../../web/hand-anchor-core.js');
  const tuning = [64, 59, 55, 50, 45, 40];
  const at = (id, t, s, f) => ({ id, start: t, end: t + 1, pitch: tuning[s] + f, pos: { string: s, fret: f } });
  const notes = [
    at('a', 0, 4, 2),
    { ...at('b', 1, 3, 5), finger: 1 },                                         // typed index: hand to 5
    at('g', 2, 4, 10), at('h', 2, 3, 9), at('i', 2, 2, 10), at('j', 2, 1, 10), // G9 at 9: hand to 9
  ];
  const holds = [{ id: 'h0', t: 0, fret: 2 }];
  const found = applyHandAnchors(notes, { notes, voiced: new Map(notes.map(n => [n, n.pos])), fingers: new Map(), seats: new Map() }, tuning, holds);
  const rail = new Set([...holds, ...derivedHandChanges(found)].map(h => h.id));
  assert.deepEqual(found.handAnchors.map(h => [h.id, h.fret]), [['h0', 2], ['finger_b', 5], ['grip_g', 9]]);
  assert.deepEqual(found.handAnchors.filter(h => !rail.has(h.id)), [], 'the rail shows every hand the fretboard shows');
}

// THE HAND IS ONE VALUE AT A TIME. A saved change where the engine moves the hand
// takes the engine's value; one that repeats the hand before it goes. The hand
// stays the same, and no two flags say the same thing.
{
  const { applyHandAnchors } = await import('../../web/voicing-core.js');
  const { normalizeHandAnchors, engineHandMoves } = await import('../../web/hand-anchor-state.js');
  const tuning = [64, 59, 55, 50, 45, 40];
  const at = (id, t, s, f) => ({ id, start: t, end: t + 1, pitch: tuning[s] + f, pos: { string: s, fret: f } });
  const notes = [
    at('a', 0, 4, 2),
    at('g', 1, 4, 10), at('h', 1, 3, 9), at('i', 1, 2, 10), at('j', 1, 1, 10), // G9 picked over the saved 2
    at('k', 2, 3, 9),                                                          // saved 9 repeats the G9's hand
    at('l', 3, 4, 2),                                                          // saved 2: a real change
  ];
  const holds = [{ id: 'h0', t: 0, fret: 2 }, { id: 'h1', t: 1, fret: 2 }, { id: 'h2', t: 2, fret: 9 }, { id: 'h3', t: 3, fret: 2 }];
  const solve = hs => applyHandAnchors(notes, { notes, voiced: new Map(notes.map(n => [n, n.pos])), fingers: new Map(), seats: new Map() }, tuning, hs);
  const before = solve(holds);
  const settled = normalizeHandAnchors(notes, holds, null, engineHandMoves(before.handAnchors));
  assert.deepEqual(settled.map(h => [h.id, h.fret]), [['h0', 2], ['h1', 9], ['h3', 2]]);
  const after = solve(settled);
  assert.deepEqual(notes.map(n => after.seats.get(n)), notes.map(n => before.seats.get(n)), 'the hand is the same');
  assert.deepEqual(after.handAnchors.map(h => [h.id, h.fret]), [['h0', 2], ['h1', 9], ['h3', 2]], 'one flag per change, no engine flag on top');
}

// DELETING A HAND CHANGE (the rail's menu and the fretboard's × both): the hand before
// it comes back. A single note it reaches is fingered from there; a chord it cannot
// hold brings its own hand back, and so does a typed index finger.
{
  const { applyHandAnchors } = await import('../../web/voicing-core.js');
  const { changedHandAnchor } = await import('../../web/hand-anchor-state.js');
  const tuning = [64, 59, 55, 50, 45, 40];
  const at = (id, t, s, f) => ({ id, start: t, end: t + .9, pitch: tuning[s] + f, pos: { string: s, fret: f } });
  const notes = [
    at('a', 0, 4, 3),
    at('b', 1, 4, 5),                                                           // single note
    at('g', 2, 4, 10), at('h', 2, 3, 9), at('i', 2, 2, 10), at('j', 2, 1, 10), // G9
    { ...at('k', 3, 3, 5), finger: 1 },                                         // typed index
  ];
  const solve = hs => applyHandAnchors(notes, { notes, voiced: new Map(notes.map(n => [n, n.pos])), fingers: new Map(), seats: new Map() }, tuning, hs);
  const holds = [{ id: 'h0', t: 0, fret: 3 }, { id: 'h1', t: 1, fret: 5 }];
  assert.equal(solve(holds).fingers.get(notes[1]), 1);
  const deleted = changedHandAnchor(notes, holds, 1, null);
  assert.deepEqual(deleted.map(h => h.id), ['h0']);
  const found = solve(deleted);
  assert.equal(found.seats.get(notes[1]), 3, 'the hand before it');
  assert.equal(found.fingers.get(notes[1]), 3, 'the single note is fingered from it');
  assert.equal(found.seats.get(notes[2]), 9, 'the G9 brings its hand back');
  assert.equal(found.seats.get(notes[6]), 5, 'so does the typed index');
  assert.deepEqual(changedHandAnchor(notes, deleted, 0, null), deleted, 'the start position cannot be deleted');
}

// A chord the hand cannot grip by shifting brings its own hand: 2-4-4 from hand 1 would
// need the pinky on two strings, so the hand goes back to 2 and the fingers stay 1-3-4.
{
  const { applyHandAnchors } = await import('../../web/voicing-core.js');
  const tuning = [64, 59, 55, 50, 45, 40];
  const at = (s, f) => ({ id: `c${s}`, start: 1, end: 2, pitch: tuning[s] + f, pos: { string: s, fret: f } });
  const notes = [{ id: 'a', start: 0, end: .9, pitch: 41, pos: { string: 5, fret: 1 } }, at(4, 2), at(3, 4), at(2, 4)];
  const found = applyHandAnchors(notes, { notes, voiced: new Map(notes.map(n => [n, n.pos])), fingers: new Map(), seats: new Map() },
    tuning, [{ id: 'h0', t: 0, fret: 1 }]);
  assert.deepEqual(notes.slice(1).map(n => found.seats.get(n)), [2, 2, 2]);
  assert.deepEqual(notes.slice(1).map(n => found.fingers.get(n)), [1, 3, 4]);
  assert.ok(!notes.some(n => found.handConflicts.has(n)), 'no conflict');
}
