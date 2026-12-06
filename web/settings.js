// App-wide preferences that survive reloads (localStorage), independent of the
// open project. Each setting has one authoritative input (the one feature code
// reads) plus an optional mirror copy in the Settings modal; the two stay in
// lock-step and changes are persisted by the input's id.

import { $ } from "./dom.js";
import { drawFretboard } from "./fretboard.js";
import { refreshStagePaint } from "./stage-paint.js";
import { draw } from "./repaint.js";
import { initTimelineScrollPreview, refreshTimelineScrollPreview } from "./timeline-scroll-preview.js";
import { initEditorPreviews, refreshEditorPreviews } from "./editor-previews.js";
import { migrateNoteAppearanceSettings } from "./spectrogram-labels.js";
import { setNoteStyle } from "./note-style.js";
import { normalizeTraceRange } from './drawing-options.js';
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

// ---- Theme: System, Dark or Light ----
// Stored under its own key so the no-FOUC inline script in index.html can apply
// it before the module graph loads. Canvas colours follow the same theme.
const THEME_KEY = "cw.theme";
const systemLight = matchMedia("(prefers-color-scheme: light)");
let themeChoice = "system";

// Dark is the :root palette, so the root carries data-theme only for light.
function applyTheme() {
  if (themeChoice === "light" || (themeChoice === "system" && systemLight.matches)) document.documentElement.dataset.theme = "light";
  else delete document.documentElement.dataset.theme;
  refreshStagePaint();
  refreshTimelineScrollPreview();
  refreshEditorPreviews();
  draw();
}

function setTheme(t) {
  themeChoice = t === "dark" || t === "light" ? t : "system";
  applyTheme();
  try { localStorage.setItem(THEME_KEY, themeChoice); } catch { /* private mode / quota */ }
  document.querySelectorAll('input[name="theme"]').forEach(radio => { radio.checked = radio.value === themeChoice; });
}

function init_theme() {
  for (const radio of document.querySelectorAll('input[name="theme"]')) {
    radio.addEventListener("input", () => { if (radio.checked) setTheme(radio.value); });
  }
  systemLight.addEventListener("change", applyTheme);   // the system switched while the app is open
  let saved = null;
  try { saved = localStorage.getItem(THEME_KEY); } catch { /* private mode */ }
  setTheme(saved);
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
  persistSetting($("noteStyle"));
  setNoteStyle($("noteStyle").value);
  $("noteStyle").addEventListener("input", () => { setNoteStyle($("noteStyle").value); refreshEditorPreviews(); draw(); });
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
