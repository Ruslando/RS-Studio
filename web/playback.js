import { channelRoute } from './audio-channel.js';
import { icon } from './icons.js';
// In-editor playback: a Tone.js sampler voice per edit lane, the transport + seek,
// the metronome, and the per-stem mixer.

import { LOOKAHEAD, MAX_METRONOME_BEATS, toneOf } from "./constants.js";
import { $, audio, editorEl, metroOn, playBtn, scroll, seek, speedSel, timeEl } from "./dom.js";
import { draw, drawNow } from "./repaint.js";
import { gridAt, gridSegments, segBeatSec } from "./grid-read.js";
import { applyLaneVolume, disposeLaneSynth, editLanes, releaseLaneSynth, targetLane } from "./lanes.js";
import { S } from "./store.js";
import { xOf } from "./geometry.js";
import { clamp, fmtTime, followerTrim, normLayerVolume, onsetSec, playheadScrollLeft, schedWindow } from "./util.js";
import { followViewportTo, stopViewportMotion, viewportFollowing, viewportMoving } from "./viewport-motion.js";
import { busLevel } from "./volume.js";
import { playbackEventFrom, playbackEvents, playSampleEvent } from "./playback-effects.js";
import { createRegionLoop } from "./region-loop.js";
import { shortcutTitle } from './keymap.js';
import { fileTimeOf, songTimeOf, stemOffset } from './audio-offset.js';

// The master element's position as song time: the master layer may sit earlier or later (audio-offset.js).
const mediaSong = () => songTimeOf(audio.currentTime, masterStem());

const regionLoop = createRegionLoop();
window.addEventListener("cw-project-opened", () => regionLoop.reset());
window.addEventListener("cw-project-closed", () => regionLoop.reset());

function updateRegionLoop() {
  const held = playbackZone(), time = transportTime();
  if (held) {
    regionLoop.reset();
    if (time >= held.t1) { pauseTransport(); seekPlayback(held.t1); }
    else if (time < held.t0) seekPlayback(held.t0);
    return;
  }
  if (S.passagePreviewActive || S.drag?.mode === "region" || S.drag?.mode === "regionEdge") {
    regionLoop.reset(); return;
  }
  const next = regionLoop.update(playbackTime(), loopRange());
  if (next !== null) seekPlayback(next);
}

let scheduled = new Set();   // notes scheduled in the current play cycle

let scheduledBeats = new Set(); // metronome beat indices scheduled this cycle
let scrollingSuspended = false;
let scrollingResumeSince = null;
window.addEventListener("cw-viewport-manual", () => {
  if (transportPlaying()) {
    scrollingSuspended = true;
    scrollingResumeSince = null;
    if (viewportFollowing("playback")) stopViewportMotion();
  }
});
// Includes scrollbar dragging, trackpad inertia and overview easing: the two
// seconds start after the viewport actually settles, not after the last input.
scroll.addEventListener("scroll", () => {
  if (scrollingSuspended) scrollingResumeSince = null;
}, { passive: true });
window.addEventListener("cw-project-opened", () => { scrollingSuspended = false; stopPreroll(); waitCursor = audioStart() > 0 ? 0 : null; });
window.addEventListener("cw-project-closed", () => { scrollingSuspended = false; stopPreroll(); waitCursor = null; });

function hasAudioTransport() { return !!S.state?.stems?.length; }

// The split view's other pane paints at its own playhead (split-view.js): paused,
// or moving with the transport while the two are linked or synced.
let shownTime = null, shownPlaying = false;
export function showPlayhead(time, playing = false) { shownTime = time; shownPlaying = playing; }

export function transportPlaying() {
  if (shownTime != null) return shownPlaying;
  return !!preroll || (hasAudioTransport() ? !audio.paused : !!S.scorePlaying);
}

// ---- before the audio: the leading silence (lead-view.js), and the silence before a
// master layer moved later (audio-offset.js) ----
// The master's element cannot play before its file starts, so the playhead crosses
// the silence on a clock of its own and hands the transport to the audio where it
// starts. Notes and metronome play along on that clock. Paused there, it stays (waitCursor).
const audioStart = () => (hasAudioTransport() ? Math.max(0, stemOffset(masterStem())) : 0);
let waitCursor = null;  // paused inside the silence
let preroll = null;     // { from, clock, timer } while crossing it
let handingOver = false;   // the audio takes over from the preroll: keep what it already scheduled
const prerollTime = () => Math.min(audioStart(), preroll.from + (performance.now() / 1000 - preroll.clock) * rate());

function startPreroll(from) {
  stopPreroll();
  waitCursor = null;
  const to = audioStart();
  preroll = { from, clock: performance.now() / 1000 };
  preroll.timer = setTimeout(() => { stopPreroll(); handingOver = true; seekPlayback(to); playTransport().catch(() => {}); },
    ((to - from) / rate()) * 1000);
  scheduled.clear(); scheduledBeats.clear();
  notesFrom = metroFrom = notesResumeAt = from;
  clockArmed = false; S.anchorSong = from; S.anchorCtx = ctxNow(); clockErr = 0;   // the preroll's clock
  setSynthsMuted(false);
  ensureStemMixer(); startFollowers();
  scrollingSuspended = false;
  playBtn.innerHTML = PAUSE_ICON; playBtn.title = shortcutTitle("Pause", "playPause");
  window.dispatchEvent(new CustomEvent("cw-transport", { detail: "play" }));
  tick();
}

function stopPreroll() {
  if (preroll) clearTimeout(preroll.timer);
  preroll = null;
}

