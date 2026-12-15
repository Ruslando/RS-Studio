import { LEAD_IN_SECONDS } from "./rocksmith-preferences.js";
import { recheckWwise, wwiseLink, wwiseStatus } from "./wwise.js";
import { renderCoverPreview } from "./cover-preview.js";
import { rowsFor } from './rocksmith-check.js';
import { renderExportFolder } from "./folders.js";
import { exportIssueIgnores, ignoredCategories, setLaneKindsIgnored } from './issue-state.js';
import { issueTone } from "./issue-tone.js";
// Rocksmith CDLC export UI: the arrangement picker, the metadata form and the
// POST that builds the .psarc. The File-menu entry is wired in ui.js with the
// other exports.

import { $ } from "./dom.js";
import { editLanes } from "./lanes.js";
import { RS_KIND_OPTIONS, defaultRsKind, isTablatureLane, laneScrollSpeed, rsKindFits } from "./layer-role.js";
import { nameExportChords } from "./chord-names.js";
import { applyCoverChange, clearProjectCover, coverStatus, exportSongName, hasCoverInTransfer, isTextInputTarget, latinFields, metadataFromState, metadataPayload, normalizeMetadata, uploadDroppedProjectCover, uploadProjectCover } from "./metadata.js";
import { timeField } from "./time-field.js";
import { icon } from "./icons.js";
import { chooseExportFile, toast } from "./notify.js";
import { jobRequest } from "./operation-progress.js";
import { S } from "./store.js";
import { markerArtifacts } from "./marker-artifacts.js";
import { adjacentMarkerTime } from "./marker-navigation-core.js";
import { createOverview } from "./overview.js";
import { matchKey } from "./keymap.js";
import { togglePlay, transportPlaying } from "./playback.js";
import { rememberPref } from "./util.js";
import { rocksmithIssueKinds } from "./rocksmith-check.js";
import { laneTuning, tuningLabel } from "./lane-tuning.js";
import { buildSpecForLanesAsync } from "./tablature.js";
import { audioEnd, fileTimeOf, masterOf, songTimeOf, stemOffset } from "./audio-offset.js";

const rsLatin = latinFields({ title: "rsTitle", artist: "rsArtist", album: "rsAlbum" });

// From 1, one decimal place at most (the server checks again).
const rsVersion = () => Math.max(1, Math.round(Number($("rsVersion").value) * 10) / 10 || 1);

export function rsMetaFromForm() {
  const meta = normalizeMetadata(S.state.metadata || {});
  meta.title = ($("rsTitle").value || "").trim();
  meta.artist = ($("rsArtist").value || "").trim();
  meta.album = ($("rsAlbum").value || "").trim();
  meta.year = ($("rsYear").value || "").trim();
  rsLatin.read(meta);
  meta.rocksmith = { ...meta.rocksmith, ...rsSongSettings() };
  return meta;
}

// Save shows only while the project details here differ from the saved ones.
const detailsKey = (m, author) => JSON.stringify([m.title, m.artist, m.album, m.year, m.titleLatin, m.artistLatin, m.albumLatin,
  m.rocksmith?.version || 1, m.rocksmith?.japaneseTitle || "", m.rocksmith?.japaneseArtist || "", author]);
const savedAuthor = () => { try { return localStorage.getItem(LS_AUTHOR) || ""; } catch { return ""; } };

export function syncRsSave() {
  const saved = S.state?.savedMetadata;
  $("rsSave").hidden = !saved || S.state.job === "tutorial"
    || detailsKey(rsMetaFromForm(), $("rsAuthor").value.trim()) === detailsKey(normalizeMetadata(saved), savedAuthor());
}

// The version and Japanese names, from the controls Project details shares.
export function rsSongSettings() {
  // Off: no Japanese names in the package, and none kept.
  const japanese = $("rsJapanese").checked;
  return { version: rsVersion(),
    japaneseTitle: japanese ? $("rsJapaneseTitle").value.trim() : "",
    japaneseArtist: japanese ? $("rsJapaneseArtist").value.trim() : "" };
}

export function fillRsSongSettings(meta) {
  $("rsVersion").value = String(meta.rocksmith?.version || 1);   // this song's, not the last window's
  $("rsJapaneseTitle").value = meta.rocksmith?.japaneseTitle || "";
  $("rsJapaneseArtist").value = meta.rocksmith?.japaneseArtist || "";
  $("rsJapanese").checked = !!($("rsJapaneseTitle").value || $("rsJapaneseArtist").value);
  syncRsJapanese();
}

function syncRsJapanese() { $("rsJapaneseFields").hidden = !$("rsJapanese").checked; }

// Failure is a dot, not red text (rule 8), so this is a class rather than an
// inline colour — and the colour it used to set, --danger, has never been a
// token in this system, so the line was rendering at its ordinary --label
// either way.
export function setRsStatus(msg, error = false) {
  const el = $("rsExportStatus");
  el.textContent = msg || "";
  el.hidden = !msg;
  el.classList.toggle("error", !!msg && error);
}

