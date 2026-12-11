import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  audioEnd, fileTimeOf, gridInSongTime, imageX, masterOf, shownStem, songTimeOf, stemOffset, timelineLength,
} from '../../web/audio-offset.js';
import { mockImport } from './mock-import.mjs';

test('each audio layer converts song and file time through its own offset', () => {
  const mix = { id: 'mix', name: 'Full song', offset: -2, spec: { duration: 10 } };
  const bass = { id: 'bass', name: 'Bass', offset: 1.5, spec: { duration: 10 } };
  const state = { duration: 10, audioDuration: 10, curStem: 'bass', stems: [mix, bass] };

  assert.equal(masterOf(state), mix);
  assert.equal(shownStem(state), bass);

  // Earlier (-2 s): file 2 s is song 0; ends at 8 s; image starts 200 px in.
  assert.equal(songTimeOf(2, mix), 0);
  assert.equal(fileTimeOf(0, mix), 2);
  assert.equal(audioEnd(mix, state), 8);
  assert.equal(imageX(0, 1000, state, mix), 200);

  // Later (+1.5 s): file 0 s is song 1.5 s; ends at 11.5 s; image x at song 1.5 s is 0.
  assert.equal(songTimeOf(0, bass), 1.5);
  assert.equal(fileTimeOf(1.5, bass), 0);
  assert.equal(fileTimeOf(0, bass), -1.5);
  assert.equal(audioEnd(bass, state), 11.5);
  assert.equal(imageX(1.5, 1000, state), 0);   // defaults to shownStem (bass)

  // Timeline length extends only for a master layer moved later.
  assert.equal(timelineLength(state), 10);
  assert.equal(timelineLength({ audioDuration: 10, stems: [{ id: 'mix', offset: 2.5 }] }), 12.5);
  assert.equal(stemOffset({ offset: 'bad' }), 0);
});

test('a detected grid moves into song time for both earlier and later master offsets', () => {
  const grid = { bpm: 120, tsNum: 4, tsDen: 4, offset: 1, tempoMap: [{ t: 1.5, bpm: 100 }, { t: 5, bpm: 90 }] };
  const earlier = gridInSongTime(grid, { stems: [{ id: 'mix', offset: -2 }] });
  assert.equal(earlier.offset, 1);   // -1 s steps forward one 2 s bar
  assert.deepEqual(earlier.tempoMap, [{ t: 3, bpm: 90 }]);

  const later = gridInSongTime(grid, { stems: [{ id: 'mix', offset: 2 }] });
  assert.equal(later.offset, 3);
  assert.deepEqual(later.tempoMap, [{ t: 3.5, bpm: 100 }, { t: 7, bpm: 90 }]);

  assert.equal(gridInSongTime(grid, {}), grid);
});

