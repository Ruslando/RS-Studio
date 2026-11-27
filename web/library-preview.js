// A detail card beside the pointer while it is on a project: the audio's spectrogram with the
// section flags, which audio and which note layers it has, how long it is, and which export it is
// at. Fetched when needed and kept. The card has one size; a list too long for it ends in "+N more".
import { TUNINGS } from "./tunings.js";
import { savedView } from "./project-view.js";
import { colorIntensity, normalizeIntensityRange } from "./spectrogram-intensity.js";

const cache = new Map();
let card = null, timer = 0, shownJob = null;
const mmss = s => { const t = Math.round(+s || 0); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`; };
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// Kept per save, so an edited or exported project is fetched again.
async function load(job, saved = "") {
  const key = `${job}@${saved}`;
  if (!cache.has(key)) cache.set(key, fetch(`/api/projects/${job}/preview`).then(r => r.ok ? r.json() : null).catch(() => null));
  return cache.get(key);
}

function html(p, row, withCover = false) {
  const title = row.querySelector(".ri-name")?.textContent || "";
  const context = row.querySelector(".ri-context")?.textContent || "";
  const dur = p.duration || 1;
  const flags = (p.sections || []).map(s => `<i style="left:${Math.min(100, Math.max(0, s.t / dur * 100))}%" title="${esc(s.text)}"></i>`).join("");
  const art = p.image && p.frames ? "<canvas></canvas>" : "";
  const audio = (p.stems || []).map(s => `<span class="lp-tag">${esc(s.name)}</span>`).join("") || `<span class="lp-none">Full song only</span>`;
  const layers = (p.layers || []).map(l => {
    const tuning = TUNINGS[l.tuning]?.label?.replace(/ \(.*\)$/, "") || "";
    return `<div class="lp-layer"><span class="lp-dot" style="background:${esc(l.color || "#999")}"></span><span class="lp-name">${esc(l.name)}</span><span class="lp-sub">${esc(tuning)}${l.capo ? ` · capo ${l.capo}` : ""}</span><span class="lp-n">${l.notes.toLocaleString("en-US")}</span></div>`;
  }).join("") || `<span class="lp-none">No note layers</span>`;
  const exported = Number.isFinite(p.export_version) ? `Export v${p.export_version}` : "Not exported";
  const cover = withCover ? row.querySelector(".ri-cover img")?.src : "";
  const head = `<div class="lp-head"><b>${esc(title)}</b><span>${esc(context)}</span></div>`;
  return `${cover ? `<div class="lp-top"><img class="lp-cover" src="${esc(cover)}" alt="">${head}</div>` : head}
    ${art ? `<div class="lp-spec">${art}<div class="lp-flags">${flags}</div></div>` : ""}
    <div class="lp-sec"><span class="lp-h">Audio</span><div class="lp-tags">${audio}</div></div>
    <div class="lp-sec lp-grow"><span class="lp-h">Layers</span><div class="lp-layers">${layers}</div></div>
    <div class="lp-foot"><span>${mmss(p.duration)}</span><span>${exported}</span></div>`;
}

// The spectrogram as the editor shows this project (its view and brightness range). It is far
// wider than the card, so only the width is reduced on the way, by the editor's own intensity
// data: letting the browser shrink the whole image loses the pitch rows along with it.
async function paintSpectrogram(el, p, job) {
  const canvas = el.querySelector(".lp-spec canvas");
  if (!canvas) return;
  const view = { ...p.view, ...savedView(job) };
  const kind = view.spectrogram || "fine";
  const stride = 2 ** Math.max(0, Math.ceil(Math.log2(p.frames / 600)));
  const key = `${kind}${view.sharp && ["fine", "fundamental"].includes(kind) ? "-sharp" : ""}`;
  p.tiles ||= {};
  p.tiles[key] ||= fetch(`/api/intensity/${job}/${p.stem}?view=${key}&stride=${stride}&start=0&count=1024`)
    .then(r => r.ok ? r.arrayBuffer() : null).catch(() => null);
  const buffer = await p.tiles[key];
  if (!buffer || !canvas.isConnected) return;
  const header = new DataView(buffer), width = header.getUint32(0, true), height = header.getUint32(4, true);
  const values = new Uint16Array(width * height);
  for (let i = 0; i < values.length; i++) values[i] = header.getUint16(8 + i * 2, true);
  const tile = Object.assign(document.createElement("canvas"), { width, height });
  const pixels = tile.getContext("2d").createImageData(width, height);
  pixels.data.set(colorIntensity(values, ...normalizeIntensityRange(...(view.intensity || [0, 100]))));
  tile.getContext("2d").putImageData(pixels, 0, 0);
  const dp = window.devicePixelRatio || 1;
  canvas.width = Math.round(canvas.clientWidth * dp); canvas.height = Math.round(canvas.clientHeight * dp);
  canvas.getContext("2d").drawImage(tile, 0, 0, canvas.width, canvas.height);
}

// Hide a list's last entries until it fits its box, and say how many went.
function trim(box) {
  if (!box) return;
  const entries = [...box.children], more = Object.assign(document.createElement("span"), { className: "lp-none lp-more" });
  for (let gone = 1; box.scrollHeight > box.clientHeight + 1 && gone <= entries.length; gone++) {
    if (gone === 1) box.append(more);
    entries[entries.length - gone].hidden = true;
    more.textContent = `+${gone} more`;
  }
}

// The Open project window's right-hand pane: the same facts, filled in place of a floating card.
export async function fillPreview(el, job, row) {
  el.dataset.job = job || "";
  if (!job || !row) { el.replaceChildren(); el.classList.add("empty"); return; }
  const p = await load(job, row.dataset.saved);
  if (el.dataset.job !== job) return;   // the pointer has moved on
  el.classList.toggle("empty", !p);
  el.innerHTML = p ? html(p, row, true) : "";
  if (p) paintSpectrogram(el, p, job);
}

let pointer = [0, 0];
// Right of the pointer, or left of it where there is no room; never off the window.
function place() {
  const [x, y] = pointer, gap = 16, w = card.offsetWidth, h = card.offsetHeight;
  const left = x + gap + w <= innerWidth - 8 ? x + gap : x - gap - w;
  card.style.left = `${Math.max(8, left)}px`;
  card.style.top = `${Math.max(8, Math.min(y - 24, innerHeight - h - 8))}px`;
}

function hide() { clearTimeout(timer); timer = 0; shownJob = null; if (card) card.hidden = true; }

export function initLibraryPreview() {
  document.addEventListener("mouseover", e => {
    const row = e.target.closest?.(".welcome-recent .recent-item");
    if (!row) { if (!e.target.closest?.(".library-preview")) hide(); return; }
    const job = row.dataset.job;
    if (job === shownJob) return;
    hide();
    timer = setTimeout(async () => {
      const p = await load(job, row.dataset.saved);
      if (!p || !row.isConnected || !row.matches(":hover")) return;
      if (!card) { card = document.createElement("div"); card.className = "library-preview panel"; document.body.append(card); }
      card.innerHTML = html(p, row);
      card.hidden = false; shownJob = job;
      trim(card.querySelector(".lp-tags")); trim(card.querySelector(".lp-layers"));
      paintSpectrogram(card, p, job);
      place();
    }, 350);
  });
  document.addEventListener("mousemove", e => {
    pointer = [e.clientX, e.clientY];
    if (card && !card.hidden) place();
  });
  document.addEventListener("mouseleave", hide);
  document.addEventListener("click", hide, true);
}
