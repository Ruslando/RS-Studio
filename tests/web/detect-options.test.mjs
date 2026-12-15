import assert from "node:assert/strict";
import { mockImport } from "./mock-import.mjs";

function makeSelect(id) {
  const listeners = new Map();
  let opts = [];
  let val = "";
  return {
    id,
    disabled: false,
    set innerHTML(html) {
      opts = [...String(html).matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)<\/option>/g)].map((m) => ({
        value: m[1],
        disabled: m[2].includes("disabled"),
        textContent: m[3],
      }));
      val = opts[0]?.value ?? "";
    },
    get options() { return opts; },
    get selectedOptions() {
      const found = opts.find((o) => o.value === val);
      return found ? [found] : [];
    },
    get value() { return val; },
    set value(v) { val = v; },
    addEventListener(type, fn) { listeners.set(type, fn); },
    trigger(type) { listeners.get(type)?.({ target: this }); },
  };
}

function makeEl(id) {
  const listeners = new Map();
  return {
    id,
    hidden: false,
    disabled: false,
    checked: true,
    value: "",
    textContent: "",
    setAttribute() {},
    addEventListener(type, fn) { listeners.set(type, fn); },
    removeEventListener() {},
    contains() { return false; },
    focus() {},
    trigger(type) { return listeners.get(type)?.({ target: this }); },
  };
}

const detectModelSel = makeSelect("detectModel");
const detectInstrumentSel = makeSelect("detectInstrument");
const detectInstrumentRow = makeEl("detectInstrumentRow");
detectInstrumentRow.hidden = true;
const detectStemSelect = makeSelect("detectStemSelect");
const detectLayerSelect = makeSelect("detectLayerSelect");
const detectBtn = makeEl("detectBtn");
const detectButtonLabel = makeEl("detectButtonLabel");
const detectPanel = makeEl("detectPanel");
detectPanel.hidden = true;
const detectClose = makeEl("detectClose");
const detectStatus = makeEl("detectStatus");
const detectWhole = makeEl("detectWhole");
const detectFrom = makeEl("detectFrom");
const detectTo = makeEl("detectTo");

const byId = new Map([
  ["detectModel", detectModelSel],
  ["detectInstrument", detectInstrumentSel],
  ["detectInstrumentRow", detectInstrumentRow],
  ["detectStemSelect", detectStemSelect],
  ["detectLayerSelect", detectLayerSelect],
  ["detectBtn", detectBtn],
  ["detectButtonLabel", detectButtonLabel],
  ["detectPanel", detectPanel],
  ["detectClose", detectClose],
  ["detectStatus", detectStatus],
  ["detectWhole", detectWhole],
  ["detectFrom", detectFrom],
  ["detectTo", detectTo],
]);

globalThis.document = {
  getElementById: (id) => byId.get(id) || null,
  addEventListener() {},
  removeEventListener() {},
};
globalThis.window = {
  addEventListener() {},
  removeEventListener() {},
};
globalThis.setTimeout = (fn) => { fn(); return 0; };

const DETECTORS = [
  { id: "basic_pitch", label: "Basic Pitch (polyphonic model)", available: true },
  {
    id: "muscriptor",
    label: "MuScriptor Large (multi-instrument model)",
    available: true,
    instruments: [
      { id: "all", label: "All melodic instruments" },
      { id: "guitar", label: "Guitar (all)" },
      { id: "distorted_electric_guitar", label: "Distorted electric guitar" },
      { id: "bass", label: "Bass (all)" },
    ],
  },
];

globalThis.fetch = async () => ({ json: async () => DETECTORS });

const lane = { id: "lane1", name: "Guitar", notes: [], active: true };
const stems = [
  { id: "mix", name: "Full song", channel: "stereo" },
  { id: "guitar", name: "Guitar", channel: "stereo", separation: { part: "guitar" } },
  { id: "bass", name: "Bass", channel: "stereo", separation: { part: "bass" } },
];

// Zoomed way out (10 px/s -> displayGridStep = 2s = whole bar at 120 BPM),
// while the authored grid is 1/16 (subdiv = 4 -> 0.125s per cell).
const S = {
  pxPerSec: 10,
  detectRegion: null,
  state: {
    job: "job1",
    curStem: "guitar",
    duration: 30,
    projectStart: 0,
    tempoMap: [],
    stems,
    lanes: [lane],
  },
};

