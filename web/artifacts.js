// Project references, indexed directly from their persisted capture boxes.
import { $, audio, scroll } from "./dom.js";
import { pitchAt, timeAt, xOf, yOf } from "./geometry.js";
import { localXY } from "./stage-hit-test.js";
import { activateLane, activeLane, canEditLane, renderLanes } from "./lanes.js";
import { seekPlayback } from "./playback.js";
import { refreshSaveState } from "./save-state.js";
import { eachRefGroup, noteBounds, notesInBox, occurrenceBox, overlapsRefBox, shiftOf, spanAt, toggleRefEditLock, toggleRefPitchLock } from "./references.js";
import { laneClock } from "./reference-clock.js";
import { toast } from "./notify.js";
import { icon } from "./icons.js";
import { draw } from "./repaint.js";
import { S, setSelection } from "./store.js";
import { moveViewportTo, stopViewportMotion } from "./viewport-motion.js";
import { initArtifactsPanel } from "./artifacts-panel.js";
import { paintArtifactPreviews, referencePreview, resetArtifactPreviews, stopArtifactPreview, stopArtifactPreviewFor, removeArtifactPreview } from "./artifact-preview.js";

import { clipOf, doCopy, doPaste, openRefMenu, openGroupMenu, placeClip } from "./edit.js";

import { artifactName, beginArtifactRename, laneGroups } from './artifact-names.js';
import { closeMarkerEditors, initMarkerArtifacts, markerArtifacts, renderMarkerArtifacts, clearMarkerArtifacts, syncMarkerButtons, syncMarkerRowSelection } from './marker-artifacts.js';
import { placeMarkers } from './marker-clipboard.js';
import { markerDragPayload, markerPreviewLabel } from './marker-clipboard-core.js';
import { duplicateCommentAt } from './comments.js';
import { gridOffset } from './grid-controls.js';
import { snap } from './grid-read.js';
import { snapSectionTime } from './section-markers.js';
import { snapPhraseTime } from './phrase-markers.js';
import { snapToneTime } from './tone-markers.js';
import { songEnd } from './project-position-core.js';
import { checkResults } from "./rocksmith-results.js";
import { initRocksmithIssues, renderRocksmithIssues, scheduleCheck } from './rocksmith-check.js';
import { PAINT } from './stage-paint.js';
import { paneFold, paneValue, setPaneValue, syncPaneFolds } from './artifact-state.js';

const rows = new Map();
let dragged = null;   // the reference or motif being dragged onto the stage
let pressed = null;   // a row pressed but not yet moved far enough to drag

function jumpToReference(lane, ref, index) {
  const group = lane.refBoxes?.[ref];
  if (!group || group.anchors[index] == null) return;
  stopArtifactPreview();
  const o = occurrenceBox(group, index, laneClock(lane));
  const box = { ...o, t0: Math.max(0, o.t0), t1: Math.min(S.state.duration, o.t1) };
  revealArtifact(lane, box, notesInBox(box, lane.notes));
}

function revealArtifact(lane, box, notes) {
  stopArtifactPreview(); lane.visible = true;
  activateLane(lane);
  setSelection(new Set(notes));
  seekPlayback(box.t0);
  moveViewportTo(xOf(box.t0) - scroll.clientWidth * 0.2,
    yOf((box.pLo + box.pHi) / 2) - scroll.clientHeight / 2);
  renderLanes(); refreshSaveState(); draw();
}

// The pane is rebuilt only while it is open, and only when something it lists
// can have changed. Not every change bumps voicingRevision (tone markers and
// layer settings do not), so the key also holds every layer setting, every
// reference's locks and every marker as the pane would list it.
let shownKey = null;
function paneKey(markers) {
  const content = $('artifactsContent');
  if (content.inert) return null;
  return [S.state, S.voicingRevision, S.undoStack?.length, S.redoStack?.length, checkResults(), S.spectImg,
    S.state?.curStem, PAINT.ground, content.clientWidth, JSON.stringify(S.state?.metadata?.rocksmith), JSON.stringify(S.state?.paneView),
    markers.map(m => `${m.key}@${m.t}:${m.name}:${m.issue?.title || ''}`).join('|'),
    ...(S.state?.editLanes || []).flatMap(l => [l.id, l.active, l.visible, l.locked, l.name, l.color, l.notes, l.notes.length,
      l.instrument, l.tuning, l.customTuning, l.capo, l.rocksmithArrangement, l.timing,
      Object.entries(l.refBoxes || {}).map(([ref, g]) => `${ref}:${!!g.locked}:${!!g.transposable}:${g.anchors?.length}`).join('|')])];
}
const sameKey = (a, b) => a && b && a.length === b.length && a.every((v, i) => v === b[i]);

