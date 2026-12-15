// Each reference card previews one occurrence; only one audition plays at a time.
import { stageMono, STAGE_ANCHORED } from "./constants.js";
import { icon } from './icons.js';
import { ensureTone, clearPreview, pauseTransport, previewNotes } from "./playback.js";
import { releaseLaneSynth } from "./lanes.js";
import { toast } from "./notify.js";
import { laneClock } from "./reference-clock.js";
import { noteBounds, notesInBox, occurrenceBox, shiftOf } from "./references.js";
import { PAINT } from "./stage-paint.js";
import { paneValue, setPaneValue } from "./artifact-state.js";
import { S } from "./store.js";
import { dpr, fmtTime, noteName } from "./util.js";

let audition = null;
const previews = new Map();
import { motifLabel } from './motifs.js';
import { artifactName as names, laneGroups } from './artifact-names.js';
import { audioEnd, fileTimeOf, imageX, shownStem, songTimeOf, stemOffset } from './audio-offset.js';
const artifactName = preview => names(preview.kind, preview.lane, preview.ref);
// A reference's occurrences are boxes in the song; the other kinds are the instances' own notes.
const isReference = preview => preview.kind === 'reference';
function groupFor(lane, preview) {
  if (isReference(preview)) return lane?.refBoxes?.[preview.ref];
  const instances = laneGroups(lane, preview.kind).get(preview.ref);
  if (!instances) return null;
  const boxes = instances.map(instance => noteBounds(instance.notes));
  return {boxes, anchors: boxes.map(box => box.t0)};
}
const memberNotes = (preview, box, lane = preview.lane) => isReference(preview)
  ? notesInBox(box, lane.notes) : laneGroups(lane, preview.kind).get(preview.ref)?.[box.index]?.notes || [];
const instanceName = preview => `instance:${preview.kind}:${preview.ref}`;

function syncPreviewState(preview, playing) {
  preview.root.toggleAttribute('data-playing', playing);
  preview.play.innerHTML = icon(playing ? 'stop' : 'play', 14);
  preview.play.setAttribute('aria-pressed', String(playing));
  preview.play.title = playing ? 'Stop preview' : 'Play preview';
  preview.play.setAttribute('aria-label', preview.play.title);
}

function visible(preview) {
  return preview.root.isConnected && preview.root.getClientRects().length > 0
    && !document.getElementById('artifactsContent').inert && !document.hidden;
}

export function stopArtifactPreviewFor(root) {
  if (audition?.preview.root === root) stopArtifactPreview();
}

export function removeArtifactPreview(root) {
  stopArtifactPreviewFor(root);
  for (const [canvas, preview] of previews) if (preview.root === root) previews.delete(canvas);
}

// The song as a thin bar with one tick per occurrence; the shown one is bright, a click shows another.
function syncWhere(preview, occurrences, position) {
  const { where, ticks, end } = preview, duration = S.state.duration || 1;
  where.hidden = occurrences.length < 2;
  end.textContent = fmtTime(duration);
  while (ticks.length < occurrences.length) {
    const tick = document.createElement('button'), index = ticks.length;
    tick.type = 'button'; tick.className = 'artifact-where-tick';
    tick.addEventListener('click', () => {
      stopArtifactPreviewFor(preview.root);
      setPaneValue(preview.lane.id, instanceName(preview), index);
      updateOccurrence(preview); paintArtifactPreviews();
    });
    ticks.push(tick); where.bar.append(tick);
  }
  while (ticks.length > occurrences.length) ticks.pop().remove();
  occurrences.forEach(({ anchor }, index) => {
    const tick = ticks[index], current = index === position;
    tick.style.left = `${Math.min(100, Math.max(0, anchor / duration * 100))}%`;
    tick.classList.toggle('is-current', current);
    if (current) tick.setAttribute('aria-current', 'true'); else tick.removeAttribute('aria-current');
    tick.title = `Instance ${index + 1} of ${occurrences.length} · ${fmtTime(anchor)}`; tick.setAttribute('aria-label', tick.title);
  });
}

