// App-wide preferences that survive reloads (localStorage), independent of the
// open project. Each setting has one authoritative input (the one feature code
// reads) plus an optional mirror copy in the Settings modal; the two stay in
// lock-step and changes are persisted by the input's id.

import { $ } from "./dom.js";
import { drawFretboard } from "./fretboard.js";
import { PAINT, refreshStagePaint } from "./stage-paint.js";
import { paintBarNumber, paintNoteRow, paintTimeGridLine } from "./timeline-paint.js";
import { EDIT_PALETTE } from "./constants.js";
import { dpr } from "./util.js";
import { draw } from "./repaint.js";
import { initTimelineScrollPreview, refreshTimelineScrollPreview } from "./timeline-scroll-preview.js";
import { initEditorPreviews, refreshEditorPreviews } from "./editor-previews.js";
import { migrateNoteAppearanceSettings } from "./spectrogram-labels.js";
import { normalizeTraceRange } from './drawing-options.js';
import { createLaneRow } from './lanes.js';
import { volumeControl } from './volume.js';
import { icon } from './icons.js';
import { parameterSlider } from './parameter-slider.js';

const KEY = "cw.settings";
const load = () => { try { return JSON.parse(localStorage.getItem(KEY) || "{}"); } catch { return {}; } };
const store = migrateNoteAppearanceSettings(load());
const persist = () => { try { localStorage.setItem(KEY, JSON.stringify(store)); } catch { /* private mode / quota */ } };

const get = (el, bool) => (bool ? el.checked : el.value);
const set = (el, bool, v) => { if (bool) el.checked = !!v; else el.value = v; };

// `main` is read by feature code; `mirror` (if any) just shadows it. The mirror
// dispatches main's native event on change so main's existing handlers run — so
// callers don't need to wire the mirror separately.
function persistSetting(main, { mirror = null, bool = false } = {}) {
  if (!main) return;
  const mirrors = (Array.isArray(mirror) ? mirror : [mirror]).filter(Boolean);
  const key = main.id, evt = bool ? "change" : "input";
  if (key in store) set(main, bool, store[key]);   // silent restore (read before init runs)
  main.addEventListener(evt, () => {
    store[key] = get(main, bool); persist();
    mirrors.forEach((el) => set(el, bool, store[key]));
  });
  mirrors.forEach((el) => {
    set(el, bool, get(main, bool));
    el.addEventListener(evt, () => { set(main, bool, get(el, bool)); main.dispatchEvent(new Event(evt)); });
  });
}

// ---- Light / dark theme ----
// Stored under its own key so the no-FOUC inline script in index.html can apply
// it before the module graph loads. Canvas colours follow the same theme.
const THEME_KEY = "cw.theme";

// Dark is the system default, so the root carries data-theme only for light.
function setTheme(t) {
  const v = t === "light" ? "light" : "dark";
  if (v === "light") document.documentElement.dataset.theme = "light";
  else delete document.documentElement.dataset.theme;
  refreshStagePaint();
  refreshTimelineScrollPreview();
  refreshEditorPreviews();
  draw();
  try { localStorage.setItem(THEME_KEY, v); } catch { /* private mode / quota */ }
  document.querySelectorAll('input[name="theme"]').forEach(radio => { radio.checked = radio.value === v; });
}

// The theme previews show a slice of the editor built from its real parts: the
// toolbar and the two layer sections use the editor's real markup and row renderer,
// with their text drawn as grey bars (style.css, icons kept); their content is fixed example data, never the open project's. The stage strip
// is painted by the stage's own painters (its colours are the spectral palette,
// which is the same in both themes). The clones live in a closed shadow root with
// the app's stylesheets, so they keep their ids, and with them their real styling,
// without clashing with the app's. They are laid out at a fixed natural width
// and zoomed to fit.
// Both side panels are equally wide; padding and gap are --s-sibling (8px) each.
// The picture is 16:10, which makes its card, with the theme's name under it, 4:3; the editor takes what the toolbar leaves of it.
// The stage, its fretboard under it and the artifacts panel make the editor's four parts.
// As in the editor, the three columns are as tall as each other: the layers, the overview over the stage over the neck, the artifacts.
const STAGE_W = 430, OVERVIEW_H = 34, FRET_H = 96, EDITOR_H = 529, STAGE_H = EDITOR_H - OVERVIEW_H - FRET_H - 2 * 8;
const SIDE_W = 250, PREVIEW_W = 2 * SIDE_W + STAGE_W + 4 * 8;
const previews = new WeakMap();   // surface -> its picture, built once
const PREVIEW_LAYERS = [
  { name: 'Lead guitar', color: EDIT_PALETTE[0], active: true, previewDescription: 'Lead · E Standard · 128 notes' },
  { name: 'Rhythm guitar', color: EDIT_PALETTE[1], previewDescription: 'Rhythm · E Standard · 96 notes' },
  { name: 'Bass', color: EDIT_PALETTE[2], previewDescription: 'Bass · E Standard · 64 notes' },
];