// Each kind's list and count in the pane.
const LISTS = { reference: ['artifactList', 'artifactCount'], motif: ['motifList', 'motifCount'],
  arpeggio: ['arpeggioList', 'arpeggioCount'], handshape: ['handshapeList', 'handshapeCount'] };

export function renderArtifacts() {
  if (!$('artifactList')) return;
  // The transport's marker buttons and the export check run whether or not the pane shows.
  const markers = syncMarkerButtons(); scheduleCheck(); syncMarkerRowSelection(markers);
  const key = paneKey(markers);
  if (!key || sameKey(key, shownKey)) return;
  shownKey = key;
  syncPaneFolds();
  const references = [], groups = { motif: [], arpeggio: [], handshape: [] };
  if (S.state) {
    // Only the active layer's artifacts: the pane follows the edit target.
    const active = activeLane();
    eachRefGroup((lane, ref) => { if (lane === active) references.push({lane, ref, kind:'reference'}); });
    for (const kind in groups)
      for (const ref of laneGroups(active, kind).keys()) groups[kind].push({lane: active, ref, kind});
  }
  references.sort((a,b) => a.ref-b.ref);
  const entries = [...references, ...Object.values(groups).flat()];
  const liveKeys = new Set(entries.map(({lane, ref, kind}) => `${kind}:${lane.id}:${ref}`));
  for (const [key, row] of rows) if (!liveKeys.has(key)) {
    removeArtifactPreview(row.querySelector('.artifact-preview')); row.remove(); rows.delete(key);
  }
  for (const [kind, collection] of Object.entries({reference: references, ...groups})) {
    const countId = LISTS[kind][1];
    if ($(countId).textContent !== String(collection.length)) $(countId).textContent = String(collection.length);
    // An empty list is not shown at all, header included.
    const head = $(countId).closest('.side-header');
    head.classList.toggle('is-empty', !collection.length); head.nextElementSibling.classList.toggle('is-empty', !collection.length);
  }
  const orders = {reference:0, motif:0, arpeggio:0, handshape:0};
  for (const {lane, ref, kind} of entries) {
    const list = $(LISTS[kind][0]);
    const order = orders[kind]++;
    const rowKey = `${kind}:${lane.id}:${ref}`;
    if (rows.has(rowKey)) {
      const row = rows.get(rowKey), name = row.querySelector('.artifact-name');
      const label = artifactName(kind, lane, ref);
      if (name.textContent !== label) name.textContent = label;
      syncPitchLock(row, lane, ref);
      if (list.children[order] !== row) list.insertBefore(row, list.children[order] || null);
      continue;
    }
    const row = document.createElement("li"); row.className = "artifact-row";
    const copy = document.createElement("div"); copy.className = "artifact-copy";
    const name = document.createElement("span"); name.className = "artifact-name"; name.textContent = artifactName(kind, lane, ref);
    name.title = 'Double-click to rename';
    name.addEventListener('dblclick', event => {
      event.stopPropagation();
      const currentLane = S.state?.editLanes.find(item => item.id === lane.id);
      if (!canEditLane(currentLane)) return;
      // An arpeggio's or handshape's name is a chord: it renames the instance shown.
      const grip = kind === 'arpeggio' || kind === 'handshape' ? shownInstance(currentLane) : null;
      beginArtifactRename(grip ? 'shape' : kind, currentLane, grip ? grip.id : ref, name.getBoundingClientRect());
    });
    row.dataset[kind] = String(ref);
    const shownInstance = currentLane => laneGroups(currentLane, kind).get(ref)?.[Number(occurrences.dataset.instance || 1) - 1];
    // The whole head is the disclosure, like a sidebar section header.
    const toggle = document.createElement('button'); toggle.type = 'button';
    toggle.className = 'artifact-row-head artifact-reference-toggle';
    toggle.innerHTML = icon('chevronDown', 12, 'side-chevron');
    // Framed as on the stage: a reference solid gold, a motif dashed.
    row.dataset.kind = kind;
    const count = document.createElement('span'); count.className = 'artifact-count-chip';
    copy.append(name); toggle.append(copy, count);
    const bar = document.createElement('div'); bar.className = 'artifact-row-bar'; bar.append(toggle);
    if (kind === 'reference') {
      const lock = document.createElement('button'); lock.type = 'button';
      lock.className = 'icon-btn icon-btn--compact artifact-transpose';
      lock.addEventListener('click', () => {
        const currentLane = S.state?.editLanes.find(item => item.id === lane.id);
        if (canEditLane(currentLane)) toggleRefPitchLock(currentLane, ref);
      });
      const protect = document.createElement('button'); protect.type = 'button';
      protect.className = 'icon-btn icon-btn--compact artifact-edit-lock';
      protect.setAttribute('aria-label', 'Lock reference');
      protect.addEventListener('click', () => {
        const currentLane = S.state?.editLanes.find(item => item.id === lane.id);
        if (canEditLane(currentLane)) toggleRefEditLock(currentLane, ref);
      });
      bar.append(lock, protect);
    }
    row.append(bar);
    const occurrences = referencePreview(lane, ref, index => {
      const currentLane = S.state.editLanes.find(item => item.id === lane.id);
      if (kind !== 'reference') {
        const notes = laneGroups(currentLane, kind).get(ref)?.[index]?.notes;
        if (notes?.length) revealArtifact(currentLane, noteBounds(notes), notes);
      } else jumpToReference(currentLane, ref, index);
    }, kind);
    occurrences.id = `artifact-occurrences-${kind}-${lane.id}-${ref}`;
    toggle.setAttribute('aria-controls', occurrences.id);
    const syncCollapse = () => {
      const collapsed = !!paneValue(lane.id, `closed:${kind}:${ref}`);
      occurrences.hidden = collapsed;
      if (collapsed) stopArtifactPreviewFor(occurrences);
      toggle.setAttribute('aria-expanded', String(!collapsed));
      toggle.title = `${collapsed ? 'Expand' : 'Collapse'} ${name.textContent}`;
    };
    toggle.addEventListener('click', () => {
      setPaneValue(lane.id, `closed:${kind}:${ref}`, !paneValue(lane.id, `closed:${kind}:${ref}`));
      syncCollapse();
    });
    syncCollapse();
    row.addEventListener('contextmenu', event => {
      event.preventDefault(); event.stopPropagation(); stopArtifactPreview(); stopViewportMotion();
      const currentLane = S.state?.editLanes.find(item => item.id === lane.id);
      if (!currentLane || !canEditLane(currentLane)) return;
      if (kind !== 'reference') {
        const instance = shownInstance(currentLane);
        if (!instance) return;
        activateLane(currentLane); setSelection(new Set(instance.notes)); draw();
        openGroupMenu(event.clientX, event.clientY, kind, currentLane, instance.id, name.textContent); return;
      }
      const group = currentLane?.refBoxes?.[ref];
      if (!group?.anchors?.length || !canEditLane(currentLane)) return;
      const ordered = group.anchors.map((anchor, index) => ({anchor, index})).sort((a,b) => a.anchor-b.anchor);
      const position = Math.min(Number(occurrences.dataset.instance || 1) - 1, ordered.length - 1);
      const {anchor, index} = ordered[position];
      const o = occurrenceBox(group, index, laneClock(currentLane)), box = {...o, t0: Math.max(0, o.t0), t1: Math.min(S.state.duration, o.t1)};
      activateLane(currentLane); setSelection(new Set(notesInBox(box, currentLane.notes))); draw();
      openRefMenu(event.clientX, event.clientY, {lane: currentLane, group, ref, i: index}, {origin: 'artifact'});
    });
    // Double-click moves there, as Move to does (the name renames instead).
    row.addEventListener('dblclick', event => {
      if (event.target.closest('button:not(.artifact-reference-toggle), .artifact-name')) return;
      occurrences.querySelector('.artifact-jump').click();
    });
    // Drag onto the spectrogram to place another copy where it is dropped.
    // Pointer events, not native drag and drop: in the desktop shell (Qt WebEngine
    // on Wayland) a native drag showed "no drop" and the drop never arrived.
    row.addEventListener('pointerdown', event => {
      if (event.button !== 0 || event.target.closest('button:not(.artifact-reference-toggle), input')) return;
      if (kind === 'reference' && S.state?.editLanes.find(item => item.id === lane.id)?.refBoxes?.[ref]?.locked) return;
      pressed = {x: event.clientX, y: event.clientY,
        item: {kind, laneId: lane.id, ref, position: Number(occurrences.dataset.instance || 1) - 1}};
    });
    count.textContent = Number(occurrences.dataset.count) > 1 ? `×${occurrences.dataset.count}` : '';
    row.append(occurrences); rows.set(rowKey, row); syncPitchLock(row, lane, ref);
    list.insertBefore(row, list.children[order] || null);
  }
  paintArtifactPreviews();
  renderMarkerArtifacts();
  renderRocksmithIssues();
}