function updateOccurrence(preview) {
  const lane = S.state?.editLanes.find(item => item.id === preview.lane.id);
  const group = groupFor(lane, preview), ref = preview.ref;
  if (!group?.anchors?.length) return false;
  preview.lane = lane;
  preview.geometry = JSON.stringify([group, S.state.duration]);
  const occurrences = group.anchors.map((anchor, index) => ({anchor, index})).sort((a,b) => a.anchor-b.anchor);
  const position = Math.min(Number(paneValue(lane.id, instanceName(preview))) || 0, occurrences.length - 1);
  setPaneValue(lane.id, instanceName(preview), position);
  preview.position = position;
  const index = occurrences[position].index;
  const bounds = isReference(preview) ? occurrenceBox(group, index, laneClock(lane)) : group.boxes[index];
  preview.box = { ...bounds, index, t0: Math.max(0, bounds.t0), t1: Math.min(S.state.duration, bounds.t1) };
  const shift = isReference(preview) ? shiftOf(group, index) : 0;
  preview.root.dataset.instance = String(position + 1);
  preview.label.textContent = `${position + 1} / ${occurrences.length} · ${fmtTime(preview.box.t0)}–${fmtTime(preview.box.t1)}${shift ? ` · ${shift > 0 ? '+' : '−'}${Math.abs(shift)}` : ''}`;
  preview.root.dataset.count = String(occurrences.length);
  const chip = preview.root.closest('.artifact-row')?.querySelector('.artifact-count-chip');
  if (chip) chip.textContent = occurrences.length > 1 ? `×${occurrences.length}` : '';
  const title = preview.root.closest('.artifact-row')?.querySelector('.artifact-name');
  if (title) title.textContent = artifactName(preview);   // an arpeggio's chord is the shown instance's
  syncWhere(preview, occurrences, position);
  preview.previous.disabled = position === 0;
  preview.next.disabled = position === occurrences.length - 1;
  preview.previous.hidden = preview.next.hidden = occurrences.length === 1;
  preview.stage.toggleAttribute('data-single', occurrences.length === 1);
  preview.key = '';
  syncPreviewState(preview, false);
  return true;
}

export function stopArtifactPreview() {
  const current = audition;
  if (!current) return;
  audition = null;
  clearTimeout(current.timer); clearTimeout(current.delayTimer); cancelAnimationFrame(current.frame);
  if (current.player) { current.player.pause(); current.player.removeAttribute('src'); current.player.load(); current.player.remove(); }
  else { clearPreview(); releaseLaneSynth(current.preview.lane); }
  syncPreviewState(current.preview, false);
  paintArtifactPreviews();
}

async function playPreview(preview) {
  const wasPlaying = audition?.preview === preview;
  stopArtifactPreview();
  if (wasPlaying) return;
  if (!updateOccurrence(preview)) return;
  pauseTransport();
  const state = S.state, { lane, box } = preview;
  const stem = state.stems.find(item => item.id === state.curStem) || state.stems[0];
  const current = { preview, source: stem?.audioUrl || null, player: null, timer: 0, delayTimer: 0, frame: 0, started: 0, noteSig: JSON.stringify(memberNotes(preview, box, lane)) };
  audition = current; syncPreviewState(preview, true);
  try {
    const hasAudio = stem && box.t1 > stemOffset(stem) && box.t0 < audioEnd(stem, state);
    if (hasAudio) {
      const startAudio = async () => {
        if (audition !== current || S.state !== state) return;
        const player = new Audio(stem.audioUrl); current.player = player;
        player.className = 'artifact-audio'; player.hidden = true;
        preview.root.append(player); player.currentTime = Math.max(0, fileTimeOf(box.t0, stem));
        player.addEventListener('timeupdate', () => {
          if (audition === current && songTimeOf(player.currentTime, stem) >= box.t1) stopArtifactPreview();
        });
        player.addEventListener('ended', () => { if (audition === current) stopArtifactPreview(); });
        try { await player.play(); } catch (error) {
          if (audition !== current) return;
          stopArtifactPreview();
          toast('Cannot play the reference preview: ' + (error.message || error), 3000, 'error');
        }
      };
      const delay = Math.max(0, stemOffset(stem) - box.t0);
      if (delay > 0) current.delayTimer = setTimeout(startAudio, delay * 1000);
      else await startAudio();
    } else if (!stem) {
      await ensureTone();
      if (window.Tone) await Tone.loaded();
      if (audition !== current || S.state !== state) return;
      const notes = memberNotes(preview, box, lane).map(note => ({ ...note,
        start: Math.max(box.t0, note.start), end: Math.min(box.t1, note.end) }));
      previewNotes(notes, lane, { start: box.t0 });
    }
    if (audition !== current || S.state !== state) return;
    current.started = performance.now();
    const animate = () => {
      if (audition !== current) return;
      if (!visible(preview)) { stopArtifactPreview(); return; }
      paintArtifactPreviews();
      if (audition === current) current.frame = requestAnimationFrame(animate);
    };
    animate();
    if (audition !== current) return;
    current.timer = setTimeout(stopArtifactPreview, Math.max(0, box.t1 - box.t0) * 1000);
  } catch (error) {
    if (audition !== current) return;
    stopArtifactPreview();
    toast('Cannot play the reference preview: ' + (error.message || error), 3000, 'error');
  }
}

