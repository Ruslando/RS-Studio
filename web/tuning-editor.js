// Settings → Tunings. Tiles of the tunings with one instrument and string count (the two switches
// by the title) over the selected one, drawn as a tuner: a column per string. Everything edits a
// draft: Settings' Apply saves it, Cancel and Escape drop it, and no layer or saved tuning changes
// before then.
//
// Your own tunings change in place. A built-in one never changes: editing it
// starts a copy ("fork") that is kept only through "Save as my tuning". A shape no tuning has
// (an 8-string guitar) opens as its standard strings, saved the same way.
// Leaving an unsaved fork asks first.
//
// A tuning is its open strings, not its name: two tunings with the same strings
// are one tuning. Saving strings that another tuning already has is refused,
// whatever it is called (clashOf).
import { ESC_DEPTH, registerEscapeLayer } from "./escape-stack.js";
import { confirmAction } from "./dialog.js";
import { toast } from "./notify.js";
import { icon } from "./icons.js";
import { releaseLaneSynth, renderLayerSettings } from "./lanes.js";
import { refreshSaveState } from "./save-state.js";
import { draw } from "./repaint.js";
import { S } from "./store.js";
import { TUNINGS, customTunings, laneTuning, newTuningId, replaceCustomTunings, tuningKeyFor } from "./lane-tuning.js";
import { parseTuning, tuningToNames } from "./util.js";
import { refreshTabIfOpen } from "./tablature.js";
import { noteName, notesLowToHigh } from "./util.js";
import { auditionNote, loadVoice } from "./playback.js";
import { rsStringKey } from "./string-colors.js";

// C0..E6: low enough for a 5/6-string bass (B0 = 23), high enough for any guitar.
const NOTE_MIN = 12, NOTE_MAX = 88;
// Picking an instrument or a string count starts from that standard tuning
// (highest string first, as stored).
const STANDARD = {
  guitar: { 6: [64, 59, 55, 50, 45, 40], 7: [64, 59, 55, 50, 45, 40, 35], 8: [64, 59, 55, 50, 45, 40, 35, 30] },
  bass: { 4: [43, 38, 33, 28], 5: [43, 38, 33, 28, 23], 6: [48, 43, 38, 33, 28, 23] },
};
const DEFAULT_STRINGS = { guitar: 6, bass: 4 };
const INSTRUMENT_LABEL = { guitar: "Guitar", bass: "Bass" };
const standard = (instrument, count) => (STANDARD[instrument][count] || STANDARD[instrument][DEFAULT_STRINGS[instrument]]).slice();
// Tunings saved before the field existed: a top string below D3 is a bass.
const instrumentOf = (t, midis) => t.instrument || (midis[0] < 50 ? "bass" : "guitar");
const builtinInstrument = (key) => (key.startsWith("bass") ? "bass" : "guitar");

const listEl = document.getElementById("tuningList");
const editorEl = document.getElementById("tuningEditor");
const shapeEl = document.getElementById("tuningShape");
const newBtn = document.getElementById("tuningNewBtn");
const STRING_ORDER_KEY = "cw.tuningStringOrder";
let stringOrder = "low-left";
try { if (localStorage.getItem(STRING_ORDER_KEY) === "high-left") stringOrder = "high-left"; } catch { /* private mode */ }
let playing = 0, playingTimer = 0;   // the string being heard, 0 for none
// A string is heard in the voice a note layer of its instrument has: these stand in for the layer.
const VOICES = { guitar: { instrument: "electric", volume: 1 }, bass: { instrument: "bass", volume: 1 } };
let asked = 0;   // the latest string asked for: a slow first load must not sound an older one

let draft = null;   // your tunings as edited: [{ id, name, notes, instrument }]
let sel = null;     // { id } of one of yours, { key } of a built-in, or { shape: { instrument, count } }
let fork = null;    // an edited built-in or shape: { name, midis, instrument }
let draftBaseline = "";

const builtinName = (key) => TUNINGS[key].label.replace(/\s*\(.*\)$/, "");
const shapeName = ({ instrument, count }) => `${notesLowToHigh(standard(instrument, count)).split(" ")[0]} Standard`;
const sameMidis = (a, b) => a.length === b.length && a.every((p, i) => p === b[i]);
const allNames = () => [...draft.map((t) => t.name), ...Object.keys(TUNINGS).map(builtinName)]
  .map((n) => n.trim().toLowerCase());
