// Every issue the editor finds in a layer: error, warning, or informational note.
// One list: the stage marks them (draw.js) and the artifact pane lists them under
// Errors, Warnings and Notes (rocksmith-check.js), next to the export's own check and the
// markers' problems. A new kind of problem goes here, nowhere else.
//
// An issue: { id, kind, tone: "error" | "warning" | "note", title, help, time, notes }.

import { chordWarnings, SHAPE_WARNINGS } from "./chord-warnings.js";
import { chordColumns, outOfFretboardRange, placementFault, placementLimits, handAnchorsInForce, handProfileForTuning, needsFret, shapeGripFault } from "./voicing-core.js";
import { SHAPE_KINDS, shapeGroups } from "./shapes.js";
import { bendCurve } from "./bend.js";
import { handAnchorAt } from "./hand-anchor-state.js";
import { OVERLAP_EPS } from "./constants.js";
import { paintMemo } from "./paint-memo.js";
import { S } from "./store.js";

export const ISSUE_TEXT = {
  outOfRange: ["Note is outside the fret range", "Change the pitch, tuning or fret range."],
  offGrid: ["Note does not fit the grid", "Move the note to the grid, or change the grid."],
  stack: ["Notes with the same pitch overlap", "Remove the overlap, or use different strings."],
  bendStack: ["Rocksmith: Bend points have the same time", "The export keeps only the first point."],
  // Positions stay where they are set, so a technique or a shape that no longer fits
  // them is said here; the help names what does not fit.
  position: ["Position does not fit the technique", "Recalculate the position, or set it on the fretboard."],
  shapeGrip: ["Shape notes are not one grip", "Recalculate the positions."],
  handStretch: ["Note is outside the 4-fret hand range", "The hand must stretch to play this note."],
};
const because = (text, fault) => `${fault}. ${text[1]}`;

// Playing techniques an imported note has in its Guitar Pro data (n.gp, guitar-pro-core.js)
// that the editor has no field for, so the Rocksmith chart does not show them. Kept for
// the Guitar Pro export. One whose editor effect was changed since is the editor's now.
const GP_ONLY_TEXT = {
  pickSlide: ["Rocksmith: Pick slide not supported", "Select a pick slide in the Slide menu."],
  harmonic: ["Rocksmith: Harmonic type not supported", "Select Natural or Pinch."],
  leftTap: ["Rocksmith: Left-hand tap not supported", "Use Tapping."],
  ornament: ["Rocksmith: Ornament not supported", "Select an ornament."],
  barVibrato: ["Rocksmith: Whammy vibrato not supported", "Use Vibrato."],
  golpe: ["Rocksmith: Golpe not supported", "Only the Guitar Pro export keeps it."],
  rasgueado: ["Rocksmith: Rasgueado not supported", "Only the Guitar Pro export keeps it."],
  deadSlapped: ["Rocksmith: Dead slap not supported", "Use Slapping and Dead note."],
};

// Editor effects the Rocksmith chart leaves out, having nothing to show them with
// (rocksmith/chart.py). A whammy, a trill and a grace note it imitates instead.
const DROPPED_TEXT = {
  staccato: ["Rocksmith: Staccato not supported", "Shorten the note."],
  letRing: ["Rocksmith: Let ring not supported", "Extend the note."],
};

const droppedEffects = (n) => [
  ...["staccato", "letRing"].filter((key) => n.fx?.[key])];

const ADAPTED_TEXT = {
  pickSlide: ["Rocksmith: Pick slide not supported", "The export uses a muted slide."],
  ghost: ["Rocksmith: Ghost note not supported", "Rocksmith shows it, but does not score it."],
  trill: ["Rocksmith: Trill not supported", "The export uses hammer-ons and pull-offs."],
  grace: ["Rocksmith: Grace note not supported", "The export uses a short note with a hammer-on."],
  whammy: ["Rocksmith: Whammy not supported", "A dive becomes a short note. A dip becomes vibrato."],
  ornament: ["Rocksmith: Ornament not supported", "The export uses hammer-ons and pull-offs."],
  artificial: ["Rocksmith: Artificial harmonic not supported", "The export uses a pinch harmonic."],
};

