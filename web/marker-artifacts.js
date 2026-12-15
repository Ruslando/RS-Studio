// Live marker views: rows retain only a key and resolve the current project
// object before every action, so normalization, undo and retiming cannot stale it.
import { mouseHeld } from './keymap.js';
import { $, scroll } from './dom.js';
import { S } from './store.js';
import { ownsSections, ownsTempo, timingData, timingIdOf } from './timing.js';
import { timingSegments } from "./grid-read.js";
import { activateLane, canEditLane, renderLanes } from './lanes.js';
import { openMarkerPop, closeMarkerPop } from './markers.js';
import { openSectionMarkerPop, closeSectionMarkerPop } from './section-markers.js';
import { openPhraseMarkerPop, closePhraseMarkerPop, phraseLabel } from './phrase-markers.js';
import { automaticCrowdEvents, closeCrowdEventPop, crowdEventLabel, editCrowdEvent } from './crowd-events.js';
import { openToneMarkerPop, closeToneMarkerPop } from './tone-markers.js';
import { sectionTypeLabel } from './section-marker-core.js';
import { tonePresetLabel, tonePresetMissing } from './tone-marker-core.js';
import { playbackTime, seekPlayback } from './playback.js';
import { adjacentMarkerTime } from './marker-navigation-core.js';
import { xOf, yOf } from './geometry.js';
import { openCommentPop, closeCommentPop } from './comments.js';
import { moveViewportTo, stopViewportMotion } from './viewport-motion.js';
import { stopArtifactPreview } from './artifact-preview.js';
import { draw } from './repaint.js';
import { icon } from './icons.js';
import { paneFold } from './artifact-state.js';
import { rocksmithEventItems } from './rocksmith-events.js';
import { RS_EVENT_NAMES } from './section-marker-core.js';
import { clearMarkerSelection, pickMarker } from './marker-clipboard.js';
import { DRAGGABLE_MARKER_KINDS } from './marker-clipboard-core.js';
import { isMarkerSelected } from './marker-rails.js';

const categories = [['tempo', 'Tempo & meter'], ['section', 'Sections'], ['phrase', 'Phrases'], ['tone', 'Tone switches'], ['comment', 'Comments'], ['rocksmith', 'Rocksmith']];
// Crowd events are Rocksmith's too, so they are listed with the export's own marks.
const groupOf = kind => (kind === 'crowd' ? 'rocksmith' : kind);
// The export's own marks (rocksmith-events.js): listed and visited, never edited.
const EXPORT_NAMES = Object.fromEntries(RS_EVENT_NAMES);
const sections = new Map(), rows = new Map();
let onStartDrag = null;
const setText = (element, text) => { if (element.textContent !== text) element.textContent = text; };
// The kinds the clipboard copies, and the key a rail flag has for each
// (markers.js tempoKey, the others their id).
const COPYABLE = new Set(['tempo', 'section', 'phrase', 'tone']);
const flagKey = entry => (entry.kind === 'tempo' ? (entry.marker.seg0 ? 'start' : (+entry.t).toFixed(4)) : entry.marker.id);
const markerTime = t => `${t < 0 ? '-' : ''}${Math.floor(Math.abs(t) / 60)}:${(Math.abs(t) % 60).toFixed(3).padStart(6, '0')}`;

export function markerArtifacts(requestedLane = null) {
  if (!S.state) return [];
  // The pane follows the active layer; export validation may request another.
  const active = requestedLane || S.state.editLanes.find(lane => lane.active);
  if (!active) return [];
  const entries = [], lanes = [active];
  for (const [timing, lane] of [[timingIdOf(active), active]]) {
    const data = timingData(timing), name = owns => (owns(lane) ? lane.name : 'Song'), owner = name(ownsTempo);
    timingSegments(data).forEach((segment, index) => entries.push({
      key: `tempo:${timing}:${index}`, kind: 'tempo', timing, lane, owner,
      marker: segment, t: segment.t,
      name: `${+Number(segment.bpm).toFixed(2)} BPM · ${segment.tsNum}/${segment.tsDen}${segment.seg0 ? ' · Start' : ''}`,
    }));
    for (const marker of data.sectionMarkers || []) entries.push({
      key: `section:${timing}:${marker.id}`, kind: 'section', timing, lane, owner: name(ownsSections),
      marker, t: marker.t, name: marker.text || sectionTypeLabel(marker.sectionType),
    });
  }
  for (const lane of lanes) {
    [...lane.phraseBoundaries || []].sort((a, b) => a.t - b.t).forEach((marker, index) => entries.push({
      key: `phrase:${lane.id}:${marker.id}`, kind: 'phrase', lane, owner: lane.name,
      marker, t: marker.t, name: phraseLabel(marker, `Phrase ${index + 1}`),
    }));
    for (const marker of lane.crowdEvents || []) entries.push({
      key: `crowd:${lane.id}:${marker.id}`, kind: 'crowd', lane, owner: lane.name,
      marker, t: marker.t, name: crowdEventLabel(marker),
    });
    automaticCrowdEvents(lane).forEach((marker) => entries.push({
      key: `crowd:${lane.id}:auto:${marker.code}:${Math.round(marker.t * 1000)}`, kind: 'crowd', lane, owner: lane.name,
      marker, t: marker.t, name: `${crowdEventLabel(marker)} · automatic`,
    }));
    for (const marker of lane.toneMarkers || []) {
      const missing = tonePresetMissing(marker.tone, undefined, marker.toneData), label = tonePresetLabel(marker.tone, marker.toneData);
      entries.push({
        key: `tone:${lane.id}:${marker.id}`, kind: 'tone', lane, owner: lane.name,
        marker, t: marker.t, name: `${missing ? '⚠ ' : ''}${label}`,
        issue: missing ? { id: 'marker.tone-preset-missing', tone: 'warning', title: `Rocksmith: Tone preset is missing: ${label}`,
          help: "Select another preset, or import this one." } : null,
      });
    }
    for (const marker of lane.comments || []) entries.push({
      key: `comment:${lane.id}:${marker.id}`, kind: 'comment', lane, owner: lane.name,
      marker, t: marker.t, name: marker.text.split('\n')[0] || 'Comment',
    });
  }
  rocksmithEventItems().forEach((item, index) => entries.push({
    key: `rocksmith:${index}:${item.code}`, kind: 'rocksmith', owner: 'Export', readOnly: true,
    code: item.code, t: item.t, name: item.name || EXPORT_NAMES[item.code] || item.code,
  }));
  return entries.sort((a, b) => a.t - b.t || a.key.localeCompare(b.key));
}