function scorePauseCleanup() {
  cancelPassagePreview(); clearPreview();
  playBtn.innerHTML = PLAY_ICON; playBtn.title = "Play (Space)";
  if (S.state) for (const lane of S.state.lanes) releaseLaneSynth(lane);
  setSynthsMuted(true);
}

export function pauseTransport() {
  if (preroll) {
    waitCursor = prerollTime(); stopPreroll();
    pauseFollowers();
    setSynthsMuted(true);
    if (S.state) for (const lane of S.state.lanes) releaseLaneSynth(lane);
    playBtn.innerHTML = PLAY_ICON; playBtn.title = shortcutTitle("Play", "playPause");
    window.dispatchEvent(new CustomEvent("cw-transport", { detail: "pause" }));
    draw(); return;
  }
  if (hasAudioTransport()) { audio.pause(); return; }
  if (!S.scorePlaying) return;
  S.scoreTime = playbackTime(); S.scorePlaying = false;
  scorePauseCleanup();
  window.dispatchEvent(new CustomEvent("cw-transport", { detail: "pause" }));
}

export function playTransport() {
  if (!S.state) return Promise.resolve();
  const held = playbackZone(), at = transportTime();
  if (held && (at < held.t0 || at >= held.t1)) seekPlayback(held.t0);
  if (waitCursor != null) { startPreroll(waitCursor); return Promise.resolve(); }
  if (hasAudioTransport()) return audio.play();
  if (S.scorePlaying) return Promise.resolve();
  regionLoop.reset();
  scrollingSuspended = false;
  const duration = Number(S.state.duration) || 0;
  if ((S.scoreTime || 0) >= duration) S.scoreTime = 0;
  S.scoreAnchorSong = S.scoreTime || 0; S.scoreAnchorClock = performance.now() / 1000; S.scorePlaying = true;
  playBtn.innerHTML = PAUSE_ICON; playBtn.title = "Pause (Space)";
  setSynthsMuted(false); resetSchedule(S.scoreAnchorSong); tick();
  window.dispatchEvent(new CustomEvent("cw-transport", { detail: "play" }));
  return Promise.resolve();
}

// Where the next scheduling window starts (song s). Each pass hands its horizon to
// the next (see schedWindow), so a tick that stalls past the lookahead (a long
// main-thread task still delays the worker's message) doesn't drop the notes
// that fell in the gap.
let notesFrom = 0, metroFrom = 0;
let notesResumeAt = null;

// Scheduling window size. Foreground: small — notes handed to Tone can't be
// recalled (see setSynthsMuted), so a seek/speed change strands at most this
// much stale audio. Hidden tab: no interaction can happen, so trade that for a
// window big enough to ride out browser timer throttling (~1s clamps).
const lookahead = () => (document.hidden ? 1.5 : LOOKAHEAD);

// ---- synth playback (edit lanes only) ----
// Silent when the lane or the note bus is muted, or either is at zero.
const laneAudible = (lane) => !lane.muted && normLayerVolume(lane.volume) * busLevel("notes") > 0;

// Who is heard. Null: the whole mix, as the sidebar sets it. The split view
// (split-view.js) narrows it to its panes' audio layers and the live pane's
// note layer.
let focus = null;   // { stems: [id], lanes: [id] }
export function setPlaybackFocus(next) { focus = next; applyStemGains(); }
const audibleLanes = () => editLanes().filter((lane) => (!focus || focus.lanes.includes(lane.id)) && laneAudible(lane));

// A range playback cannot leave (repeats.js: the instance under review). Paused,
// the playhead goes anywhere; play starts from the range's start when it is
// outside, and stops at its end.
let zone = null;   // () => { t0, t1 } | null
export function setPlaybackZone(next) { zone = next; regionLoop.reset(); }
export function playbackZone() { return zone?.() || null; }
const loopRange = () => playbackZone() || S.loopOff ? null : S.detectRegion || null;
const playbackEnd = () => Math.min(playbackZone()?.t1 ?? Infinity, regionLoop.end(loopRange()));

function laneSynth(lane) {
  if (!window.Tone) return null;
  if (lane._synth) return lane._synth;
  // The instrument names the voice. A legacy silent layer (instrument "none")
  // arrives from the loader muted, so there is no third state here.
  const def = toneOf(lane);
  if (!def.make) return null;
  lane._synth = def.make();   // factories self-connect to the destination
  applyLaneVolume(lane);
  return lane._synth;
}

export function disposeSynths() {
  if (!S.state) return;
  for (const l of S.state.editLanes) disposeLaneSynth(l);
}

// Eagerly build the open edit lanes' voices so the sample mp3s start downloading
// before the first play (sampled guitars are silent until loaded). Safe before
// Tone.start(): buffers fetch even while the audio context is still suspended.
export function warmSynths() {
  if (!window.Tone || !S.state) return;
  for (const l of S.state.editLanes) laneSynth(l);
}

// Mute / unmute every voice (lanes + metronome) at the output. Used on pause:
// notes already scheduled inside the LOOKAHEAD window can't be unscheduled —
// Tone drops the source handle on triggerAttackRelease, so the pause-time
// releaseAll() has nothing left to stop — so they'd still sound after the
// playhead stopped. Muting the voices makes those orphans (and any held note we
// just cut) inaudible until playback resumes. previewNotes lifts the mute, since
// auditioning is an explicit request for sound.
function setSynthsMuted(muted) {
  if (!S.state) return;
  for (const l of S.state.lanes) {
    if (!l._synth || !l._synth.volume) continue;
    if (muted) { try { l._synth.volume.value = -Infinity; } catch { /* ignore */ } }
    else applyLaneVolume(l);
  }
  if (S.metro && S.metro.volume) { try { S.metro.volume.value = muted ? -Infinity : -4; } catch { /* ignore */ } }
}

