// Free comments on the spectrogram. Each sits at a grid time and a pitch row and
// belongs to one layer (lane.comments: { id, t, pitch, text }): it shows while that
// layer is the active one, and is listed under Artifacts (marker-artifacts.js).
// A lane marker like phrases and tones, so saving and retiming carry it along.
import { paintDragGhost, paintMarkerFlag } from './canvas-components.js';
import { normalizeComments } from './comment-core.js';
import { canEditLane, laneShown } from './lane-state.js';
import { clearDragGhost, dragGhostTime, registerLaneField, setDragGhost } from './marker-rails.js';
import { copyMarkerItem } from './marker-clipboard.js';
import { stageUi } from './constants.js';
import { $, scroll, sctx, stage } from './dom.js';
import { commit, snapshotEdit, STATE_RESTORED } from "./edit-history.js";
import { pitchAt, timeAt, xOf, yOf } from './geometry.js';
import { snap } from "./grid-read.js";
import { placeFloating } from './floating-position.js';
import { registerEscapeLayer, ESC_DEPTH } from './escape-stack.js';
import { refreshSaveState } from "./save-state.js";
import { draw } from './repaint.js';
import { toast } from './notify.js';
import { PAINT } from './stage-paint.js';
import { S } from './store.js';

const H = 20, MAX_W = 220;
let rects = [], editing = null;

const activeLane = () => S.state?.editLanes?.find(lane => lane.active);
const laneOf = comment => S.state?.editLanes?.find(lane => lane.comments?.includes(comment));
const editable = lane => !!lane && canEditLane(lane);
const clampTime = t => Math.max(0, Math.min(Number(S.state.duration) || Infinity, snap(Math.max(0, t))));
const toCanvas = (clientX, clientY) => {
  const r = stage.getBoundingClientRect();
  return [clientX - r.left + scroll.scrollLeft, clientY - r.top + scroll.scrollTop];
};
export const commentAt = (x, y) => rects.findLast(r => x >= r.x0 && x <= r.x1 && y >= r.y0 && y <= r.y1)?.comment || null;

export function drawComments() {
  rects = [];
  const lane = activeLane();
  if (!lane?.comments?.length || !laneShown(lane)) return;
  const left = scroll.scrollLeft, right = left + scroll.clientWidth;
  sctx.save();
  sctx.font = stageUi(11, 600); sctx.textBaseline = 'middle';
  for (const comment of lane.comments) {
    let label = comment.text.split('\n')[0] || 'Comment';
    const fits = s => sctx.measureText(s).width + 18 <= MAX_W;
    if (!fits(label)) { while (label && !fits(label + '…')) label = label.slice(0, -1); label += '…'; }
    const x = xOf(comment.t), y = yOf(comment.pitch) + S.state.rowH / 2 - H / 2;
    const rect = { comment, x0: x, x1: x + Math.ceil(sctx.measureText(label).width) + 18, y0: y, y1: y + H };
    rects.push(rect);
    if (rect.x0 > right || rect.x1 < left) continue;
    paintMarkerFlag(sctx, rect, PAINT.comment);
    const landing = dragGhostTime('comment', comment.id);
    if (landing != null) paintDragGhost(sctx, rect, xOf(landing) - xOf(comment.t));
    sctx.fillStyle = PAINT.text;
    sctx.fillText(label, x + 9, y + H / 2);
  }
  sctx.restore();
}

export const commentCursorAt = (x, y) => (commentAt(x, y) ? 'grab' : null);

