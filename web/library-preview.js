// What a library project holds: the audio's spectrogram with the section flags, which audio and
// which note layers it has, how long it is, and its version. Fills the home screen's pane and the
// Open project window's. Fetched when needed and kept. In a fixed-height pane the audio and the
// layers each scroll on their own.
import { laneTuning, resolveTuning, tuningLabel } from "./lane-tuning.js";
import { RS_KIND_OPTIONS, assignRsKinds, inferTablatureEnabled, isTablatureLane } from "./layer-role.js";
import { savedView } from "./project-view.js";
import { colorIntensity, normalizeIntensityRange } from "./spectrogram-intensity.js";
import { projectCardInfo } from "./project-card.js";
import { icon } from "./icons.js";
import { attachSong, songControls } from "./library-player.js";

const cache = new Map();
const mmss = s => { const t = Math.round(+s || 0); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`; };
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// Kept per save, so an edited or exported project is fetched again.
async function load(job, saved = "") {
  const key = `${job}@${saved}`;
  if (!cache.has(key)) cache.set(key, fetch(`/api/projects/${job}/preview`).then(r => r.ok ? r.json() : null).catch(() => null));
  return cache.get(key);
}

function head(info, version = 1, length = "") {
  const cover = info.coverUrl ? `<img src="${esc(info.coverUrl)}" alt="">` : icon("waveform", 22);
  const sub = [info.context, length].filter(Boolean).join(" · ");
  return `<div class="lp-top"><span class="lp-cover">${cover}</span><div class="lp-head"><div class="lp-title-row"><b>${esc(info.title)}</b><span class="lp-ver" title="Version ${version}">v${version}</span></div>${sub ? `<span>${esc(sub)}</span>` : ""}</div></div>`;
}

function html(p, info, player) {
  const dur = p.duration || 1;
  const flags = (p.sections || []).map(s => `<i style="left:${Math.min(100, Math.max(0, s.t / dur * 100))}%" title="${esc(s.text)}"></i>`).join("");
  const art = p.image && p.frames ? "<canvas></canvas>" : "";
  // A song to play has its strip even without a picture: the playhead needs somewhere to run.
  const strip = art || player ? `<div class="lp-spec">${art}<div class="lp-flags">${flags}</div></div>` : "";
  const stems = p.stems || [];
  const audio = stems.length
    ? `<div class="lp-tags">${stems.map(s => `<span class="lp-tag" title="${esc(s.name)}">${esc(s.name)}</span>`).join("")}</div>`
    : `<span class="lp-none">${p.stem ? "Full song only" : "No audio"}</span>`;
  const resolved = (p.layers || []).map(l => ({
    ...l,
    tuning: resolveTuning(l),
    tablatureEnabled: inferTablatureEnabled(l),
    ...(l.gpPart != null ? { gpSource: { part: l.gpPart } } : {}),
  }));
  assignRsKinds(resolved, laneTuning);
  const layers = resolved.map(l => {
    const arrangement = isTablatureLane(l)
      ? RS_KIND_OPTIONS.find(([k]) => k === l.rocksmithArrangement)?.[1] || "No export"
      : "No export";
    const sub = [arrangement, tuningLabel(l), ...(l.capo ? [`Capo ${l.capo}`] : [])].join(" · ");
    const notes = l.notes ?? 0;
    return `<div class="lp-layer"><span class="lp-dot" style="background:${esc(l.color || "#999")}"></span><span class="lp-name">${esc(l.name)}</span><span class="lp-n">${notes.toLocaleString("en-US")} ${notes === 1 ? "note" : "notes"}</span><span class="lp-sub" title="${esc(sub)}">${esc(sub)}</span></div>`;
  }).join("") || `<span class="lp-none">No note layers</span>`;
  const length = !player && p.duration ? mmss(p.duration) : "";
  return `${head(info, p.export_version || 1, length)}
    ${player ? `<div class="lp-song"><div class="lp-strip">${strip}<i class="lp-playhead"></i></div>${songControls()}</div>` : strip}
    <div class="lp-sec"><span class="lp-h">Audio</span>${audio}</div>
    <div class="lp-sec lp-grow"><span class="lp-h">Layers</span><div class="lp-layers">${layers}</div></div>`;
}

// The spectrogram as the editor shows this project (its view and brightness range). It is far
// wider than the pane, so only the width is reduced on the way, by the editor's own intensity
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

// Fill a pane with one project from the library list, or empty it. Its name shows at once; the
// rest follows when it has arrived. With `player`, the song can be played there.
export async function fillPreview(el, project, { player = false } = {}) {
  const job = project?.job || "";
  const wanted = project ? `${job}@${project.saved_at || ""}` : "";
  const other = el.dataset.shown !== wanted;
  el.dataset.shown = wanted;
  el.classList.toggle("empty", !project);
  if (!project) { el.replaceChildren(); return; }
  const info = projectCardInfo(project);
  if (other) el.innerHTML = head(info, project.export_version || 1);
  const p = await load(job, project.saved_at || "");
  if (el.dataset.shown !== wanted || !p) return;   // another project has been asked for meanwhile
  const song = player && !!p.stem;   // a score-only project has no audio
  el.innerHTML = html(p, info, song);
  if (song) attachSong(el, `/api/audio/${job}/${p.stem}?v=${encodeURIComponent(project.saved_at || "")}`, p.duration);
  paintSpectrogram(el, p, job);
}
