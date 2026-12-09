// Run: node tests/web/helpers.test.mjs
// Note names and tunings, shortcuts, and which Rocksmith arrangement a layer defaults to.
import assert from "node:assert/strict";
import { KEY_COMMANDS, MOUSE_GESTURES, mouseConflict, mouseHeld, KEY_GROUPS, conflictOf, eventKey, keyOf, keySnapshot, matchKey, resetKeys, restoreKeys, setKey, shortcutTitle } from "../../web/keymap.js";
import { assignRsKinds, defaultRsKind, isTablatureLane, rsKindFits, selectedTablatureLane } from "../../web/layer-role.js";
import { fmtTime, followerTrim, isAudioFile, isGuitarProFile, noteName, noteToMidi, onsetSec, parseTuning, playheadScrollLeft, songTimeToTabMs, tabMsToSongTime, tuningToNames, volumeToDb } from "../../web/util.js";

// ---- note names and tunings ----------------------------------------------
{
  assert.deepEqual([noteName(40), noteName(60), noteName(61), noteName(-1)], ["E2", "C4", "C#4", "B-2"]);
  assert.deepEqual([noteToMidi("E2"), noteToMidi("c#4"), noteToMidi("Db4"), noteToMidi(" A4 "), noteToMidi("H2"), noteToMidi("E")], [40, 61, 61, 69, null, null]);
  for (let p = 0; p < 128; p++) assert.equal(noteToMidi(noteName(p)), p);
  assert.deepEqual(parseTuning("E4 B3 G3 D3 A2 E2"), [64, 59, 55, 50, 45, 40]);
  assert.deepEqual(parseTuning("G2, D2,A1,E1"), [43, 38, 33, 28]);
  assert.equal(parseTuning("E4 B3"), null, "two strings are not an instrument");
  assert.equal(parseTuning("E4 B3 X3"), null);
  assert.equal(tuningToNames([64, 59, 55]), "E4 B3 G3");
}

// ---- time and playback helpers --------------------------------------------
{
  assert.deepEqual([fmtTime(0), fmtTime(65.9), fmtTime(600), fmtTime(NaN)], ["0:00", "1:05", "10:00", "0:00"]);
  assert.equal(tabMsToSongTime(songTimeToTabMs(12.5, 0.35, 0.98), 0.35, 0.98), 12.5);
  assert.equal(tabMsToSongTime(1000, 2, 0), 3, "a broken scale reads as none");
  // The view follows the playhead only once it leaves the visible part.
  assert.equal(playheadScrollLeft(5, 100, 800, 4000, 200), 200);
  assert.equal(playheadScrollLeft(15, 100, 800, 4000, 200), 1440);
  assert.equal(playheadScrollLeft(100, 100, 800, 4000, 200), 3200, "never past the end");
  assert.equal(playheadScrollLeft(15, 100, 800, 4000, 0, true), 1100);
  assert.equal(playheadScrollLeft(5, 100, 800, 4000, 200, false, "follow"), 440);
  assert.ok(Math.abs(playheadScrollLeft(5.1, 100, 800, 4000, 440, false, "follow") - 450) < 1e-9);
  assert.equal(playheadScrollLeft(0, 100, 800, 4000, 200, false, "follow"), 0);
  assert.equal(playheadScrollLeft(100, 100, 800, 4000, 0, false, "follow"), 3200);
  assert.equal(playheadScrollLeft(15, 100, 800, 4000, 200, false, "off"), 200);
  assert.equal(playheadScrollLeft(0, 100, 800, 4000, 200, false, "off"), 200);
  assert.equal(playheadScrollLeft(15, 100, 800, 4000, 0, true, "off"), 1100,
    "an explicit view switch can still reveal the playhead");
  assert.deepEqual([volumeToDb(1), volumeToDb(0), Math.round(volumeToDb(0.5))], [0, -80, -6]);
  // A sample's attack starts where it first reaches half its early peak, not at its noise.
  const sample = new Float32Array(1000); sample[100] = 0.02; sample[200] = 0.6; sample[300] = 1;
  assert.equal(onsetSec(sample, 1000), 0.2);
  assert.equal(onsetSec(new Float32Array(100), 1000), 0);
  assert.deepEqual([followerTrim(0.02), followerTrim(-0.02), followerTrim(0.001, 0.02), followerTrim(0.008, 0.02)], [-0.02, 0.02, 0, 0.02]);
  assert.ok(isAudioFile({ name: "a.bin", type: "audio/wav" }) && isAudioFile({ name: "Song.FLAC", type: "" }));
  assert.ok(!isAudioFile({ name: "a.gp5", type: "" }) && !isAudioFile(null));
  assert.ok(isGuitarProFile({ name: "a.GP5" }) && isGuitarProFile({ name: "a.gp" }) && !isGuitarProFile({ name: "a.gp6" }));
}