const uniqueName = (base) => {
  const taken = new Set(allNames());
  for (let i = 1; ; i++) { const n = i === 1 ? base : `${base} ${i}`; if (!taken.has(n.toLowerCase())) return n; }
};
// The other tuning with these strings: a built-in, or another of yours. Its name, or null.
function clashOf(midis, exceptId = null) {
  const key = Object.keys(TUNINGS).find((k) => sameMidis(TUNINGS[k].tuning, midis));
  if (key) return builtinName(key);
  return draft.find((t) => t.id !== exceptId && sameMidis(parseTuning(t.notes) || [], midis))?.name || null;
}
const lanesUsing = (id) => (S.state?.editLanes || []).filter((lane) => lane.tuning === id);
const mine = () => (sel?.id ? draft.find((t) => t.id === sel.id) : null);
// What the selection is when it is not one of yours: a built-in, or a shape's standard strings.
function base() {
  if (sel.key) return { name: builtinName(sel.key), midis: TUNINGS[sel.key].tuning.slice(), instrument: builtinInstrument(sel.key) };
  const { instrument, count } = sel.shape;
  return { name: shapeName(sel.shape), midis: standard(instrument, count), instrument };
}
const forkDirty = () => !!fork && !sameMidis(fork.midis, base().midis);

function current() {
  const t = mine();
  if (t) { const midis = parseTuning(t.notes) || standard("guitar", 6); return { name: t.name, midis, instrument: instrumentOf(t, midis) }; }
  return fork || base();
}

function edit(patch) {
  const t = mine();
  if (t) {
    if (patch.name != null) t.name = patch.name;
    if (patch.midis) t.notes = tuningToNames(patch.midis);
    if (patch.instrument) t.instrument = patch.instrument;
  } else {
    fork = fork || base();
    Object.assign(fork, patch);
  }
  window.dispatchEvent(new Event("settings-draft-changed"));
}

// ---- lifecycle (called by the Settings window) ----

export function beginTuningDraft(selectKey) {
  draft = customTunings.map((t) => ({ ...t }));
  draftBaseline = JSON.stringify(draft);
  fork = null;
  sel = draft.some((t) => t.id === selectKey) ? { id: selectKey }
    : TUNINGS[selectKey] ? { key: selectKey }
    : draft[0] ? { id: draft[0].id } : { key: "guitar6" };
  render();
}
export const tuningDraftOpen = () => !!draft;
export const tuningDraftDirty = () => !!draft && (JSON.stringify(draft) !== draftBaseline || forkDirty());
export function dropTuningDraft() { draft = null; fork = null; sel = null; silence(); }

// Back to the saved tunings, staying on the one on show. One that was only in the draft is gone:
// the first preset of its shape takes its place.
export function revertTuningDraft() {
  if (!draft) return;
  const keep = sel, { midis, instrument } = current();
  silence();
  beginTuningDraft(keep.id || keep.key);
  if (keep.shape) sel = keep;
  else if (keep.id && !draft.some((t) => t.id === keep.id)) {
    const key = builtins(instrument, midis.length)[0];
    sel = key ? { key } : { shape: { instrument, count: midis.length } };
  }
  render();
}

// Apply: false when an unsaved built-in edit made the user stay.
export async function saveTuningDraft({ keepOpen = false } = {}) {
  if (!draft) return true;
  if (forkDirty() && !(await confirmDiscard())) return false;
  const twin = draft.findLast((t) => clashOf(parseTuning(t.notes) || [], t.id));   // the newer of two is the one to fix
  if (twin) {
    toast(`“${twin.name}” has the same strings as “${clashOf(parseTuning(twin.notes) || [], twin.id)}”. Change them or delete it.`, 6000, "error");
    if (sel?.id !== twin.id) await select({ id: twin.id });
    return false;
  }
  const before = new Map(customTunings.map((t) => [t.id, t.notes]));
  const after = new Map(draft.map((t) => [t.id, t]));
  const lanes = S.state?.editLanes || [];
  // A deleted tuning a layer still uses keeps its strings as an unnamed tuning
  // rather than falling back to standard. Delete is refused for a tuning in
  // use, so this is the fallback, not the rule.
  for (const lane of lanes)
    if (before.has(lane.tuning) && !after.has(lane.tuning)) {
      lane.customTuning = tuningToNames(laneTuning(lane));
      lane.tuning = "custom";
    }
  replaceCustomTunings(draft);
  for (const lane of lanes) {
    const t = after.get(lane.tuning);
    if (t && before.get(t.id) !== t.notes) { lane.customTuning = t.notes; }
    // Bare strings a tuning now has are that tuning.
    if (lane.tuning === "custom") lane.tuning = tuningKeyFor(laneTuning(lane)) || "custom";
  }
  const shape = sel?.shape;
  if (keepOpen) beginTuningDraft(sel?.id || sel?.key); else dropTuningDraft();
  if (keepOpen && shape) { sel = { shape }; render(); }
  renderLayerSettings(); draw(); refreshTabIfOpen(); refreshSaveState();
  return true;
}