function renderRsCover(meta) {
  renderCoverPreview(meta, {
    thumb: $("rsCoverThumb"), title: $("rsCoverTitle"),
    sub: $("rsCoverSub"), clear: $("rsCoverClear"),
  });
}

// Rule 24: a warning is a triangle with its sentence in the tooltip, on a
// wrapping span — `title` on an <svg> is inert without a <title> child, and an
// aria-hidden svg would leave the mark with no accessible name either.
const OFF_REASON = "Tablature is off for this layer.";
const WARN_ICON = icon("warning", 14);
const CHECK_ICON = icon("check", 13);

// Lanes shown in the currently-open export dialog, indexed by rs-arr-row
// dataset.track. Includes layers with tablature off (shown but unchecked) so
// the user can see and override that per-layer setting instead of the lane
// silently disappearing from the picker.
let rsModalLanes = [];

// A card per layer: the head says what goes out (name, notes,
// tuning, capo) and takes the one choice made here, the arrangement; the body
// lists that layer's issues once it is ticked (renderRsIssues).
function renderRsArrangements(lanes) {
  const wrap = $("rsArrangements");
  // Every layer's own arrangement is spoken for before a layer without one is given a free one.
  const used = new Set(lanes.map((lane) => lane.rocksmithArrangement));
  wrap.innerHTML = "";
  lanes.forEach((lane, i) => {
    const notes = lane.notes || [];
    const track = { name: lane.name, notes, tuning: laneTuning(lane), arrangement: lane.rocksmithArrangement };
    const enabled = isTablatureLane(lane);
    const row = document.createElement("div");
    row.className = "rs-arr-row";
    row.dataset.track = String(i);
    const kind = defaultRsKind(track, used);
    // Only arrangements the layer's neck can play. Its tuning and capo are the
    // layer's own; changing them here could move notes, so this only names them.
    const fits = RS_KIND_OPTIONS.filter(([value]) => rsKindFits(value, track.tuning));
    row.innerHTML = `
      <div class="rs-arr-head">
        <input type="checkbox" class="rs-arr-on" ${enabled && notes.length ? "checked" : ""}>
        <span class="lane-dot" aria-hidden="true"></span>
        <div class="rs-arr-text">
          <span class="rs-arr-name"></span>
          <span class="rs-arr-meta"><span class="rs-arr-notes"></span> · <span class="rs-arr-setup"></span></span>
        </div>
        ${enabled ? "" : `<span class="rs-arr-warn" role="img" title="${OFF_REASON}" aria-label="${OFF_REASON}">${WARN_ICON}</span>`}
        <div class="rs-arr-status">
          <span class="rs-arr-tally"></span>
        </div>
        <select class="rs-arr-kind">
          ${(fits.length ? fits : RS_KIND_OPTIONS).map(([value, label]) => `<option value="${value}" ${value === kind ? "selected" : ""}>${label}</option>`).join("")}
        </select>
      </div>
      <div class="rs-arr-issues" hidden>
        <div class="rs-issues-head"><span>Issues</span><label class="chk" hidden><input type="checkbox" class="rs-issue-all"> Ignore all</label></div>
        <div class="rs-issue-list rs-issue-grid"></div>
      </div>
    `;
    const trackName = track.name || `Layer ${i + 1}`;
    row.querySelector(".lane-dot").style.background = lane.color || "";
    row.querySelector(".rs-arr-on").setAttribute("aria-label", `Export ${trackName}`);
    row.querySelector(".rs-arr-kind").setAttribute("aria-label", `Arrangement for ${trackName}`);
    row.querySelector(".rs-arr-name").textContent = trackName;
    // Written the way the layer list writes it ("12 notes", "Eb Standard · Capo 2").
    row.querySelector(".rs-arr-notes").textContent = `${notes.length.toLocaleString()} note${notes.length === 1 ? "" : "s"}`;
    const setup = row.querySelector(".rs-arr-setup");
    setup.textContent = [tuningLabel(lane), Number(lane.capo) > 0 ? `Capo ${lane.capo}` : "No capo"].join(" · ");
    setup.title = "Change this in the layer settings";
    wrap.append(row);
  });
}

// ---- Preview clip ----
// A start in the song's audio and a length, like DLC Builder's preview (28 s,
// 2.5 s fade-in, 3 s fade-out). The server clamps the same way.
//
// The strip is the editor's overview (overview.js) with the clip as its window
// and a playhead of its own: click, drag or type a time to move it, Play from
// there (Space too, while this window is open). Dragging the clip moves it.
const PREVIEW_DEFAULT = 28, PREVIEW_MIN = 5, PREVIEW_MAX = 30, FADE_IN = 2.5, FADE_OUT = 3;
const PREVIEW_MAP_H = 64;
let clip = { start: 0, length: PREVIEW_DEFAULT }, songLength = 0, playT = 0;
let previewAudio = null, previewFrame = 0, previewImage = null, previewOverview = null;