function previewToolbar() {
  const toolbar = $('transport').cloneNode(true);
  // The app bar can contain the current project's status. The title is kept, with the
  // name left out: the preview is a skeleton (style.css), the project's name never in it.
  toolbar.querySelector('#appbar')?.remove();
  toolbar.querySelector('#projTab').hidden = false;
  toolbar.querySelector('#projDirtyDot').hidden = true;
  toolbar.querySelector('#projTabName').textContent = '';
  const time = toolbar.querySelector('#time');
  time.textContent = '0:00 / 0:00'; time.hidden = true;
  toolbar.querySelector('#speed').value = '1';
  toolbar.querySelector('#metro').checked = false;
  toolbar.querySelector('#seek').value = '0';
  toolbar.querySelector('#play').innerHTML = icon('play');
  return toolbar;
}

function paintPreviewStage(canvas, color) {
  const dp = dpr();
  canvas.width = Math.round(STAGE_W * dp); canvas.height = Math.round(STAGE_H * dp);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dp, 0, 0, dp, 0, 0);
  ctx.fillStyle = PAINT.ground; ctx.fillRect(0, 0, STAGE_W, STAGE_H);
  const half = 15, rowH = 20, spacing = 22;
  for (let i = 0; i * half < STAGE_W; i++) paintTimeGridLine(ctx, i * half, 0, STAGE_H, i % 8 ? i % 2 ? 'sub' : 'beat' : 'bar');
  for (const [beat, row, beats] of [[0, 15, 2], [2, 11, 1], [3, 9, 1], [4, 13, 3], [8, 6, 2], [10, 10, 2], [12, 3, 4]])
    paintNoteRow(ctx, beat * 2 * half, 20 + row * spacing, beats * 2 * half, rowH, color);
  for (let bar = 0; bar * 8 * half < STAGE_W; bar++) paintBarNumber(ctx, bar * 8 * half, STAGE_H - 3, String(bar + 1));
  ctx.strokeStyle = PAINT.accent; ctx.lineWidth = 2;
  ctx.beginPath(); ctx.moveTo(5 * 2 * half, 0); ctx.lineTo(5 * 2 * half, STAGE_H); ctx.stroke();
}

// The overview strip over the stage: the whole song small, with the part the stage shows boxed.
function paintPreviewOverview(canvas, color) {
  const dp = dpr();
  canvas.width = Math.round(STAGE_W * dp); canvas.height = Math.round(OVERVIEW_H * dp);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dp, 0, 0, dp, 0, 0);
  ctx.fillStyle = PAINT.ground; ctx.fillRect(0, 0, STAGE_W, OVERVIEW_H);
  ctx.fillStyle = color;
  for (let x = 6; x < STAGE_W - 6; x += 7) { const h = 2 + ((x * 7919) % 11); ctx.fillRect(x, OVERVIEW_H - 4 - h, 4, h); }
  ctx.strokeStyle = PAINT.accent; ctx.lineWidth = 1.5; ctx.strokeRect(150.5, 3.5, 110, OVERVIEW_H - 7);
}

