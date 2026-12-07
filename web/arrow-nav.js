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

// Controls as the lines they make on screen, top to bottom and left to right, however the
// page is built: the tuning's strings and the knobs come column by column.
export function linesOf(controls) {
  const lines = [];
  for (const el of controls) {
    if (el.disabled || !el.checkVisibility({ visibilityProperty: true })) continue;
    const { top, bottom, left } = el.getBoundingClientRect(), middle = (top + bottom) / 2;
    let line = lines.find((other) => middle > other.top && middle < other.bottom);
    if (!line) lines.push(line = { top, bottom, items: [] });
    line.top = Math.min(line.top, top);
    line.bottom = Math.max(line.bottom, bottom);
    line.items.push({ el, left });
  }
  return lines.sort((a, b) => a.top - b.top).map((line) => line.items.sort((a, b) => a.left - b.left).map((item) => item.el));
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

// Help icons and preview pictures take focus too, but only by Tab: arrows go from setting to setting.
// So are a chain device's × (Delete does the same) and a knob's small reset button.
const CONTROLS = 'button:not(.sound-chain-replace, .sound-chain-remove, .sound-dial .parameter-default), input:not([type="hidden"], [type="file"]), select, textarea, a[href]';
// Where up and down keep their column; elsewhere they take the first control of a line.
const GRIDS = "#tuningList, .tuning-strings, #soundDevices";
const CHOSEN = ':checked, [aria-checked="true"], [aria-selected="true"], [aria-pressed="true"]';
const centre = (el) => { const box = el.getBoundingClientRect(); return box.left + box.width / 2; };

// In the left list up and down open each page; right goes into it, and left at the start of a
// line comes back. On a page the arrows only move: Enter or Space chooses.
export function initSettingsArrows(modal) {
  const nav = modal.querySelector("#settingsNav"), body = modal.querySelector(".dialog-body");
  // The footer floats over the page, so each part makes its own lines.
  const parts = [modal.querySelector(":scope > .dialog-header"), body, modal.querySelector(":scope > .dialog-footer")];
  const current = () => nav.querySelector(".active");
  const lines = (root, skip) => linesOf([...root.querySelectorAll(CONTROLS)]
    .filter((el) => !nav.contains(el) && !(skip && el.closest(skip))));
  // A device in the signal chain shows its settings as soon as the arrows reach it.
  const reach = (el) => {
    el.focus();
    if (el.matches('.sound-chain-item[aria-pressed="false"]')) el.click();
  };
  // Up and down: within a grid the same column, into a set of choices the chosen one.
  const land = (line, from) => {
    const grid = from?.closest(GRIDS);
    const same = grid && line.filter((el) => grid.contains(el));
    reach(same?.length ? same.reduce((a, b) => Math.abs(centre(b) - centre(from)) < Math.abs(centre(a) - centre(from)) ? b : a)
      : line.find((el) => el.matches(CHOSEN)) || line[0]);
  };

  modal.addEventListener("keydown", (e) => {
    // Escape on an open dropdown closes only that: the window must not see the key.
    if (e.key === "Escape" && e.target.tagName === "OPTION") { e.stopPropagation(); return; }
    const el = e.target, item = el.closest("[data-settings-pane]"), pop = el.closest("dialog");
    // Project details is a form without the list; the gear picker is a list with its own keys.
    if (nav.hidden || pop?.id === "soundGearDialog" || el.closest("[popover]")) return;
    if (item) {
      const into = e.key === "Enter" || arrowStep(e)?.[0] > 0, step = arrowStep(e);
      if (!into && !step) return;
      e.preventDefault();
      if (into) {
        if (item !== current()) item.click();
        const first = lines(body)[0];
        if (first) land(first);
      } else if (step[1]) {
        const items = [...nav.querySelectorAll("[data-settings-pane]")];
        const next = items[items.indexOf(item) + step[1]];
        if (next) { next.focus(); next.click(); }
      }
      return;
    }
    if (adjustKey(e)) return;
    if (e.key === "Enter" && el.matches('input[type="radio"], input[type="checkbox"]')) { e.preventDefault(); el.click(); return; }
    const step = arrowStep(e);
    if (!step) return;
    e.preventDefault();
    // A dialog or the open list of pitches floats over the page and is walked on its own.
    const over = el.closest(".tuning-pitch-picker");
    const areas = over ? [over] : pop ? [...pop.querySelectorAll(":scope > .dialog-header, :scope > .dialog-body")] : parts;
    const [dx, dy] = step;
    // The signal chain and the device beside it are two columns: up and down stay in their own.
    const beside = dy && (el.closest("#soundChain") ? ".sound-rig-detail" : el.closest(".sound-rig-detail") && "#soundChain");
    const all = areas.flatMap((area) => lines(area, beside)), y = all.findIndex((line) => line.includes(el));
    if (y < 0) { if (!pop) current().focus(); return; }
    const x = all[y].indexOf(el);
    if (dy) { if (all[y + dy]) land(all[y + dy], el); }
    else if (all[y][x + dx]) reach(all[y][x + dx]);
    else if (dx < 0 && !pop && !over) current().focus();
  });
}