// Play the currently-dragged notes through their lane synth so you hear the
// pitch under the cursor while moving. Called once per row crossing. A
// multi-note selection plays back as a little phrase — each note offset by its
// real spacing relative to the earliest one — so you preview the rhythm/melody,
// not a blunt chord. clearPreview + releaseAll drop the prior pass so fast
// vertical scrubbing restarts cleanly instead of piling up.
let previewTimers = [];

export let passagePreviewToken = 0;

export function clearPreview() {
  for (const t of previewTimers) clearTimeout(t);
  previewTimers = [];
}

export function cancelPassagePreview(opts = {}) {
  passagePreviewToken++;
  if (S.passagePreviewTimer) clearTimeout(S.passagePreviewTimer);
  const hadPreview = S.passagePreviewActive || !!S.passagePreviewTimer;
  S.passagePreviewTimer = 0;
  S.passagePreviewActive = false;
  if (opts.pauseAudio && hadPreview && audio && !audio.paused) audio.pause();
}

export function previewNotes(notes, lane, { start } = {}) {
  if (!window.Tone || !S.toneReady) return;
  // A muted layer still auditions, at its own volume (applyLaneVolume ignores mute).
  if (normLayerVolume(lane.volume) * busLevel("notes") <= 0) return;
  const synth = laneSynth(lane);
  if (!synth) return;
  setSynthsMuted(false); // auditioning is an explicit request for sound — lift any pause mute
  clearPreview();
  try { synth.releaseAll(); } catch { /* ignore */ }
  // Earliest-first, capped so a huge selection can't schedule a runaway swarm.
  const playable = [...notes].sort((a, b) => a.start - b.start).slice(0, 64);
  if (!playable.length) return;
  const events = playbackEvents(playable, (t) => gridAt(t)?.bpm || 120);
  const t0 = start ?? events[0].start, now = ctxNow() + 0.01;
  for (const event of events) {
    const delay = event.start - t0;
    const fire = () => {
      try { playSampleEvent(synth, event, Math.max(now + delay, ctxNow()), Math.max(now + delay, ctxNow()), 1, concertRatio()); }
      catch { /* unavailable samples */ }
    };
    if (delay < 0.001) fire();
    else previewTimers.push(setTimeout(fire, delay * 1000));
  }
}

// Build a layer's voice ahead of its first note, and wait until its samples are in: a sampler
// that is still loading is silent.
export async function loadVoice(lane) {
  if (laneSynth(lane)) await Tone.loaded();
}

// Play a single note's pitch the moment you click/select it, so you can confirm
// by ear what you're about to edit — not only while dragging. Falls back to the
// active/first lane's voice if none is passed. ensureTone() resolves once audio
// is unlocked on this gesture.
export function auditionNote(note, lane) {
  const voiceLane = lane || targetLane();
  if (!voiceLane) return;
  ensureTone().then(() => previewNotes([note], voiceLane));
}

// Raw AudioContext clock (NO Tone lookAhead) — this is what audio.currentTime
// maps onto, so notes fire exactly when the playhead crosses them.
const ctxNow = () => (window.Tone ? Tone.getContext().currentTime : 0);

export const rate = () => audio.playbackRate || 1;
// The pitch the audio is heard at, relative to A440: notes play along with it.
const concertRatio = () => 2 ** (((S.state?.tuning?.reference || 0) + (S.state?.tuning?.shift || 0)) / 1200);

// ---- the playback clock ----
// audio.currentTime is authoritative but unusable raw: it advances in coarse,
// jittery steps (worse on slow machines) and sits frozen through the decode/
// output spin-up after play()/seek. So the schedulers and the playhead read a
// smooth estimate instead — song position as a linear map of the audio-context
// clock (anchorSong + (ctxNow − anchorCtx) · rate) — and updateClock() servos
// that map toward the media clock a few ms per scheduler tick. Two rules keep it honest:
//   arm  — after play/seek/rate-change, don't anchor until currentTime actually
//          moves; that's the moment sound is truly flowing, so synths can't
//          lead the stems by the spin-up gap.
//   slew — ongoing error (time-stretch drift at speed ≠ 1, decoder wander) is
//          smoothed (EMA) and bled off capped at 3ms/tick; never snapped, so
//          the pin stays visually still and note timing can't jitter.
let clockArmed = false;  // waiting for the media clock to move before anchoring
let armSong = 0;         // currentTime snapshot taken when armed
let clockErr = 0;        // EMA of (media clock − estimate), s

function updateClock() {
  if (!window.Tone || !hasAudioTransport()) return;
  const ct = mediaSong();
  if (clockArmed) {
    if (ct !== armSong) {
      S.anchorCtx = ctxNow(); S.anchorSong = ct; clockArmed = false; clockErr = 0;
      // Master just truly started flowing — re-align the followers to it now, so
      // the spin-up delta between the elements can't linger as a steady flam.
      syncFollowerTimes();
    }
    return;
  }
  const err = ct - (S.anchorSong + (ctxNow() - S.anchorCtx) * rate());
  if (Math.abs(err) > 0.3) { clockArmed = true; armSong = ct; return; } // gross jump (media stall): re-lock
  clockErr = clockErr * 0.85 + err * 0.15;
  const step = Math.max(-0.003, Math.min(0.003, clockErr * 0.1));
  S.anchorSong += step; clockErr -= step;
}

