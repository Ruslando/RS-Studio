// The full song of the project that is open on the home screen: play or pause, the editor
// overview's playhead on its spectrogram (click or drag there to seek) and a volume of its own,
// in steps of 5 %. One song at a time, and nothing is fetched before the first play or seek.
import { icon } from "./icons.js";
import { toast } from "./notify.js";
import { rememberPref } from "./util.js";

const VOLUME = "cw.libraryVolume";
let audio = null, url = "", length = 0, view = null, frame = 0, muted = false;

const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const unit = (v) => Math.min(1, Math.max(0, v));
const loaded = () => !!audio?.getAttribute("src");

function savedVolume() {
  try { const v = parseFloat(localStorage.getItem(VOLUME)); return Number.isFinite(v) ? unit(Math.round(v * 20) / 20) : 0.8; }
  catch { return 0.8; }
}

export const songControls = () => `<div class="lp-player">
  <button type="button" class="icon-btn lp-play"></button><span class="lp-time"></span>
  <div class="lp-volume">
    <span class="lp-slide"><input type="range" min="0" max="100" step="5" aria-label="Volume"></span>
    <button type="button" class="icon-btn lp-mute"></button><span class="lp-level"></span>
  </div>
</div>`;

// The speaker, the level in percent, and the slider that unfolds from them.
function paintVolume() {
  const percent = Math.round(savedVolume() * 100);
  view.slider.value = String(percent);
  view.level.textContent = `${percent}%`;
  view.level.classList.toggle("muted", muted);
  view.mute.innerHTML = icon(muted ? "speakerOff" : "speaker", 14);
  view.mute.setAttribute("aria-label", muted ? "Unmute" : "Mute");
  view.mute.setAttribute("aria-pressed", String(muted));
  if (audio) { audio.volume = percent / 100; audio.muted = muted; }
}

function paint() {
  if (!view) return;
  const time = loaded() ? audio.currentTime : 0, playing = loaded() && !audio.paused;
  view.head.style.left = `${unit(time / length) * 100}%`;
  view.time.textContent = `${clock(time)} / ${clock(Math.round(length))}`;   // rounded like the list
  if (view.playing === playing) return;
  view.playing = playing;
  view.play.innerHTML = icon(playing ? "pause" : "play", 14);
  view.play.setAttribute("aria-label", playing ? "Pause" : "Play");
}

// Every frame while it plays: the element's own time events come only a few times a second.
function follow() {
  cancelAnimationFrame(frame);
  paint();
  if (loaded() && !audio.paused) frame = requestAnimationFrame(follow);
}

function load() {
  if (!audio) {
    audio = new Audio();
    for (const type of ["play", "pause", "seeked", "emptied"]) audio.addEventListener(type, follow);
  }
  if (!loaded()) { audio.src = url; audio.volume = savedVolume(); audio.muted = muted; }
}

async function toggle() {
  if (loaded() && !audio.paused) { audio.pause(); return; }
  load();
  try { await audio.play(); }
  catch (error) { if (error.name !== "AbortError") toast("Couldn't play the song", 2200, "error"); }
}

// Silence, and let go of the file: a project cannot be deleted while it is being read.
export function stopSong() {
  if (!loaded()) return;
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  follow();
}

// Wire the controls in a freshly drawn pane. Redrawing the same song leaves it playing.
export function attachSong(pane, source, duration) {
  if (source !== url) { stopSong(); url = source; }
  length = duration || 1;
  const strip = pane.querySelector(".lp-strip"), spec = strip.querySelector(".lp-spec"), q = (s) => pane.querySelector(s);
  view = { play: q(".lp-play"), time: q(".lp-time"), head: q(".lp-playhead"),
    slider: q(".lp-slide input"), level: q(".lp-level"), mute: q(".lp-mute") };
  view.play.addEventListener("click", toggle);
  view.mute.addEventListener("click", () => { muted = !muted; paintVolume(); });
  view.slider.addEventListener("input", () => {
    muted = false;
    rememberPref(VOLUME, view.slider.value / 100);
    paintVolume();
  });
  // By keyboard the slider changes only between Enter or Space and the next one (or Escape);
  // until then the arrows walk past it, as past a button.
  const slider = view.slider;
  slider.addEventListener("keydown", (e) => {
    const on = slider.hasAttribute("data-adjusting");
    if (e.key !== "Enter" && e.key !== " " && !(on && e.key === "Escape")) return;
    e.preventDefault();
    slider.toggleAttribute("data-adjusting", !on);
  });
  slider.addEventListener("blur", () => slider.removeAttribute("data-adjusting"));
  const seek = (e) => {
    const box = spec.getBoundingClientRect();
    load();
    audio.currentTime = unit((e.clientX - box.left) / box.width) * length;
    follow();
  };
  // The headroom with the pin and the spectrogram below it both scrub.
  strip.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    strip.setPointerCapture(e.pointerId);
    strip.classList.add("seeking");
    seek(e);
  });
  strip.addEventListener("pointermove", (e) => { if (strip.hasPointerCapture(e.pointerId)) seek(e); });
  strip.addEventListener("lostpointercapture", () => strip.classList.remove("seeking"));
  paintVolume();
  follow();
}
