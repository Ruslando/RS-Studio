// Every shortcut can be rebound: keys, two per action, and the key held for a mouse
// gesture. Only Escape stays fixed. Overrides persist in localStorage. Pure module
// (no DOM) so it's unit-testable: see helpers.test.mjs.

export const KEY_COMMANDS = [
  { id: "playPause",   label: "Play / pause",            def: "Space" },
  { id: "delete",      label: "Delete selection",        def: "Delete" },
  { id: "muteLayer",   label: "Mute note layer (Shift: audio layer)", def: "M" },
  // The fretboard gets F. It had G — for guitar — while F belonged to Find similar,
  // and that was the wrong way round: the neck is opened and closed many times in a
  // session where finding a passage is something you do once and then work inside,
  // and it is the letter of the thing. Find similar has no key at all now; it is in
  // the Edit menu and in the selection's own context menu, which is where the rest of
  // its four steps live. The marker lanes keep L for lanes.
  { id: "fretboard",   label: "Fretboard",               def: "F" },
  { id: "markerLanes", label: "Marker lanes",            def: "L" },
  { id: "sidebar",     label: "Layer sidebar",           def: "B" },
  { id: "artifacts",   label: "Artifacts sidebar",       def: "R" },
  { id: "zoomIn",      label: "Zoom in",                 def: "+" },
  { id: "zoomOut",     label: "Zoom out",                def: "-" },
  { id: "resetZoom",   label: "Reset zoom",              def: "0" },
  { id: "drawingSnap", label: "Drawing: toggle snap to pitch", def: "T" },
  { id: "drawingSettings", label: "Drawing settings", def: "H" },
  { id: "slice",       label: "Slice notes (hold and drag a line)", def: "S" },
  { id: "previousChord", label: "Previous chord (or similar passage)", def: "ArrowLeft" },
  { id: "nextChord",   label: "Next chord (or similar passage)", def: "ArrowRight" },
  { id: "higherVoice", label: "Higher note sounding here", def: "ArrowUp" },
  { id: "lowerVoice",  label: "Lower note sounding here", def: "ArrowDown" },
  { id: "previousMarker", label: "Previous marker", def: "Ctrl+ArrowLeft" },
  { id: "nextMarker",  label: "Next marker", def: "Ctrl+ArrowRight" },
  { id: "octaveUp",    label: "Move selected notes an octave up", def: "Ctrl+ArrowUp" },
  { id: "octaveDown",  label: "Move selected notes an octave down", def: "Ctrl+ArrowDown" },
  { id: "effectsMenu", label: "Note effects menu", def: "Tab" },
  { id: "undo",        label: "Undo",                    def: "Ctrl+Z" },
  { id: "redo",        label: "Redo",                    def: "Ctrl+Shift+Z", def2: "Ctrl+Y" },
  { id: "selectAll",   label: "Select all notes of the active layer", def: "Ctrl+A" },
  { id: "copy",        label: "Copy",                    def: "Ctrl+C" },
  { id: "cut",         label: "Cut",                     def: "Ctrl+X" },
  { id: "paste",       label: "Paste",                   def: "Ctrl+V" },
  { id: "pasteReference", label: "Paste as reference",   def: "Ctrl+Shift+V" },
  { id: "save",        label: "Save project",            def: "Ctrl+S" },
  { id: "exportChart", label: "Export .chart",           def: "Ctrl+Shift+S" },
  // A scope is a place with keys of its own: its actions share keys with the editor's.
  ...[0, 1, 2, 3, 4].map((n) => ({ id: `finger${n}`, label: `Finger ${n} for the note under the pointer`, def: `${n}`, scope: "fretboard" })),
  { id: "compareGroupPrev", label: "Compare view: previous group", def: "Shift+ArrowLeft", scope: "compare" },
  { id: "compareGroupNext", label: "Compare view: next group", def: "Shift+ArrowRight", scope: "compare" },
  { id: "compareCopyPrev", label: "Compare view: previous instance", def: "Alt+ArrowLeft", scope: "compare" },
  { id: "compareCopyNext", label: "Compare view: next instance", def: "Alt+ArrowRight", scope: "compare" },
  // Existing actions offered for binding, without choosing defaults for the user.
  ...[
    ["slower", "Playback: slower"], ["faster", "Playback: faster"],
    ["normalSpeed", "Playback: normal speed"], ["metronome", "Metronome"],
    ["rangeStart", "Go to range start"], ["clearRange", "Clear loop / detection range"],
    ["detectNotes", "Open note detection"], ["findSimilar", "Find similar passage"],
    ["groupReference", "Group selection into reference"],
    ["detachReference", "Detach selected reference occurrences (keep notes)"],
    ["markMotif", "Mark selection as motif"], ["selectMotif", "Select entire motif"],
    ["unmarkMotif", "Unmark selected motifs (keep notes)"],
    ["markArpeggio", "Mark selection as arpeggio"], ["markHandshape", "Mark selection as handshape"],
    ["unmarkShape", "Remove arpeggio / handshape (keep notes)"],
    ["fretboardShape", "Fretboard: build a grip"],
    ["applyFretboardShape", "Fretboard: apply custom grip"],
    ["autoFretboard", "Fretboard: return to automatic"],
    ["palmMute", "Toggle palm mute"], ["hammer", "Toggle hammer-on / pull-off"],
    ["vibrato", "Toggle vibrato"], ["dead", "Toggle dead note"],
    ["accent", "Toggle accent"], ["letRing", "Toggle let ring"],
    ["linkNext", "Toggle tie / link to next note"],
    ["previousLayer", "Previous note layer"], ["nextLayer", "Next note layer"],
    ["addLayer", "Add note layer"], ["layerSettings", "Active note layer settings"],
    ["layerVisible", "Show / hide active note layer"], ["layerLock", "Lock / unlock active note layer"],
    ["channelStereo", "Spectrogram channel: stereo"], ["channelLeft", "Spectrogram channel: left"],
    ["channelRight", "Spectrogram channel: right"], ["channelSide", "Spectrogram channel: side"],
    ["viewCqt", "Spectrogram view: constant-Q transform"], ["viewHps", "Spectrogram view: harmonic product spectrum"],
    ["viewWhitening", "Spectrogram view: spectral whitening"], ["reassignment", "Spectrogram: toggle reassignment (sharp)"],
    ["splitView", "Split view"], ["tablature", "Open tablature view"], ["editorSettings", "Editor settings"],
    ["projectDetails", "Project details"], ["tunings", "Manage tunings"],
    ["toneDesigner", "Tone designer"], ["keyboardSettings", "Keyboard shortcuts"],
    ["projectLibrary", "Open project from library"], ["closeProject", "Close project"],
    ["importGuitarPro", "Import Guitar Pro tracks"], ["attachAudio", "Attach audio"],
    ["exportGuitarPro", "Export Guitar Pro (.gp)"],
    ["exportLegacyGuitarPro", "Export legacy Guitar Pro (.gp5)"],
    ["exportRocksmith", "Export Rocksmith CDLC (.psarc)"],
  ].map(([id, label]) => ({ id, label, def: null })),
];