function resetSchedule(current = hasAudioTransport() ? mediaSong() : playbackTime()) {
  const keep = handingOver;   // the preroll's notes are already on their way: no repeats, no cut-offs
  handingOver = false;
  if (!keep) { scheduled.clear(); scheduledBeats.clear(); }
  notesFrom = metroFrom = current;
  notesResumeAt = keep ? null : current;
  if (!keep) clearPreview(); // drop any pending drag-preview notes so they don't leak into playback
  if (hasAudioTransport()) {
    clockArmed = true; armSong = mediaSong(); clockErr = 0;
  } else {
    clockArmed = false; S.anchorSong = current; S.anchorCtx = ctxNow(); clockErr = 0;
  }
  if (S.state && !keep) for (const l of S.state.lanes) releaseLaneSynth(l);
}

function metroSynth() {
  if (!window.Tone) return null;
  if (S.metro) return S.metro;
  S.metro = new Tone.MembraneSynth({
    pitchDecay: 0.006, octaves: 1.5,
    envelope: { attack: 0.001, decay: 0.1, sustain: 0, release: 0.02 },
  }).toDestination();
  S.metro.volume.value = -4;
  return S.metro;
}

function scheduleMetro() {
  if (clockArmed) return; // no valid clock to schedule against yet
  // Tight grace: a late click is worse than a missed one — it lands off the grid.
  const [from, planned] = schedWindow(metroFrom, playbackTime(), lookahead(), 0.05);
  const horizon = Math.min(planned, playbackEnd());
  metroFrom = horizon;   // advance even while the metronome is off, so enabling it mid-play can't backfire old beats
  if (!window.Tone || !S.state || !metroOn.checked) return;
  const segs = gridSegments();
  if (!segs[0].bpm) return;
  const synth = metroSynth();
  if (!synth) return;
  // Walk each tempo/meter segment's beats within the schedule window; beats are
  // keyed by rounded time (not a global index, which isn't uniform across
  // segments) so dedupe survives a tempo change. Each segment restarts its bar
  // count at its marker, so the downbeat accents track the local meter.
  for (let si = 0; si < segs.length; si++) {
    const seg = segs[si], beatDur = segBeatSec(seg);
    if (!beatDur) continue;
    const segEnd = si + 1 < segs.length ? segs[si + 1].t : horizon + beatDur;
    const bpb = parseInt(seg.tsNum, 10) || 4;
    for (let b = Math.max(0, Math.ceil((Math.max(from, seg.t) - seg.t) / beatDur - 1e-9)), guard = 0; guard < MAX_METRONOME_BEATS; guard++, b++) {
      const bt = seg.t + b * beatDur;
      if (bt >= horizon || bt >= segEnd - 1e-9) break;
      if (bt < from) continue;
      const key = Math.round(bt * 1000);
      if (scheduledBeats.has(key)) continue;
      scheduledBeats.add(key);
      const accent = b % bpb === 0;
      const when = Math.max(S.anchorCtx + (bt - S.anchorSong) / rate(), ctxNow());
      try { synth.triggerAttackRelease(accent ? "C5" : "G4", "32n", when, accent ? 1 : 0.55); } catch { /* ignore */ }
    }
  }
}

// A sampled voice's heard attack lags its trigger by the leading silence baked
// into its files (mp3 encoder padding + the recording's pre-attack). Measured
// once per voice from the decoded buffers — median first −40dB crossing — and
// scheduleNotes pre-fires by it so the attack lands on the note. Measuring the
// decoded data (not the files) stays correct whatever the browser's decoder
// strips.
function synthOnset(synth) {
  if (synth.onsetSec === undefined) {
    if (!synth.loaded || !synth._buffers) return 0; // buffers still fetching — measure on a later tick
    try {
      const on = [];
      synth._buffers._buffers.forEach((b) => on.push(onsetSec(b.getChannelData(0), b.sampleRate)));
      on.sort((a, b) => a - b);
      synth.onsetSec = on.length ? on[on.length >> 1] : 0;
    } catch { synth.onsetSec = 0; } // Limitation: reads private Tone internals — on breakage, no compensation
  }
  return synth.onsetSec;
}

// Plans are rebuilt after edits, never once per audio tick. Each event is one
// sample attack (a linked legato phrase shares an attack; tremolo has many).
const eventCache = new WeakMap();
function lanePlaybackEvents(lane) {
  const tempo = gridSegments().map((seg) => `${seg.t}:${seg.bpm}`).join(",");
  const hit = eventCache.get(lane);
  if (hit && hit.revision === S.voicingRevision && hit.count === lane.notes.length
      && hit.duration === S.state.duration && hit.tempo === tempo && hit.notes === lane.notes) return hit.events;
  // A grip-only note is shown in a Rocksmith grip, never played.
  const events = playbackEvents(lane.notes.filter((n) => !n.gripOnly), (t) => gridAt(t)?.bpm || 120, S.state.duration);
  eventCache.set(lane, { revision: S.voicingRevision, count: lane.notes.length,
    duration: S.state.duration, tempo, notes: lane.notes, events });
  return events;
}

function scheduleNotes() {
  if (!window.Tone || !S.state || clockArmed) return;
  const now = playbackTime();
  const [from, planned] = schedWindow(notesFrom, now, lookahead());
  const loopEnd = playbackEnd(), horizon = Math.min(planned, loopEnd);
  const resumeAt = notesResumeAt; notesResumeAt = null;
  notesFrom = horizon;   // advance during passage previews too — their notes are meant to be skipped, not queued
  if (S.passagePreviewActive) return; // similar-passage previews audition the stem slice only
  for (const lane of audibleLanes()) {
    const synth = laneSynth(lane);
    if (!synth) continue;
    const onset = synthOnset(synth); // real output-path seconds (samples play at 1×), so not divided by rate
    for (const event of lanePlaybackEvents(lane)) {
      const soundingAtRestart = resumeAt !== null && event.start <= resumeAt && event.start + event.duration > resumeAt;
      if ((event.start >= from || soundingAtRestart) && event.start < horizon && !scheduled.has(event)) {
        // Resume old sustains from the current position. Ordinary attacks retain
        // the existing late-tick grace rather than losing short notes to jitter.
        const start = soundingAtRestart && event.start < resumeAt ? Math.max(now, resumeAt) : event.start;
        const remaining = playbackEventFrom(event, start, loopEnd);
        if (!remaining) continue;
        scheduled.add(event);
        const r = rate();
        const when = Math.max(S.anchorCtx + (remaining.start - S.anchorSong) / r - onset, ctxNow());
        try { playSampleEvent(synth, remaining, when, when + onset, r, concertRatio()); }
        catch { /* unavailable samples */ }
      }
    }
  }
}

