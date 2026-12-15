// Settings > Keyboard shortcuts: every action in its group, with a primary and a secondary
// key, and the key held for each mouse gesture.
import { KEY_COMMANDS, KEY_GROUPS, KEY_SLOTS, MOUSE_GESTURES, SECOND, actionOf, conflictOf, defaultOf, eventKey, keyName, keyOf, mouseConflict, resetKeys, setKey } from './keymap.js';
import { $ } from './dom.js';
import { icon } from './icons.js';

const LABEL = new Map(KEY_COMMANDS.map((command) => [command.id, command.label]));
let capture = null;   // the slot waiting for a key
let clash = null;     // { slot, key, other }: a key in use is asked about, never taken silently
let filter = null;    // "assigned" | "unassigned" | null: all
const closed = new Set();    // folded groups
const touched = new Set();   // edited rows stay, though the filter would drop them now
let swap = null;     // { id, held, other }: a gesture's key asked for by another one

function make(tag, className = '', text) {
  const el = document.createElement(tag);
  el.className = className;
  if (text !== undefined) el.textContent = text;
  if (tag === 'button') el.type = 'button';
  return el;
}
const keysOf = (id) => [keyOf(id), keyOf(id + SECOND)].filter(Boolean);

// Keys a keyboard marks with a symbol; every other key keeps its name.
const SYMBOLS = {
  Shift: 'shift', Space: 'space', Enter: 'enter', Tab: 'tabKey', Delete: 'backspace',
  ArrowUp: 'arrowUp', ArrowDown: 'arrowDown', ArrowLeft: 'arrowLeft', ArrowRight: 'arrowRight',
};
const spoken = (key) => key.replace(/^Arrow(\w+)/, (_, way) => `Arrow ${way.toLowerCase()}`);
// A binding ("Ctrl+ArrowLeft") in a cap or button: a symbol where a keyboard has one.
function face(el, binding) {
  const modifiers = /^(?:(?:Ctrl|Alt|Shift)\+)*/.exec(binding)[0];
  const keys = [...modifiers.split('+').filter(Boolean), binding.slice(modifiers.length)];
  el.replaceChildren(...keys.flatMap((key, index) => {
    const glyph = make('span', 'keymap-glyph', SYMBOLS[key] ? undefined : key);
    if (SYMBOLS[key]) glyph.innerHTML = icon(SYMBOLS[key], 14);
    return index ? ['+', glyph] : [glyph];
  }));
  if (keys.some((key) => SYMBOLS[key])) el.title = keys.map(spoken).join('+');
  return el;
}

function put(slot, key) {
  setKey(slot, key);
  touched.add(actionOf(slot));
}

function assign(slot, key) {
  capture = clash = null;
  const other = key && conflictOf(key, slot);
  // The action's own other key just moves over.
  if (other?.slot && actionOf(other.slot) === actionOf(slot)) { put(other.slot, null); put(slot, key); }
  else if (other) clash = { slot, key, other };
  else put(slot, key);
  renderKeymap();
}

function slotBox(id, second) {
  const slot = second ? id + SECOND : id, key = keyOf(slot), listening = capture === slot;
  const what = `${LABEL.get(id)}, ${second ? 'secondary' : 'primary'} key`;
  const box = make('div', 'keymap-slot');
  box.dataset.slot = slot;
  box.classList.toggle('capturing', listening);
  box.classList.toggle('empty', !key && !listening);
  const cap = make('button', 'keymap-key', listening ? 'Press a key' : 'Add key');
  if (key && !listening) face(cap, key);
  cap.setAttribute('aria-label', `${what}: ${key || 'none'}. Change`);
  cap.addEventListener('click', () => { capture = slot; clash = null; renderKeymap(); });
  box.append(cap);
  if (key && !listening) {
    const clear = make('button', 'keymap-clear');
    clear.innerHTML = icon('close', 12);
    clear.title = 'Clear';
    clear.setAttribute('aria-label', `Clear ${what}`);
    clear.addEventListener('click', () => assign(slot, null));
    box.append(clear);
  }
  return box;
}

function question() {
  const { slot, key, other } = clash;
  const box = make('div', 'keymap-ask');
  box.id = 'keymapNote';
  box.dataset.slot = slot;
  box.setAttribute('role', 'alert');
  box.innerHTML = icon('warning', 14);
  box.append(make('span', '', `${keyName(key)} is used by “${other.label}”`));
  const move = make('button', 'primary', 'Move it here');
  move.addEventListener('click', () => { clash = null; put(other.slot, null); put(slot, key); renderKeymap(); });
  const keep = make('button', '', 'Keep as it is');
  keep.addEventListener('click', () => { clash = null; renderKeymap(); });
  box.append(move, keep);
  return box;
}