const BEAT_TECHNIQUES = new Set(["barVibrato", "golpe", "rasgueado", "deadSlapped"]);
// Only in Guitar Pro, with nothing in the editor to use instead: said, not asked about.
const GP_ONLY_NOTES = new Set(["golpe", "rasgueado"]);

export function gpOnlyTechniques(n) {
  const gp = n.gp;
  if (!gp) return [];
  // Every tied part has its own (gp.tieSegments).
  const parts = [gp, ...(gp.tieSegments || [])];
  const onNote = (key) => parts.some((p) => p[key] || p.noteExtras?.[key]), onBeat = (key) => parts.some((p) => p.beatExtras?.[key]);
  const kept = (key) => (n[key] ?? null) === (gp.editorEffects?.[key] ?? null);
  const out = [];
  if (!n.slide?.startsWith("pick") && kept("slide") && parts.some((p) => p.slideOutType === 5 || p.slideOutType === 6)) out.push("pickSlide");
  if (kept("harmonic") && parts.some((p) => [4, 5, 6].includes(p.harmonicType))) out.push("harmonic");
  if (kept("slap") && n.slap !== "tap" && onNote("isLeftHandTapped")) out.push("leftTap");
  if (!n.ornament && onNote("ornament")) out.push("ornament");
  if (onBeat("vibrato") && !n.fx?.vibrato) out.push("barVibrato");
  for (const key of ["golpe", "rasgueado", "deadSlapped"]) if (onBeat(key) && !(key === "deadSlapped" && n.slap === "slap" && n.fx?.dead)) out.push(key);
  return out;
}

// Same-pitch notes that overlap in time, as clusters of two or more, earliest first.
// Diagnostics allow unisons on separate strings; the visual count includes them.
const clusterCache = new WeakMap();
const current = (entry, notes) => sameNotes(entry.notes, notes) && sameNumbers(entry.nums, notes);
export function stackClusters(notes, separateStrings = true) {
  const hit = clusterCache.get(notes)?.[separateStrings ? 1 : 0];
  if (hit && current(hit, notes)) return hit.clusters;
  const nums = noteNumbers(notes);
  const clusters = findStackClusters(notes, separateStrings);
  const both = clusterCache.get(notes) || [];
  both[separateStrings ? 1 : 0] = { notes: notes.slice(), nums, clusters };
  clusterCache.set(notes, both);
  return clusters;
}

// Both lists, as stackClusters(notes) then stackClusters(notes, false) give them. A
// list taken from the same copy of the notes as the other is as current as the other,
// so the notes are compared once, not twice.
export function stackClusterPair(notes) {
  const both = clusterCache.get(notes) || [];
  const separate = both[1] && current(both[1], notes) ? both[1] : null;
  const together = both[0] && (both[0].nums === both[1]?.nums && both[0].notes === both[1]?.notes ? separate : current(both[0], notes) && both[0]);
  const copy = separate || together || { notes: notes.slice(), nums: noteNumbers(notes) };
  if (!separate) both[1] = { notes: copy.notes, nums: copy.nums, clusters: findStackClusters(notes, true) };
  if (!together) both[0] = { notes: copy.notes, nums: copy.nums, clusters: findStackClusters(notes, false) };
  clusterCache.set(notes, both);
  return [both[1].clusters, both[0].clusters];
}