function pickRow(key, event) {
  const entries = markerArtifacts(), entry = entries.find(item => item.key === key);
  if (!entry || !COPYABLE.has(entry.kind)) return false;
  const flag = e => ({ kind: e.kind, key: flagKey(e), t: e.t });
  pickMarker(event, flag(entry), entries.filter(e => e.kind === entry.kind).map(flag));
  syncMarkerRowSelection(entries);
  return true;
}

// Selected markers are marked in the list too; cheap, so it runs every pass.
export function syncMarkerRowSelection(entries = markerArtifacts()) {
  if (!rows.size) return;
  const byKey = new Map(entries.map(entry => [entry.key, entry]));
  for (const [key, row] of rows) {
    const entry = byKey.get(key);
    row.classList.toggle('is-selected', !!entry && COPYABLE.has(entry.kind) && isMarkerSelected(entry.kind, flagKey(entry)));
  }
}

export function closeMarkerEditors() {
  closeMarkerPop(); closeSectionMarkerPop(); closePhraseMarkerPop(); closeCrowdEventPop(); closeToneMarkerPop(); closeCommentPop();
}

function actOnMarker(key, edit, target, event) {
  stopArtifactPreview(); stopViewportMotion();
  // Commit an open editor while its original timing and layer still own it.
  closeMarkerEditors();
  const entry = markerArtifacts().find(item => item.key === key);
  if (!entry || (edit && entry.readOnly) || (edit && ['tone', 'phrase', 'crowd', 'comment'].includes(entry.kind) && !canEditLane(entry.lane))) return;
  const { lane, kind, marker, timing, t } = entry;
  if (lane) { lane.visible = true; activateLane(lane); renderLanes(); }
  if (!edit) {
    seekPlayback(t);
    moveViewportTo(xOf(t) - scroll.clientWidth * .2, kind === 'comment' ? yOf(marker.pitch) - scroll.clientHeight / 2 : scroll.scrollTop);
    draw(); return;
  }
  const rect = target.getBoundingClientRect();
  const x = event?.type === 'contextmenu' ? event.clientX : rect.left;
  const y = event?.type === 'contextmenu' ? event.clientY : rect.bottom;
  if (kind === 'tempo') openMarkerPop(x, y, marker, timing);
  else if (kind === 'section') openSectionMarkerPop(x, y, marker, timing);
  else if (kind === 'phrase') openPhraseMarkerPop(x, y, marker, lane);
  else if (kind === 'crowd') editCrowdEvent(x, y, marker, lane);
  else if (kind === 'comment') openCommentPop(x, y, marker);
  else openToneMarkerPop(x, y, marker, lane);
  draw();
}

export function navigateMarker(direction) {
  if (!S.state) return;
  // Closing a marker editor commits its draft before resolving the live list.
  closeMarkerEditors();
  const time = adjacentMarkerTime(markerArtifacts(), playbackTime(), direction, S.state.duration, -S.leadView);
  if (time === null) return;
  stopArtifactPreview(); stopViewportMotion();
  seekPlayback(time);
  moveViewportTo(xOf(time) - scroll.clientWidth * .2, scroll.scrollTop);
  draw();
}