export async function ensureTone() {
  if (!window.Tone) return;
  if (!S.toneReady) { try { await Tone.start(); S.toneReady = true; } catch { return; } }
  // Route the backing <audio> through the SAME audio context as the synths, so
  // the track and the synth share one output path/clock — they stay matched
  // without any manual latency compensation. (createMediaElementSource can only
  // be called once per element, hence the guard.)
  if (!S.mediaNode) {
    try {
      const ctx = Tone.getContext().rawContext;
      S.mediaNode = ctx.createMediaElementSource(audio);
      S.mediaNode.connect(ctx.destination);
    } catch { S.mediaNode = "skip"; }
  }
  ensureStemMixer();
}

// ---- stem mixer ----
// The full song (stem 0) is the master: its element (#audio) is the clock and the
// transport everything else reads. Each *separated* stem plays through its own
// slaved <audio> "follower" routed via a GainNode, so several stems can sound at
// once (guitar + bass, no vocals…). Media elements — not buffer sources — so the
// pitch-preserving Speed control keeps working; followers are nudged back onto the
// master's time in tick() to fight decoder drift.
const stemNodes = new Map();      // stem.id -> { el, src, gain }  (master excluded)

let masterChannel;
let masterGain = null;

export const masterStem = () => (S.state && S.state.stems[0]) || null;

export const isMasterStem = (stem) => { const m = masterStem(); return !!m && stem.id === m.id; };

const separatedStems = () => (S.state ? S.state.stems.filter((stem) => !isMasterStem(stem)) : []);

export const masterStemAudible = () => {
  const m = masterStem();
  return !!m && !m.muted;
};

export function resetStemMixer() {
  // Tearing down media elements: any of them may already be detached.
  for (const { el } of stemNodes.values()) { try { el.pause(); el.src = ""; } catch { /* already detached */ } }
  stemNodes.clear();
}

// A stem's audio was replaced/recreated in place (same id, new bytes on disk) —
// point its already-built element at the fresh (cache-busted) URL instead of
// waiting for ensureStemMixer, which skips ids it already has a node for.
export function refreshStemAudio(stem, url) {
  stem.audioUrl = url;
  if (isMasterStem(stem)) {
    const wasPlaying = !audio.paused;
    audio.pause(); audio.src = url; audio.load();
    if (wasPlaying) audio.play().catch(() => {});
  } else {
    const node = stemNodes.get(stem.id);
    if (node) { node.el.pause(); node.el.src = url; node.el.load(); }
  }
}

export function ensureStemMixer() {
  if (!S.toneReady || !S.state || !S.mediaNode || S.mediaNode === "skip") return;
  const ctx = Tone.getContext().rawContext;
  // Re-route the master through a gain we control (ensureTone wired it straight to
  // the destination — splice mediaNode -> masterGain -> destination once).
  if (!masterGain) {
    try {
      S.mediaNode.disconnect();
      masterGain = ctx.createGain();
      masterChannel = channelRoute(ctx, S.mediaNode, masterGain);
      masterChannel("stereo"); masterGain.connect(ctx.destination);
    } catch { /* leave master on its direct connection */ }
  }
  for (const stem of S.state.stems) {
    if (isMasterStem(stem) || stemNodes.has(stem.id)) continue;
    const el = new Audio();
    el.src = stem.audioUrl; el.preload = "auto"; el.playbackRate = audio.playbackRate;
    el.preservesPitch = true; if ("webkitPreservesPitch" in el) el.webkitPreservesPitch = true;
    let src = null, gain = null, selectChannel = null;
    try {
      src = ctx.createMediaElementSource(el);
      gain = ctx.createGain();
      selectChannel = channelRoute(ctx, src, gain);
      selectChannel(stem.channel); gain.connect(ctx.destination);
    } catch { /* fall back to element.muted below */ }
    stemNodes.set(stem.id, { el, src, gain, selectChannel });
  }
  applyStemGains();
}

// Full song is the default audible source. When it is muted, separated stems
// solo restricts the audible group, but mute always silences its own stem.
function stemAudible(stem) {
  if (focus) return focus.stems.includes(stem.id) && !stem.muted;
  if (isMasterStem(stem)) return !stem.muted;
  if (masterStemAudible()) return false;
  const soloed = separatedStems().some((s) => s.solo);
  return !stem.muted && (!soloed || !!stem.solo);
}

// Stems default to full volume; normLayerVolume clamps and defaults the same way.
// Every stem plays through the audio bus.
const stemVolume = (stem) => normLayerVolume(stem.volume) * busLevel("audio");