function actionRow(id) {
  const item = make('div'), line = make('div', 'keymap-row'), def = defaultOf(id);
  line.dataset.command = id;
  const back = make('button', 'icon-btn icon-btn--compact keymap-back');
  back.innerHTML = icon('return', 14);
  back.title = `Back to ${keyName(def)}`;
  back.setAttribute('aria-label', `Back to ${keyName(def)} for ${LABEL.get(id)}`);
  back.style.visibility = def && keyOf(id) !== def ? '' : 'hidden';
  back.addEventListener('click', () => assign(id, def));
  line.append(make('span', 'keymap-name', LABEL.get(id)), back, slotBox(id, false), slotBox(id, true));
  item.append(line);
  if (clash && actionOf(clash.slot) === id) item.append(question());
  return item;
}

function groups() {
  const query = $('keymapSearch').value.trim().toLowerCase();
  const wanted = (id) => touched.has(id) || [capture, clash?.slot].some((slot) => slot && actionOf(slot) === id)
    || ((!filter || (filter === 'assigned') === !!keysOf(id).length)
      && (!query || LABEL.get(id).toLowerCase().includes(query) || keysOf(id).some((key) => key.toLowerCase() === query)));
  return KEY_GROUPS.flatMap(([name, ids]) => {
    const shown = ids.filter(wanted);
    if (!shown.length) return [];
    const open = !!query || !closed.has(name);   // a search shows what it found
    const group = make('div');
    const head = make('button', 'keymap-group');
    head.dataset.group = name;
    head.setAttribute('aria-expanded', String(open));
    head.innerHTML = icon('chevronRight', 14);
    head.append(make('span', '', name), make('small', '', `${ids.filter((id) => keysOf(id).length).length} of ${ids.length} assigned`));
    head.addEventListener('click', () => {
      if (query) return;
      if (open) closed.add(name); else closed.delete(name);
      capture = clash = null;
      renderKeymap();
    });
    group.append(head, ...(open ? shown.map(actionRow) : []));
    return [group];
  });
}

const MODIFIERS = ['Ctrl', 'Alt', 'Shift'];
const MOVES = { drag: 'mouseClick', wheel: 'mouse' };

function swapQuestion() {
  const { id, held, other } = swap, mine = keyOf(id);
  const box = make('div', 'keymap-ask');
  box.id = 'keymapNote';
  box.setAttribute('role', 'alert');
  box.innerHTML = icon('warning', 14);
  box.append(make('span', '', `${held} is used by “${other.label}”`));
  const trade = make('button', 'primary', mine ? 'Swap them' : 'Move it here');
  trade.addEventListener('click', () => { swap = null; setKey(other.id, mine); setKey(id, held); renderKeymap(); });
  const keep = make('button', '', 'Keep as it is');
  keep.addEventListener('click', () => { swap = null; renderKeymap(); });
  box.append(trade, keep);
  return box;
}

// Pressing a modifier adds it to the gesture or takes it away; none turns the gesture off.
function hold(id, modifier) {
  const now = (keyOf(id) || '').split('+').filter(Boolean);
  const held = MODIFIERS.filter((each) => now.includes(each) !== (each === modifier)).join('+') || null;
  const other = mouseConflict(id, held);
  swap = other ? { id, held, other } : null;
  if (!other) setKey(id, held);
  renderKeymap();
}

function gestureRow(gesture) {
  const item = make('div'), line = make('div', 'keymap-mouse-row'), held = (keyOf(gesture.id) || '').split('+');
  line.dataset.gesture = gesture.id;
  const move = make('span', 'keymap-move');
  move.innerHTML = icon(MOVES[gesture.move], 14);
  move.append(gesture.move);
  const keys = make('span', 'keymap-holds');
  keys.setAttribute('role', 'group');
  keys.setAttribute('aria-label', `${gesture.label}: hold ${keyOf(gesture.id) || 'nothing, off'}`);
  keys.append(...MODIFIERS.map((modifier) => {
    const button = face(make('button', 'keymap-hold'), modifier);
    button.dataset.modifier = modifier;
    button.setAttribute('aria-label', modifier);
    button.setAttribute('aria-pressed', String(held.includes(modifier)));
    button.addEventListener('click', () => hold(gesture.id, modifier));
    return button;
  }));
  line.append(make('span', '', gesture.label), move, keys);
  item.append(line);
  if (swap?.id === gesture.id) item.append(swapQuestion());
  return item;
}