// A neck: six strings, frets, and a few notes in the layer's colour.
function paintPreviewFretboard(canvas, color) {
  const dp = dpr();
  canvas.width = Math.round(STAGE_W * dp); canvas.height = Math.round(FRET_H * dp);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dp, 0, 0, dp, 0, 0);
  ctx.fillStyle = PAINT.ground; ctx.fillRect(0, 0, STAGE_W, FRET_H);
  const gap = (FRET_H - 12) / 5;
  ctx.strokeStyle = 'rgba(255,255,255,.28)'; ctx.lineWidth = 1;
  for (let i = 0; i < 6; i++) { ctx.beginPath(); ctx.moveTo(0, 6 + i * gap); ctx.lineTo(STAGE_W, 6 + i * gap); ctx.stroke(); }
  ctx.strokeStyle = 'rgba(255,255,255,.16)';
  for (let f = 1; f < 14; f++) { const x = Math.round(STAGE_W * (1 - 0.94 ** (f * 3.4)) * 1.1); ctx.beginPath(); ctx.moveTo(x, 6); ctx.lineTo(x, FRET_H - 6); ctx.stroke(); }
  ctx.fillStyle = color;
  for (const [x, string] of [[70, 4], [140, 3], [215, 2], [215, 4], [300, 1], [365, 3]]) {
    ctx.beginPath(); ctx.arc(x, 6 + string * gap, 5.5, 0, Math.PI * 2); ctx.fill();
  }
}

// The artifacts panel: its real section headers over rows of grey bars with a marker dot.
function previewArtifacts() {
  const panel = document.createElement('div');
  panel.className = 'theme-preview-artifacts';
  panel.style.width = SIDE_W + 'px'; panel.style.height = EDITOR_H + 'px';
  for (const [toggle, rows] of [['artifactReferencesToggle', 5], ['artifactMotifsToggle', 4]]) {
    const head = $(toggle).closest('.side-header').cloneNode(true);
    head.querySelector('.artifact-count').textContent = '';
    panel.append(head);
    for (let i = 0; i < rows; i++) {
      const row = document.createElement('div'); row.className = 'tp-row';
      row.append(Object.assign(document.createElement('i'), { className: 'tp-dot' }), Object.assign(document.createElement('span'), { className: 'tp-line' }));
      panel.append(row);
    }
  }
  return panel;
}

// A copy of a sidebar section with only its title: not the open project's bus volume, rows,
// folded state or dragged height.
function previewSection(id) {
  const section = $(id).cloneNode(true);
  section.classList.remove('collapsed', 'folding');
  section.removeAttribute('style');
  section.querySelector('.side-header').replaceChildren(section.querySelector('.side-label'));
  section.querySelector('.side-items').removeAttribute('style');
  return section;
}

function previewAdd() {
  const actions = document.createElement('div');
  actions.className = 'layer-actions';
  const add = document.createElement('button');
  add.className = 'icon-btn icon-btn--compact layer-add';
  add.innerHTML = icon('plus', 16);
  actions.append(add);
  return actions;
}

// The audio layer rows, in the markup the project's stem list builds: the full song, then two parts.
function previewStemRow(name, index) {
  const row = document.createElement('div');
  row.className = 'stem-row' + (index ? '' : ' stem-master viewing');
  const title = Object.assign(document.createElement('button'), { className: 'stem-name', textContent: name });
  const edit = Object.assign(document.createElement('button'), { className: 'stem-btn edit', innerHTML: icon('edit', 14) });
  const solo = Object.assign(document.createElement('button'), { className: 'stem-btn solo', textContent: 'S' });
  const mute = volumeControl({ id: `preview-stem-${index}`, volume: 1, muted: false },
    { name, onChange() {}, onMute() {}, onDone() {} });
  const ctrls = document.createElement('div');
  ctrls.className = 'stem-ctrls';
  ctrls.append(edit, ...(index ? [solo] : []), mute);
  row.append(title, ctrls);
  return row;
}

