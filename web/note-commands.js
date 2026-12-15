// The keyboard's edits: move, resize, join and duplicate the selected notes, and
// add markers or go to an end of the song from where the playhead is.

import { activeLane, canEditLane, refreshCounts } from "./lanes.js";
import { addCommentAt } from "./comments.js";
import { MIN_DUR } from "./constants.js";
import { scroll, stage } from "./dom.js";
import { commit, snapshotEdit } from "./edit-history.js";
import { doCopy, doPaste } from "./edit.js";
import { xOf } from "./geometry.js";
import { displayGridStep, gridAt, gridSegments, minDur, snap } from "./grid-read.js";
import { HAND_ANCHOR_VERSION } from "./hand-anchor-state.js";
import { nid } from "./ids.js";
import { hasMarkerSelection } from "./marker-clipboard.js";
import { railMenuItems, railsHidden } from "./marker-rails.js";
import { makeResizeRoom } from "./note-merge.js";
import { hasFreeNoteLength, noteLength } from "./note-length.js";
import { toast } from "./notify.js";
import { playbackTime, seekPlayback } from "./playback.js";
import { projectStart, songEnd } from "./project-position-core.js";
import { handsFollowNotes, noteHands } from "./reference-hands.js";
import { boxOfNote } from "./references.js";
import { draw } from "./repaint.js";
import { S, setSelection } from "./store.js";
import { refreshTabIfOpen } from "./tablature.js";
import { moveViewportTo, stopViewportMotion } from "./viewport-motion.js";

const locked = (note) => !!boxOfNote(note)?.group.locked;

// The selected notes of the active layer that may change.
function picked() {
  const lane = activeLane();
  const notes = canEditLane(lane) ? lane.notes.filter((n) => S.selection.has(n) && !locked(n)) : [];
  return { lane, notes: notes.sort((a, b) => a.start - b.start) };
}

function finish(prev) {
  commit(prev, undefined, null, { preserveTiming: true });
  refreshCounts(); refreshTabIfOpen(); draw();
}

// One grid cell from `time`, on the grid unless the note is freely placed.
function stepped(time, direction, free) {
  const raw = time + direction * (displayGridStep(gridAt(direction < 0 ? time - 1e-6 : time)) || MIN_DUR);
  if (free) return raw;
  const snapped = snap(raw);
  return (snapped - time) * direction > 1e-6 ? snapped : raw;
}

// All move by the first note's step, so their spacing stays.
export function nudgeSelection(direction) {
  const { lane, notes } = picked();
  if (!notes.length) return;
  const first = notes[0];
  const delta = Math.max(projectStart(S.state) - first.start,
    Math.min(songEnd(S.state) - Math.max(...notes.map((n) => n.end)),
      stepped(first.start, direction, hasFreeNoteLength(first)) - first.start));
  if (delta * direction <= 1e-9) return;
  const prev = snapshotEdit();
  // Hand changes are timed, not on notes: each note keeps its hand, as in a drag.
  const hands = lane.handAnchorVersion === HAND_ANCHOR_VERSION && lane.handHolds?.length ? noteHands(lane) : null;
  for (const note of notes) { note.start += delta; note.end += delta; }
  if (hands) lane.handHolds = handsFollowNotes(lane, hands, nid);
  finish(prev);
}

export function resizeSelection(direction) {
  const { lane, notes } = picked();
  if (!notes.length) return;
  const prev = snapshotEdit();
  const original = new Map(lane.notes.map((n) => [n, { start: n.start, end: n.end }]));
  const changed = notes.filter((note) => {
    const end = Math.min(songEnd(S.state), stepped(note.end, direction, hasFreeNoteLength(note)));
    if ((end - note.end) * direction <= 1e-9 || end - note.start < MIN_DUR - 1e-6) return false;
    note.end = end;
    return true;
  });
  if (!changed.length) return;
  // A longer note takes the room from the next one of its pitch, as dragging does.
  lane.notes = makeResizeRoom([...lane.notes], changed, original, "r", Math.min(MIN_DUR, minDur()), locked);
  noteLength.remember(S.state, changed.at(-1), gridSegments());
  finish(prev);
}

// Selected neighbours of one pitch become one note: the first, up to the last's end.
// ponytail: it keeps the first note's effects, so a bend curve stretches over the whole.
export function joinSelection() {
  const { lane, notes } = picked();
  const runs = [];
  for (const pitch of new Set(notes.map((n) => n.pitch))) {
    let run = [];
    for (const note of lane.notes.filter((n) => n.pitch === pitch).sort((a, b) => a.start - b.start)) {
      if (notes.includes(note)) run.push(note);
      else { runs.push(run); run = []; }
    }
    runs.push(run);
  }
  const joinable = runs.filter((run) => run.length > 1);
  if (!joinable.length) { toast("Select neighbouring notes of the same pitch to join"); return; }
  const prev = snapshotEdit(), gone = new Set();
  for (const [first, ...rest] of joinable) {
    first.end = Math.max(first.end, ...rest.map((n) => n.end));
    if (rest.at(-1).linkNext) first.linkNext = true; else delete first.linkNext;
    if (rest.some(hasFreeNoteLength)) first.preciseLength = true;
    for (const note of rest) gone.add(note);
  }
  lane.notes = lane.notes.filter((n) => !gone.has(n));
  setSelection(new Set(notes.filter((n) => !gone.has(n))));
  finish(prev);
}

// The selection again, right after itself. What was copied before stays copied.
export async function duplicateSelection() {
  if (hasMarkerSelection() || !S.selection.size) return;
  const kept = { clipboard: S.clipboard, clipboardSrc: S.clipboardSrc, clipboardRef: S.clipboardRef };
  const at = Math.max(...[...S.selection].map((n) => n.end));
  doCopy();
  await doPaste({ mode: "copy", at });
  Object.assign(S, kept);
}

// A section, phrase boundary, tone switch (`rail`) or comment at the playhead.
export function addAtPlayhead(rail) {
  const time = playbackTime(), box = stage.getBoundingClientRect();
  const x = Math.max(box.left + 8, Math.min(box.right - 8, box.left + xOf(time) - scroll.scrollLeft));
  const y = box.top + box.height / 3;
  if (rail === "comment") { addCommentAt(x, y, time); return; }
  if (railsHidden()) { toast("Show the marker lanes first"); return; }
  railMenuItems(time, x, y).find((item) => item.rail === rail)?.fn();
}

export function goTo(end) {
  const time = end ? songEnd(S.state) : projectStart(S.state);
  stopViewportMotion();
  seekPlayback(time);
  moveViewportTo(xOf(time) - scroll.clientWidth * (end ? .8 : .2), scroll.scrollTop);
  draw();
}