const mixStem = () => S.state?.stems?.find((s) => s.id === "mix") || S.state?.stems?.[0] || null;
const previewEnd = () => Math.min(songLength, clip.start + clip.length);
const previewPlaying = () => !!previewAudio && !previewAudio.paused;
// The section holding the clip, in whichever window has it now.
const previewBox = () => $("rsPreviewOverview").closest(".section, .project-section");
const inClip = (t) => t >= clip.start && t <= previewEnd();

// The playhead goes back to the clip's start with every change; playing, the
// clip plays again from there. `live` (while dragging) only moves the playhead.
function setClip(start, length = clip.length, live = false, remember = true) {
  length = Math.min(PREVIEW_MAX, Math.max(PREVIEW_MIN, Math.round(length * 10) / 10));
  start = Math.max(0, Math.min(Math.max(0, songLength - length), start));
  clip = { start: Math.round(start * 10) / 10, length };
  $("rsPreviewStart").value = String(clip.start);
  $("rsPreviewLength").value = String(clip.length);
  if (remember) rememberClip();
  if (live) setPlayhead(clip.start);
  else seekPreview(clip.start);
}

// The clip is the song's, saved with the project as soon as it is chosen, not
// only on export. Debounced: a drag sets it every frame.
let rememberTimer = 0;
function rememberClip() {
  const job = S.state?.job;
  if (!job || job === "tutorial") return;
  const rs = (S.state.metadata ||= {}).rocksmith ||= {};
  if (rs.previewStart === clip.start && rs.previewLength === clip.length) return;
  Object.assign(rs, { previewStart: clip.start, previewLength: clip.length });
  clearTimeout(rememberTimer);
  rememberTimer = setTimeout(() => fetch(`/api/projects/${job}`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ metadata: metadataPayload(S.state.metadata) }),
  }).catch(() => {}), 400);   // ponytail: a failed save is retried by the next change or the export
}

function setPlayhead(t) {
  playT = Math.max(0, Math.min(songLength, t));
  previewOverview?.draw();
  // As the editor's buttons (renderMarkerArtifacts): off with no marker that way.
  const markers = previewMarkers();
  $("rsPreviewPrev").disabled = adjacentMarkerTime(markers, playT, -1, songLength) === null;
  $("rsPreviewNext").disabled = adjacentMarkerTime(markers, playT, 1, songLength) === null;
}

// Song sections, phrases, tone switches and tempo flags: places a preview tends
// to start well. Hand anchors are left out; they mark the hand, not the music.
const previewMarkers = () => markerArtifacts().filter((m) => m.kind !== "anchor" && m.t < songLength);

// DLC Builder's default: the first chorus, else the middle of the song.
function defaultStart() {
  const chorus = (S.state.sectionMarkers || []).find((m) => String(m.sectionType || "").startsWith("chorus"));
  return chorus ? Number(chorus.t) : songLength / 2 - PREVIEW_DEFAULT / 2;
}

export function stopPreview() {
  cancelAnimationFrame(previewFrame);
  if (previewAudio) previewAudio.pause();
  $("rsPreviewPlay").setAttribute("aria-pressed", "false");
}

// From the playhead. Started inside the clip, it plays the clip as Rocksmith
// will, fades included, and returns to the clip's start; outside, it plays on.
function playPreview() {
  if (previewPlaying()) { stopPreview(); return; }
  const stem = mixStem();
  if (!stem?.audioUrl) return;
  if (!previewAudio || previewAudio.dataset.src !== stem.audioUrl) {
    previewAudio = new Audio(stem.audioUrl);
    previewAudio.dataset.src = stem.audioUrl;
  }
  playsClip = startsClip(playT);
  previewAudio.currentTime = Math.max(0, fileTimeOf(playT, masterOf(S.state)));
  previewAudio.volume = previewGain(playT);
  previewAudio.play().catch(stopPreview);
  $("rsPreviewPlay").setAttribute("aria-pressed", "true");
  const tick = () => {
    const t = songTimeOf(previewAudio.currentTime, masterOf(S.state));
    if (previewAudio.paused || previewAudio.ended) { stopPreview(); return; }
    if (playsClip && t >= previewEnd()) { stopPreview(); setPlayhead(clip.start); return; }
    previewAudio.volume = previewGain(t);
    setPlayhead(t);
    previewFrame = requestAnimationFrame(tick);
  };
  previewFrame = requestAnimationFrame(tick);
}

// Started inside the clip, playback is the clip with its fades; outside, the song.
let playsClip = false;
const startsClip = (t) => t >= clip.start && t < previewEnd() - 0.05;
function previewGain(t) {
  if (!playsClip) return 1;
  const start = clip.start, end = previewEnd(), len = end - start;
  const short = len < FADE_IN + FADE_OUT, fadeIn = short ? len / 2 : FADE_IN, fadeOut = short ? len / 2 : FADE_OUT;
  return Math.max(0, Math.min(1, (t - start) / fadeIn, (end - t) / fadeOut));
}

// Like the editor's seekPlayback: while playing, the audio moves with the
// playhead and keeps playing from there, scrubbing included.
function seekPreview(t) {
  setPlayhead(t);
  if (!previewPlaying()) return;
  playsClip = startsClip(playT);
  previewAudio.currentTime = Math.max(0, fileTimeOf(playT, masterOf(S.state)));
  previewAudio.volume = previewGain(playT);
}