test('audio start handle drags the shown layer, shows signed seconds, and commits one undo step', async () => {
  const mix = { id: 'mix', name: 'Full song', offset: 0, spec: { duration: 10 } };
  const bass = { id: 'bass', name: 'Bass', offset: 0, spec: { duration: 10 } };
  const endMarker = { t: 10, text: 'End', sectionType: 'end' };
  const S = {
    pxPerSec: 100, stageHeight: 400, leadView: 0, drag: null,
    state: { duration: 10, audioDuration: 10, curStem: 'mix', spec: {}, stems: [mix, bass], sectionMarkers: [endMarker] },
  };
  const readout = { value: '', hidden: true };
  const listeners = {}, winListeners = {};
  const attrs = {};
  const handle = {
    hidden: true, dataset: {}, style: { setProperty() {}, removeProperty() {} }, classList: { add() {}, remove() {} },
    querySelector: () => readout,
    setAttribute: (k, v) => { attrs[k] = v; },
    getBoundingClientRect: () => ({ top: 0, height: 400 }),
    setPointerCapture() {}, releasePointerCapture() {}, hasPointerCapture: () => false, blur() {},
    addEventListener: (t, fn) => { (listeners[t] ||= []).push(fn); },
  };
  globalThis.document = {
    documentElement: {},
    body: { classList: { add() {}, remove() {} } },
  };
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => '12' });
  globalThis.window = {
    addEventListener: (t, fn) => { (winListeners[t] ||= []).push(fn); },
  };
  const seeks = [], commits = [];
  let layouts = 0;
  const noop = () => {};
  const mod = await mockImport(new URL('../../web/audio-move.js', import.meta.url), {
    './dom.js': {
      $: () => handle,
      scroll: { offsetLeft: 44, offsetTop: 0, scrollLeft: 0, clientWidth: 1000 },
      stage: { getBoundingClientRect: () => ({ left: 0, top: 0 }) },
    },
    './store.js': { S },
    './edit-history.js': {
      snapshotEdit: () => ({ snap: true }),
      commitStructure: (prev, opts) => commits.push({ prev, opts }),
      undo: noop, redo: noop, STATE_RESTORED: 'cw-state-restored',
    },
    './geometry.js': { xOf: (t) => (t + (S.leadView || 0)) * S.pxPerSec, layout: () => { layouts++; } },
    './keymap.js': { matchKey: () => false },
    './markers.js': { closeMarkerPop: noop },
    './section-markers.js': { closeSectionMarkerPop: noop, sectionMarkersChanged: noop },
    './tone-markers.js': { closeToneMarkerPop: noop },
    './phrase-markers.js': { closePhraseMarkerPop: noop },
    './crowd-events.js': { closeCrowdEventPop: noop },
    './tracing.js': { clearMatches: noop },
    './playback.js': {
      isMasterStem: (stem) => stem === S.state.stems[0],
      playbackTime: () => 2,
      seekPlayback: (t) => seeks.push(t),
      realignAudio: (prev) => seeks.push(['realign', prev]),
    },
    './repaint.js': { draw: noop, drawNow: noop },
    './save-state.js': { refreshSaveState: noop },
    './timing.js': { SONG: 'song', timingData: () => ({ sectionMarkers: S.state.sectionMarkers }) },
    './tooltip.js': { hideTooltip: noop },
  });

  mod.initAudioMove({});
  mod.syncAudioStartHandle();
  assert.equal(handle.hidden, false);
  assert.equal(readout.hidden, true, 'readout stays hidden at 0 s');
  assert.match(handle.dataset.tip, /Audio offset · 0\.000 s/);

  // Drag master +1.5 s: duration and End section grow; bass stays at 0.
  listeners.pointerdown[0]({ button: 0, clientX: 0, clientY: 100, pointerId: 1, preventDefault: noop });
  listeners.pointermove[0]({ clientX: 150, clientY: 100 });
  listeners.pointerup[0]({});
  assert.equal(mix.offset, 1.5);
  assert.equal(bass.offset, 0);
  assert.equal(S.state.duration, 11.5);
  assert.equal(endMarker.t, 11.5);
  assert.equal(layouts, 1);
  assert.equal(commits.length, 1);
  mod.syncAudioStartHandle();
  assert.equal(readout.hidden, false, 'readout shows when offset is non-zero');
  assert.equal(readout.value, '+1.500 s');

  // Switch to bass layer and drag -1.0 s: only bass moves; line pins at x = 0 so it stays reachable.
  S.state.curStem = 'bass';
  listeners.pointerdown[0]({ button: 0, clientX: 100, clientY: 100, pointerId: 2, preventDefault: noop });
  listeners.pointermove[0]({ clientX: 0, clientY: 100 });
  listeners.pointerup[0]({});
  assert.equal(bass.offset, -1);
  assert.equal(mix.offset, 1.5);
  assert.equal(S.state.duration, 11.5);
  mod.syncAudioStartHandle();
  assert.equal(handle.hidden, false, 'negative offset stays pinned and reachable at the start edge');
  assert.equal(readout.hidden, false);
  assert.equal(readout.value, 'Bass -1.000 s');
  assert.equal(handle.style.left, `${44 + 0 - 0 - 6}px`);

  // Double-click resets the shown layer back to 0.000 s as one undo step and hides the readout again.
  listeners.dblclick[0]({ preventDefault: noop });
  assert.equal(bass.offset, 0);
  assert.equal(commits.length, 3);
  mod.syncAudioStartHandle();
  assert.equal(readout.hidden, true, 'resetting to 0 hides the readout again');
});