export function applyStemGains() {
  if (!S.state) return;
  for (const stem of S.state.stems) {
    const on = stemAudible(stem);
    if (isMasterStem(stem)) masterChannel?.(stem.channel);
    else stemNodes.get(stem.id)?.selectChannel?.(stem.channel);
    if (isMasterStem(stem)) {
      if (masterGain) {
        audio.muted = false;
        masterGain.gain.value = on ? stemVolume(stem) : 0;
      } else {
        audio.muted = !on;
        audio.volume = stemVolume(stem);
      }
    } else {
      const node = stemNodes.get(stem.id);
      if (!node) continue;
      if (node.gain) {
        node.el.muted = false;
        node.gain.gain.value = on ? stemVolume(stem) : 0;
      } else {
        node.el.muted = !on;
        node.el.volume = stemVolume(stem);
      }
    }
  }
}

// A follower's own file time for the song's current position: each layer has its own
// offset (audio-offset.js). Before its file starts it waits, paused at 0.
const followerSongTime = () => (preroll ? prerollTime() : (waitCursor != null ? waitCursor : mediaSong()));
const followerTime = (id) => fileTimeOf(followerSongTime(), S.state?.stems.find((stem) => stem.id === id));
function placeFollower(f, id, play) {
  const t = followerTime(id);
  f.waiting = t < 0;
  f.el.currentTime = Math.max(0, t);
  if (f.waiting) { if (!f.el.paused) f.el.pause(); }
  else if (play) f.el.play().catch(() => {});
}

function startFollowers() {
  for (const [id, f] of stemNodes) {
    // .catch too: try/catch misses the async rejection when a pause interrupts play().
    // Follower resync is best-effort per element: seeking a stem that has not
    // loaded yet throws, and it will be resynced on the next tick anyway.
    try { f.err = 0; f.trim = 0; f.el.playbackRate = audio.playbackRate; placeFollower(f, id, true); } catch { /* not ready; next tick retries */ }
  }
}

function pauseFollowers() { for (const { el } of stemNodes.values()) { try { el.pause(); } catch { /* not ready */ } } }

function syncFollowerTimes() { for (const [id, f] of stemNodes) { try { f.err = 0; placeFollower(f, id, transportPlaying()); } catch { /* not ready */ } } }

function syncFollowerRate() { for (const f of stemNodes.values()) { try { f.trim = 0; f.el.playbackRate = audio.playbackRate; } catch { /* not ready */ } } }

// Keep the follower stems locked to the master. The raw error is smoothed first;
// real drift then engages a small fixed vari-speed trim (see followerTrim) that
// reels the stem in and disengages near zero — playbackRate is only written when
// the trim state changes, never per frame.
// The old scheme let stems sit up to 80ms apart (an audible flam), then hard-seeked:
// a glitch that landed late by its own seek latency — the "slightly off… now it's
// fine again" feel. A hard seek remains only for gross drift.
function resyncFollowers() {
  if (!preroll && (audio.paused || clockArmed)) return; // master still spinning up — nothing meaningful to compare
  const r = audio.playbackRate;
  for (const [id, f] of stemNodes) {
    try {
      const mt = followerTime(id);
      if (f.waiting) { if (mt >= 0) placeFollower(f, id, true); continue; }   // its file starts now
      if (mt < 0) { placeFollower(f, id, false); continue; }
      const raw = f.el.currentTime - mt;   // >0: follower runs ahead of the master
      f.err = (f.err || 0) * 0.8 + raw * 0.2;
      if (Math.abs(f.err) > 0.25) { f.el.currentTime = Math.max(0, mt); f.el.playbackRate = r; f.err = 0; f.trim = 0; continue; }
      const trim = followerTrim(f.err, f.trim || 0);
      if (trim !== f.trim) { f.trim = trim; f.el.playbackRate = r * (1 + trim); }
    } catch { /* element not ready; the next resync corrects it */ }
  }
}

export function togglePlay() {
  if (!S.state) return;
  cancelPassagePreview();
  // .catch: a pause landing before play() resolves rejects the promise (harmless).
  if (transportPlaying()) pauseTransport(); else playTransport().catch(() => {});
}

// Slow-down / speed-up, preserving pitch (so the key doesn't change by ear).
export function applyPreservePitch() {
  audio.preservesPitch = true;
  if ("webkitPreservesPitch" in audio) audio.webkitPreservesPitch = true;
}

// Smooth, ear-aligned playback position. While playing through the audio
// context we use its high-resolution clock (audio.currentTime only updates in
// coarse steps -> choppy) and subtract the output latency so the line sits
// where the sound actually is, not where the decoder is. Paused/scrubbing
// falls back to the element's reported time.
export function playbackTime() {
  const time = transportTime(), held = shownTime == null && transportPlaying() ? playbackZone() : null;
  return held ? clamp(time, held.t0, held.t1) : time;
}
function transportTime() {
  if (shownTime != null) return shownTime;
  if (preroll) return prerollTime();
  if (waitCursor != null) return waitCursor;
  if (S.state && !hasAudioTransport()) {
    const elapsed = S.scorePlaying ? (performance.now() / 1000 - (S.scoreAnchorClock || 0)) * rate() : 0;
    const base = (S.scorePlaying ? S.scoreAnchorSong : S.scoreTime) || 0;
    return clamp(base + elapsed, 0, Number(S.state.duration) || 0);
  }
  if (S.state && !audio.paused && !clockArmed && S.toneReady && S.mediaNode && S.mediaNode !== "skip") {
    const raw = Tone.getContext().rawContext;
    const lat = raw.outputLatency || raw.baseLatency || 0;
    const r = rate();
    const heard = S.anchorSong + (ctxNow() - S.anchorCtx - lat) * r;
    return Math.max(0, Math.min(S.state.duration, heard));
  }
  return audio ? mediaSong() : 0;
}