const LS = typeof localStorage !== "undefined" ? localStorage : null;   // Limitation: undefined under node test
const STORE = "cw.keymap";
const load = () => { try { return JSON.parse(LS && LS.getItem(STORE)) || {}; } catch { return {}; } };
let overrides = load();

// Mouse gestures: the movement is the gesture, the held key is the binding. Gestures
// of one `area` cannot hold the same key.
export const MOUSE_GESTURES = [
  { id: "mouse.add", label: "Draw notes (drag) · add to the selection (click)", move: "drag", def: "Ctrl", area: "space" },
  { id: "mouse.range", label: "Select a rectangle (drag) · select up to here (click)", move: "drag", def: "Shift", area: "space" },
  { id: "mouse.loop", label: "Set a loop range (drag) · loop up to here (click)", move: "drag", def: "Alt", area: "space" },
  { id: "mouse.freeResize", label: "Resize a note without snapping (drag its edge)", move: "drag", def: "Alt", area: "edge" },
  { id: "mouse.pitchScroll", label: "Scroll the pitch", move: "wheel", def: "Shift", area: "wheel" },
  { id: "mouse.zoom", label: "Zoom both axes", move: "wheel", def: "Ctrl", area: "wheel" },
  { id: "mouse.pitchZoom", label: "Zoom the pitch only", move: "wheel", def: "Ctrl+Shift", area: "wheel" },
];
// The modifiers an event holds, as a binding names them. Cmd counts as Ctrl.
export const heldKeys = (e) => [(e.ctrlKey || e.metaKey) && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift"].filter(Boolean).join("+");
export const mouseHeld = (e, id) => keyOf(id) === heldKeys(e);
export const mouseConflict = (id, held) => {
  const area = MOUSE_GESTURES.find((gesture) => gesture.id === id).area;
  return held && MOUSE_GESTURES.find((gesture) => gesture.id !== id && gesture.area === area && keyOf(gesture.id) === held) || null;
};

// The editor's list, in the order it shows.
export const KEY_GROUPS = [
  ["Playback", ["playPause", "slower", "faster", "normalSpeed", "metronome", "rangeStart", "clearRange"]],
  ["Navigation", ["previousChord", "nextChord", "higherVoice", "lowerVoice", "previousMarker", "nextMarker"]],
  ["View", ["fretboard", "markerLanes", "sidebar", "artifacts", "zoomIn", "zoomOut", "resetZoom", "splitView", "tablature"]],
  ["Editing", ["undo", "redo", "selectAll", "copy", "cut", "paste", "pasteReference", "delete"]],
  ["Selection and drawing", ["slice", "octaveUp", "octaveDown", "drawingSnap", "drawingSettings", "detectNotes", "findSimilar", "groupReference",
    "detachReference", "markMotif", "selectMotif", "unmarkMotif", "markArpeggio", "markHandshape", "unmarkShape"]],
  ["Note techniques", ["effectsMenu", "palmMute", "hammer", "vibrato", "dead", "accent", "letRing", "linkNext"]],
  ["Fretboard", ["fretboardShape", "applyFretboardShape", "autoFretboard", "finger0", "finger1", "finger2", "finger3", "finger4"]],
  ["Compare view", ["compareGroupPrev", "compareGroupNext", "compareCopyPrev", "compareCopyNext"]],
  ["Note layers", ["muteLayer", "previousLayer", "nextLayer", "addLayer", "layerSettings", "layerVisible", "layerLock"]],
  ["Spectrogram", ["channelStereo", "channelLeft", "channelRight", "channelSide", "viewCqt", "viewHps", "viewWhitening", "reassignment"]],
  ["Windows", ["editorSettings", "projectDetails", "tunings", "toneDesigner", "keyboardSettings"]],
  ["Project and files", ["save", "exportChart", "projectLibrary", "closeProject", "importGuitarPro", "attachAudio", "exportGuitarPro",
    "exportLegacyGuitarPro", "exportRocksmith"]],
];

// A binding's slot: the command's id for its primary key, id + SECOND for its secondary.
export const SECOND = "#2";
export const actionOf = (slot) => slot.split("#")[0];
export const KEY_SLOTS = KEY_COMMANDS.flatMap((command) => [command.id, command.id + SECOND]);
const commandOf = (slot) => KEY_COMMANDS.find((command) => command.id === actionOf(slot));
const scopeOf = (slot) => slot && commandOf(slot)?.scope;
export const defaultOf = (slot) => (slot.startsWith("mouse.") ? MOUSE_GESTURES.find((gesture) => gesture.id === slot)?.def
  : slot.endsWith(SECOND) ? commandOf(slot)?.def2 : commandOf(slot)?.def) ?? null;

export function keyOf(slot) {
  if (Object.hasOwn(overrides, slot)) return overrides[slot];
  const key = defaultOf(slot);
  // A newly introduced default must never take a user's existing custom key.
  return key && Object.entries(overrides).some(([other, value]) => other !== slot && value === key &&
    KEY_SLOTS.includes(other) && scopeOf(other) === scopeOf(slot)) ? null : key;
}
// The key to name beside an action: its primary, else its secondary.
export const shownKey = (id) => keyOf(id) ?? keyOf(id + SECOND);
// A binding as text shows it: arrows as arrows.
const ARROWS = { Left: "←", Right: "→", Up: "↑", Down: "↓" };
export const keyName = (key) => key && key.replace(/Arrow(Left|Right|Up|Down)/, (_, way) => ARROWS[way]);

// The slot that already has `key` where `exceptSlot` works (with its command), or null.
export function conflictOf(key, exceptSlot) {
  if (!key) return null;
  const scope = scopeOf(exceptSlot);
  const slot = KEY_SLOTS.find((other) => other !== exceptSlot && scopeOf(other) === scope && keyOf(other) === key);
  return slot ? { ...commandOf(slot), slot } : null;
}

const changed = () => { if (typeof window !== 'undefined') window.dispatchEvent(new Event('cw-keymap-changed')); };
export function shortcutTitle(label, id) { const key = keyName(shownKey(id)); return key ? `${label} (${key})` : label; }
// A slot back on its default is no longer an override.
export function setKey(slot, key) { if (key === defaultOf(slot)) delete overrides[slot]; else overrides[slot] = key; if (LS) LS.setItem(STORE, JSON.stringify(overrides)); changed(); }
export function resetKeys() { overrides = {}; if (LS) LS.removeItem(STORE); changed(); }

// The shortcuts editor is a scrimmed modal, so it is staged (rule 17): it takes
// a snapshot when it opens and puts the bindings back if you Cancel. Rebinding
// has to apply as you go — you press the key to bind it — so the revert is what
// makes the scrim honest, not a deferred write.
export const keySnapshot = () => ({ ...overrides });
export function restoreKeys(snap) {
  overrides = { ...snap };
  if (LS) LS.setItem(STORE, JSON.stringify(overrides));
  changed();
}

// Normalize a keydown event to a binding string: the held modifiers, then the key
// ("F", "Space", "Ctrl+ArrowLeft"). A symbol already says what Shift did to it ("+",
// "?"), so it takes no "Shift+". Backspace folds into Delete.
export function eventKey(e) {
  const key = e.code === "Space" || e.key === " " ? "Space"
    : e.key === "Delete" || e.key === "Backspace" ? "Delete"
      : e.key.length === 1 ? e.key.toUpperCase() : e.key;
  const shift = e.shiftKey && (key.length > 1 || key.toLowerCase() !== key);
  return (e.ctrlKey || e.metaKey ? "Ctrl+" : "") + (e.altKey ? "Alt+" : "") + (shift ? "Shift+" : "") + key;
}

// Does this event fire command `id`? Shift alone is also a sub-modifier (Shift+M mutes
// the stem), unless something is bound to the key with Shift itself.
export function matchKey(e, id) {
  const key = eventKey(e), keys = [keyOf(id), keyOf(id + SECOND)];
  if (keys.includes(key)) return true;
  return !!e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && !conflictOf(key, id) && keys.includes(key.replace("Shift+", ""));
}