// Transposition is enabled when occurrences may use independent pitch offsets.
function syncPitchLock(row, lane, ref) {
  const transpose = row.querySelector('.artifact-transpose');
  if (!transpose) return;
  const group = lane.refBoxes?.[ref], free = !!group?.transposable, locked = !!group?.locked;
  row.toggleAttribute('data-locked', locked);
  transpose.disabled = locked;
  if (transpose.dataset.free !== String(free)) {
    transpose.dataset.free = String(free);
    transpose.innerHTML = icon('transpose', 18);
    transpose.title = free ? 'Each copy can have its own pitch. Click to use the same pitch.' : 'All copies have the same pitch. Click to allow different pitches.';
    transpose.setAttribute('aria-label', 'Transposable');
    transpose.setAttribute('aria-pressed', String(free));
  }
  const protect = row.querySelector('.artifact-edit-lock');
  if (protect.dataset.locked !== String(locked)) {
    protect.dataset.locked = String(locked);
    protect.innerHTML = icon(locked ? 'lock' : 'unlock', 16);
    protect.title = locked ? 'Unlock reference' : 'Lock reference';
    protect.setAttribute('aria-pressed', String(locked));
  }
}

// The notes of a reference's displayed occurrence (with that occurrence's
// shift), or of a motif's, arpeggio's or handshape's displayed instance.
function artifactNotes({kind, lane, ref, position}) {
  if (kind !== 'reference') return {notes: laneGroups(lane, kind).get(ref)?.[position]?.notes || [], shift: 0};
  const group = lane.refBoxes?.[ref];
  if (!group?.anchors?.length) return {notes: [], shift: 0};
  const order = group.anchors.map((a, i) => i).sort((p, q) => group.anchors[p] - group.anchors[q]);
  const index = order[Math.min(position, order.length - 1)], clock = laneClock(lane);
  const notes = notesInBox(occurrenceBox(group, index, clock), lane.notes);
  // Beats from the first note to the anchor, kept by the paste (edit.js pasteAnchor).
  const lead = notes.length ? clock.beatAt(group.anchors[index]) - clock.beatAt(Math.min(...notes.map(n => n.start))) : 0;
  return {notes, shift: shiftOf(group, index), lead};
}