// The editor's marker jump (marker-artifacts.js navigateMarker): from the
// playhead to the next marker, and the clip starts there. The playhead stays on
// the marker itself, so the next jump goes on from it even where the clip had
// to be rounded or pulled back from the song's end.
function jumpPreview(direction) {
  const t = adjacentMarkerTime(previewMarkers(), playT, direction, songLength);
  if (t === null) return;
  setClip(t, clip.length, true);
  seekPreview(t);
}

export function renderPreviewClip() {
  const stem = mixStem();
  // In song time: audio moved earlier ends earlier (audio-offset.js).
  songLength = stem ? audioEnd(stem, S.state) : Number(S.state?.duration) || 0;
  // A score without audio has no clip to choose; the export refuses it anyway.
  previewBox().hidden = !stem || songLength < PREVIEW_MIN;
  if (!stem || songLength < PREVIEW_MIN) return;
  if (transportPlaying()) togglePlay();     // one song playing at a time
  previewImage = null;
  if (stem.spec?.url) {
    previewImage = new Image();
    previewImage.onload = () => previewOverview.draw();
    previewImage.src = stem.spec.url;
  }
  const saved = S.state.metadata?.rocksmith || {};
  setClip(Number.isFinite(saved.previewStart) ? saved.previewStart : defaultStart(),
    Number.isFinite(saved.previewLength) ? saved.previewLength : PREVIEW_DEFAULT, false, false);
}

function initPreviewClip() {
  previewOverview = createOverview({
    ruler: $("rsPreviewRuler"), map: $("rsPreviewMap"), keys: true,
    time: { root: $("rsPreviewTime"), button: $("rsPreviewTimeLabel"), input: $("rsPreviewTimeInput") },
    getTime: () => playT, getDuration: () => songLength, getImage: () => previewImage, getStem: mixStem,
    seek: (t, phase) => { if (phase !== "end") seekPreview(t); },
    frame: () => ({ t0: clip.start, t1: previewEnd(), y0: 0, y1: 1 }),
    bodyCursor: (t) => (inClip(t) ? "grab" : "pointer"),
    // Pressed on the clip, a drag moves it and a click seeks; elsewhere it scrubs.
    bodyDown: (t0) => {
      if (!inClip(t0)) return null;
      const base = clip.start;
      let resume = false;
      return {
        move: (t, moved) => {
          if (!moved) return;
          if (previewPlaying()) { resume = true; stopPreview(); }
          setClip(base + t - t0, clip.length, true);
        },
        up: (t, moved) => {
          if (!moved) seekPreview(t0);
          else if (resume) playPreview();
        },
      };
    },
  });
  // The dialog is hidden until opened, so the canvases are sized once it shows.
  new ResizeObserver(() => { previewOverview.fit(PREVIEW_MAP_H); previewOverview.draw(); }).observe($("rsPreviewOverview"));
  window.addEventListener("cw-intensity-status", () => previewOverview.draw());
  timeField($("rsPreviewStart"), { decimals: 1, playhead: () => playT });
  $("rsPreviewStart").addEventListener("input", () => setClip(Number($("rsPreviewStart").value) || 0, clip.length, true));
  $("rsPreviewStart").addEventListener("change", () => setClip(Number($("rsPreviewStart").value) || 0));
  $("rsPreviewLength").addEventListener("change", () => setClip(clip.start, Number($("rsPreviewLength").value) || PREVIEW_DEFAULT));
  // The editor's buttons give the focus up after a jump, so Space plays rather
  // than jumping again; here it goes back to the window, whose Space plays.
  for (const [id, direction] of [["rsPreviewPrev", -1], ["rsPreviewNext", 1]]) {
    $(id).addEventListener("click", () => {
      jumpPreview(direction);
      $(id).closest("#rocksmithExportModal, #settingsModal").focus({ preventScroll: true });
    });
  }
  $("rsPreviewPlay").addEventListener("click", playPreview);
  // The window's own Space: the preview, not the song behind it. A focused
  // button keeps Space as its click, and a text field keeps it as a character.
  for (const id of ["rocksmithExportModal", "settingsModal"]) $(id).addEventListener("keydown", previewKeys);
}

function previewKeys(e) {
  // Only while this window shows the clip.
  if (!e.currentTarget.contains($("rsPreviewOverview")) || !$("rsPreviewOverview").offsetParent) return;
  // The marker keys jump between markers, as in the editor (edit.js), outside fields.
  const marker = matchKey(e, "previousMarker") ? -1 : matchKey(e, "nextMarker") ? 1 : 0;
  if (marker && !e.target.closest("input, select, textarea")) {
    e.preventDefault();
    jumpPreview(marker);
    return;
  }
  if (!matchKey(e, "playPause") || e.target.closest("button, select, textarea, input[type=text]:not(.rs-preview-fields .timefield input), input:not([type])")) return;
  e.preventDefault();
  playPreview();
}

