// Short choices are segmented buttons, never a dropdown. Two sources become one:
// a menu of radio items (the spectrogram's Channel and View) or a plain select (the drawing
// range). The original stays in the page, hidden, and keeps doing the work: a click on a
// segment clicks its menu item or sets the select, and the segments follow the original.
const selectDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
const watchers = new WeakMap();
Object.defineProperty(HTMLSelectElement.prototype, "value", {
  ...selectDesc,
  set(v) { selectDesc.set.call(this, v); watchers.get(this)?.(); },
});

function build(labels, onPick, ariaLabel) {
  const seg = document.createElement("div");
  seg.className = "pill seg-inline"; seg.setAttribute("role", "radiogroup"); seg.setAttribute("aria-label", ariaLabel);
  const buttons = labels.map(({ key, text, title }) => {
    const b = document.createElement("button"); b.type = "button"; b.setAttribute("role", "radio"); b.textContent = text; b.dataset.key = key;
    if (title) b.title = title;
    b.addEventListener("click", () => onPick(key));
    seg.append(b);
    return b;
  });
  return { seg, buttons };
}

function fromMenu(menuId, attr) {
  const menu = document.getElementById(menuId);
  if (!menu) return;
  const anchor = menu.closest(".menu-anchor");
  const items = [...menu.querySelectorAll(`[data-${attr}]`)];
  const { seg, buttons } = build(
    items.map(i => ({ key: i.dataset[attr], text: i.dataset.short || i.firstChild?.textContent?.trim() || i.dataset[attr], title: i.title })),
    key => items.find(i => i.dataset[attr] === key)?.click(), menu.getAttribute("aria-label") || "");
  anchor.after(seg); anchor.hidden = true; anchor.style.display = "none";
  const sync = () => buttons.forEach((b, n) => b.setAttribute("aria-checked", String(items[n].getAttribute("aria-checked") === "true")));
  items.forEach(i => new MutationObserver(sync).observe(i, { attributes: true, attributeFilter: ["aria-checked"] }));
  sync();
}

function fromSelect(id) {
  const select = document.getElementById(id);
  if (!select) return;
  const { seg, buttons } = build([...select.options].map(o => ({ key: o.value, text: o.textContent })),
    key => { selectDesc.set.call(select, key); select.dispatchEvent(new Event("input", { bubbles: true })); select.dispatchEvent(new Event("change", { bubbles: true })); sync(); },
    select.getAttribute("aria-label") || "");
  select.after(seg); select.style.display = "none";
  const sync = () => buttons.forEach(b => b.setAttribute("aria-checked", String(b.dataset.key === select.value)));
  watchers.set(select, sync);
  select.addEventListener("change", sync);
  sync();
}

// A checkbox that says "follows the song" or "own" reads better as a two-way switch than as a
// box. The checkbox stays (hidden) and is what the layer editor reads and writes.
const checkedDesc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "checked");
const boxWatchers = new WeakMap();
Object.defineProperty(HTMLInputElement.prototype, "checked", {
  ...checkedDesc,
  set(v) { checkedDesc.set.call(this, v); boxWatchers.get(this)?.(); },
});

function fromCheckbox(id, off, on, title) {
  const box = document.getElementById(id);
  if (!box) return;
  const label = box.closest("label");
  const text = title || [...label.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join("").trim();
  const info = label.querySelector(".info");
  const { seg, buttons } = build([{ key: "off", text: off }, { key: "on", text: on }], key => {
    checkedDesc.set.call(box, key === "on");
    box.dispatchEvent(new Event("change", { bubbles: true })); sync();
  }, text);
  const row = document.createElement("div"); row.className = "switch-row";
  const name = document.createElement("span"); name.className = "label"; name.textContent = text;
  if (info) name.append(" ", info);
  row.append(name, seg);
  label.after(row); label.style.display = "none";
  const sync = () => buttons.forEach(b => b.setAttribute("aria-checked", String((b.dataset.key === "on") === box.checked)));
  boxWatchers.set(box, sync);
  box.addEventListener("change", sync);
  sync();
}

// The pitch block (New project, Project details, Rocksmith export): "Keep as recorded · 438 Hz |
// Shift to target" instead of a "Pitch-shift audio" checkbox, and the detected pitch moves into
// the first choice. The checkbox stays, hidden, as what the features read and write.
function fromPitch(boxId, detectedId) {
  const box = document.getElementById(boxId), out = document.getElementById(detectedId);
  if (!box || !out) return;
  const row = box.closest("label").parentElement;
  const { seg, buttons } = build([{ key: "off", text: "Keep as recorded" }, { key: "on", text: "Shift to target" }], key => {
    checkedDesc.set.call(box, key === "on");
    box.dispatchEvent(new Event("change", { bubbles: true })); sync();
  }, "Audio");
  const sw = document.createElement("div"); sw.className = "switch-row pitch-switch";
  const name = document.createElement("span"); name.className = "label"; name.textContent = "Audio";
  sw.append(name, seg);
  row.after(sw); row.hidden = true; out.parentElement.hidden = true;
  const sync = () => {
    const hz = /\d/.test(out.textContent) ? out.textContent.trim() : "";
    buttons[0].textContent = hz ? `Keep as recorded · ${hz}` : "Keep as recorded";
    buttons.forEach(b => { b.setAttribute("aria-checked", String((b.dataset.key === "on") === box.checked)); b.disabled = box.disabled; });
  };
  boxWatchers.set(box, sync);
  box.addEventListener("change", sync);
  new MutationObserver(sync).observe(box, { attributes: true, attributeFilter: ["disabled"] });
  new MutationObserver(sync).observe(out, { childList: true, characterData: true, subtree: true });
  sync();
}

export function initSegments() {
  fromCheckbox("layerOwnTempo", "Follows song", "Own", "Tempo");
  fromCheckbox("layerOwnSections", "Follows song", "Own", "Sections");
  fromPitch("npTuningShiftAudio", "npTuningDetected");
  fromPitch("projPitchShiftAudio", "projPitchDetected");
  fromMenu("stageChannelMenu", "channel");
  fromMenu("stageViewMenu", "view");
  fromSelect("quickTraceRange");
}
