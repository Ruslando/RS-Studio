// The time field: every time in the UI (a marker's Position, Detect's From and To) is two
// boxes, minutes and seconds with hundredths, and a button that takes the playhead.
// The seconds input it replaces stays in the page, hidden, as the one source of truth:
// the features keep reading and writing it, this only mirrors it in both directions.
import { icon } from "./icons.js";
import { playbackTime } from "./playback.js";

const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
const fields = new WeakMap();   // seconds input -> refresh()

const prev = desc;
Object.defineProperty(HTMLInputElement.prototype, "value", {
  ...prev,
  set(v) { prev.set.call(this, v); fields.get(this)?.(); },
});

export function timeField(input, { playhead = true, decimals = 2 } = {}) {
  if (fields.has(input)) return;
  const maxSec = +(60 - 10 ** -decimals).toFixed(decimals);
  const fmtSec = (n) => String(Math.min(maxSec, Math.max(0, n)).toFixed(decimals)).padStart(decimals ? 3 + decimals : 2, "0");
  const getPlayhead = typeof playhead === "function" ? playhead : playbackTime;
  const host = input.closest(".pop-field") || input;
  const wrap = document.createElement("span");
  wrap.className = "timefield";
  const mk = (cls, unit, label) => {
    const box = document.createElement("label"); box.className = `tf-box ${cls}`;
    const field = document.createElement("input"); field.type = "text"; field.inputMode = "decimal";
    field.autocomplete = "off"; field.spellcheck = false; field.setAttribute("aria-label", label);
    const u = document.createElement("span"); u.className = "tf-unit"; u.textContent = unit;
    box.append(field, u);
    return [box, field];
  };
  const [minBox, min] = mk("tf-min", "min", "Minutes");
  const [secBox, sec] = mk("tf-sec", "s", "Seconds");
  wrap.append(minBox, secBox);
  let button = null;
  if (playhead) {
    button = document.createElement("button");
    button.type = "button"; button.className = "tf-playhead"; button.title = "Set to playhead"; button.setAttribute("aria-label", "Set to playhead");
    button.innerHTML = icon("locate", 15);
    wrap.append(button);
  }
  host.after(wrap);
  host.classList.add("tf-source");

  const refresh = () => {
    const t = Math.max(0, parseFloat(input.value) || 0);
    const m = Math.floor(t / 60);
    if (document.activeElement !== min) min.value = String(m);
    if (document.activeElement !== sec) sec.value = fmtSec(t - m * 60);
    wrap.toggleAttribute("data-disabled", input.disabled);
    min.disabled = sec.disabled = input.disabled;
    if (button) button.disabled = input.disabled;
  };
  fields.set(input, refresh);
  const write = (type) => {
    const total = Math.max(0, (parseInt(min.value, 10) || 0) * 60 + Math.min(maxSec, parseFloat(sec.value) || 0));
    prev.set.call(input, String(+total.toFixed(Math.max(decimals, 3))));
    input.dispatchEvent(new Event(type, { bubbles: true }));
  };
  for (const box of [min, sec]) {
    box.addEventListener("input", () => write("input"));
    box.addEventListener("change", () => { write("change"); refresh(); });
    box.addEventListener("focus", () => box.select());
    box.addEventListener("blur", refresh);
    box.addEventListener("keydown", e => {
      if (e.key === "Enter") { box.blur(); e.stopPropagation(); }
      if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        e.preventDefault();
        const dir = e.key === "ArrowUp" ? 1 : -1, big = e.shiftKey ? 10 : 1;
        const t = Math.max(0, (parseFloat(input.value) || 0) + dir * (box === min ? 60 * big : 0.1 * big));
        prev.set.call(input, String(+t.toFixed(3))); refresh();
        input.dispatchEvent(new Event("input", { bubbles: true })); input.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
  }
  // DAW-style scrub: press on the seconds and drag sideways, 10 ms per pixel (1 ms with Shift).
  // A press without a drag still focuses the box for typing; once focused a drag selects text.
  sec.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || document.activeElement === sec || input.disabled) return;
    const x0 = e.clientX, t0 = parseFloat(input.value) || 0;
    let scrubbing = false;
    const move = (ev) => {
      if (!scrubbing) {
        if (Math.abs(ev.clientX - x0) < 3) return;
        scrubbing = true; sec.blur(); document.body.classList.add("scrubbing");
      }
      const t = Math.max(0, t0 + (ev.clientX - x0) * 0.01 * (ev.shiftKey ? 0.1 : 1));
      prev.set.call(input, t.toFixed(3)); refresh();
      input.dispatchEvent(new Event("input", { bubbles: true }));
    };
    const up = () => {
      removeEventListener("pointermove", move); removeEventListener("pointerup", up); removeEventListener("pointercancel", up);
      document.body.classList.remove("scrubbing");
      if (scrubbing) input.dispatchEvent(new Event("change", { bubbles: true }));
    };
    addEventListener("pointermove", move); addEventListener("pointerup", up); addEventListener("pointercancel", up);
  });
  button?.addEventListener("click", () => {
    prev.set.call(input, String(+Math.max(0, getPlayhead()).toFixed(decimals === 1 ? 1 : 3))); refresh();
    input.dispatchEvent(new Event("input", { bubbles: true })); input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  // `disabled` is a property the features toggle; follow it.
  new MutationObserver(refresh).observe(input, { attributes: true, attributeFilter: ["disabled"] });
  refresh();
}

export function initTimeFields() {
  for (const id of ["markerTime", "sectionMarkerTime", "phraseMarkerTime", "crowdEventTime", "toneMarkerTime"]) {
    const input = document.getElementById(id);
    if (input) timeField(input);
  }
}