// Check the audio tools before the user fills in the export form. The backend
// selects Wwise on Windows and native Vorbis/WEM tools on Linux.
let converterOk = false;

function showAudioConverter(status) {
  const linux = status?.platform === "linux";
  converterOk = status?.found === true;
  $("rsWwiseWarn").querySelector(".rs-wwise-text").textContent = !status
    ? "Cannot check the audio converter."
    : linux ? (converterOk ? "Linux audio export is experimental." : "Install wwise-wem to export.")
    : "Install Wwise to export audio.";
  const link = $("rsWwiseGet");
  link.href = wwiseLink(status).href;
  link.textContent = wwiseLink(status).label;
  link.hidden = !status || converterOk;
  $("rsWwiseRecheck").hidden = converterOk;
  $("rsWwiseWarn").hidden = converterOk && !linux;
  syncRsExportGo();
}

const checkAudioConverter = async () => showAudioConverter(await wwiseStatus());

// Export only with the audio tools found and every issue fixed or ignored.
function syncRsExportGo() {
  const open = rsOpenIssues().length;
  $("rsExportGo").disabled = !converterOk || open > 0;
  $("rsExportGo").title = open ? `Fix or ignore the ${open === 1 ? "issue" : `${open} issues`} first` : "";
}

function openRocksmithExportModal() {
  if (!S.state) return;
  const lanes = editLanes();
  if (!lanes.length) { toast("No note layers to export"); return; }
  rsModalLanes = lanes;
  const meta = metadataFromState(S.state);
  $("rsTitle").value = meta.title || "";
  $("rsArtist").value = meta.artist || "";
  $("rsAlbum").value = meta.album || "";
  $("rsYear").value = meta.year || "";
  rsLatin.fill(meta);
  fillRsSongSettings(meta);
  renderRsCover(meta);
  renderRsArrangements(lanes);
  renderPreviewClip();
  fillRsAuthor();
  try { $("rsMac").checked = localStorage.getItem(LS_MAC) === "1"; } catch { /* storage blocked: off */ }
  try { $("rsPsarcOnly").checked = localStorage.getItem(LS_PSARC_ONLY) === "1"; } catch { /* storage blocked: off */ }
  renderRsIssues();
  setRsStatus("");
  // The metadata as saved: an export or a cover change puts unsaved typing into state.metadata.
  S.state.savedMetadata ||= normalizeMetadata(S.state.metadata);
  syncRsSave();
  renderExportFolder();
  converterOk = false;
  $("rsExportGo").disabled = true;
  $("rsWwiseGet").hidden = false;
  checkAudioConverter();
  $("rocksmithExportBackdrop").hidden = false;
  // The window itself, not the title: Space then plays the preview right away.
  $("rocksmithExportModal").focus({ preventScroll: true });
}

function closeRocksmithExportModal() {
  stopPreview();
  $("rocksmithExportBackdrop").hidden = true;
}

// Upload, drop and clear differ only in which metadata call they make and what
// they say afterwards. The shared part is the bit that is easy to get wrong:
// the text fields are read from the form FIRST, so a cover change does not
// discard a title the user has typed but not yet exported with.
async function applyRsCover(working, done, run) {
  if (!S.state) return;
  const meta = await applyCoverChange(rsMetaFromForm(), () => run(S.state.job), coverStatus($("rsCoverDrop"), setRsStatus), working, done);
  if (!meta) return;
  S.state.metadata = meta;
  renderRsCover(S.state.metadata);
}

const uploadRsCover = (file) => file &&
  applyRsCover("Uploading cover art…", "Cover art uploaded", (job) => uploadProjectCover(job, file));
const uploadRsCoverFromDrop = (dataTransfer) =>
  applyRsCover("Uploading cover art…", "Cover art uploaded", (job) => uploadDroppedProjectCover(job, dataTransfer));
const clearRsCover = () =>
  applyRsCover("Removing cover art…", "Cover art removed", (job) => clearProjectCover(job));

// The charter's name for toolkit.version, like DLC Builder's "Charter name": one per user.
const LS_AUTHOR = "cw.rsAuthor";
// A Mac package beside the PC one: off unless turned on.
const LS_MAC = "cw.rsMac";
// The package alone instead of the zip with DLC Builder's project files: off unless turned on.
const LS_PSARC_ONLY = "cw.rsPsarcOnly";

// Kinds of issue this song exports past, as DLC Builder's IgnoredIssues: kept
// with the song's details, also for kinds the chart no longer has.

const rsPickedLanes = () => [...$("rsArrangements").querySelectorAll(".rs-arr-row")]
  .filter((row) => row.querySelector(".rs-arr-on").checked)
  .map((row) => rsModalLanes[parseInt(row.dataset.track, 10)]).filter(Boolean);