const requests = [];
const commits = [];
let nextId = 1;
const detectMod = await mockImport(
  new URL("../../web/detect.js", import.meta.url),
  {
    "./operation-progress.js": {
      operationRequest: async (url, body) => {
        requests.push({ url, body });
        return {
          notes: [
            { start: 0.137, end: 0.289, pitch: 52, name: "E3", confidence: 1.0 },
            { start: 0.413, end: 0.617, pitch: 55, name: "G3", confidence: 1.0 },
          ],
        };
      },
    },
    "./notify.js": { toast() {} },
    "./floating-position.js": { placeFloating() {} },
    "./dom.js": {
      confirmAppendBtn: makeEl("a"), confirmBackdrop: makeEl("b"), confirmCancelBtn: makeEl("c"),
      confirmMsgEl: makeEl("m"), confirmReplaceBtn: makeEl("r"),
      detectBtn, detectClose, detectInstrumentRow, detectInstrumentSel, detectModelSel,
      detectPanel, detectStatus, detectStemNameEl: makeEl("sn"), detectTargetLayer: makeEl("tl"),
    },
    "./escape-stack.js": { ESC_DEPTH: { panel: 1 }, registerEscapeLayer() {} },
    "./repaint.js": { draw() {} },
    "./edit-history.js": {
      commit: (...args) => commits.push(args),
      snapshotEdit: () => ({}),
    },
    "./ids.js": { nid: () => `n${nextId++}` },
    "./store.js": { S, setSelection() {} },
    "./lanes.js": {
      activateLane() {},
      curStemObj: () => stems.find((s) => s.id === S.state.curStem),
      editLanes: () => [lane],
      refreshCounts() {},
      renderLanes() {},
      targetLane: () => lane,
    },
    "./project.js": { selectStem: (id) => { S.state.curStem = id; } },
    "./time-field.js": { timeField() {} },
    "./util.js": { fmtTime: (t) => String(t) },
  },
  {
    "./note-merge.js": true,
    "./project-position-core.js": true,
    "./audio-offset.js": true,
  },
);

detectMod.init_detect();
await Promise.resolve();
await Promise.resolve();

// Non-MuScriptor model hides the instrument picker.
assert.equal(detectModelSel.value, "basic_pitch");
assert.equal(detectInstrumentRow.hidden, true, "Basic Pitch hides the instrument row");

// Switching to MuScriptor shows the picker and defaults to the active Guitar stem.
detectModelSel.value = "muscriptor";
detectModelSel.trigger("change");
assert.equal(detectInstrumentRow.hidden, false, "MuScriptor reveals the instrument picker");
assert.equal(detectInstrumentSel.value, "guitar", "Guitar stem defaults to Guitar (all)");

// Switching stem to Bass updates default instrument to Bass.
detectStemSelect.value = "bass";
detectStemSelect.trigger("change");
assert.equal(detectInstrumentSel.value, "bass", "Bass stem defaults to Bass (all)");

// Explicit user choice is preserved and sent in /api/detect.
detectStemSelect.value = "mix";
detectStemSelect.trigger("change");
assert.equal(detectInstrumentSel.value, "all", "Full song defaults to All melodic instruments");
detectInstrumentSel.value = "distorted_electric_guitar";
detectInstrumentSel.trigger("change");

await detectBtn.trigger("click");
assert.equal(requests.length, 1);
assert.equal(requests[0].url, "/api/detect");
assert.equal(requests[0].body.instruments, "distorted_electric_guitar");

// Raw off-grid model timings are kept verbatim without snapping to grid/tempo,
// and commit() is told preserveTiming: true so snapStrayNotes leaves them alone.
assert.equal(lane.notes.length, 2);
assert.equal(lane.notes[0].start, 0.137);
assert.equal(lane.notes[0].end, 0.289);
assert.equal(lane.notes[1].start, 0.413);
assert.equal(lane.notes[1].end, 0.617);
assert.equal(commits.length, 1);
assert.deepEqual(commits[0][3], { preserveTiming: true });

console.log("detect options & raw-timing preservation passed");
