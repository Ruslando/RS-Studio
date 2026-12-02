// Arrow keys that move the way a screen looks, for the home screen and the Settings window.
const STEPS = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] };

// [dx, dy] when this key is a move; null when the control keeps it for itself.
export function arrowStep(e) {
  const step = STEPS[e.key], el = e.target;
  if (!step || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return null;
  if (el.tagName === "OPTION" || el.matches("[data-adjusting]")) return null;
  // A text field moves its cursor first and gives the key up at its ends.
  if (step[0] && el.matches('input[type="text"], input[type="search"]')
      && (step[0] < 0 ? el.selectionStart > 0 : el.selectionEnd < el.value.length)) return null;
  return step;
}

// Controls, given in document order, as the lines they make on screen.
export function linesOf(controls) {
  const lines = [];
  for (const el of controls) {
    if (el.disabled || !el.checkVisibility({ visibilityProperty: true })) continue;
    const { top, bottom } = el.getBoundingClientRect(), middle = (top + bottom) / 2, line = lines.at(-1);
    if (line && middle > line.top && middle < line.bottom) {
      line.items.push(el);
      line.top = Math.min(line.top, top);
      line.bottom = Math.max(line.bottom, bottom);
    } else lines.push({ top, bottom, items: [el] });
  }
  return lines.map((line) => line.items);
}

// By keyboard a slider or number field changes only between Enter or Space and the next one
// (or Escape); until then the arrows walk past it, as past a button. True if the key did that.
export function adjustKey(e) {
  const el = e.target;
  if (!el.matches('input[type="range"], input[type="number"]')) return false;
  const on = el.hasAttribute("data-adjusting");
  if (e.key !== "Enter" && e.key !== " " && !(on && e.key === "Escape")) return false;
  e.preventDefault();
  el.toggleAttribute("data-adjusting", !on);
  if (!on) el.addEventListener("blur", () => el.removeAttribute("data-adjusting"), { once: true });
  return true;
}

// Settings pages that are editors with arrow keys of their own.
export const OWN_ARROWS = ["tunings", "sounds"];

// Help icons and preview pictures take focus too, but only by Tab: arrows go from setting to setting.
const CONTROLS = 'button, input:not([type="hidden"], [type="file"]), select, textarea, a[href]';

// In the left list up and down open each page; right goes into it, and left at the start of a
// line comes back. On a page the arrows only move: Enter or Space chooses.
export function initSettingsArrows(modal) {
  const nav = modal.querySelector("#settingsNav"), body = modal.querySelector(".dialog-body");
  // The footer floats over the page, so each part makes its own lines.
  const parts = [modal.querySelector(":scope > .dialog-header"), body, modal.querySelector(":scope > .dialog-footer")];
  const current = () => nav.querySelector(".active");
  const ownArrows = () => OWN_ARROWS.includes(current()?.dataset.settingsPane);
  const lines = (root) => linesOf([...root.querySelectorAll(CONTROLS)].filter((el) => !nav.contains(el)));
  // Up and down land on the chosen one of a set of choices.
  const land = (line) => (line.find((el) => el.matches('input[type="radio"]:checked')) || line[0]).focus();

  modal.addEventListener("keydown", (e) => {
    // Escape on an open dropdown closes only that: the window must not see the key.
    if (e.key === "Escape" && e.target.tagName === "OPTION") { e.stopPropagation(); return; }
    if (nav.hidden) return;   // project details: a form without the list
    const el = e.target, item = el.closest("[data-settings-pane]");
    if (item) {
      const into = e.key === "Enter" || arrowStep(e)?.[0] > 0, step = arrowStep(e);
      if (!into && !step) return;
      e.preventDefault();
      if (into) {
        if (item !== current()) item.click();
        const first = !ownArrows() && lines(body)[0];
        if (first) land(first);
      } else if (step[1]) {
        const items = [...nav.querySelectorAll("[data-settings-pane]")];
        const next = items[items.indexOf(item) + step[1]];
        if (next) { next.focus(); next.click(); }
      }
      return;
    }
    if (ownArrows() || adjustKey(e)) return;
    if (e.key === "Enter" && el.matches('input[type="radio"], input[type="checkbox"]')) { e.preventDefault(); el.click(); return; }
    const step = arrowStep(e);
    if (!step) return;
    e.preventDefault();
    const all = parts.flatMap(lines), y = all.findIndex((line) => line.includes(el));
    if (y < 0) { current().focus(); return; }
    const [dx, dy] = step, x = all[y].indexOf(el);
    if (dy) { if (all[y + dy]) land(all[y + dy]); }
    else if (all[y][x + dx]) all[y][x + dx].focus();
    else if (dx < 0) current().focus();
  });
}