// A drop at world (x, y) puts the first note under the pointer. A motif keeps
// only its intervals, so it moves in pitch too; so does a reference whose pitch
// is not locked.
function dropPlacement(item, notes, x, y, lane) {
  const first = [...notes].sort((a, b) => a.start - b.start || a.pitch - b.pitch)[0];
  const t = timeAt(x);
  if (item.kind === 'reference' && !lane.refBoxes?.[item.ref]?.transposable) return { t, shift: 0 };
  const spec = S.state.spec, lo = Math.min(...notes.map(n => n.pitch)), hi = Math.max(...notes.map(n => n.pitch));
  const shift = Math.max(spec.midi_low - lo, Math.min(spec.midi_high - hi, Math.round(pitchAt(y)) - first.pitch));
  return { t, shift };
}

// Where a dragged marker or comment would land on the stage.
function markerDropPlacement(entry, x, y) {
  const rawT = Math.max(0, timeAt(x));
  const end = Number(S.state?.duration) || Number(S.state?.scoreDuration) || Infinity;
  const songLimit = songEnd(S.state) || end;
  if (entry.kind === 'comment') {
    const { midi_low: lo, midi_high: hi } = S.state.spec;
    return {
      t: Math.max(0, Math.min(end, snap(rawT))),
      pitch: Math.max(lo, Math.min(hi, Math.round(pitchAt(y)))),
      blocked: false,
    };
  }
  let t = Math.min(end, snap(rawT));
  if (entry.kind === 'tempo') t = Math.min(end, Math.max(gridOffset(), t));
  else if (entry.kind === 'section') t = snapSectionTime(rawT, entry.marker.sectionType);
  else if (entry.kind === 'phrase') t = snapPhraseTime(rawT);
  else if (entry.kind === 'tone') t = snapToneTime(rawT);
  const blocked = entry.kind === 'section' && entry.marker.sectionType === 'end'
    ? t > end + 1e-6
    : t >= songLimit;
  return { t, pitch: null, blocked };
}

