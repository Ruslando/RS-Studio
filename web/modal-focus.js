// One desktop focus lifecycle for every modal, including nested tuning dialogs.
// Feature controllers still own Save, Cancel, Escape and their draft state.
const explicitOpeners = new WeakMap();
export function rememberModalOpener(dialog, opener) {
  explicitOpeners.set(dialog, opener);
}
// While a dialog is open its keys are its own: the editor's shortcuts wait.
// `selector` narrows which dialogs count (see data-editor-keys in edit.js).
export function modalOpen(selector = '[aria-modal="true"]') {
  return [...document.querySelectorAll(selector)].some((el) => el.getClientRects().length && !el.closest('[hidden]'));
}
export function initModalFocus() {
  const priorFocus = new Map();
  const priorInert = new Map();
  let open = [];
  const visible = (el) => !el.closest('[hidden]') && el.getClientRects().length > 0;
  const focusable = (dialog) => [...dialog.querySelectorAll(
    'button, input:not([type="hidden"]), select, textarea, a[href], [tabindex]'
  )].filter((el) => !el.disabled && el.tabIndex >= 0 && visible(el));
  // The walkthrough must stay operable while it explains an open settings dialog.
  // A confirmation still owns the whole interaction until answered.
  const interactionRoots = (top) => {
    const tour = document.body.classList.contains('tour-active') &&
      top.getAttribute('role') !== 'alertdialog'
      ? document.querySelector('.tour-card') : null;
    return tour ? [top, tour] : [top];
  };
  function sync() {
    const next = [...document.querySelectorAll('[aria-modal="true"]')].filter(visible);
    for (const child of priorInert.keys()) {
      if (!child.isConnected) priorInert.delete(child);
    }
    const closed = open.filter((dialog) => !next.includes(dialog));
    const opened = next.filter((dialog) => !open.includes(dialog));
    for (const dialog of opened) {
      priorFocus.set(dialog, explicitOpeners.get(dialog) || document.activeElement);
      // A click on a blank spot focuses the dialog itself, not the page, so the
      // dialog keeps its keys and nothing pulls focus back into a field.
      if (!dialog.hasAttribute('tabindex')) dialog.tabIndex = -1;
    }
    // Preserve opening order: the most recently opened dialog owns focus.
    open = [...open.filter((dialog) => next.includes(dialog)), ...next.filter((dialog) => !open.includes(dialog))];
    const top = open.at(-1);
    const roots = top ? interactionRoots(top) : [];
    for (const child of document.body.children) {
      if (!priorInert.has(child)) priorInert.set(child, child.inert);
      // The toasts and the window's title bar (dragged to move it) stay live: nothing in either takes focus.
      const inert = top ? !child.matches(".toasts, #titlebar") && !roots.some((root) => child.contains(root)) : priorInert.get(child);
      // Reapplying inert can dismiss native select popups in WebView2.
      // Leave the active control untouched while unrelated UI redraws.
      if (child.inert !== inert) child.inert = inert;
    }
    const returnTarget = priorFocus.get(closed.at(-1));
    if (top && returnTarget && roots.some((root) => root.contains(returnTarget)) && visible(returnTarget)) {
      returnTarget.focus({ preventScroll: true });
    }
    if (top && opened.includes(top) && !roots.some((root) => root.contains(document.activeElement))) {
      const controls = focusable(top);
      // Confirmations start on Cancel; ordinary forms start in their first field.
      const target = top.getAttribute('role') === 'alertdialog'
        ? controls.find((el) => /cancel/i.test(el.id))
        : controls.find((el) => el.matches('input, select, textarea'));
      (target || controls[0] || top).focus({ preventScroll: true });
    }
    if (!top && closed.length) {
      const target = priorFocus.get(closed[0]);
      if (target?.isConnected && visible(target) && !target.closest('[inert]')) target.focus({ preventScroll: true });
    }
    for (const dialog of closed) {
      priorFocus.delete(dialog);
      explicitOpeners.delete(dialog);
    }
  }
  // Focus lost in a dialog already in use (its control hidden or removed, a click on
  // the backdrop) goes back to the dialog, not to its first field. This answers focus
  // leaving, never page changes: those also happen mid-click (a tooltip hides on
  // mousedown) and refocusing then cancelled the click's own focus.
  document.addEventListener('focusout', (event) => {
    const top = open.at(-1);
    if (!top || !interactionRoots(top).some((root) => root.contains(event.target))) return;
    setTimeout(() => {   // after the event that moved focus has finished
      if (open.at(-1) === top && !interactionRoots(top).some((root) => root.contains(document.activeElement))) {
        top.focus({ preventScroll: true });
      }
    });
  });
  document.addEventListener('keydown', (event) => {
    const top = open.at(-1);
    if (!top || event.key !== 'Tab') return;
    const controls = interactionRoots(top).flatMap(focusable);
    const index = controls.indexOf(document.activeElement);
    if (!controls.length) { event.preventDefault(); return; }
    if (event.shiftKey && index <= 0) {
      event.preventDefault(); controls.at(-1).focus();
    } else if (!event.shiftKey && (index < 0 || index === controls.length - 1)) {
      event.preventDefault(); controls[0].focus();
    }
  }, true);
  // The editor page runs on shortcuts, not focus: a control there that gains focus
  // (a click, a closing menu or dialog handing it back) drops it again, so Space and
  // the arrows always reach the editor. Menus, the note menu, popovers and the tour
  // keep focus for their own keys, as does the project start handle and the
  // home screen's project list (arrows, Enter); text fields keep it for typing.
  const ownKeys = '.ctxmenu, .menu-list, .live-editor, .tour-card, [aria-modal="true"], #projectStartHandle, #recentList';
  const typing = 'input:not([type="checkbox"], [type="radio"], [type="range"]), textarea, [contenteditable]';
  // Blurring a control during pointerdown cancels Chromium's pending native
  // drag, including a drag of an ancestor row. Keep focus until release, then
  // return the editor's shortcuts just as for an ordinary control click.
  let dragPress = false, deferredBlur = null;
  const releaseDragFocus = () => {
    dragPress = false;
    const el = deferredBlur; deferredBlur = null;
    if (el === document.activeElement) el.blur();
  };
  document.addEventListener('pointerdown', (event) => {
    releaseDragFocus();
    dragPress = event.button === 0 && !!event.target.closest('[draggable="true"]');
  }, true);
  for (const type of ['pointerup', 'dragend']) window.addEventListener(type, releaseDragFocus, true);
  document.addEventListener('focusin', (event) => {
    const el = event.target;
    // A dropdown or slider closes or stops if blurred mid-use; it lets go on change.
    if (open.length || el.closest(ownKeys) || el.matches(`${typing}, select, input[type="range"]`)) return;
    if (dragPress) { deferredBlur = el; return; }
    el.blur();
  });
  document.addEventListener('change', (event) => {
    const el = event.target;
    if (!open.length && el.matches('select, input[type="range"]') && !el.closest(ownKeys)) el.blur();
  });
  // A popover that closes with focus inside hands it back to where it came from;
  // left on a hidden button, focus would swallow the editor's keys (Ctrl+Z).
  const popOpeners = new Map();
  function syncPopovers() {
    for (const pop of document.querySelectorAll('.live-editor')) {
      if (visible(pop)) { if (!popOpeners.has(pop)) popOpeners.set(pop, document.activeElement); continue; }
      if (!popOpeners.has(pop)) continue;
      const opener = popOpeners.get(pop);
      popOpeners.delete(pop);
      if (!pop.contains(document.activeElement)) continue;
      if (opener?.isConnected && !pop.contains(opener) && visible(opener) && opener !== document.body) opener.focus({ preventScroll: true });
      else document.activeElement.blur();
    }
  }
  new MutationObserver(() => { sync(); syncPopovers(); }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['hidden', 'aria-modal', 'role'] });
  // Walkthroughs may start or end while a dialog remains open.
  new MutationObserver(sync).observe(document.body, { attributes: true, attributeFilter: ['class'] });
  sync();
}