const confirmDiscard = () => confirmAction({
  title: "Discard changes?",
  message: `Your changes to “${base().name}” are not saved. Built-in tunings stay as they are; use “Save as my tuning” to keep the changes.`,
  confirmLabel: "Discard", danger: true,
});

async function select(target) {
  if (forkDirty() && !(await confirmDiscard())) return false;
  fork = null;
  sel = target;
  render();
  return true;
}

// ---- actions ----

// A new tuning starts from the strings on show (unsaved edits included, so nothing is lost).
// Until its strings differ from every other tuning's, Apply refuses it.
function newTuning() {
  const { midis, instrument } = current();
  const t = { id: newTuningId(), name: uniqueName("New tuning"), notes: tuningToNames(midis), instrument };
  fork = null;
  draft.push(t);
  sel = { id: t.id };
  render();
  editorEl.querySelector(".tuning-name")?.select();
}

// An edited built-in becomes a tuning of your own (Save is refused while its
// strings are another tuning's).
function save() {
  const { midis, instrument } = current();
  const t = { id: newTuningId(), name: uniqueName(`${base().name} copy`), notes: tuningToNames(midis), instrument };
  draft.push(t);
  fork = null;
  sel = { id: t.id };
  render();
  editorEl.querySelector(".tuning-name")?.select();
}

function remove() {
  const i = draft.findIndex((t) => t.id === sel.id);
  draft.splice(i, 1);
  const next = draft[Math.min(i, draft.length - 1)];
  sel = next ? { id: next.id } : { key: "guitar6" };
  render();
}

// ---- rendering ----

function render() {
  if (!draft) return;
  renderShape();
  renderList();
  renderEditor();
  loadVoice(VOICES[current().instrument]);   // so the first string asked for answers at once
  listEl.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  window.dispatchEvent(new Event("settings-draft-changed"));
}

// The app's segmented switch.
function pill(label, options, value, onPick, className) {
  const group = document.createElement("div");
  group.className = `pill ${className}`;
  group.setAttribute("role", "radiogroup");
  group.setAttribute("aria-label", label);
  for (const [v, text] of options) {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = text; b.dataset.value = String(v);
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(v === value));
    b.addEventListener("click", () => { if (v !== value) onPick(v); });
    group.append(b);
  }
  return group;
}

const midisOf = (t) => parseTuning(t.notes) || [];
const yours = (instrument, count) => draft.filter((t) => midisOf(t).length === count && instrumentOf(t, midisOf(t)) === instrument);
const builtins = (instrument, count) => Object.keys(TUNINGS)
  .filter((k) => builtinInstrument(k) === instrument && TUNINGS[k].tuning.length === count);

async function showShape(instrument, count) {
  const key = builtins(instrument, count)[0], own = yours(instrument, count)[0];
  const done = await select(key ? { key } : own ? { id: own.id } : { shape: { instrument, count } });
  if (done) shapeEl.querySelector(`.tuning-counts [data-value="${count}"]`)?.focus({ preventScroll: true });
}

function renderShape() {
  const { midis, instrument } = current();
  const counts = new Set([...Object.keys(STANDARD[instrument]).map(Number), midis.length,
    ...draft.filter((t) => instrumentOf(t, midisOf(t)) === instrument).map((t) => midisOf(t).length)]);
  const strings = pill("Strings", [...counts].sort((a, b) => a - b).map((n) => [n, String(n)]), midis.length,
    (n) => showShape(instrument, n), "tuning-counts");
  shapeEl.replaceChildren(
    pill("Instrument", Object.entries(INSTRUMENT_LABEL), instrument, (v) => showShape(v, DEFAULT_STRINGS[v]), "tuning-instruments"),
    strings);
}

