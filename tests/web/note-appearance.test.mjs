import assert from 'node:assert/strict';
import { mockImport } from './mock-import.mjs';

const painted = [], transforms = [], graceBars = [], canvasStack = [], noop = () => {};
let grace = null, curve = null, ribbon = null;
let strokes = 0;
const ctx = new Proxy({ globalAlpha: 1,
  save() { canvasStack.push({ globalAlpha: this.globalAlpha, font: this.font }); },
  restore() { assert.ok(canvasStack.length, 'canvas restore must have a matching save'); Object.assign(this, canvasStack.pop()); },
  stroke() { strokes++; }, translate(...args) { transforms.push(['translate', ...args]); }, scale(...args) { transforms.push(['scale', ...args]); }, measureText(text) { return { width: text.length * parseFloat(this.font.match(/[\d.]+(?=px)/)[0]) * 0.5 }; }, fillText(text, x, y) { painted.push({ text, x, y, font: this.font, alpha: this.globalAlpha }); } }, {
  get: (target, name) => name in target ? target[name] : noop,
});
const controls = { spectrogramNoteNames: { value: 'always' }, spectrogramPositions: { value: 'hover' },
  spectrogramEffects: { value: 'hover' }, fretNumbering: { value: 'capo' } };
const note = { start: 1, end: 2, pitch: 64, slide: 'inBelow' };
const lane = { visible: true, notes: [note] };
const S = { state: { lanes: [lane], rowH: 20 }, voicingRevision: 0, selection: new Set() };
const oldDocument = globalThis.document;
try {
  globalThis.document = { getElementById: id => controls[id] };
  const painter = await mockImport(new URL('../../web/note-label-paint.js', import.meta.url), {
    './stage-paint.js': { PAINT: { text: '#fff' }, halo: () => '#000' },
  }, { './constants.js': true, './spectrogram-labels.js': true });
  const { drawNoteFx } = await mockImport(new URL('../../web/note-render.js', import.meta.url), {
    './store.js': { S }, './dom.js': { scroll: { scrollLeft: 0, clientWidth: 500 }, sctx: ctx },
    "./lane-fingering.js": { laneFingeringKey: () => 'one', laneFingering: async () => ({ notes: [note], voiced: new Map([[note, { string: 1, fret: 5 }]]) }) },
    './repaint.js': { draw: noop }, './articulations.js': { hammerDirections: () => new Map() },
    './bend.js': { slideTargets: () => new Map(), slideRibbon: () => ribbon, bendCurve: () => curve, SLIDES_TO_NEXT: new Set(), SLIDE_IN: new Set(), SLIDE_OUT: new Set() },
    './geometry.js': { xOf: time => time * 100, yOf: () => 0 }, "./grid-read.js": { gridAt: () => ({ bpm: 120 }), gridSegments: () => [{t: 0, bpm: 120, tsDen: 4, subdiv: 8}] },
    './stage-paint.js': { PAINT: { text: '#fff', accent: '#4af', ground: '#000' }, halo: () => '#000', veil: () => '#000', WASH: .14 },
    './constants.js': { REGION_GRAB: 6, REGION_HANDLE_H: 40, STAGE_ANCHORED: 9, stageMono: (px = 11, weight = 400) => `${weight} ${px}px mono` }, './grace.js': { graceBefore: () => grace, hasGraceBar: () => !!grace }, './lane-tuning.js': { laneTuning: () => [64, 59, 55, 50, 45, 40] }, './whammy.js': { pitchCurve: () => curve }, './canvas-components.js': { paintNoteBar: (...args) => graceBars.push(args) }, './note-effects.js': { noteMarks: () => ['PM'], FX_GLYPHS: {}, HARMONIC_TAG: {} },
    './note-label-paint.js': painter,
  }, { './spectrogram-labels.js': true, './note-length.js': true, './util.js': true, './string-colors.js': true });
  drawNoteFx(); await Promise.resolve(); painted.length = 0;
  drawNoteFx();
  assert.deepEqual(painted.map(item => item.text), ['E4'], 'hover-only components stay hidden until hovered');
  assert.match(painted[0].font, /12px/);
  S.hoverNote = note; painted.length = 0; drawNoteFx();
  assert.deepEqual(painted.map(item => item.text), ['B 5', 'E4', '↗'], 'the string and fret are on the cap, the name beside it');
  assert.ok(painted[2].x < 100, 'slide-in sits left of the note');
  note.slide = 'outUp'; painted.length = 0; drawNoteFx();
  assert.ok(painted.at(-1).x > 200, 'slide-out sits right of the note');
  controls.fretNumbering.value = 'nut'; lane.capo = 2; painted.length = 0; drawNoteFx();
  assert.equal(painted[0].text, 'B 7', 'one shared capo preference changes the fret on the cap');
  controls.noteStringLabel = { value: 'number' }; painted.length = 0; drawNoteFx();
  assert.equal(painted[0].text, '2 7', 'the string can be named by its number');
  controls.noteStringLabel.value = 'none'; painted.length = 0; drawNoteFx();
  assert.equal(painted[0].text, '7', 'or by its colour alone');
  delete controls.noteStringLabel;
  S.hoverNote = null;
  S.state.rowH = 10; painted.length = 0; drawNoteFx();
  assert.ok(painted.length > 0, 'a row shorter than the label still shows it, overhanging the note');
  assert.match(painted[0].font, /12px/, 'at its own size, never shrunk');
  S.state.rowH = 7; painted.length = 0; drawNoteFx();
  assert.equal(painted.length, 0, 'rows too short for any label omit it');
  S.state.rowH = 20; note.end = 1.12; painted.length = 0; drawNoteFx();
  assert.equal(painted.length, 0, 'short notes omit labels instead of shrinking them to fit');
  note.end = 1.03; painted.length = 0; drawNoteFx();
  assert.equal(painted.length, 0, 'tiny note bodies remain visible without oversized labels');
  note.end = 2; S.state.rowH = 5; painted.length = 0; drawNoteFx();
  assert.equal(painted.length, 0, 'tiny rows hide unreadable text');
  S.state.rowH = 20;
  for (const id of ['spectrogramNoteNames', 'spectrogramPositions', 'spectrogramEffects']) controls[id].value = 'off';
  painted.length = 0; drawNoteFx();
  assert.equal(painted.length, 0, 'Off hides every label including slide glyphs');
  delete note.slide; note.end = 1.13; note.preciseLength = true; strokes = 0; drawNoteFx();
  assert.equal(strokes, 2, 'a free-length note retains its chevron (a dark and a light stroke) with labels off');
  note.end = 1.125; delete note.preciseLength; strokes = 0; drawNoteFx();
  assert.equal(strokes, 0, 'a regular grid duration has no free-length marker');
  controls.spectrogramNoteNames.value = 'always'; note.end = 2; lane.active = true;
  painted.length = 0; transforms.length = 0; ctx.globalAlpha = 1;
  drawNoteFx(note, { lane, source: note, note: { ...note, start: 2.5, end: 4.5 }, alpha: .55 });
  assert.deepEqual(painted.map(item => item.text), ['E4'], 'the preview uses the normal note label even when the original is hidden');
  assert.equal(painted[0].alpha, .55, 'the normal label and effects use preview opacity');
  assert.ok(painted[0].x >= 250 && painted[0].x < 450, 'the label follows the destination time and tempo');
  assert.deepEqual(transforms, [], 'previewing at another tempo does not stretch note labels');

  assert.equal(ctx.globalAlpha, 1, 'preview opacity must not leak to subsequent drawing');
  assert.equal(canvasStack.length, 0, 'lane, preview and label drawing balance their canvas state');
  painted.length = 0;
  drawNoteFx(note, { lane, source: note, note: { ...note, start: 6, end: 8 }, alpha: .2 });
  assert.equal(painted.length, 0, 'off-screen previews do not paint labels');
  assert.equal(ctx.globalAlpha, 1, 'culling a preview must not change canvas opacity');
  assert.equal(canvasStack.length, 0);

  note.start = 6; note.end = 7;
  drawNoteFx();
  assert.equal(painted.length, 0, 'off-screen note bodies are culled');
  grace = { start: 4.8, offset: -2 };
  drawNoteFx();
  assert.equal(graceBars.length, 1, 'an on-screen grace note remains visible when its main note starts off-screen');
  assert.equal(graceBars[0][1], 480);
  assert.equal(graceBars[0][3], 120);
  assert.equal(canvasStack.length, 0);

  grace = null; note.start = 1; note.end = 2;
  curve = [[0, 0], [1, 2]];
  painted.length = 0; drawNoteFx();
  assert.deepEqual(painted.map(item => item.text), ['E4', 'F#4'], 'bend labels follow their control-point pitches');
  S.selection.add(note); painted.length = 0; drawNoteFx();
  assert.equal(painted.length, 0, 'selected bends reserve their space for editing handles');
  S.selection.clear(); curve = null;

  note.slide = 'outUp'; ribbon = { end: 1.5, points: [[0, 0], [1, 2]] };
  painted.length = 0;
  drawNoteFx(note, { lane, source: note, note: { ...note, start: 2.5, end: 4.5 }, alpha: .4 });
  assert.deepEqual(painted.map(item => item.text), ['E4', 'F#4', '+2'], 'slide previews label the source and far pitch, and the frets slid');
  assert.ok(painted[1].x > 350 && painted[1].x < 380, 'the far label follows the retimed ribbon endpoint');
  assert.ok(painted.every(item => item.alpha === .4), 'preview opacity applies to both slide labels');
  delete note.slide; ribbon = null;

  assert.equal(ctx.globalAlpha, 1);
  assert.equal(canvasStack.length, 0);

} finally { globalThis.document = oldDocument; }
console.log('Note appearance visibility, font and slide placement passed');
