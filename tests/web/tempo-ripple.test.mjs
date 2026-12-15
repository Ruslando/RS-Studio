import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mockImport } from './mock-import.mjs';

// Drag tempo flags: plain keeps later flags put, ripple (Alt or its grip) carries them,
// and the start flag's ripple grip moves the whole song.
async function setup({ laneMarkers = [] } = {}) {
  const S = { state: { duration: 10, stems: [{}], tempoMap: [{ t: 2, bpm: 100 }, { t: 4, bpm: 90 }] } };
  const lane = { notes: [1, 2.5, 4.5].map(start => ({ start, end: start + 0.25 })) };
  S.state.editLanes = [lane];
  const shifts = [];
  const handlers = {};
  globalThis.window = { addEventListener: (type, fn) => { handlers[type] = fn; }, removeEventListener() {} };
  const noop = () => {};
  const sctx = new Proxy({ measureText: () => ({ width: 10 }) }, { get: (o, k) => o[k] ?? noop, set: () => true });
  const markers = await mockImport(new URL('../../web/markers.js', import.meta.url), {
    './canvas-components.js': { paintMarkerFlag: noop },
    './floating-position.js': { placeFloating: noop },
    './dom.js': { scroll: { scrollTop: 0, scrollLeft: 0, clientWidth: 1e6 }, stage: { getBoundingClientRect: () => ({ left: 0, top: 0 }) },
      sctx, markerPop: { hidden: true }, offsetInput: { value: '0' } },
    './repaint.js': { draw: noop },
    './edit-history.js': { snapshotEdit: () => ({}), commitStructure: noop },
    './grid-controls.js': { gridOffset: () => 0, gridDivLabelFor: () => '1/4' },
    './grid-read.js': {
      snap: t => t,
      gridSegments: () => [{ seg0: true, t: 0, bpm: 120, tsNum: 4, tsDen: 4 },
        ...S.state.tempoMap.map(ref => ({ ref, t: ref.t, bpm: ref.bpm, tsNum: 4, tsDen: 4 }))],
    },
    './geometry.js': { timeAt: x => x / 100, xOf: t => t * 100 },
    './stage-paint.js': { PAINT: {} },
    './store.js': { S },
    './marker-rails.js': { isMarkerSelected: () => false, railScale: () => 1, railsHidden: () => false, timedLaneMarkers: () => laneMarkers },
    './lanes.js': { editLanes: () => [lane] },
    './timing.js': { onLiveTiming: () => true, sectionsOnLiveTempo: () => [], SONG: 'song', withTiming: (_, fn) => fn() },
    './section-markers.js': { sectionMarkersChanged: noop },
    './tablature.js': { refreshTabIfOpen: noop },
    './save-state.js': { refreshSaveState: noop },
    './keymap.js': { mouseHeld: (e, id) => id === 'mouse.ripple' && !!e.altKey, keyOf: () => 'Alt', keyName: k => k },
    './project-position.js': { beginProjectShift: () => ({ move: d => shifts.push(d), end: noop }) },
  }, { './constants.js': true });
  const drag = (x0, x1, mods = {}) => {
    assert.ok(markers.markerMouseDown({ button: 0, clientX: x0, clientY: 10, preventDefault: noop, ...mods }));
    handlers.mousemove({ clientX: x1, clientY: 10 });
    handlers.mouseup({ clientX: x1, clientY: 10 });
  };
  const hover = (x, y = 10) => { S.mouseX = x; S.mouseY = y; markers.drawMarkers(); };
  return { S, lane, shifts, drag, hover, markers };
}

test('plain drag moves one flag and its own notes', async () => {
  const { S, lane, drag, hover } = await setup();
  hover(-1);
  drag(210, 310);
  assert.deepEqual(S.state.tempoMap.map(m => m.t), [3, 4]);
  assert.deepEqual(lane.notes.map(n => n.start), [1, 3.5, 4.5]);
});

test('Alt-drag carries every later flag and note', async () => {
  const { S, lane, drag, hover } = await setup();
  hover(-1);
  drag(210, 310, { altKey: true });
  assert.deepEqual(S.state.tempoMap.map(m => m.t), [3, 5]);
  assert.deepEqual(lane.notes.map(n => n.start), [1, 3.5, 5.5]);
});

test('a ripple stops where the last note meets the end of the song', async () => {
  const { S, lane, drag, hover } = await setup();
  hover(-1);
  drag(210, 2000, { altKey: true });   // +17.9 s asked; only 10 - 4.75 = 5.25 s fit
  assert.deepEqual(S.state.tempoMap.map(m => m.t), [7.25, 9.25]);
  assert.equal(lane.notes.at(-1).end, 10);
});

test("the start flag's ripple grip stays reachable across the flag edge and moves the chart", async () => {
  const { shifts, drag, hover, markers } = await setup();
  hover(10);                // the start flag spans 0..76 px; its flush grips span 76..98 and 98..120
  // Walking pixel-by-pixel across the flag edge and between grips (with slight vertical drift) keeps them visible.
  for (let x = 70; x <= 112; x++) hover(x, x % 2 ? 23 : 10);
  assert.ok(markers.markerTipAt(110, 10)?.title.includes('everything after'));
  drag(110, 160);
  assert.deepEqual(shifts, [0.5]);
});

test('a marker sitting at the song end clamps instead of pinning a ripple drag', async () => {
  const crowd = { t: 10 };
  const { S, lane, drag, hover } = await setup({ laneMarkers: [crowd] });
  hover(-1);
  drag(210, 2000, { altKey: true });   // crowd marker at 10 s must clamp, not pin the drag to 0
  assert.deepEqual(S.state.tempoMap.map(m => m.t), [7.25, 9.25]);
  assert.equal(lane.notes.at(-1).end, 10);
  assert.equal(crowd.t, 10);
});