function tile(target, name, midis, selected) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "tuning-item";
  b.setAttribute("role", "option");
  b.setAttribute("aria-selected", String(selected));
  b.tabIndex = selected ? 0 : -1;
  const n = document.createElement("span"); n.className = "tuning-item-name"; n.textContent = name;
  const notes = document.createElement("span"); notes.className = "tuning-item-notes"; notes.textContent = notesLowToHigh(midis);
  b.append(n, notes);
  b.addEventListener("click", () => { if (!selected) select(target); });
  return b;
}

function renderList() {
  const { midis, instrument } = current();
  const count = midis.length;
  const own = yours(instrument, count).map((t) => tile({ id: t.id }, t.name || "Untitled", midisOf(t), sel.id === t.id));
  // An edited built-in shows its edits on its tile too, so the tile matches the editor.
  const shipped = builtins(instrument, count).map((key) => tile({ key }, builtinName(key),
    sel.key === key ? midis : TUNINGS[key].tuning, sel.key === key));
  const shaped = sel.shape ? [tile({ shape: sel.shape }, shapeName(sel.shape), midis, true)] : [];
  listEl.replaceChildren(...own, ...shaped, ...shipped, newBtn);
}

const stepBtn = (html, title, on, className, disabled = false) => {
  const b = document.createElement("button");
  b.type = "button"; b.className = className; b.innerHTML = html;
  b.title = title; b.setAttribute("aria-label", title); b.disabled = disabled;
  b.addEventListener("click", on);
  return b;
};

function selectOf(options, value, onPick, className = "") {
  const s = document.createElement("select");
  if (className) s.className = className;
  for (const [v, label] of options) s.append(new Option(label, String(v)));
  s.value = String(value);
  s.addEventListener("change", () => onPick(s.value));
  return s;
}

const labelled = (text, control) => {
  const l = document.createElement("label");
  l.append(text, control);
  return l;
};

const textButton = (text, on, className = "") => {
  const b = document.createElement("button");
  b.type = "button"; b.textContent = text; b.className = className;
  b.addEventListener("click", on);
  return b;
};

// What Reset goes back to: your tuning as saved, or the built-in as shipped. A
// tuning added in this session has nothing to go back to.
function original() {
  if (!sel.id) return base();
  const saved = customTunings.find((c) => c.id === sel.id);
  if (!saved) return null;
  const midis = parseTuning(saved.notes) || standard("guitar", 6);
  return { name: saved.name, midis, instrument: instrumentOf(saved, midis) };
}

function markPlaying() {
  for (const column of editorEl.querySelectorAll(".tuning-string-row"))
    column.classList.toggle("playing", Number(column.dataset.string) === playing);
}
async function hear(number, midi) {
  const voice = VOICES[current().instrument], mine = ++asked;
  playing = number; markPlaying();
  clearTimeout(playingTimer);
  await loadVoice(voice);
  if (mine !== asked) return;
  auditionNote({ pitch: midi, start: 0, end: 1.4 }, voice);
  playingTimer = setTimeout(() => { playing = 0; markPlaying(); }, 1400);
}
function silence() {
  asked++; clearTimeout(playingTimer); playing = 0;
  for (const voice of Object.values(VOICES)) releaseLaneSynth(voice);
}

function closePitchPicker() {
  const picker = editorEl.querySelector('.tuning-pitch-picker:not([hidden])');
  if (!picker || picker.closest('.sp-pane[hidden]')) return false;
  picker.hidden = true;
  const button = editorEl.querySelector(`[data-string="${picker.dataset.for}"] .tuning-pitch`);
  button.setAttribute('aria-expanded', 'false');
  button.focus({ preventScroll: true });
  return true;
}
registerEscapeLayer(ESC_DEPTH.popover, closePitchPicker);