// Each ticked layer's issues in its own card: errors, then warnings, then notes,
// as a wrapping grid of compact rows. Ignoring here is per kind and per layer:
// the same kind in another layer stays as it is.
const TONE_ORDER = { error: 0, warning: 1, note: 2 };
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function rsIssueRow(lane, key, { title, help, count, tone }, ignored) {
  const row = document.createElement("div");
  row.className = "rs-issue-row";
  row.dataset.tone = tone;
  row.dataset.issueId = key;
  row.toggleAttribute("data-ignored", ignored);
  // The sentence is the row's tooltip; DLC Builder's codes stay internal.
  row.dataset.tip = help ? `${title}\n${help}` : title;
  row.dataset.tipTone = tone;
  const mark = document.createElement("span");
  mark.className = "rs-issue-mark";
  mark.innerHTML = tone === "note" ? icon("info", 14) : WARN_ICON;
  const name = document.createElement("span");
  name.className = "rs-issue-name";
  name.textContent = title;
  const times = document.createElement("span");
  times.className = "count";
  times.textContent = count > 1 ? `${count}×` : "";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.className = "rs-issue-ignore";
  input.checked = ignored;
  input.setAttribute("aria-label", `Ignore ${title} in ${lane.name || "this layer"}`);
  input.addEventListener("change", () => {
    setLaneKindsIgnored(lane, [key], input.checked, editLanes());
    renderRsIssues();
  });
  const ignore = document.createElement("label");
  ignore.className = "chk rs-issue-ignore-label";
  ignore.append(input, "Ignore");
  row.append(mark, name, times, ignore);
  return row;
}

function syncRsArrangementKinds(changedRow = null) {
  const rows = [...$("rsArrangements").querySelectorAll(".rs-arr-row")];
  const taken = new Map();
  const ordered = changedRow ? [...rows.filter((r) => r !== changedRow), changedRow] : rows;
  for (const row of ordered) {
    const box = row.querySelector(".rs-arr-on"), sel = row.querySelector(".rs-arr-kind");
    if (!box.checked) continue;
    if (taken.has(sel.value)) {
      const free = [...sel.options].find((o) => !taken.has(o.value));
      if (free) sel.value = free.value;
      else box.checked = false;
    }
    if (box.checked) taken.set(sel.value, row);
  }
  for (const row of rows) {
    const box = row.querySelector(".rs-arr-on"), sel = row.querySelector(".rs-arr-kind");
    for (const opt of sel.options) opt.disabled = taken.has(opt.value) && taken.get(opt.value) !== row;
    if (!box.checked && sel.selectedOptions[0]?.disabled) {
      const free = [...sel.options].find((o) => !o.disabled);
      if (free) sel.value = free.value;
    }
    const anyFree = [...sel.options].some((o) => !o.disabled);
    box.disabled = !box.checked && !anyFree;
    box.title = box.disabled ? "All arrangements for this instrument are already in use." : "";
  }
}

function renderRsIssues(changedRow = null) {
  syncRsArrangementKinds(changedRow);
  for (const card of $("rsArrangements").querySelectorAll(".rs-arr-row")) {
    const lane = rsModalLanes[parseInt(card.dataset.track, 10)];
    const on = card.querySelector(".rs-arr-on").checked;
    const kinds = on && lane ? [...rocksmithIssueKinds([lane], true)]
      .sort(([, a], [, b]) => TONE_ORDER[issueTone(a)] - TONE_ORDER[issueTone(b)] || a.title.localeCompare(b.title)) : [];
    card.toggleAttribute("data-off", !on);
    const body = card.querySelector(".rs-arr-issues"), tallyEl = card.querySelector(".rs-arr-tally");
    body.hidden = !kinds.length;
    tallyEl.hidden = !on;
    // Kinds with an occurrence still open; only open issues count toward the chips and card outline.
    const openKinds = on && lane ? rocksmithIssueKinds([lane]) : new Map();
    const open = kinds.filter(([key]) => openKinds.has(key));
    const tally = { error: 0, warning: 0, note: 0 };
    for (const [, kind] of open) tally[issueTone(kind)]++;
    const severity = tally.error ? "error" : tally.warning ? "warning" : "ok";
    if (on) card.dataset.tone = severity;
    else delete card.dataset.tone;
    tallyEl.dataset.tone = severity;
    // One chip per open kind, and a Ready chip once no blocking error or warning remains.
    tallyEl.replaceChildren();
    if (severity === "ok") {
      const okChip = document.createElement("span");
      okChip.className = "rs-chip"; okChip.dataset.tone = "ok";
      okChip.innerHTML = CHECK_ICON;
      okChip.append("Ready");
      tallyEl.append(okChip);
    }
    for (const t of ["error", "warning", "note"].filter((t) => tally[t])) {
      const chip = document.createElement("span");
      chip.className = "rs-chip"; chip.dataset.tone = t;
      chip.innerHTML = t === "note" ? icon("info", 13) : WARN_ICON;
      chip.append(plural(tally[t], t));
      tallyEl.append(chip);
    }
    card.querySelector(".rs-issue-all").closest("label").hidden = true;
    if (!kinds.length) continue;
    body.querySelector(".rs-issue-list").replaceChildren(...kinds.map(([key, kind]) => rsIssueRow(lane, key, { ...kind, tone: issueTone(kind) }, !openKinds.has(key))));
    const allKeys = kinds.map(([key]) => key);
    const all = card.querySelector(".rs-issue-all"), ignored = allKeys.filter((key) => !openKinds.has(key)).length;
    all.closest("label").hidden = allKeys.length < 2;   // one kind has its own Ignore
    all.checked = !!allKeys.length && ignored === allKeys.length;
    all.indeterminate = ignored > 0 && ignored < allKeys.length;
    all.onchange = () => {
      setLaneKindsIgnored(lane, allKeys, all.checked, editLanes());
      renderRsIssues();
    };
  }
  syncRsExportGo();
}

