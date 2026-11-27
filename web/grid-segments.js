// Grid division in the tempo marker: four buttons (1/4 1/8 1/16 1/32), a Triplet checkbox that
// applies to 1/8 and 1/16, and a Custom link. The select it replaces stays, hidden, as the
// value the marker editor reads: 1 = 1/4, 2 = 1/8, 3 = 1/8T, 4 = 1/16, 6 = 1/16T, 8 = 1/32.
const BASES = [["1", "1/4"], ["2", "1/8"], ["4", "1/16"], ["8", "1/32"]];
const TRIPLET = { "2": "3", "4": "6" };
const BASE_OF = { "3": "2", "6": "4" };

const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
let refresh = null;
Object.defineProperty(HTMLSelectElement.prototype, "value", {
  ...desc,
  set(v) { desc.set.call(this, v); if (this.id === "markerSubdiv") refresh?.(); },
});

export function initGridSegments() {
  const select = document.getElementById("markerSubdiv");
  if (!select) return;
  const wrap = document.createElement("div");
  wrap.className = "gridseg";
  const seg = document.createElement("div"); seg.className = "pill gridpill"; seg.setAttribute("role", "radiogroup"); seg.setAttribute("aria-label", "Grid division");
  const buttons = BASES.map(([value, label]) => {
    const b = document.createElement("button"); b.type = "button"; b.textContent = label; b.setAttribute("role", "radio"); b.dataset.base = value;
    seg.append(b);
    return b;
  });
  const row = document.createElement("div"); row.className = "gridseg-row";
  const tri = document.createElement("label"); tri.className = "chk";
  const triBox = document.createElement("input"); triBox.type = "checkbox";
  tri.append(triBox, " Triplet");
  const custom = document.createElement("button"); custom.type = "button"; custom.className = "link"; custom.textContent = "Custom…";
  row.append(tri, custom);
  wrap.append(seg, row);
  select.after(wrap);
  select.classList.add("tf-source");

  const set = value => { desc.set.call(select, value); select.dispatchEvent(new Event("change", { bubbles: true })); refresh(); };
  refresh = () => {
    const v = select.value, base = BASE_OF[v] || v, isCustom = v === "custom";
    buttons.forEach(b => b.setAttribute("aria-checked", String(!isCustom && b.dataset.base === base)));
    triBox.disabled = !TRIPLET[base] || isCustom;
    triBox.checked = !!BASE_OF[v];
    custom.classList.toggle("is-on", isCustom);
  };
  buttons.forEach(b => b.addEventListener("click", () => set(triBox.checked && TRIPLET[b.dataset.base] ? TRIPLET[b.dataset.base] : b.dataset.base)));
  triBox.addEventListener("change", () => {
    const v = select.value, base = BASE_OF[v] || v;
    if (TRIPLET[base]) set(triBox.checked ? TRIPLET[base] : base);
  });
  custom.addEventListener("click", () => set("custom"));
  select.addEventListener("change", refresh);
  refresh();
}