// Drag moves a comment along the grid and between pitch rows; a click opens it.
export function commentMouseDown(event) {
  if (!S.state || event.button !== 0) return false;
  const [x0, y0] = toCanvas(event.clientX, event.clientY);
  const comment = commentAt(x0, y0);
  if (!comment || !editable(laneOf(comment))) return false;
  event.preventDefault();
  const prev = snapshotEdit(), t0 = comment.t, p0 = comment.pitch;
  let moved = false;
  // Free movement while dragging, snapped to the grid on release; the outline shows where.
  const onMove = e => {
    const [x, y] = toCanvas(e.clientX, e.clientY);
    comment.t = Math.max(0, Math.min(Number(S.state.duration) || Infinity, t0 + timeAt(x) - timeAt(x0)));
    const { midi_low: lo, midi_high: hi } = S.state.spec;
    comment.pitch = Math.max(lo, Math.min(hi, p0 + pitchAt(y) - pitchAt(y0)));
    moved ||= Math.abs(x - x0) > 3 || Math.abs(y - y0) > 3;   // a click that wobbles is still a click
    if (moved) setDragGhost('comment', comment.id, clampTime(comment.t));
    stage.style.cursor = 'grabbing';
    draw();
  };
  const onUp = e => {
    window.removeEventListener('mousemove', onMove);
    window.removeEventListener('mouseup', onUp);
    clearDragGhost();
    if (moved) {
      comment.t = clampTime(comment.t);
      if (comment.t !== t0 || comment.pitch !== p0) commit(prev); else draw();
    } else { comment.t = t0; comment.pitch = p0; draw(); openCommentPop(e.clientX, e.clientY, comment); }
  };
  window.addEventListener('mousemove', onMove);
  window.addEventListener('mouseup', onUp);
  return true;
}

// `time` places it away from the pointer, as the playhead's shortcut does.
export function addCommentAt(clientX, clientY, time) {
  if (!S.state) return;
  const lane = activeLane();
  if (!editable(lane)) { toast('Unlock the layer to add a comment'); return; }
  const [x, y] = toCanvas(clientX, clientY);
  const prev = snapshotEdit();
  const comment = { id: `comment_${Date.now()}`, t: clampTime(time ?? timeAt(x)), pitch: pitchAt(y), text: '' };
  (lane.comments ||= []).push(comment);
  commit(prev);
  openCommentPop(clientX, clientY, comment);
}

// Drop a copy of an existing comment at a snapped time and pitch (Artifacts drag-and-drop).
export function duplicateCommentAt(lane, text, t, pitch) {
  if (!S.state) return false;
  const target = lane || activeLane();
  if (!editable(target)) { toast(`Unlock layer “${target?.name || 'layer'}” to edit it.`); return false; }
  const { midi_low: lo, midi_high: hi } = S.state.spec;
  const prev = snapshotEdit();
  const comment = {
    id: `comment_${Date.now()}`,
    t: clampTime(t),
    pitch: Math.max(lo, Math.min(hi, Math.round(pitch))),
    text: String(text || ''),
  };
  (target.comments ||= []).push(comment);
  commit(prev);
  return true;
}

export function openCommentPop(clientX, clientY, comment) {
  closeCommentPop();
  if (!editable(laneOf(comment))) return;
  editing = comment;
  $('commentText').value = comment.text;
  $('commentPop').hidden = false;
  placeFloating($('commentPop'), clientX, clientY);
  $('commentText').focus({ preventScroll: true });
}

// Closing an empty comment removes it, so a stray "Add comment" leaves nothing.
export function closeCommentPop() {
  if ($('commentPop').hidden) return false;
  $('commentPop').hidden = true;
  const comment = editing; editing = null;
  if (comment && !comment.text.trim()) removeComment(comment);
  return true;
}

function removeComment(comment) {
  const lane = laneOf(comment);
  if (!lane) return;
  const prev = snapshotEdit();
  lane.comments = lane.comments.filter(c => c !== comment);
  commit(prev);
}

export function initComments() {
  registerLaneField('comments', { normalize: normalizeComments });
  $('commentText').addEventListener('input', () => {
    if (!editing) return;
    editing.text = $('commentText').value;
    refreshSaveState(); draw();
  });
  // Typing must not trigger editor shortcuts or playback.
  $('commentPop').addEventListener('keydown', e => { if (e.key !== 'Escape') e.stopPropagation(); });
  $('commentPopClose').addEventListener('click', closeCommentPop);
  $('commentCopy').addEventListener('click', () => {
    if (!editing || !editing.text.trim()) return;
    copyMarkerItem({ kind: 'comment', t: editing.t, pitch: editing.pitch, text: editing.text });
    closeCommentPop();
  });
  $('commentDelete').addEventListener('click', () => {
    const comment = editing; editing = null;
    $('commentPop').hidden = true;
    if (comment) removeComment(comment);
  });
  registerEscapeLayer(ESC_DEPTH.popover, closeCommentPop);
  // Undo replaced the comment objects; let go without deleting anything.
  window.addEventListener(STATE_RESTORED, () => { editing = null; $('commentPop').hidden = true; });
  window.addEventListener('cw-project-closed', () => { editing = null; $('commentPop').hidden = true; });
}