function showMarkerDropPreview(item, x, y) {
  const entry = item.entry || markerArtifacts().find(e => e.key === item.key);
  if (!entry) return;
  const { t, pitch, blocked } = markerDropPlacement(entry, x, y);
  const key = `marker:${entry.kind}:${entry.key}:${t}:${pitch ?? ''}:${blocked}`;
  if (S.dropPreview?.key === key) return;
  S.dropPreview = { key, marker: true, kind: entry.kind, t, pitch, label: markerPreviewLabel(entry), blocked };
  draw();
}

function dropMarkerArtifact(item, x, y) {
  const entry = item.entry || markerArtifacts().find(e => e.key === item.key);
  if (!entry) return;
  const { t, pitch, blocked } = markerDropPlacement(entry, x, y);
  if (blocked) return;
  if (entry.kind === 'comment') {
    const lane = S.state?.editLanes.find(l => l.id === entry.lane?.id) || activeLane();
    if (lane) { lane.visible = true; activateLane(lane); }
    duplicateCommentAt(lane, entry.marker.text, t, pitch);
    return;
  }
  const payload = markerDragPayload(entry, t);
  if (!payload) return;
  if (entry.lane) {
    const lane = S.state?.editLanes.find(l => l.id === entry.lane.id);
    if (lane) { lane.visible = true; activateLane(lane); }
  }
  placeMarkers([payload], t, { snapAt: false });
}

// Where the drop would put the notes, worked out exactly as doPaste does:
// a reference keeps its shape, a copy snaps each note onto the grid.
function showDropPreview(item, x, y) {
  if (item.marker) return showMarkerDropPreview(item, x, y);
  const lane = S.state?.editLanes.find(l => l.id === item.laneId);
  // The dragged notes and their clip do not change during a drag; clipOf fingers
  // the whole lane, far too slow to repeat on every dragover.
  item.source ??= lane ? artifactNotes({...item, lane}) : {};
  const { notes, shift: base } = item.source;
  if (!notes?.length) return;
  const { t, shift } = dropPlacement(item, notes, x, y, lane);
  // Exactly as doPaste will place them: in beats on this layer's grid.
  item.source.clip ??= clipOf(notes);
  const placed = placeClip(item.source.clip, lane, t);
  const key = `${item.kind}:${item.laneId}:${item.ref}:${item.position}:${placed[0]?.start}:${shift}`;
  if (S.dropPreview?.key === key) return;
  const moved = notes.map((n, k) => ({ start: placed[k].start, end: placed[k].end, pitch: n.pitch + shift }));
  // A reference's new box is anchored as linkPasteAsReference does it.
  const group = item.kind === 'reference' && lane.refBoxes?.[item.ref], clock = laneClock(lane);
  const at = group && clock.timeAt(clock.beatAt(Math.min(...moved.map(n => n.start))) + item.source.lead);
  const box = group ? { ...spanAt(group, at, clock), pLo: group.pLo + base + shift, pHi: group.pHi + base + shift } : null;
  S.dropPreview = { key, kind: item.kind, color: lane.color, notes: moved, box,
    blocked: overlapsRefBox(lane, box || noteBounds(moved)) };
  draw();
}

