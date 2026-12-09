// Bindable editor actions reuse the same controllers as the visible controls.
import { KEY_COMMANDS, matchKey } from './keymap.js';
import { $ } from './dom.js';
import { S } from './store.js';
import { activeLane, activateLane, canEditLane, editLanes, laneOf } from './lanes.js';
import { refMenuEntry, detachSelection } from './references.js';
import { fxOn } from './note-effects.js';
import { toggleDrawingSettings, toggleDrawingSnap } from './drawing-settings.js';
import { addAtPlayhead, duplicateSelection, goTo, joinSelection, nudgeSelection, resizeSelection } from './note-commands.js';
import { runFindSimilar } from './tracing.js';

const click = id => { const control = $(id); if (control && !control.disabled) control.click(); };
// The next item of a radio menu, through the item itself so disabled states apply.
function cycle(selector) {
  const items = [...document.querySelectorAll(selector)];
  items[(items.findIndex(item => item.getAttribute('aria-checked') === 'true') + 1) % items.length]?.click();
  document.activeElement?.blur();   // the menu's button must not keep the editor's keys
}
const layerControl = selector => document.querySelector(`#lanes .lane-row.active ${selector}`)?.click();
function stepLayer(direction) {
  const lanes = editLanes(), index = lanes.indexOf(activeLane());
  const lane = lanes[index + direction];
  if (lane) activateLane(lane);
}
function speed(direction) {
  const control = $('speed');
  control.selectedIndex = Math.max(0, Math.min(control.options.length - 1, control.selectedIndex + direction));
  control.dispatchEvent(new Event('change', { bubbles: true }));
}
function withSelection(action) {
  const notes = [...S.selection].filter(note => laneOf(note));
  if (notes.length && notes.every(note => canEditLane(laneOf(note)))) action(notes);
}

export function createEditorShortcutRunner({ openSettingsModal, markSelectionAsMotif, markSelectionAsShape, unmarkSelectedMotifs, unmarkSelectedShapes, setFxOnSelection, toggleLinkNextOnSelection,
  EFFECT_KEYS, stepEffect, askSplitCount, shiftSelectionPitch }) {
  const toggleShape = kind => withSelection(notes => notes.every(note => note.shapeId && note.shapeKind === kind)
    ? unmarkSelectedShapes(kind) : markSelectionAsShape(kind));
  const handlers = {
    sidebar: () => click('sidebarToggle'), artifacts: () => click('artifactsToggle'),
    zoomIn: () => click('zoomIn'), zoomOut: () => click('zoomOut'),
    drawingSnap: toggleDrawingSnap, drawingSettings: toggleDrawingSettings,
    slower: () => speed(-1), faster: () => speed(1),
    metronome: () => click('metro'),
    // One key each way: what is already marked gets unmarked.
    groupReference: () => withSelection(notes => { const entry = refMenuEntry(notes); entry ? entry.fn() : detachSelection(); }),
    markMotif: () => withSelection(notes => notes.every(note => note.motifId) ? unmarkSelectedMotifs() : markSelectionAsMotif()),
    markArpeggio: () => toggleShape('arpeggio'), markHandshape: () => toggleShape('handshape'),
    linkNext: toggleLinkNextOnSelection,
    ...Object.fromEntries(['palmMute', 'hammer', 'vibrato', 'dead', 'accent', 'letRing', 'ghost', 'staccato'].map(key =>
      [key, () => withSelection(notes => setFxOnSelection(key, !notes.every(note => fxOn(note, key))))])),
    ...Object.fromEntries(Object.keys(EFFECT_KEYS).map(id => [id, () => withSelection(notes => stepEffect(id, notes))])),
    split: () => withSelection(askSplitCount), join: joinSelection, duplicate: duplicateSelection,
    shorter: () => resizeSelection(-1), longer: () => resizeSelection(1),
    noteEarlier: () => nudgeSelection(-1), noteLater: () => nudgeSelection(1),
    semitoneUp: () => shiftSelectionPitch(1), semitoneDown: () => shiftSelectionPitch(-1),
    loop: () => click('loopToggle'), findSimilar: runFindSimilar,
    songStart: () => goTo(false), songEnd: () => goTo(true),
    addSection: () => addAtPlayhead('section'), addPhrase: () => addAtPlayhead('phrase'),
    addTone: () => addAtPlayhead('tone'), addComment: () => addAtPlayhead('comment'),
    channelCycle: () => cycle('#stageChannelMenu [data-channel]'),
    viewCycle: () => cycle('[role="menuitemradio"][data-view]'),
    previousLayer: () => stepLayer(-1), nextLayer: () => stepLayer(1), addLayer: () => click('addLane'),
    layerVisible: () => layerControl('.vis-btn'), layerLock: () => layerControl('.lock-btn'),
    tablature: () => click('menuPreviewTab'), editorSettings: () => openSettingsModal('trace'),
    projectLibrary: () => click('openProjMenu'), closeProject: () => click('closeProj'),
    exportRocksmith: () => click('menuExportRocksmith'),
  };

  return function runEditorShortcut(event) {
    if (!S.state || S.drag) return false;
    const command = KEY_COMMANDS.find(command => handlers[command.id] && matchKey(event, command.id));
    if (!command) return false;
    handlers[command.id]();
    return true;
  };
}
