// The app's tooltip (design 4.19). Any element with `data-tip` gets it on hover
// (`data-tip-tone` "error" or "warning" marks it as one); a canvas, whose marks
// are not elements, calls showTooltip with the pointer. A tip is a string, its
// first line the title, or blocks { title, body, tone, actionKey?, actions? }.
// Diagnostic actions stay separate from the serializable hover identity. A tip with actions
// shows them as rows straight away, and stays while the pointer is on it.
import { placeFloating } from './floating-position.js';
import { icon } from './icons.js';

const TONES = { error: 'Error', warning: 'Warning', note: 'Note' };

const DELAY_MS = 400, DISMISS_MS = 300;
let tip = null, timer = 0, dismissTimer = 0, shownText = '', owner = null;
let interactive = false, pointerInside = false;

function element() {
  if (!tip) {
    tip = document.createElement('div');
    tip.className = 'tooltip app-tooltip';
    tip.setAttribute('role', 'tooltip');
    tip.hidden = true;
    tip.addEventListener('mouseenter', () => { pointerInside = true; cancelDismiss(); });
    tip.addEventListener('mouseleave', () => { pointerInside = false; scheduleTooltipHide(); });
    tip.addEventListener('focusin', cancelDismiss);
    tip.addEventListener('focusout', event => { if (!tip.contains(event.relatedTarget)) scheduleTooltipHide(); });
    document.body.append(tip);
  }
  return tip;
}

function fill(blocks) {
  element().replaceChildren(...blocks.map(({ title, body, tone, actions }) => {
    const part = document.createElement('div');
    part.className = 'app-tooltip-block';
    if (TONES[tone]) {
      const kind = document.createElement('div');
      kind.className = 'app-tooltip-kind';
      kind.dataset.tone = tone;
      kind.innerHTML = icon(tone === 'note' ? 'info' : 'warning', 14);
      kind.append(TONES[tone]);
      part.append(kind);
    }
    const head = document.createElement('div');
    head.className = 'app-tooltip-title';
    head.textContent = title;
    part.append(head);
    if (body) {
      const text = document.createElement('div');
      text.textContent = body;
      part.append(text);
    }
    if (actions?.length) {
      const controls = document.createElement('div'); controls.className = 'app-tooltip-actions';
      for (const action of actions) {
        const button = document.createElement('button'); button.type = 'button';
        const glyph = /fix/i.test(action.label) ? 'wand' : /go to|jump/i.test(action.label) ? 'jump' : 'eyeOff';
        button.innerHTML = icon(glyph, 16);
        button.append(action.label);
        button.addEventListener('click', event => { event.stopPropagation(); hideTooltip(); action.fn(); });
        controls.append(button);
      }
      part.append(controls);
    }
    if (tone && TONES[tone]) part.dataset.tone = tone;
    return part;
  }));
}

const asBlocks = (tip, tone) => typeof tip !== 'string' ? tip : tip ? [{
  title: tip.split('\n')[0], body: tip.split('\n').slice(1).join('\n'), tone }] : [];

// Show `tip` below (x, y) after the hover delay; the same tip again keeps its place.
export function showTooltip(tip, x, y, from = null, tone = null) {
  // Canvas tips also carry live objects for context menus. Only display fields
  // belong in the hover identity: synths can be circular and notes can change.
  const blocks = asBlocks(tip, tone).map(({title, body, tone, actionKey, actions}) => ({title, body, tone, actionKey, actions}));
  if (!blocks.length) { scheduleTooltipHide(); return; }
  cancelDismiss();
  owner = from;
  const text = JSON.stringify(blocks.map(({title, body, tone, actionKey, actions}) => ({
    title, body, tone, actionKey, actions: actions?.map(action => action.label),
  })));
  if (text === shownText) return;
  clearTimeout(timer);
  const wasShown = !!shownText && !element().hidden;
  shownText = text;
  const open = () => {
    timer = 0;
    interactive = blocks.some(block => block.actions?.length);
    element().toggleAttribute('data-interactive', interactive);
    element().setAttribute('role', interactive ? 'dialog' : 'tooltip');
    if (interactive) element().setAttribute('aria-label', 'Issue details');
    else element().removeAttribute('aria-label');
    fill(blocks);
    element().dataset.tone = blocks.find(b => TONES[b.tone])?.tone || '';
    element().hidden = false;
    placeFloating(element(), x, y, 14);
  };
  if (wasShown) open();             // moving from one tip to the next: no second wait
  else timer = setTimeout(open, DELAY_MS);
}

function cancelDismiss() { clearTimeout(dismissTimer); dismissTimer = 0; }

// Leaving the symbol starts a grace period; entering the popup cancels it.
export function scheduleTooltipHide() {
  clearTimeout(timer); timer = 0;
  if (!tip || tip.hidden || !interactive) { hideTooltip(); return; }
  if (pointerInside || tip.contains(document.activeElement) || dismissTimer) return;
  dismissTimer = setTimeout(hideTooltip, DISMISS_MS);
}

export function hideTooltip() {
  clearTimeout(timer); timer = 0; cancelDismiss();
  interactive = pointerInside = false;
  shownText = ''; owner = null;
  if (tip) tip.hidden = true;
}

// A `title` shows here too, never as the browser's own box: it is taken off while the pointer
// is on the element and put back when it leaves. Code that retitles it meanwhile is picked up.
let held = null, heldTitle = '';
const retitled = new MutationObserver(() => {
  if (!held?.title) return;
  takeTitle(held);
  if (owner === held) showTooltip(heldTitle, ...heldAt, held);
});
let heldAt = [0, 0];
function takeTitle(el) { heldTitle = el.title; el.removeAttribute('title'); retitled.takeRecords(); }
function releaseTitle() {
  if (!held) return;
  retitled.disconnect();
  if (!held.hasAttribute('title')) held.title = heldTitle;
  held = null;
}
document.addEventListener('mouseout', event => { if (held && !held.contains(event.relatedTarget)) releaseTitle(); });

document.addEventListener('mouseover', event => {
  if (tip?.contains(event.target)) { cancelDismiss(); return; }
  let target = event.target.closest?.('[data-tip], [title]:not([title=""])');
  // A held element has no title attribute for the moment, but is still the nearest one.
  if (held?.contains(event.target) && !(target && target !== held && held.contains(target))) target = held;
  else if (target?.hasAttribute('title')) {
    releaseTitle();
    held = target; takeTitle(held);
    retitled.observe(held, { attributeFilter: ['title'] });
  }
  if (!target) { if (owner) scheduleTooltipHide(); return; }
  if (target === owner) { cancelDismiss(); return; }
  const rect = target.getBoundingClientRect();
  // Beside a menu row, so it does not cover the rows below; under anything else (under the
  // pointer when that is a tall block).
  const [x, y] = target.closest('.ctxmenu') ? [rect.right + 8, rect.top - 14]
    : [Math.max(rect.left, event.clientX - 12), rect.height > 48 ? event.clientY + 4 : rect.bottom - 8];
  heldAt = [x, y];
  showTooltip(target === held ? heldTitle : target.dataset.tip, x, y, target, target.dataset.tipTone);
});
for (const type of ['mousedown', 'wheel']) window.addEventListener(type, event => {
  if (!tip?.contains(event.target)) hideTooltip();
}, true);
window.addEventListener('keydown', event => {
  if (event.key === 'Escape') { hideTooltip(); return; }
  if (tip?.contains(event.target) || (interactive && event.key === 'Tab')) return;
  hideTooltip();
}, true);
window.addEventListener('blur', event => { if (event.target === window) hideTooltip(); }, true);