// One transport seek path for the spectrogram, overview, hidden range control,
// and alphaTab. Updating the readout and scheduler here prevents a view-specific
// cursor from moving while the actual playback clock remains somewhere else.
export function seekPlayback(t) {
  const held = transportPlaying() ? playbackZone() : null;
  if (held) t = clamp(Number.isFinite(t) ? t : held.t0, held.t0, held.t1);
  regionLoop.reset();
  if (viewportFollowing("playback")) stopViewportMotion();
  const lower = -(S.leadView || 0), start = audioStart();   // the shown silence, before the song; where the audio starts
  const fallback = Number.isFinite(t) ? Math.max(lower, t) : 0;
  const limit = S.state?.duration || (Number.isFinite(audio.duration) ? audio.duration : fallback);
  const next = clamp(fallback, lower, Math.max(0, limit));
  const playing = transportPlaying(), crossing = !!preroll;
  if (next < start) {
    // Into the silence: the audio waits where it starts; playing, the playhead crosses to it.
    stopPreroll();
    if (hasAudioTransport()) { if (!audio.paused) audio.pause(); try { audio.currentTime = fileTimeOf(start, masterStem()); } catch { /* not ready */ } }
    else if (S.scorePlaying) { S.scoreTime = 0; S.scorePlaying = false; scorePauseCleanup(); }
    else S.scoreTime = 0;
    if (playing) startPreroll(next); else { waitCursor = next; pauseFollowers(); syncFollowerTimes(); }
    timeEl.textContent = `${fmtTime(next)} / ${fmtTime(S.state?.duration || audio.duration || 0)}`;
    window.dispatchEvent(new CustomEvent("cw-transport", { detail: "seek" }));
    draw(); return next;
  }
  // Out of the silence while crossing it: the song plays on from there.
  stopPreroll(); waitCursor = null;
  if (crossing) queueMicrotask(() => playTransport().catch(() => {}));
  // Prime the new range before the scheduler runs. Even a very short loop must
  // cap its first lookahead window immediately after a seek / loop restart.
  if (!S.passagePreviewActive && !["region", "regionEdge"].includes(S.drag?.mode))
    regionLoop.update(next, loopRange());
  if (!hasAudioTransport()) {
    S.scoreTime = next; S.scoreAnchorSong = next; S.scoreAnchorClock = performance.now() / 1000;
    if (S.state?.duration) seek.value = Math.round((next / S.state.duration) * 1000);
    timeEl.textContent = `${fmtTime(next)} / ${fmtTime(S.state?.duration || 0)}`;
    if (S.scorePlaying) resetSchedule(next);
    window.dispatchEvent(new CustomEvent("cw-transport", { detail: "seek" }));
    draw(); return next;
  }
  try { audio.currentTime = fileTimeOf(next, masterStem()); } catch { return mediaSong() || 0; }
  syncFollowerTimes();
  const end = S.state?.duration || audio.duration;
  if (end) seek.value = Math.round((next / end) * 1000);
  timeEl.textContent = `${fmtTime(next)} / ${fmtTime(end || 0)}`;
  if (!audio.paused) resetSchedule();
  window.dispatchEvent(new CustomEvent("cw-transport", { detail: "seek" }));
  draw();
  return next;
}

// Keep the playhead at its song time after undo/redo restores earlier stem offsets.
export function realignAudio(prevMasterOffset) {
  if (!hasAudioTransport()) return;
  const at = (preroll || waitCursor != null) ? playbackTime() : audio.currentTime + prevMasterOffset;
  seekPlayback(at);
}

// View switches center explicitly; continuous following eases toward its left
// margin and keeps retargeting as the transport moves, even during the catch-up.
export function revealPlaybackPosition({ center = false, redraw = true } = {}) {
  if (scrollingSuspended && transportPlaying() && !center) {
    const head = xOf(playbackTime());
    const inFrame = scroll.clientWidth > 0 && head >= scroll.scrollLeft && head <= scroll.scrollLeft + scroll.clientWidth;
    if (!inFrame || viewportMoving() || S.mmSeeking || S.mmDragging) {
      scrollingResumeSince = null;
      return;
    }
    const now = performance.now();
    if (scrollingResumeSince === null) scrollingResumeSince = now;
    if (now - scrollingResumeSince < 2000) return;
    scrollingSuspended = false;
    scrollingResumeSince = null;
  }
  const mode = $("playbackScrollMode")?.value || "page";
  if (viewportFollowing("playback") && (center || mode !== "follow")) stopViewportMotion();
  if ((viewportMoving() && !viewportFollowing("playback")) || S.mmSeeking || S.mmDragging) return;
  if (!S.state || !scroll.clientWidth) return;
  const target = playheadScrollLeft(
    playbackTime() + S.leadView, S.pxPerSec, scroll.clientWidth, scroll.scrollWidth,
    scroll.scrollLeft, center, mode,
  );
  if (mode === "follow" && !center) followViewportTo(target, scroll.scrollTop, "playback");
  else scroll.scrollLeft = target;
  if (redraw) draw();
}

// The audio-critical pass: clock servo, note + metronome scheduling, follower
// resync. It must NOT ride rAF — hidden tabs freeze rAF outright and heavy
// paints (zooming) starve it, which silenced/desynced the synth notes while the
// stems (fire-and-forget media elements) played on. A worker's setInterval is
// exempt from both, so this runs a steady ~20Hz whatever the page is doing.
function schedulerTick() {
  if (!S.state || !transportPlaying()) return;
  if (preroll) { scheduleNotes(); scheduleMetro(); resyncFollowers(); return; }   // the preroll's own clock: no master audio to follow yet
  updateClock();
  updateRegionLoop();
  if (!transportPlaying()) return;
  scheduleNotes();
  scheduleMetro();
  resyncFollowers();
}