// The ticked layers' errors and warnings with an occurrence neither fixed nor ignored.
const rsOpenIssues = () => rsPickedLanes().flatMap((lane) => [...rocksmithIssueKinds([lane])]
  .filter(([, issue]) => issueTone(issue) !== "note").map(([key]) => key));
export function fillRsAuthor() {
  try { $("rsAuthor").value = localStorage.getItem(LS_AUTHOR) || ""; } catch { /* storage blocked: empty */ }
}
export const saveRsAuthor = () => rememberPref(LS_AUTHOR, $("rsAuthor").value.trim());

// Settings > General holds the author the export window starts with.
export function fillAuthorSetting() {
  try { $("setRsAuthor").value = localStorage.getItem(LS_AUTHOR) || ""; } catch { /* storage blocked: empty */ }
}

export function exportRocksmith() {
  openRocksmithExportModal();
}

let exporting = false;

// The file name the server will give the export, asked before it is built so that
// its destination can be asked first (the name follows the song's sort names and key).
async function rocksmithFileNames(job, spec) {
  const res = await fetch(`/api/projects/${job}/rocksmith/name`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(spec),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "Cannot name the file");
  return res.json();
}

async function submitRocksmithExport() {
  if (!S.state || exporting) return;
  // Enter in a text field submits a form whether or not its submit button is
  // disabled, so the check guards the work as well as the button.
  if (!converterOk) return;
  if (!$("rsTitle").value.trim() || !$("rsArtist").value.trim()) {
    setRsStatus("Enter a song title and an artist.", true);
    return;
  }
  if (rsLatin.missing()) {
    setRsStatus("Add a Latin spelling for each name.", true);
    return;
  }
  const picks = [];
  const seenKinds = new Set();
  for (const row of $("rsArrangements").querySelectorAll(".rs-arr-row")) {
    if (!row.querySelector(".rs-arr-on").checked) continue;
    const lane = rsModalLanes[parseInt(row.dataset.track, 10)];
    const kind = row.querySelector(".rs-arr-kind").value;
    if (seenKinds.has(kind)) {
      setRsStatus("Use each arrangement type only once.", true);
      return;
    }
    seenKinds.add(kind);
    const tuning = laneTuning(lane);
    if (![4, 6].includes(tuning.length)) {
      setRsStatus("Use 4 strings for bass, 6 for guitar.", true);
      return;
    }
    if (kind.includes("bass") !== (tuning.length === 4)) {
      setRsStatus("Use 4 strings for bass, 6 for guitar.", true);
      return;
    }
    picks.push({ lane, kind, tuning, capo: Number(lane.capo) || 0 });
  }
  if (!picks.length) { setRsStatus("Select at least one arrangement.", true); return; }
  const open = rsOpenIssues();
  if (open.length) {
    setRsStatus("Fix or ignore the issues first.", true);
    return;
  }

  const meta = rsMetaFromForm();
  meta.rocksmith = { ...S.state.metadata?.rocksmith, ...meta.rocksmith, previewStart: clip.start, previewLength: clip.length, ignoredIssues: [...ignoredCategories()].sort() };
  S.state.metadata = { ...normalizeMetadata(S.state.metadata || {}), ...meta };
  const leadingSilence = LEAD_IN_SECONDS;
  const author = $("rsAuthor").value.trim();
  rememberPref(LS_AUTHOR, author);
  const mac = $("rsMac").checked;
  rememberPref(LS_MAC, mac ? "1" : "0");
  const psarcOnly = $("rsPsarcOnly").checked;
  rememberPref(LS_PSARC_ONLY, psarcOnly ? "1" : "0");
  const projectZip = !psarcOnly;
  const version = meta.rocksmith.version;
  $("rsVersion").value = String(version);
  const state = S.state, songName = exportSongName(meta, state.name || state.filename || "song");

  // Where it goes comes first, before anything is built; cancelling leaves the window as it was.
  exporting = true;
  let target;
  try {
    const { name } = await rocksmithFileNames(state.job, { metadata: metadataPayload(state.metadata), rocksmith: { version, mac, projectZip } });
    target = await chooseExportFile(name);
  } catch (error) {
    setRsStatus(error.message, true);
  }
  if (!target) { exporting = false; return; }

  // A job, not a wait in a window: the form has been read, so the
  // window closes and the build runs in the progress panel while the editor stays
  // usable. What was typed is in the project's details, so reopening the window
  // after a failure finds it again.
  closeRocksmithExportModal();
  try {
    await jobRequest("Exporting Rocksmith CDLC", songName, async (panel) => {
      panel.update({ stage: "Calculating fingerings", fraction: null });
      // Rocksmith is independent of eye visibility and note count: the picker
      // decides what to voice, including layers with tablature switched off if
      // the user ticked them.
      const spec = await buildSpecForLanesAsync(picks.map((p) => p.lane));
      // The chord names the editor shows, the user's own included, are the ones the game shows.
      spec.tracks.forEach((track, i) => nameExportChords(picks[i].lane, track.notes));
      spec.name = songName;
      spec.audioOffset = stemOffset(masterOf(state));   // the package's audio starts where the song does
      spec.metadata = metadataPayload(state.metadata);
      spec.rocksmith = { arrangements: picks.map((p, i) => ({ track: i, kind: p.kind, tuning: p.tuning, capo: p.capo, scrollSpeed: laneScrollSpeed(p.lane),
        bassPicked: p.kind.includes("bass") && !!p.lane.bassPicked })), leadingSilence, version, author,
        mac, projectZip,
        ...exportIssueIgnores(picks.flatMap((pick, track) => rowsFor(pick.lane)
          .map(issue => ({lane: pick.lane, track, issue})))),
        preview: { start: clip.start, length: clip.length } };
      panel.update({ stage: "Building the package", fraction: null });
      const res = await fetch(`/api/projects/${state.job}/rocksmith`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(spec),
      });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || "CDLC build failed");
      state.savedMetadata.rocksmith = { ...state.savedMetadata.rocksmith, version };   // the export saves it
      const buf = await res.arrayBuffer();
      let warns = []; try { warns = JSON.parse(res.headers.get("X-Tab-Warnings") || "[]"); } catch { /* advisory only */ }
      await target.save(new Blob([buf], { type: res.headers.get("Content-Type") || "application/octet-stream" }));
      toast(warns.length ? `Exported ${target.name} - ${warns.length} warning(s)` : `Exported ${target.name}`, 2200, warns.length ? "warn" : "ok");
    });
  } catch { /* the panel's toast has said what failed */ } finally {
    exporting = false;
  }
}