function renderThemePreviews() {
  const sheets = [...document.querySelectorAll('link[rel="stylesheet"]')];
  for (const surface of document.querySelectorAll('.theme-preview-surface')) {
    const built = previews.get(surface);
    if (built) { built.style.zoom = String(surface.clientWidth / PREVIEW_W); continue; }
    const root = surface.attachShadow({ mode: 'closed' });
    const content = document.createElement('div');
    previews.set(surface, content);
    content.className = 'theme-preview-content';
    content.style.visibility = 'hidden';   // until its stylesheets arrive and show it (style.css)
    content.inert = true;
    content.style.width = PREVIEW_W + 'px';
    content.style.zoom = String(surface.clientWidth / PREVIEW_W);
    const side = document.createElement('aside');
    side.id = 'sidebar';
    const audio = previewSection('stemsSection');
    audio.querySelector('.side-items').replaceChildren(...['Full song', 'Guitar', 'Bass'].map(previewStemRow), previewAdd());
    const notes = previewSection('layersSection');
    notes.querySelector('.side-items').replaceChildren(...PREVIEW_LAYERS.map((sample, index) => createLaneRow({
      ...sample, id: `preview-${index}`, visible: true, locked: false, muted: false, volume: 1,
    }, { preview: true })), previewAdd());
    side.append(audio, $('sepDrag').cloneNode(true), notes);
    const stage = document.createElement('canvas');
    stage.className = 'theme-preview-stage';
    stage.style.width = STAGE_W + 'px'; stage.style.height = STAGE_H + 'px';
    const editor = document.createElement('div');
    editor.className = 'theme-preview-editor';
    const overview = document.createElement('canvas');
    overview.className = 'theme-preview-stage';
    overview.style.width = STAGE_W + 'px'; overview.style.height = OVERVIEW_H + 'px';
    side.style.setProperty('--sidebar-w', SIDE_W + 'px');   // the sections are sized from it too
    side.style.height = EDITOR_H + 'px';
    const fret = document.createElement('canvas');
    fret.className = 'theme-preview-stage';
    fret.style.width = STAGE_W + 'px'; fret.style.height = FRET_H + 'px';
    const middle = document.createElement('div');
    middle.className = 'theme-preview-middle';
    middle.append(overview, stage, fret);
    editor.append(side, middle, previewArtifacts());
    content.append(previewToolbar(), editor);
    root.replaceChildren(...sheets.map(link => link.cloneNode()), content);
    paintPreviewStage(stage, PREVIEW_LAYERS[0].color);
    paintPreviewFretboard(fret, PREVIEW_LAYERS[0].color);
    paintPreviewOverview(overview, PREVIEW_LAYERS[0].color);
  }
}

function init_theme() {
  // A new width only rescales the previews. Rebuilding them loads the stylesheets again, and
  // an unstyled picture changes the pane's size, which asked for another rebuild, endlessly.
  let renderedWidth = 0;
  new ResizeObserver(([entry]) => {
    const width = entry.contentRect.width;
    if ($('spAppearance').hidden || !width || width === renderedWidth) return;
    renderedWidth = width;
    renderThemePreviews();
  }).observe($('spAppearance'));
  for (const radio of document.querySelectorAll('input[name="theme"]')) {
    radio.addEventListener("input", () => { if (radio.checked) setTheme(radio.value); });
  }
  // The inline head script already set data-theme; reflect it in the control.
  setTheme(document.documentElement.dataset.theme === "light" ? "light" : "dark");
}

// Restore must happen before the feature inits read these inputs (see main.js).
// Interface scale: the window's own zoom, through its bridge (no-op in a plain browser).
function init_ui_scale() {
  const input = $("uiScale");
  persistSetting(input);
  // The app's own slider: rest marks at the snap points and a click-to-reset default.
  const slot = document.createComment("");   // the slider moves into its wrapper, so it can't replace itself
  input.replaceWith(slot);
  slot.replaceWith(parameterSlider(input, {
    min: 0.5, max: 2, step: 0.05, defaultValue: 1, format: v => `${v}x`,
    snapPoints: [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2],
    onDefault: () => { input.value = "1"; input.dispatchEvent(new Event("input")); input.dispatchEvent(new Event("change")); },
  }));
  const show = () => { $("uiScaleValue").textContent = `${Number(input.value)}x`; input.setAttribute("aria-valuetext", `${Number(input.value)} times`); };
  const apply = () => window.desktop?.set_zoom?.(Number(input.value) || 1);
  input.addEventListener("input", show);
  input.addEventListener("change", apply);   // on release: each zoom reflows the whole page
  show();
  apply();
}