export function initMarkerArtifacts({ startDrag } = {}) {
  onStartDrag = startDrag || null;
  for (const [id, direction] of [['previousMarker', -1], ['nextMarker', 1]]) {
    $(id).addEventListener('click', event => {
      navigateMarker(direction);
      event.currentTarget.blur();
    });
  }
  const root = $('artifactMarkers');
  for (const [kind, label] of categories) {
    const head = document.createElement('div'); head.className = 'side-header';
    const toggle = document.createElement('button'); toggle.type = 'button'; toggle.className = 'side-label';
    toggle.innerHTML = icon('chevronDown', 12, 'side-chevron');
    const title = document.createElement('span'); title.textContent = label;
    const count = document.createElement('span'); count.className = 'artifact-count'; count.setAttribute('aria-live', 'polite');
    toggle.append(title, count);
    const body = document.createElement('div'); body.className = 'artifact-panel-body'; body.id = `artifact-${kind}-body`;
    const list = document.createElement('ul'); list.className = 'artifact-list'; list.dataset.markerKind = kind;
    body.append(list); head.append(toggle); root.append(head, body);
    paneFold(`marker:${kind}`, toggle, body, label.toLowerCase());
    sections.set(kind, {list, count, head, body});
  }
}

// The transport's previous/next buttons follow the playhead, so they update on
// every pass. Returns the entries, which tell the pane whether a marker changed.
export function syncMarkerButtons() {
  const entries = S.state ? markerArtifacts() : [];
  for (const [id, direction] of [['previousMarker', -1], ['nextMarker', 1]])
    $(id).disabled = !S.state || adjacentMarkerTime(entries, playbackTime(), direction, S.state.duration, -S.leadView) === null;
  return entries;
}

export function renderMarkerArtifacts() {
  if (!sections.size) return;
  const entries = markerArtifacts(), live = new Set(entries.map(entry => entry.key));
  for (const [key, row] of rows) if (!live.has(key)) { row.remove(); rows.delete(key); }
  for (const [kind, {list, count, head, body}] of sections) {
    const group = entries.filter(entry => groupOf(entry.kind) === kind);
    setText(count, String(group.length));
    head.classList.toggle('is-empty', !group.length); body.classList.toggle('is-empty', !group.length);
    group.forEach((entry, index) => {
      const key = entry.key;
      let row = rows.get(entry.key);
      if (!row) {
        row = document.createElement('li'); row.className = 'artifact-row artifact-marker-row'; row.dataset.markerKey = entry.key;
        row.dataset.kind = entry.kind;
        const copy = document.createElement('div'); copy.className = 'artifact-copy';
        const name = document.createElement('span'); name.className = 'artifact-name';
        const detail = document.createElement('span'); detail.className = 'artifact-detail artifact-time'; copy.append(name);
        const controls = document.createElement('div'); controls.className = 'artifact-marker-actions';
        for (const [edit, label, svg] of [[true, 'Edit', icon('edit', 14)], [false, 'Move to', icon('jump', 14)]]) {
          const button = document.createElement('button'); button.type = 'button'; button.className = 'icon-btn icon-btn--compact';
          button.classList.add(edit ? 'artifact-marker-edit' : 'artifact-marker-jump'); button.innerHTML = svg;
          button.title = label; button.setAttribute('aria-label', label);
          button.addEventListener('click', event => actOnMarker(key, edit, button, event));
          controls.append(button);
        }
        // A click on the row itself moves there; the buttons stay for keyboard use.
        // With the add or range key it picks the marker instead, as on the rail, for copy and paste.
        row.addEventListener('click', event => {
          if (event.target.closest('button')) return;
          if ((mouseHeld(event, 'mouse.add') || mouseHeld(event, 'mouse.range')) && pickRow(key, event)) { event.preventDefault(); return; }
          clearMarkerSelection();
          actOnMarker(key, false, row);
        });
        row.addEventListener('contextmenu', event => {
          event.preventDefault(); event.stopPropagation(); actOnMarker(key, true, row, event);
        });
        // Drag onto the stage to place a copy where it is dropped (same pointer-event
        // path as references and motifs; Rocksmith export/crowd marks stay non-draggable).
        row.addEventListener('pointerdown', event => {
          if (event.button !== 0 || event.target.closest('button')) return;
          if (mouseHeld(event, 'mouse.add') || mouseHeld(event, 'mouse.range')) return;
          const current = markerArtifacts().find(item => item.key === key);
          if (!current || !DRAGGABLE_MARKER_KINDS.has(current.kind)) return;
          if (['phrase', 'tone', 'comment'].includes(current.kind) && !canEditLane(current.lane)) return;
          onStartDrag?.(event, { marker: true, key, kind: current.kind, entry: current });
        });
        row.append(copy, detail, controls); rows.set(entry.key, row);
      }
      setText(row.querySelector('.artifact-name'), entry.name);
      setText(row.querySelector('.artifact-detail'), markerTime(entry.t));
      // As on the rail: COUNT is a phrase, the ticks and crowd events keep time like the tempo flags.
      if (entry.kind === 'rocksmith' || entry.kind === 'crowd') row.style.setProperty('--mark', `var(${entry.code === 'COUNT' ? '--stage-phrase' : '--stage-marker'})`);
      row.querySelector('.artifact-marker-edit').hidden = !!entry.readOnly;
      row.querySelector('.artifact-marker-edit').disabled = ['tone', 'phrase', 'crowd', 'comment'].includes(entry.kind) && !canEditLane(entry.lane);
      if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
    });
  }
}

export function clearMarkerArtifacts() {
  for (const row of rows.values()) row.remove();
  rows.clear();
}