function findStackClusters(notes, separateStrings) {
  const byPitch = new Map();
  for (const n of notes) (byPitch.get(n.pitch) || byPitch.set(n.pitch, []).get(n.pitch)).push(n);
  const out = [];
  for (const arr of byPitch.values()) {
    if (arr.length < 2) continue;
    arr.sort((p, q) => p.start - q.start);
    let active = [];
    const finish = (group) => { if (group.notes.length > 1) out.push(group.notes.sort((a, b) => a.start - b.start)); };
    for (const n of arr) {
      const cutoff = n.start + OVERLAP_EPS;
      active = active.filter(group => {
        if (group.end > cutoff) return true;
        finish(group); return false;
      });
      // Separate strings can sound a unison. They must not end the scan for
      // duplicates on another string, or extend that string's overlap window.
      const string = Number.isInteger(n.pos?.string) ? n.pos.string : null;
      const matches = active.filter(group => !separateStrings || string === null ||
        (group.ends.get(null) ?? -Infinity) > cutoff || (group.ends.get(string) ?? -Infinity) > cutoff);
      const group = { notes: [], end: n.end, ends: new Map([[string, n.end]]) };
      for (const match of matches) {
        group.notes.push(...match.notes);
        group.end = Math.max(group.end, match.end);
        for (const [key, end] of match.ends) group.ends.set(key, Math.max(group.ends.get(key) ?? -Infinity, end));
      }
      group.notes.push(n);
      active = active.filter(group => !matches.includes(group));
      active.push(group);
    }
    active.forEach(finish);
  }
  return out.sort((a, b) => a[0].start - b[0].start);
}

// Bend points of one note that land on the same millisecond: [{ index, count, time }].
export function stackedBends(note) {
  const pts = bendCurve(note);
  if (!pts || pts.length < 2) return [];
  const dur = note.end - note.start, ms = (f) => Math.round(f * dur * 1000), out = [];
  for (let i = 0, j; i < pts.length; i = j) {
    for (j = i + 1; j < pts.length && ms(pts[j][0]) === ms(pts[i][0]); j++);
    if (j - i > 1) out.push({ index: i, count: j - i, time: note.start + pts[i][0] * dur });
  }
  return out;
}

const issue = (kind, tone, text, notes, time = notes[0].start) => {
  const [title, help] = text;
  const group = Object.values(ISSUE_TEXT).includes(text) ? "note"
    : Object.values(GP_ONLY_TEXT).includes(text) ? "import"
    : Object.values(DROPPED_TEXT).includes(text) ? "effect" : "adapt";
  return { id: `editor.${group}.${kind}`, kind, tone, title, help, time, notes };
};

// Whether `time` misses the grid: `grid` is [{ t, step }], one per tempo segment.
// Within a millisecond counts as on it: the Rocksmith export keeps milliseconds,
// and a grid line moved by a fraction of one (a tempo marker typed with three
// decimals) must not flag every note that sat on the old line.
export function offGrid(time, grid) {
  return !!grid?.length && Math.abs(gridLine(time, grid) - time) >= 1e-3;
}

// The line of `grid` nearest `time`. A tempo marker is one too, also where it
// cuts the cell before it short.
export function gridLine(time, grid) {
  let i = 0;
  while (i + 1 < grid.length && grid[i + 1].t <= time + 1e-6) i++;
  const segment = grid[i], next = grid[i + 1]?.t;
  if (!(segment.step > 0)) return time;
  const line = segment.t + Math.round((time - segment.t) / segment.step) * segment.step;
  return next != null && Math.abs(next - time) < Math.abs(line - time) ? next : line;
}

// A layer's issues change only when its notes, hand positions, tuning, grid or the
// voicing revision do, yet every frame asked again (a scroll or a hover repaints the
// same notes). Edits bump the revision; the gestures that move notes without
// bumping it are caught by comparing the numbers the checks read, exactly.
const issueCache = new WeakMap();
const NOTE_FIELDS = 6, TEXT_FIELDS = 5;
const techniqueBits = (n, fx = n.fx) => (n.slide?.startsWith("pick") ? 1 : 0) | (fx?.ghost ? 2 : 0) | (fx?.staccato ? 4 : 0) | (fx?.letRing ? 8 : 0)
  | (fx?.vibrato ? 16 : 0) | (fx?.dead ? 32 : 0) | (n.trill ? 64 : 0) | (n.grace ? 128 : 0) | (n.whammy ? 256 : 0)
  | (n.ornament ? 512 : 0) | (n.preciseLength === true ? 1024 : 0);
