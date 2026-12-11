// Every shortcut can be rebound: keys, two per action, and the key held for a mouse
// gesture. Only Escape stays fixed. Overrides persist in localStorage. Pure module
// (no DOM) so it's unit-testable: see helpers.test.mjs.

// Which modifier a default gets: none for the constant work of transcribing (playback,
// zoom, editing notes), Shift to mark the selection as something, Alt for the interface
// (panels, views, layer switches), Ctrl for program and file commands.
export const KEY_COMMANDS = [
  { id: "playPause",   label: "Play / pause",            def: "Space" },
  { id: "delete",      label: "Delete selection",        def: "Delete" },
  { id: "muteLayer",   label: "Mute note layer",         def: "Alt+M" },
  { id: "muteAudio",   label: "Mute audio layer",        def: "Alt+Shift+M" },
  { id: "fretboard",   label: "Fretboard",               def: "Alt+ArrowDown" },
  { id: "markerLanes", label: "Marker lanes",            def: "Alt+ArrowUp" },
  { id: "sidebar",     label: "Layer sidebar",           def: "Alt+ArrowLeft" },
  { id: "artifacts",   label: "Artifacts sidebar",       def: "Alt+ArrowRight" },
  { id: "zoomIn",      label: "Zoom in",                 def: "+", def2: "=" },
  { id: "zoomOut",     label: "Zoom out",                def: "-" },
  { id: "resetZoom",   label: "Reset zoom",              def: "0" },
  { id: "drawingSnap", label: "Drawing: toggle snap to pitch", def: null },
  { id: "drawingSettings", label: "Drawing settings", def: "Alt+D" },
  { id: "slice",       label: "Slice notes (hold and drag a line)", def: "Shift+K" },
  { id: "split",       label: "Split into equal parts",  def: "K" },
  { id: "join",        label: "Join notes",              def: "J" },
  { id: "duplicate",   label: "Duplicate selection",     def: "Ctrl+D" },
  { id: "shorter",     label: "Shorten selected notes",  def: "Q" },
  { id: "longer",      label: "Lengthen selected notes", def: "W" },
  { id: "noteEarlier", label: "Move selected notes earlier", def: "Ctrl+Shift+ArrowLeft" },
  { id: "noteLater",   label: "Move selected notes later", def: "Ctrl+Shift+ArrowRight" },
  { id: "semitoneUp",  label: "Move selected notes a semitone up", def: "Ctrl+Shift+ArrowUp" },
  { id: "semitoneDown", label: "Move selected notes a semitone down", def: "Ctrl+Shift+ArrowDown" },
  { id: "loop",        label: "Loop on / off",           def: "R" },
  { id: "findSimilar", label: "Find similar passage",    def: "F" },
  { id: "songStart",   label: "Go to the start",         def: "Home" },
  { id: "songEnd",     label: "Go to the end",           def: "End" },
  { id: "addSection",  label: "Add section at the playhead", def: "Shift+S" },
  { id: "addPhrase",   label: "Add phrase at the playhead", def: "Shift+P" },
  { id: "addTone",     label: "Add tone switch at the playhead", def: "Shift+T" },
  { id: "addComment",  label: "Add comment at the playhead", def: "Shift+C" },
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
  // A scope is a place with keys of its own: its actions may share keys with the editor's.
  { id: "compareGroupPrev", label: "Compare view: previous group", def: null, scope: "compare" },
  { id: "compareGroupNext", label: "Compare view: next group", def: null, scope: "compare" },
  { id: "compareCopyPrev", label: "Compare view: previous instance", def: null, scope: "compare" },
  { id: "compareCopyNext", label: "Compare view: next instance", def: null, scope: "compare" },
  { id: "slower",      label: "Playback: slower",        def: "," },
  { id: "faster",      label: "Playback: faster",        def: "." },
  { id: "metronome",   label: "Metronome",               def: "C" },
  { id: "splitView",   label: "Split view",              def: "Alt+V" },
  { id: "tablature",   label: "Open tablature view",     def: "Alt+T" },
  { id: "groupReference", label: "Create / detach reference", def: "Shift+R" },
  { id: "markMotif",   label: "Mark / unmark motif",     def: "Shift+O" },
  { id: "markArpeggio", label: "Mark / unmark arpeggio", def: "Shift+A" },
  { id: "markHandshape", label: "Mark / unmark handshape", def: "Shift+H" },
  { id: "palmMute",    label: "Toggle palm mute",        def: "M" },
  { id: "hammer",      label: "Toggle hammer-on / pull-off", def: "H" },
  { id: "vibrato",     label: "Toggle vibrato",          def: "V" },
  { id: "dead",        label: "Toggle dead note",        def: "X" },
  { id: "accent",      label: "Toggle accent",           def: "A" },
  { id: "letRing",     label: "Toggle let ring",         def: "I" },
  { id: "linkNext",    label: "Toggle tie / link to next note", def: "L" },
  { id: "bend",        label: "Toggle bend",             def: "B" },
  { id: "slide",       label: "Slide: shift, legato, off", def: "D" },
  { id: "ghost",       label: "Toggle ghost note",       def: "G" },
  { id: "naturalHarmonic", label: "Toggle natural harmonic", def: "N" },
  { id: "pinchHarmonic", label: "Toggle pinch harmonic", def: "E" },
  { id: "tap",         label: "Toggle tapping",          def: "T" },
  { id: "slap",        label: "Toggle slap",             def: "S" },
  { id: "pop",         label: "Toggle pop",              def: "P" },
  { id: "artificialHarmonic", label: "Toggle artificial harmonic", def: null },
  { id: "staccato",    label: "Toggle staccato",         def: null },
  { id: "tremPick",    label: "Tremolo pick: 8th, 16th, 32nd, off", def: null },
  { id: "whammy",      label: "Toggle whammy bar",       def: null },
  { id: "trill",       label: "Trill: half, whole, off", def: null },
  { id: "grace",       label: "Grace note: half, whole, off", def: null },
  { id: "ornament",    label: "Ornament: next kind, off", def: null },
  { id: "previousLayer", label: "Previous note layer",   def: "Shift+ArrowUp" },
  { id: "nextLayer",   label: "Next note layer",         def: "Shift+ArrowDown" },
  { id: "addLayer",    label: "Add note layer",          def: null },
  { id: "layerVisible", label: "Show / hide active note layer", def: "Alt+H" },
  { id: "layerLock",   label: "Lock / unlock active note layer", def: "Alt+L" },
  { id: "channelCycle", label: "Spectrogram: next channel", def: "Alt+C" },
  { id: "viewCycle",   label: "Spectrogram: next view",  def: "Alt+W" },
  { id: "editorSettings", label: "Editor settings",      def: "Ctrl+," },
  { id: "projectLibrary", label: "Open project from library", def: "Ctrl+O" },
  { id: "closeProject", label: "Close project",          def: "Ctrl+W" },
  { id: "exportRocksmith", label: "Export Rocksmith CDLC (.psarc)", def: "Ctrl+E" },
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
  { id: "mouse.ripple", label: "Move a tempo flag and everything after it (drag the flag)", move: "drag", def: "Alt", area: "flag" },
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
  ["Playback", ["playPause", "slower", "faster", "loop", "metronome"]],
  ["Navigation", ["previousChord", "nextChord", "higherVoice", "lowerVoice", "previousMarker", "nextMarker", "songStart", "songEnd"]],
  ["View", ["fretboard", "markerLanes", "sidebar", "artifacts", "zoomIn", "zoomOut", "resetZoom", "splitView", "tablature"]],
  ["Editing", ["undo", "redo", "selectAll", "copy", "cut", "paste", "pasteReference", "duplicate", "delete"]],
  ["Note editing", ["split", "join", "slice", "shorter", "longer", "noteEarlier", "noteLater",
    "semitoneUp", "semitoneDown", "octaveUp", "octaveDown"]],
  ["Selection and drawing", ["findSimilar", "drawingSnap", "drawingSettings", "groupReference",
    "markMotif", "markArpeggio", "markHandshape"]],
  ["Markers", ["addSection", "addPhrase", "addTone", "addComment"]],
  ["Note techniques", ["effectsMenu", "palmMute", "hammer", "vibrato", "dead", "accent", "letRing", "linkNext",
    "bend", "slide", "ghost", "naturalHarmonic", "pinchHarmonic", "tap", "slap", "pop", "artificialHarmonic",
    "staccato", "tremPick", "whammy", "trill", "grace", "ornament"]],
  ["Compare view", ["compareGroupPrev", "compareGroupNext", "compareCopyPrev", "compareCopyNext"]],
  ["Note layers", ["muteLayer", "muteAudio", "previousLayer", "nextLayer", "addLayer", "layerVisible", "layerLock"]],
  ["Spectrogram", ["channelCycle", "viewCycle"]],
  ["Windows", ["editorSettings"]],
  ["Project and files", ["save", "exportChart", "projectLibrary", "closeProject", "exportRocksmith"]],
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

// Does this event fire command `id`? Shift alone also reaches a key bound without it,
// unless something is bound to the key with Shift itself.
export function matchKey(e, id) {
  const key = eventKey(e), keys = [keyOf(id), keyOf(id + SECOND)];
  if (keys.includes(key)) return true;
  return !!e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && !conflictOf(key, id) && keys.includes(key.replace("Shift+", ""));
}