let schedWorker = null; // module-level ref: an unreferenced Worker may be GC'd (= terminated)
let schedTimer = 0;     // ...and the fallback timer's id, for the same reason: without
                        // a handle it can never be cleared, and a second startScheduler()
                        // would leave two tickers running for the life of the page.

function startScheduler() {
  stopScheduler();
  try {
    schedWorker = new Worker(URL.createObjectURL(new Blob(["setInterval(()=>postMessage(0),50)"], { type: "text/javascript" })));
    schedWorker.onmessage = schedulerTick;
  } catch {
    // Limitation: blob workers blocked (CSP) → main-thread timer. Hidden tabs then
    // tick at ~1Hz, which the 1.5s hidden lookahead still covers.
    schedTimer = setInterval(schedulerTick, 50);
  }
}

function stopScheduler() {
  if (schedWorker) { schedWorker.terminate(); schedWorker = null; }
  if (schedTimer) { clearInterval(schedTimer); schedTimer = 0; }
}

// The render loop: playhead readout, seek slider, canvas, follow-scroll. Purely
// visual, so rAF throttling/freezing is fine here.
function tick() {
  if (!S.state) return;
  if (transportPlaying()) updateRegionLoop();
  const ct = playbackTime();
  const duration = Number(S.state.duration) || Number(audio.duration) || 0;
  timeEl.textContent = `${fmtTime(ct)} / ${fmtTime(duration)}`;
  // :active = the thumb is being dragged — don't yank it back between input events.
  if (duration && !seek.matches(":active")) seek.value = Math.round((ct / duration) * 1000);
  // The hidden spectrogram has a zero-width viewport. Drawing/layouting it while
  // tablature is active used to shrink and clear its backing canvas, producing a
  // black frame when switching back.
  if (!editorEl.hidden) {
    // Only while playing: the frame after a pause must not pull a view you scrolled away to back to the playhead.
    if (transportPlaying()) revealPlaybackPosition({ redraw: false });
    drawNow({ playhead: true });
  }
  if (!hasAudioTransport() && S.scorePlaying && ct >= duration) pauseTransport();
  else if (transportPlaying()) requestAnimationFrame(tick);
}

const PLAY_ICON = icon('play'), PAUSE_ICON = icon('pause');

export function init_playback() {
  const syncPlayHint = () => { playBtn.title = shortcutTitle(transportPlaying() ? 'Pause' : 'Play', 'playPause'); };
  window.addEventListener('cw-keymap-changed', syncPlayHint);
  syncPlayHint();
  startScheduler();
  audio.addEventListener("ended", () => {
    if (playbackZone()) { pauseTransport(); seekPlayback(playbackZone().t1); return; }
    if (S.passagePreviewActive) return;
    const next = regionLoop.update(mediaSong(), loopRange());
    if (next !== null) { seekPlayback(next); audio.play().catch(() => {}); }
  });
  playBtn.addEventListener("click", async () => { await ensureTone(); togglePlay(); });
  $("loopToggle").addEventListener("click", () => {
    S.loopOff = !S.loopOff;
    $("loopToggle").setAttribute("aria-pressed", String(!S.loopOff));
    regionLoop.reset();
  });
  audio.addEventListener("play", () => {
    clockArmed = true; armSong = mediaSong();
    regionLoop.reset(); updateRegionLoop();
    if (!transportPlaying()) return;
    scrollingSuspended = false; playBtn.innerHTML = PAUSE_ICON; syncPlayHint();
    setSynthsMuted(false); ensureStemMixer(); startFollowers(); resetSchedule();
    window.dispatchEvent(new CustomEvent("cw-transport", { detail: "play" }));
    tick();
  });
  audio.addEventListener("pause", () => {
    // play() unpauses before its "play" event re-arms the clock; until then the
    // playhead must read the media time, not the anchor of the last playback.
    clockArmed = true; armSong = mediaSong();
    cancelPassagePreview();
    clearPreview();
    if (preroll) return;  // paused for a seek into the silence: the playhead plays on there
    pauseFollowers();
    if (S.state) for (const l of S.state.lanes) releaseLaneSynth(l);
    setSynthsMuted(true); // silence notes already scheduled in the LOOKAHEAD window (releaseAll can't recall them)
    playBtn.innerHTML = PLAY_ICON; syncPlayHint();
    window.dispatchEvent(new CustomEvent("cw-transport", { detail: "pause" }));
    draw();
  });
  audio.addEventListener("seeked", () => {
    syncFollowerTimes();
    if (!audio.paused) resetSchedule();
    timeEl.textContent = `${fmtTime(playbackTime())} / ${fmtTime(S.state?.duration || audio.duration)}`;   // paused seeks update the readout too
    draw();
  });
  audio.addEventListener("loadedmetadata", () => {
    const start = fileTimeOf(0, masterStem());
    if (start > 0 && audio.currentTime < 1e-3 && audio.paused) {
      try { audio.currentTime = start; } catch { /* not ready */ }
    }
    timeEl.textContent = `${fmtTime(playbackTime())} / ${fmtTime(S.state?.duration || audio.duration)}`;
  });
  seek.addEventListener("input", () => {
    const duration = Number(S.state?.duration) || Number(audio.duration) || 0;
    if (duration) seekPlayback((seek.value / 1000) * duration);
  });
  speedSel.addEventListener("change", () => {
    const scoreTime = !hasAudioTransport() ? playbackTime() : 0;
    audio.playbackRate = parseFloat(speedSel.value) || 1;
    applyPreservePitch();
    syncFollowerRate();
    if (!hasAudioTransport()) seekPlayback(scoreTime);
    if (preroll) startPreroll(prerollTime());
    else if (transportPlaying()) resetSchedule(); // re-anchor + reschedule synth/metro at the new rate
  });
  applyPreservePitch();
}