// ---- shortcuts ------------------------------------------------------------
{
  const key = (k, extra = {}) => ({ key: k, code: "", ...extra });
  assert.deepEqual([eventKey(key(" ")), eventKey(key("x", { code: "Space" })), eventKey(key("Backspace")), eventKey(key("m")), eventKey(key("ArrowLeft"))],
    ["Space", "Space", "Delete", "M", "ArrowLeft"]);
  assert.ok(matchKey(key("m"), "palmMute"));
  assert.ok(!matchKey(key("m", { ctrlKey: true }), "palmMute"), "Ctrl+M is somebody else's");
  assert.ok(matchKey(key("m", { altKey: true }), "muteLayer") && matchKey(key("M", { altKey: true, shiftKey: true }), "muteAudio"));
  assert.ok(matchKey(key("K", { shiftKey: true }), "slice") && !matchKey(key("K", { shiftKey: true }), "split") && matchKey(key("k"), "split"));
  assert.ok(matchKey(key("Backspace"), "delete"));
  assert.equal(conflictOf("Alt+ArrowDown", "fretboard"), null, "a command does not conflict with itself");
  assert.equal(conflictOf("Alt+ArrowDown", "muteLayer").id, "fretboard");
  assert.equal(conflictOf("Ctrl+Z", "muteLayer").slot, "undo", "the familiar ones are bindings like any other");
  assert.ok(matchKey(key("y", { ctrlKey: true }), "redo") && matchKey(key("z", { ctrlKey: true, shiftKey: true }), "redo"));
  setKey("undo", null);
  assert.equal(conflictOf("Ctrl+Z", "muteLayer"), null, "and can be taken");
  resetKeys();
  // The compare view has keys of its own.
  setKey("compareGroupPrev", "M");
  assert.equal(conflictOf("M", "compareGroupPrev"), null);
  assert.ok(matchKey(key("m"), "palmMute") && matchKey(key("m"), "compareGroupPrev"));
  resetKeys();
  assert.ok(matchKey(key("ArrowLeft", { shiftKey: true }), "previousChord"), "Shift passes through while nothing is bound with it");
  assert.ok(matchKey(key("="), "zoomIn") && matchKey(key("0"), "resetZoom") && !matchKey(key("0", { ctrlKey: true }), "resetZoom"));
  assert.equal(conflictOf("Ctrl+N", "muteLayer"), null, "a removed shortcut frees its keys");
  assert.equal(conflictOf("O", "muteLayer"), null);
  setKey("palmMute", "O");
  assert.ok(matchKey(key("o"), "palmMute") && !matchKey(key("m"), "palmMute"));
  assert.equal(conflictOf("M", "fretboard"), null, "the old key is free again");
  resetKeys();
  assert.equal(keyOf("palmMute"), "M");
  assert.ok(matchKey(key('+'), 'zoomIn') && matchKey(key('-'), 'zoomOut'));
  assert.ok(!matchKey(key('+', { ctrlKey: true }), 'zoomIn'), 'browser zoom remains separate');
  assert.equal(conflictOf('ArrowLeft', 'addLayer').slot, 'previousChord');
  assert.equal(keyOf('addLayer'), null, 'some actions start unbound');
  setKey('addLayer', 'O');
  assert.ok(matchKey(key('o'), 'addLayer'));
  const snapshot = keySnapshot();
  setKey('addLayer', null);
  setKey('zoomIn', null);
  setKey('zoomIn#2', null);
  assert.equal(keyOf('zoomIn'), null, 'a default binding can also be removed');
  assert.ok(!matchKey(key('+'), 'zoomIn'));
  assert.equal(shortcutTitle('Zoom in', 'zoomIn'), 'Zoom in');
  restoreKeys(snapshot);
  assert.equal(keyOf('addLayer'), 'O');
  assert.equal(keyOf('zoomIn'), '+');
  setKey('muteLayer', 'L');
  assert.equal(keyOf('linkNext'), null, 'new defaults yield to existing custom bindings');
  assert.ok(matchKey(key('l'), 'muteLayer'));
  resetKeys();

  // Where Shift has a binding of its own, the unshifted one does not take it.
  assert.ok(matchKey(key("A", { shiftKey: true }), "markArpeggio") && !matchKey(key("A", { shiftKey: true }), "accent"));
  assert.ok(matchKey(key("ArrowUp", { shiftKey: true }), "previousLayer") && !matchKey(key("ArrowUp", { shiftKey: true }), "higherVoice"));
  assert.ok(matchKey(key("ArrowLeft", { altKey: true }), "sidebar") && !matchKey(key("ArrowLeft", { altKey: true }), "previousChord"));
  assert.equal(KEY_COMMANDS.flatMap((c) => [c.def, c.def2].filter(Boolean).map((k) => `${c.scope} ${k}`)).length,
    new Set(KEY_COMMANDS.flatMap((c) => [c.def, c.def2].filter(Boolean).map((k) => `${c.scope} ${k}`))).size, "no two defaults collide");

  // Modifiers are part of a binding; Shift alone passes through until it is bound.
  assert.deepEqual([key("ArrowLeft", { ctrlKey: true }), key("v", { ctrlKey: true, shiftKey: true }), key("+", { shiftKey: true }),
    key("k", { altKey: true })].map(eventKey), ["Ctrl+ArrowLeft", "Ctrl+Shift+V", "+", "Alt+K"]);
  assert.ok(matchKey(key("ArrowLeft", { ctrlKey: true }), "previousMarker") && !matchKey(key("ArrowLeft", { ctrlKey: true }), "previousChord"));
  assert.ok(matchKey(key("M", { shiftKey: true }), "palmMute"));
  setKey("fretboard#2", "Shift+M");
  assert.ok(matchKey(key("M", { shiftKey: true }), "fretboard") && !matchKey(key("M", { shiftKey: true }), "palmMute"));
  assert.equal(shortcutTitle("Previous marker", "previousMarker"), "Previous marker (Ctrl+←)");
  resetKeys();

  // A second key fires the action too, is taken like a first one, and stands in where only it is set.
  setKey("palmMute#2", "O");
  assert.ok(matchKey(key("o"), "palmMute") && matchKey(key("m"), "palmMute"), "either key fires");
  assert.equal(conflictOf("O", "fretboard").slot, "palmMute#2");
  setKey("palmMute", null);
  assert.equal(shortcutTitle("Mute", "palmMute"), "Mute (O)");
  setKey("palmMute", "M");
  setKey("palmMute#2", null);
  assert.deepEqual(keySnapshot(), {}, "back on the defaults, nothing is kept");
  assert.deepEqual(KEY_GROUPS.flatMap(([, ids]) => ids).sort(), KEY_COMMANDS.map((c) => c.id).sort(), "every action is in one group");

  // A mouse gesture holds the bound key, and two of one area cannot share it.
  const held = (extra) => ({ ctrlKey: false, altKey: false, shiftKey: false, ...extra });
  assert.ok(mouseHeld(held({ metaKey: true }), "mouse.add") && !mouseHeld(held({ shiftKey: true }), "mouse.add"));
  assert.equal(mouseConflict("mouse.range", "Ctrl").id, "mouse.add");
  assert.equal(mouseConflict("mouse.freeResize", "Ctrl"), null, "an edge drag is a place of its own");
  setKey("mouse.range", "Alt+Shift");
  assert.ok(mouseHeld(held({ altKey: true, shiftKey: true }), "mouse.range") && !mouseHeld(held({ shiftKey: true }), "mouse.range"));
  setKey("mouse.range", null);
  assert.ok(!mouseHeld(held({}), "mouse.range"), "an unbound gesture is off, not the plain mouse");
  resetKeys();
  assert.ok(MOUSE_GESTURES.every((gesture) => mouseConflict(gesture.id, gesture.def) === null), "the defaults do not collide");
}