export function init_rocksmith_export() {
  $("rsWwiseRecheck").addEventListener("click", recheckWwise);
  window.addEventListener("cw-wwise-status", (e) => { if (!$("rocksmithExportBackdrop").hidden) showAudioConverter(e.detail); });
  $("setRsAuthor").addEventListener("input", (event) => rememberPref(LS_AUTHOR, event.target.value.trim()));
  initPreviewClip();
  $("rocksmithExportForm").addEventListener("submit", (e) => { e.preventDefault(); submitRocksmithExport(); });
  $("rsExportClose").addEventListener("click", closeRocksmithExportModal);
  $("rsArrangements").addEventListener("change", (e) => renderRsIssues(e.target.closest(".rs-arr-row")));
  $("rsJapanese").addEventListener("change", syncRsJapanese);
  for (const type of ["input", "change"]) $("rocksmithExportForm").addEventListener(type, () => {
    syncRsSave();
    if (!$("rsSave").hidden && $("rsExportStatus").textContent === "Saved") setRsStatus("");
  });
  for (const event of ["cw-rocksmith-checked", "cw-issue-ignore-changed"])
    window.addEventListener(event, () => { if (!$("rocksmithExportBackdrop").hidden) renderRsIssues(); });
  $("rsCoverDrop").addEventListener("click", (e) => { if (!e.target.closest(".cover-clear")) $("rsCoverInput").click(); });
  $("rsCoverDrop").addEventListener("keydown", (e) => {
    if (e.target.closest(".cover-clear")) return;
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("rsCoverInput").click(); }
  });
  $("rsCoverInput").addEventListener("change", () => {
    if ($("rsCoverInput").files[0]) uploadRsCover($("rsCoverInput").files[0]);
    $("rsCoverInput").value = "";
  });
  $("rsCoverClear").addEventListener("click", (e) => { e.stopPropagation(); clearRsCover(); });
  ["dragenter", "dragover"].forEach((ev) => $("rsCoverDrop").addEventListener(ev, (e) => { e.preventDefault(); $("rsCoverDrop").classList.add("drag"); }));
  ["dragleave", "drop"].forEach((ev) => $("rsCoverDrop").addEventListener(ev, (e) => { e.preventDefault(); $("rsCoverDrop").classList.remove("drag"); }));
  $("rsCoverDrop").addEventListener("drop", (e) => { uploadRsCoverFromDrop(e.dataTransfer); });
  window.addEventListener("paste", (e) => {
    if ($("rocksmithExportBackdrop").hidden) return;
    const dt = e.clipboardData;
    if (hasCoverInTransfer(dt, { allowUrl: !isTextInputTarget(e.target) })) {
      e.preventDefault();
      uploadRsCoverFromDrop(dt);
    }
  });
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("rocksmithExportBackdrop").hidden) {
      e.preventDefault();
      closeRocksmithExportModal();
    }
  });
}