export function resetArtifactPreviews() {
  stopArtifactPreview(); previews.clear();
}

export function referencePreview(lane, ref, moveTo, kind = 'reference') {
  const root = document.createElement('section'); root.className = 'artifact-preview artifact-occurrences';
  const heading = kind === 'reference' ? `Reference #${ref}` : kind === 'motif' ? motifLabel(ref) : names(kind, lane, ref);
  root.setAttribute('aria-label', `${heading} preview`);
  const label = document.createElement('div'); label.className = 'artifact-time artifact-preview-title';
  label.setAttribute('aria-live', 'polite');
  const stage = document.createElement('div'); stage.className = 'artifact-preview-stage';
  const canvas = document.createElement('canvas'); canvas.className = 'artifact-preview-canvas'; canvas.setAttribute('role', 'img');
  const previous = document.createElement('button'), next = document.createElement('button');
  const play = document.createElement('button'); play.type = 'button'; play.className = 'icon-btn icon-btn--compact artifact-preview-play';
  play.addEventListener('click', () => playPreview(preview));
  const where = document.createElement('div'), bar = document.createElement('div'), ends = document.createElement('div'), end = document.createElement('span');
  where.className = 'artifact-where'; bar.className = 'artifact-where-bar'; ends.className = 'artifact-where-ends';
  const start = document.createElement('span'); start.textContent = fmtTime(0); ends.append(start, end); where.append(bar, ends);
  where.bar = bar;
  const preview = {lane, ref, kind, root, label, stage, previous, next, play, where, ticks: [], end, geometry: '', position: 0, box: null, key: '', image: null};
  const change = delta => {
    stopArtifactPreviewFor(root);
    setPaneValue(preview.lane.id, instanceName(preview), preview.position + delta);
    updateOccurrence(preview); paintArtifactPreviews();
  };
  for (const [button, delta, name] of [[previous,-1,'Previous'],[next,1,'Next']]) {
    button.type = 'button'; button.className = `icon-btn icon-btn--compact artifact-instance-${delta < 0 ? 'previous' : 'next'}`;
    button.innerHTML = icon(delta < 0 ? 'chevronLeft' : 'chevronRight', 14); button.title = `${name} instance of ${artifactName(preview)}`;
    button.setAttribute('aria-label', button.title); button.addEventListener('click', () => change(delta));
  }
  const move = document.createElement('button'); move.type = 'button'; move.className = 'btn btn--compact btn--ghost artifact-jump';
  move.textContent = 'Move to'; move.title = `Move to displayed instance of ${artifactName(preview)}`; move.setAttribute('aria-label', move.title);
  move.addEventListener('click', () => moveTo(preview.box.index));
  root.tabIndex = 0;
  root.title = 'Right-click for actions';
  const footer = document.createElement('div'); footer.className = 'artifact-preview-footer'; footer.append(play, label, move);
  stage.append(canvas, previous, next); root.append(where, stage, footer);
  previews.set(canvas, preview); updateOccurrence(preview);
  return root;
}