function renderEditor() {
  const t = mine();
  const { name, midis, instrument } = current();
  const set = (patch) => { edit(patch); render(); };
  const o = original();
  const twin = clashOf(midis, t?.id);

  // The name, and what can be done with the tuning.
  const top = document.createElement("div");
  top.className = "tuning-top";
  let title;
  const differs = (shownName) => !!o && (o.name !== shownName || !sameMidis(o.midis, midis));
  const reset = textButton("Reset", () => {
    if (t) set({ name: o.name, midis: o.midis.slice(), instrument: o.instrument });
    else { fork = null; render(); }
  }, "tuning-reset");
  reset.hidden = !differs(name);
  if (t) {
    title = document.createElement("input");
    title.type = "text"; title.className = "tuning-name"; title.value = name; title.placeholder = "Name";
    title.setAttribute("aria-label", "Name");
    title.addEventListener("input", () => { edit({ name: title.value }); renderList(); reset.hidden = !differs(title.value); });
  } else {
    title = document.createElement("h3");
    title.className = "tuning-title"; title.textContent = name;
  }
  const spacer = document.createElement("span");
  spacer.className = "tuning-spacer";
  let action;
  if (t) {
    const users = lanesUsing(t.id);
    action = textButton("Delete", remove, "danger");
    action.disabled = users.length > 0;
    action.title = users.length
      ? `In use by ${users.map((l) => `“${l.name}”`).join(", ")}. Give ${users.length === 1 ? "that layer" : "those layers"} another tuning first.`
      : "Delete this tuning";
  } else {
    action = textButton("Save as my tuning", save, "tuning-save");
    action.disabled = !!twin;
    action.title = twin ? `“${twin}” already has these strings. Change them to save a tuning of your own.` : "";
  }
  top.append(title, spacer, reset, action);

  // One column per string. Physical string numbers and storage order do not follow the display order.
  const standardMidis = STANDARD[instrument][midis.length];
  const columns = document.createElement("div");
  columns.className = "tuning-strings";
  const pickers = document.createElement("div");
  pickers.className = "tuning-pickers";
  const ordered = midis.map((p, index) => ({ p, index }));
  if (stringOrder === "low-left") ordered.reverse();
  for (const { p, index } of ordered) {
    const number = index + 1;
    const column = document.createElement("div");
    column.className = "tuning-string-row";
    column.dataset.string = String(number);
    // Rocksmith's colour for this string; one it has none for stays neutral. A five- or six-string
    // bass adds a low string unless its lowest is still an E1 (a "High C" adds on top).
    const colour = rsStringKey(index, midis.length,
      instrument === "bass" ? Number(midis.length > 4 && Math.min(...midis) < 28) : undefined);
    if (colour) column.style.setProperty("--string", `var(--stage-string-${colour.slice(6).toLowerCase()})`);
    const pick = (v, focus, expanded = false) => {
      const m = midis.slice(); m[index] = Math.max(NOTE_MIN, Math.min(NOTE_MAX, v));
      set({ midis: m });
      const next = editorEl.querySelector(`[data-string="${number}"]`);
      if (expanded) next.querySelector('.tuning-pitch').click();
      const target = editorEl.querySelector(expanded ? `#tuningPitch${number} ${focus}` : `[data-string="${number}"] ${focus}`);
      (target?.disabled ? next.querySelector('.tuning-pitch') : target)?.focus({ preventScroll: true });
    };
    const play = stepBtn(`${icon("speaker", 14)}<span>${number}</span>`, `Hear string ${number}, ${noteName(p)}`,
      () => hear(number, p), "tuning-play");
    const up = stepBtn(icon("plus", 14), `String ${number} up a semitone`, () => pick(p + 1, '.tuning-string-up'), "tuning-string-up", p >= NOTE_MAX);
    const down = stepBtn(icon("minus", 14), `String ${number} down a semitone`, () => pick(p - 1, '.tuning-string-down'), "tuning-string-down", p <= NOTE_MIN);
    const dial = document.createElement("button");
    dial.type = "button"; dial.className = "tuning-pitch";
    const letter = document.createElement("b"); letter.textContent = noteName(p).replace(/-?\d+$/, "");
    const octaveMark = document.createElement("i"); octaveMark.textContent = noteName(p).slice(letter.textContent.length);
    dial.append(letter, octaveMark);
    dial.setAttribute("aria-label", `String ${number}: ${noteName(p)}. Choose pitch`);
    dial.setAttribute("aria-expanded", "false");
    dial.setAttribute("aria-controls", `tuningPitch${number}`);
    const off = standardMidis ? p - standardMidis[index] : 0;
    dial.classList.toggle("moved", off !== 0);
    const offset = document.createElement("span");
    offset.className = "tuning-offset";
    offset.textContent = off === 0 ? "" : off > 0 ? `+${off}` : `−${-off}`;
    if (off) offset.title = `${Math.abs(off)} semitone${Math.abs(off) === 1 ? "" : "s"} ${off > 0 ? "above" : "below"} standard`;

    const picker = document.createElement("div");
    picker.className = "tuning-pitch-picker"; picker.id = `tuningPitch${number}`; picker.dataset.for = String(number); picker.hidden = true;
    const octave = Math.floor(p / 12) - 1;
    const noteOptions = Array.from({ length: 12 }, (_, n) => [n, noteName(60 + n).replace(/\d+$/, '')]);
    const note = selectOf(noteOptions, p % 12, v => pick((octave + 1) * 12 + Number(v), '.tuning-note', true), 'tuning-note');
    for (const option of note.options) option.disabled = (octave + 1) * 12 + Number(option.value) > NOTE_MAX;
    note.setAttribute('aria-label', `String ${number} note`);
    const oct = selectOf(Array.from({ length: 7 }, (_, n) => [n, String(n)]), octave,
      v => pick((Number(v) + 1) * 12 + p % 12, '.tuning-octave', true), 'tuning-octave');
    for (const option of oct.options) option.disabled = (Number(option.value) + 1) * 12 + p % 12 > NOTE_MAX;
    oct.setAttribute('aria-label', `String ${number} octave`);
    const which = document.createElement("strong"); which.textContent = `String ${number}`;
    picker.append(which, labelled('Note', note), labelled('Octave', oct));
    dial.addEventListener('click', () => {
      const open = picker.hidden;
      closePitchPicker();
      picker.hidden = !open;
      dial.setAttribute('aria-expanded', String(open));
      if (open) note.focus({ preventScroll: true });
    });
    column.append(play, up, dial, down, offset);
    columns.append(column);
    pickers.append(picker);
  }

  const shift = (d) => {
    set({ midis: midis.map((p) => Math.max(NOTE_MIN, Math.min(NOTE_MAX, p + d))) });
    const button = editorEl.querySelectorAll('.tuning-whole-btn')[d > 0 ? 1 : 0];
    (button.disabled ? editorEl.querySelector('.tuning-pitch') : button).focus({ preventScroll: true });
  };
  const under = document.createElement("div");
  under.className = "tuning-under";
  const whole = document.createElement("div");
  whole.className = "tuning-whole";
  whole.append(
    stepBtn("All −½", "Every string down a semitone", () => shift(-1), "tuning-whole-btn", midis.some((p) => p <= NOTE_MIN)),
    stepBtn("All +½", "Every string up a semitone", () => shift(1), "tuning-whole-btn", midis.some((p) => p >= NOTE_MAX)),
  );
  const order = pill("String order", [["low-left", "Low → high"], ["high-left", "High → low"]], stringOrder, (value) => {
    stringOrder = value;
    try { localStorage.setItem(STRING_ORDER_KEY, value); } catch { /* private mode / quota */ }
    renderEditor();
    editorEl.querySelector(`.tuning-order [data-value="${value}"]`).focus({ preventScroll: true });
  }, "tuning-order");
  under.append(whole, order);
  // Strings another tuning has cannot be kept: said under them. A built-in left as it is has no clash to tell.
  if (twin && (t || forkDirty())) {
    const clash = document.createElement("div");
    clash.className = "status-line status-line--warn";
    clash.setAttribute("role", "status");
    clash.textContent = `“${twin}” already has these strings`;
    under.append(clash);
  }

  editorEl.replaceChildren(top, columns, pickers, under);
  markPlaying();
}

// The arrow keys walk the tiles; the editor follows.
listEl.addEventListener("keydown", (e) => {
  const step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key];
  if (!step) return;
  e.preventDefault(); e.stopPropagation();
  const items = [...listEl.querySelectorAll(".tuning-item")];
  const i = items.findIndex((b) => b.getAttribute("aria-selected") === "true");
  const next = items[Math.max(0, Math.min(items.length - 1, i + step))];
  if (next && next !== items[i]) next.click();
  requestAnimationFrame(() => listEl.querySelector('.tuning-item[aria-selected="true"]')?.focus());
});

newBtn.addEventListener("click", () => newTuning());