// Every number and technique the checks read, so an in-place edit of one never serves a stale list.
function noteNumbers(notes) {
  const nums = new Float64Array(notes.length * NOTE_FIELDS), texts = new Array(notes.length * TEXT_FIELDS);
  notes.forEach((n, i) => {
    const at = i * NOTE_FIELDS, t = i * TEXT_FIELDS;
    nums[at] = n.start; nums[at + 1] = n.end; nums[at + 2] = n.pitch;
    nums[at + 3] = n.pos?.string ?? -1; nums[at + 4] = n.pos?.fret ?? -1; nums[at + 5] = techniqueBits(n);
    texts[t] = n.slide; texts[t + 1] = n.harmonic; texts[t + 2] = n.slap; texts[t + 3] = n.shapeId; texts[t + 4] = n.shapeKind;
  });
  return { nums, texts };
}
// The notes still read as the snapshot recorded them: compared in place, nothing built.
function sameNumbers({ nums, texts }, notes) {
  if (nums.length !== notes.length * NOTE_FIELDS) return false;
  for (let i = 0; i < notes.length; i++) {
    const n = notes[i], at = i * NOTE_FIELDS, t = i * TEXT_FIELDS;
    // NaN misses: recomputed, never stale
    if (nums[at] !== n.start || nums[at + 1] !== n.end || nums[at + 2] !== n.pitch
      || nums[at + 3] !== (n.pos?.string ?? -1) || nums[at + 4] !== (n.pos?.fret ?? -1) || nums[at + 5] !== techniqueBits(n)
      || texts[t] !== n.slide || texts[t + 1] !== n.harmonic || texts[t + 2] !== n.slap || texts[t + 3] !== n.shapeId || texts[t + 4] !== n.shapeKind) return false;
  }
  return true;
}
function sameNotes(a, b) {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
  return true;
}

// The grip test reads only pitches, positions and whether a technique needs a fret,
// so a shape that is unchanged (most of them, on any edit) is not searched again.
const gripFaultCache = new Map();
function cachedGripFault(members, tuning, maxFret) {
  const key = JSON.stringify([tuning, maxFret, members.map((n) => [n.pitch, n.pos?.string, n.pos?.fret, needsFret(n)])]);
  if (!gripFaultCache.has(key)) {
    gripFaultCache.set(key, shapeGripFault(members, tuning, maxFret));
    if (gripFaultCache.size > 512) gripFaultCache.delete(gripFaultCache.keys().next().value);
  }
  return gripFaultCache.get(key);
}

export const laneIssues = paintMemo(function laneIssues(lane, tuning, maxFret, revision = 0, grid = null) {
  if (!lane?.notes?.length) return [];
  // Gestures that edit a note's effects in place never bump the revision.
  if (S.drag?.mode === "bendPoint" || S.drag?.mode === "effectStart") return computeLaneIssues(lane, tuning, maxFret, revision, grid);
  const key = JSON.stringify([revision, tuning, maxFret, grid, lane.handHolds || null]);
  const hit = issueCache.get(lane);
  if (hit && hit.key === key && sameNotes(hit.notes, lane.notes) && sameNumbers(hit.nums, lane.notes)) return hit.issues;
  const nums = noteNumbers(lane.notes);
  const issues = computeLaneIssues(lane, tuning, maxFret, revision, grid);
  issueCache.set(lane, { key, notes: lane.notes.slice(), nums, issues });
  return issues;
});