export function paintArtifactPreviews() {
  if (!S.state?.spec || document.getElementById("artifactsContent").inert) return;
  const stem = S.state.stems.find(item => item.id === S.state.curStem) || S.state.stems[0];
  if (audition && audition.source !== (stem?.audioUrl || null)) { stopArtifactPreview(); return; }
  for (const [canvas, preview] of previews) {
    const lane = S.state.editLanes.find(item => item.id === preview.lane.id);
    const group = groupFor(lane, preview);
    if (!group?.anchors?.length) continue;
    preview.lane = lane;
    if (preview.geometry !== JSON.stringify([group, S.state.duration])) {
      preview.geometry = JSON.stringify([group, S.state.duration]);
      stopArtifactPreviewFor(preview.root); updateOccurrence(preview);
    }
    const box = preview.box;
    const width = Math.round(canvas.clientWidth), height = canvas.clientHeight, dp = dpr();
    if (!width || !height || box.t1 <= box.t0) continue;
    const notes = memberNotes(preview, box, lane);
    if (audition?.preview === preview && audition.noteSig !== JSON.stringify(notes)) {
      stopArtifactPreview(); return;
    }
    canvas.setAttribute("aria-label", `${artifactName(preview)}, instance ${preview.position + 1} in ${lane.name}, ${notes.length} notes`);
    const playhead = audition?.preview === preview && audition.started ? (audition.player ? songTimeOf(audition.player.currentTime, shownStem(S.state))
      : box.t0 + (performance.now() - audition.started) / 1000) : null;
    const key = JSON.stringify([width, height, dp, PAINT.ground, lane.color, playhead,
      S.state.curStem, stemOffset(stem), box, S.state.spec, notes.map(n => [n.start, n.end, n.pitch])]);
    if (key === preview.key && preview.image === S.spectImg) continue;
    preview.key = key; preview.image = S.spectImg;
    canvas.width = Math.round(width * dp); canvas.height = Math.round(height * dp);
    const ctx = canvas.getContext("2d"); ctx.scale(dp, dp);
    ctx.fillStyle = PAINT.ground; ctx.fillRect(0, 0, width, height);
    const lo = Math.max(S.state.spec.midi_low, box.pLo - 2), hi = Math.min(S.state.spec.midi_high, box.pHi + 2);
    const rows = hi - lo + 1, rowH = height / rows;
    const x = t => (t - box.t0) / (box.t1 - box.t0) * width;
    if (S.spectImg) {
      const image = S.spectImg, specRows = S.state.spec.midi_high - S.state.spec.midi_low + 1;
      const t0 = Math.max(box.t0, stemOffset(stem)), t1 = Math.min(box.t1, audioEnd(stem, S.state));
      if (t1 > t0) {
        const sx = imageX(t0, image.width, S.state, stem);
        const sw = imageX(t1, image.width, S.state, stem) - sx;
        const dx = x(t0), dw = x(t1) - dx;
        ctx.drawImage(image, sx, (S.state.spec.midi_high - hi) / specRows * image.height,
          sw, rows / specRows * image.height, dx, 0, dw, height);
      }
    }
    ctx.strokeStyle = PAINT.gridSub; ctx.lineWidth = 1;
    for (let p = lo; p <= hi; p++) {
      const y = (hi - p) * rowH;
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke();
    }
    ctx.font = stageMono(STAGE_ANCHORED); ctx.textBaseline = "middle";
    for (const note of notes) {
      const left = Math.max(0, x(note.start)), right = Math.min(width, x(note.end));
      const y = (hi - note.pitch) * rowH;
      ctx.fillStyle = lane.color; ctx.globalAlpha = .3;
      ctx.fillRect(left, y, Math.max(1, right - left), rowH);
      ctx.globalAlpha = 1; ctx.strokeStyle = lane.color;
      ctx.strokeRect(left + .5, y + .5, Math.max(1, right - left - 1), Math.max(1, rowH - 1));
      if (right - left > 24 && rowH >= 10) {
        ctx.fillStyle = PAINT.text; ctx.fillText(noteName(note.pitch), left + 4, y + rowH / 2);
      }
    }
    if (playhead != null) {
      ctx.strokeStyle = PAINT.accent;
      ctx.beginPath(); ctx.moveTo(x(playhead), 0); ctx.lineTo(x(playhead), height); ctx.stroke();
    }
  }
}
