// The field slider (redesign): a range input is a field whose plum fill shows the value.
// CSS reads --fill (0-100%); this keeps it in step with the input, whoever sets the value.
const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
// Where the range is not obvious a slider carries data-ends="0|100%": the two ends, named under the field.
const ends = el => {
  if (!el.dataset.ends || el.nextElementSibling?.classList.contains("slider-ends")) return;
  const row = document.createElement("span"); row.className = "slider-ends";
  for (const text of el.dataset.ends.split("|")) row.append(Object.assign(document.createElement("span"), { textContent: text }));
  el.after(row);
};
const sync = el => {
  if (el.type !== "range") return;
  ends(el);
  const min = +el.min || 0, max = el.max === "" ? 100 : +el.max;
  el.style.setProperty("--fill", `${max > min ? Math.min(100, Math.max(0, (+el.value - min) / (max - min) * 100)) : 0}%`);
};
Object.defineProperty(HTMLInputElement.prototype, "value", {
  ...desc,
  set(v) { desc.set.call(this, v); sync(this); },
});
const all = root => root.querySelectorAll?.('input[type="range"]').forEach(sync);
document.addEventListener("input", e => sync(e.target), true);
new MutationObserver(list => {
  for (const m of list) {
    if (m.type === "attributes") sync(m.target);
    else m.addedNodes.forEach(n => { if (n.nodeType === 1) { sync(n); all(n); } });
  }
}).observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ["min", "max", "step"] });
addEventListener("DOMContentLoaded", () => all(document));
all(document);