function computeLaneIssues(lane, tuning, maxFret, revision, grid) {
  const out = [];
  const outside = (n) => outOfFretboardRange(n.pitch, tuning, maxFret);
  const byBeat = new Map();
  const precise = (n) => n.preciseLength === true;
  // A position the note's technique cannot be played at, said with the reason. A
  // slide is said once, at the note it starts on.
  const misplaced = new Set(), columns = chordColumns(lane.notes);
  columns.forEach((_, i) => {
    for (const [n, limit] of placementLimits(columns, i, tuning, (m) => m.pos, maxFret)) {
      if (!Number.isInteger(n.pos?.string) || tuning[n.pos.string] + n.pos.fret !== n.pitch) continue;
      const fault = placementFault({ ...limit, from: null }, n.pitch, n.pos.string, tuning, maxFret);
      if (!fault) continue;
      misplaced.add(n);
      out.push({ ...issue("position", "warning", ISSUE_TEXT.position, [n]), help: because(ISSUE_TEXT.position, fault) });
    }
  });
  const holds = lane.handHolds?.length ? handAnchorsInForce(columns, lane.handHolds, undefined, handProfileForTuning(tuning)) : [];
  if (holds.length) for (const column of columns) {
    const active = handAnchorAt(holds, column.t0);
    if (!active) continue;
    for (const n of column.notes) {
      if (n.pos?.fret > 0 && (n.pos.fret - active.fret > 3 || n.pos.fret < active.fret))
        out.push(issue("handStretch", "note", ISSUE_TEXT.handStretch, [n]));
    }
  }
  // A chord with a note no fret reaches is that note's problem, said once, below; one
  // with a misplaced note is said above.
  for (const { notes, kind } of chordWarnings(lane, tuning, maxFret, revision)) if (!notes.some(outside) && !notes.some((n) => misplaced.has(n)))
    out.push({ ...issue("shape", kind === "stretch" ? "note" : "warning", SHAPE_WARNINGS[kind], notes), id: `editor.shape.${kind}` });
  for (const n of lane.notes) {
    if (!precise(n) && (offGrid(n.start, grid) || offGrid(n.end, grid)))
      out.push(issue("offGrid", "note", ISSUE_TEXT.offGrid, [n]));
    if (outside(n)) out.push(issue("outOfRange", "warning", ISSUE_TEXT.outOfRange, [n]));
    for (const b of stackedBends(n)) out.push(issue("bendStack", "warning", ISSUE_TEXT.bendStack, [n], b.time));
    const adapted = [n.slide?.startsWith("pick") && "pickSlide", n.fx?.ghost && "ghost", n.trill && "trill",
      n.grace && "grace", n.whammy && "whammy", n.ornament && "ornament", n.harmonic === "artificial" && "artificial"];
    for (const kind of adapted.filter(Boolean)) out.push(issue(kind, "note", ADAPTED_TEXT[kind], [n]));
    for (const kind of [...gpOnlyTechniques(n), ...droppedEffects(n)]) {
      // A beat's technique (a rasgueado on a chord) is one warning for the chord.
      const key = BEAT_TECHNIQUES.has(kind) ? `${kind}@${n.start}` : null, same = key && byBeat.get(key);
      if (same) same.notes.push(n);
      else { const found = issue(kind, GP_ONLY_NOTES.has(kind) ? "note" : "warning", GP_ONLY_TEXT[kind] || DROPPED_TEXT[kind], [n]); out.push(found); if (key) byBeat.set(key, found); }
    }
  }
  for (const notes of stackClusters(lane.notes)) out.push(issue("stack", "warning", ISSUE_TEXT.stack, notes));
  for (const members of shapeGroups(lane.notes).values()) {
    const fault = cachedGripFault(members, tuning, maxFret);
    if (fault) out.push({ ...issue("shapeGrip", "warning", ISSUE_TEXT.shapeGrip, members),
      title: `${SHAPE_KINDS[members[0].shapeKind]} notes are not one grip`, help: because(ISSUE_TEXT.shapeGrip, fault) });
  }
  return out.sort((a, b) => a.time - b.time);
}