export function init_settings() {
  init_ui_scale();
  if ('traceRange' in store && store.traceRange !== normalizeTraceRange(store.traceRange)) {
    store.traceRange = normalizeTraceRange(store.traceRange); persist();
  }
  persistSetting($("traceSnap"), { mirror: [$("traceSnapM"), $('quickTraceSnap')], bool: true });
  persistSetting($("traceRange"), { mirror: [$("traceRangeM"), $('quickTraceRange')] });
  persistSetting($("traceThreshold"), { mirror: $('quickTraceThreshold') });
  // The fretboard reads its options straight off the inputs while it draws, the way
  // the voicing engine reads its own preferences — so persisting them and repainting
  // is the whole wiring. These controls live in Editor options.
  persistSetting($("fretboardOnionEnabled"), { bool: true });
  persistSetting($("fretNumbering"));
  persistSetting($("playbackScrollMode"));
  // Migrate the former Off preference to Page. Manual scrolling now suspends
  // following for just the current playback run, independently of this choice.
  const scrollMode = $("playbackScrollMode");
  if (!["page", "follow"].includes(scrollMode.value)) {
    scrollMode.value = "page"; store.playbackScrollMode = "page"; persist();
  }
  const scrollChoices = [...document.querySelectorAll('input[name="playbackScrollMode"]')];
  const syncScrollChoices = () => scrollChoices.forEach(radio => { radio.checked = radio.value === scrollMode.value; });
  syncScrollChoices();
  scrollMode.addEventListener("input", syncScrollChoices);
  for (const radio of scrollChoices) radio.addEventListener("input", () => {
    if (!radio.checked) return;
    scrollMode.value = radio.value; scrollMode.dispatchEvent(new Event("input"));
  });
  initTimelineScrollPreview();
  persistSetting($("fretboardStringOrder"));
  persistSetting($("fretboardAnimations"), { bool: true });
  for (const id of ['spectrogramNoteNames', 'spectrogramPositions', 'spectrogramEffects', 'spectrogramTails']) {
    persistSetting($(id));
    $(id).addEventListener('input', () => { refreshEditorPreviews(); draw(); });
  }
  persistSetting($("noteLabelSize"));
  {
    const input = $("noteLabelSize"), slot = document.createComment("");
    input.replaceWith(slot);
    slot.replaceWith(parameterSlider(input, {
      min: 10, max: 16, step: 1, defaultValue: 12, format: v => `${v} px`, snapPoints: [10, 11, 12, 13, 14, 15, 16],
      onDefault: () => { input.value = "12"; input.dispatchEvent(new Event("input")); input.dispatchEvent(new Event("change")); },
    }));
  }
  const showNoteSize = () => {
    const input = $("noteLabelSize");
    $("noteLabelSizeValue").textContent = `${input.value} px`;
    input.setAttribute('aria-valuetext', `${input.value} pixels`);
    refreshEditorPreviews(); draw();
  };
  $("noteLabelSize").addEventListener('input', showNoteSize);
  showNoteSize();
  const labelChoices = [...document.querySelectorAll('input[name="fretboardLabels"]')];
  const savedLabels = ["fingers", "notes", "both", "none"].includes(store.fretboardLabels) ? store.fretboardLabels : "both";
  for (const radio of labelChoices) {
    radio.checked = radio.value === savedLabels;
    radio.addEventListener("input", () => {
      if (!radio.checked) return;
      store.fretboardLabels = radio.value; persist(); drawFretboard(); refreshEditorPreviews();
    });
  }
  for (const id of ["playbackScrollMode", "fretboardStringOrder", "fretboardAnimations", "fretNumbering", "fretboardOnionEnabled"]) {
    $(id).addEventListener(["fretboardAnimations", "fretboardOnionEnabled"].includes(id) ? "change" : "input", () => {
      draw(); refreshEditorPreviews();
    });
  }
  for (const id of ["onionAlphaPrev", "onionAlphaNext"]) {
    persistSetting($(id));
    const show = () => {
      $(id + "Value").textContent = `${$(id).value}%`;
      drawFretboard(); refreshEditorPreviews();
    };
    $(id).addEventListener("input", show);
    show();
  }
  initEditorPreviews();
  persist();
  init_theme();
}