function renderMouse() {
  const list = $('keymapMouse');
  const held = list.contains(document.activeElement) ? document.activeElement : null;
  const at = held && [held.closest('[data-gesture]')?.dataset.gesture, held.dataset.modifier];
  list.replaceChildren(...MOUSE_GESTURES.map(gestureRow));
  if (at) list.querySelector(`[data-gesture="${at[0]}"] [data-modifier="${at[1]}"]`)?.focus();
}

export function renderKeymap() {
  renderMouse();
  const list = $('keymapList');
  // Redrawing replaces the buttons: keyboard users stay where they were.
  const held = list.contains(document.activeElement) ? document.activeElement : null;
  const group = held?.dataset.group;
  const slot = held?.closest('[data-slot]')?.dataset.slot || held?.closest('[data-command]')?.dataset.command;
  const shown = groups();
  list.replaceChildren(...(shown.length ? shown : [make('p', 'keymap-none', 'No action matches')]));
  if (held) list.querySelector(group ? `[data-group="${group}"]` : `.keymap-slot[data-slot="${slot}"] .keymap-key`)?.focus();
  document.querySelectorAll('#spKeys .keymap-filter').forEach((button) =>
    button.setAttribute('aria-pressed', String(button.dataset.filter === filter)));
  $('keymapReset').hidden = ![...KEY_SLOTS, ...MOUSE_GESTURES.map((gesture) => gesture.id)].some((each) => keyOf(each) !== defaultOf(each));
  window.dispatchEvent(new Event('settings-draft-changed'));
}

// The two sub-tabs of the page.
function setKeyTab(name) {
  $('keysPaneEdit').hidden = name !== 'edit';
  $('keysPaneMouse').hidden = name !== 'mouse';
  document.querySelectorAll('#spKeys .keymap-tab').forEach((tab) => {
    const active = tab.dataset.keytab === name;
    tab.classList.toggle('active', active);
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
  });
  capture = clash = swap = null;
  renderKeymap();
}

// The page as it opens: everything, unfiltered.
export function openKeymap() {
  filter = null;
  touched.clear();
  $('keymapSearch').value = '';
  setKeyTab('edit');
}

// Escape with no slot waiting: it answers the question or empties the search, if there
// is either, before it may close the window (which drops what was not applied).
function dismiss(e) {
  const search = $('keymapSearch');
  if (clash || swap) clash = swap = null;
  else if (search.value && !$('keysPaneEdit').hidden) { search.value = ''; touched.clear(); }
  else return;
  e.preventDefault(); e.stopPropagation();
  renderKeymap();
}

// Runs at capture phase so that while a slot is waiting, the pressed key is bound
// instead of firing its old action.
function captureKey(e) {
  if (!$('spKeys').checkVisibility()) { capture = null; return; }   // the page is not on show
  if (!capture) { if (e.key === 'Escape') dismiss(e); return; }
  e.preventDefault(); e.stopPropagation();
  if (e.key === 'Escape') { capture = null; renderKeymap(); return; }
  // A modifier waits for its key; AltGr types a character and is not one to bind with.
  if (/^(Shift|Control|Alt|AltGraph|Meta)$/.test(e.key) || e.getModifierState?.('AltGraph')) return;
  assign(capture, eventKey(e));
}

export function initKeymapEditor() {
  const refresh = () => { touched.clear(); capture = clash = null; renderKeymap(); };
  $('keymapSearch').addEventListener('input', refresh);
  $('keymapSearch').addEventListener('focus', () => { if (capture) { capture = null; renderKeymap(); } });
  document.querySelectorAll('#spKeys .keymap-filter').forEach((button) => button.addEventListener('click', () => {
    filter = filter === button.dataset.filter ? null : button.dataset.filter;   // pressed again: everything
    refresh();
  }));
  $('keymapReset').addEventListener('click', () => {
    resetKeys();
    capture = clash = swap = null;
    document.querySelector('#spKeys .keymap-tab.active').focus();   // the button goes away
    renderKeymap();
  });
  const tabs = [...document.querySelectorAll('#spKeys .keymap-tab')];
  tabs.forEach((tab) => tab.addEventListener('click', () => setKeyTab(tab.dataset.keytab)));
  document.querySelector('#spKeys .keymap-tabs').addEventListener('keydown', (event) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const name = event.key === 'Home' ? 'edit' : event.key === 'End' ? 'mouse' : $('keysPaneEdit').hidden ? 'edit' : 'mouse';
    setKeyTab(name);
    document.querySelector(`[data-keytab="${name}"]`).focus();
  });
  window.addEventListener('keydown', captureKey, true);
}