function clearDropPreview() {
  if (!S.dropPreview) return;
  S.dropPreview = null; draw();
}

// Paste through the editor's own path (a reference as another linked occurrence,
// a motif as an independent copy), leaving the user's clipboard as it was.
async function dropArtifact(item, x, y) {
  if (item.marker) return dropMarkerArtifact(item, x, y);
  const lane = S.state?.editLanes.find(l => l.id === item.laneId);
  const { notes, shift: base } = lane ? artifactNotes({...item, lane}) : {};
  if (!notes?.length || !canEditLane(lane)) return;
  const { t, shift } = dropPlacement(item, notes, x, y, lane);
  const saved = [S.clipboard, S.clipboardSrc, S.clipboardRef];
  try {
    activateLane(lane); setSelection(new Set(notes)); doCopy();
    await doPaste({mode: item.kind === 'reference' && S.clipboardRef ? 'reference' : 'copy', at: t, shift, refShift: base + shift});
  } finally { [S.clipboard, S.clipboardSrc, S.clipboardRef] = saved; }
}

export function init_artifacts() {
  // Anything inside the scroller counts: overlays above the canvas are under the pointer.
  const overStage = event => scroll.contains(document.elementFromPoint(event.clientX, event.clientY));
  const endDrag = () => {
    pressed = dragged = null; clearDropPreview();
    document.body.classList.remove('artifact-dragging', 'artifact-drop-blocked');
  };
  window.addEventListener('pointermove', event => {
    if (pressed && !dragged && Math.hypot(event.clientX - pressed.x, event.clientY - pressed.y) > 4) {
      dragged = pressed.item; stopArtifactPreview();
      if (dragged.marker) closeMarkerEditors();
      getSelection()?.removeAllRanges(); document.body.classList.add('artifact-dragging');
    }
    if (!dragged) return;
    if (overStage(event)) showDropPreview(dragged, ...localXY(event)); else clearDropPreview();
    document.body.classList.toggle('artifact-drop-blocked', !S.dropPreview || !!S.dropPreview.blocked);
  });
  window.addEventListener('pointerup', event => {
    const item = dragged, blocked = S.dropPreview?.blocked, over = item && overStage(event);
    endDrag();
    if (item) {
      const suppress = e => { e.stopPropagation(); e.preventDefault(); };
      window.addEventListener('click', suppress, { capture: true, once: true });
      setTimeout(() => window.removeEventListener('click', suppress, true), 0);
    }
    if (!over) return;
    // Keys go back to the editor, not the row's button the drag started on.
    if (document.activeElement?.closest?.('.artifact-row')) document.activeElement.blur();
    if (blocked) {
      toast(item.marker ? 'Cannot place a marker past the end of the song' : 'A reference cannot sit inside another reference');
      return;
    }
    dropArtifact(item, ...localXY(event));
  });
  window.addEventListener('pointercancel', endDrag);
  window.addEventListener('blur', endDrag);
  initArtifactsPanel();
  initMarkerArtifacts({ startDrag: (event, item) => { pressed = { x: event.clientX, y: event.clientY, item }; } });
  initRocksmithIssues();
  for (const name of ['references', 'motifs', 'arpeggios', 'handshapes']) {
    const id = 'artifact' + name[0].toUpperCase() + name.slice(1), toggleId = id + 'Toggle', bodyId = id + 'Body';
    paneFold(name, $(toggleId), $(bodyId), name, stopArtifactPreview);
  }
  audio.addEventListener("play", stopArtifactPreview);
  window.addEventListener("cw-transport", event => { if (event.detail === "play") stopArtifactPreview(); });
  const clear = () => {
    shownKey = null;
    clearMarkerArtifacts();
    resetArtifactPreviews(); rows.clear(); for (const [list] of Object.values(LISTS)) $(list).replaceChildren();
  };
  window.addEventListener('cw-project-opened', () => { clear(); renderArtifacts(); });
  window.addEventListener('cw-project-closed', clear);
  window.addEventListener('blur', stopArtifactPreview);
  document.addEventListener('visibilitychange', () => { if (document.hidden) stopArtifactPreview(); });
  renderArtifacts();
}