// ---- which arrangement a layer exports as ---------------------------------
{
  const guitar = [64, 59, 55, 50, 45, 40], bass = [43, 38, 33, 28], bass5 = [43, 38, 33, 28, 23];
  const used = new Set();
  const kinds = [{ tuning: guitar }, { tuning: guitar }, { tuning: bass }, { tuning: bass5 }, { tuning: guitar, arrangement: "bonus_rhythm" }, { tuning: guitar }]
    .map((track) => defaultRsKind(track, used));
  assert.deepEqual(kinds, ["lead", "rhythm", "bass", "alt_bass", "bonus_rhythm", "alt_lead"],
    "each layer gets the next free type for its instrument; a chosen one is kept");
  assert.equal(defaultRsKind({ tuning: guitar, arrangement: "banjo" }, new Set()), "lead");
  assert.equal(defaultRsKind({ tuning: bass }, new Set(["bass", "alt_bass", "bonus_bass"])), "bass", "out of types: start over");

  // Every layer has an arrangement of its own. Lead first, then rhythm, then the list;
  // a bass neck takes the bass ones, in the same order.
  const kindsOf = (lanes) => { assignRsKinds(lanes, (lane) => lane.strings); return lanes.map((lane) => lane.rocksmithArrangement); };
  const g = (extra = {}) => ({ strings: guitar, ...extra }), b = (extra = {}) => ({ strings: bass, ...extra });
  assert.deepEqual(kindsOf([g(), g(), b(), g(), b()]), ["lead", "rhythm", "bass", "alt_lead", "alt_bass"]);
  assert.deepEqual(kindsOf([g(), g({ rocksmithArrangement: "lead" })]), ["rhythm", "lead"], "a chosen one is kept; the layer without one takes the next");
  assert.deepEqual(kindsOf([g({ rocksmithArrangement: "lead" }), g({ rocksmithArrangement: "lead" })]), ["lead", "rhythm"], "never the same twice: the first keeps it");
  assert.deepEqual(kindsOf([g({ rocksmithArrangement: "bass" }), b({ rocksmithArrangement: "lead" })]), ["lead", "bass"], "one the neck cannot play is replaced");
  assert.deepEqual(kindsOf([g({ rocksmithArrangement: "none" }), g({ tablatureEnabled: false }), g()]), ["none", "none", "lead"], "any number of layers may stay out");
  const seven = kindsOf(Array.from({ length: 7 }, () => g()));
  assert.deepEqual(seven, ["lead", "rhythm", "alt_lead", "alt_rhythm", "bonus_lead", "bonus_rhythm", "none"], "past the six guitar parts a layer is not exported");
  // The staves of one Guitar Pro track are one part.
  const part = (p) => ({ gpSource: { data: "", part: p } });
  assert.deepEqual(kindsOf([g(part("a:0")), g(part("a:0")), g(part("a:1")), g(part("b:0"))]), ["lead", "lead", "rhythm", "alt_lead"],
    "track 0 of another file is another part");
  const settled = [g(), b()];
  assert.equal(assignRsKinds(settled, (lane) => lane.strings), true);
  assert.equal(assignRsKinds(settled, (lane) => lane.strings), false, "nothing to do the second time");
  const out = g(); kindsOf([...Array.from({ length: 6 }, () => g()), out]);
  assert.equal(out.tablatureEnabled, false);
  assert.ok(rsKindFits("alt_bass", bass5) && !rsKindFits("bass", guitar) && !rsKindFits("lead", bass));
  assert.ok(isTablatureLane({}) && !isTablatureLane({ tablatureEnabled: false }) && !isTablatureLane({ rocksmithArrangement: "none" }));
  const off = { active: true, tablatureEnabled: false }, on = { active: true };
  assert.equal(selectedTablatureLane([{}, off]), null);
  assert.equal(selectedTablatureLane([{}, on]), on);
}
console.log("helpers: ok");
