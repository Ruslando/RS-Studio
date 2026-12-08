// Renaming a reference, motif or grip shape, from its artifact row or its label on the stage.
// One undoable step; an empty name returns to the numbered default.
import { commit, snapshotEdit } from "./edit-history.js";
import { byShape, motifGroups, motifLabel, motifName, renameMotif } from "./motifs.js";
import { paneValue } from "./artifact-state.js";
import { laneClock } from "./reference-clock.js";
import { SHAPE_KINDS, renameShape, shapeChord, shapeDefaultName, shapeGroups, shapeTakesName } from "./shapes.js";
import { refreshSaveState } from "./save-state.js";
import { refName } from "./references.js";
import { draw } from "./repaint.js";
import { toast } from "./notify.js";

const shapeNotes = (lane, id) => shapeGroups(lane.notes).get(id) || [];

// A layer's motifs, arpeggios or handshapes (`kind`), each with its instances (byShape).
export function laneGroups(lane, kind) {
  const groups = !lane ? new Map() : kind === "motif" ? motifGroups(lane.notes)
    : new Map([...shapeGroups(lane.notes)].filter(([, notes]) => notes[0].shapeKind === kind));
  return groups.size ? byShape(groups, laneClock(lane).beatAt) : groups;
}
// The motif an instance belongs to: [ref, instances].
const motifOf = (lane, id) => [...laneGroups(lane, "motif")].find(([, list]) => list.some((m) => m.id === id)) || [id, []];

export function artifactName(kind, lane, ref) {
  if (kind === "motif") return motifName(...motifOf(lane, ref));
  if (kind === "shape") return shapeChord(shapeNotes(lane, ref));
  if (kind === "reference") return refName(lane.refBoxes?.[ref], ref);
  // An arpeggio's or handshape's row: the chord of the instance it shows, else its place in the list.
  const grips = laneGroups(lane, kind), shown = grips.get(ref)?.[Number(paneValue(lane.id, `instance:${kind}:${ref}`)) || 0];
  return (shown && shapeChord(shown.notes)) || `${SHAPE_KINDS[kind]} #${[...grips.keys()].indexOf(ref) + 1}`;
}

function setName(kind, lane, ref, name) {
  const prev = snapshotEdit();
  if (kind === "motif") renameMotif(motifOf(lane, ref)[1], name);
  else if (kind === "shape") renameShape(lane.notes, ref, name);
  else if (lane.refBoxes?.[ref]) {
    if (name) lane.refBoxes[ref].name = name; else delete lane.refBoxes[ref].name;
  }
  commit(prev); refreshSaveState(); draw();
}

// A text field laid over `rect` (client px). Enter or leaving commits, Escape cancels.
export function beginArtifactRename(kind, lane, ref, rect) {
  if (kind === "reference" && lane.refBoxes?.[ref]?.locked) return;
  if (kind === "shape" && !shapeTakesName(shapeNotes(lane, ref))) {
    toast("A shape of two notes takes no name", 2200);
    return;
  }
  const input = document.createElement("input");
  input.type = "text"; input.className = "artifact-rename";
  input.value = artifactName(kind, lane, ref);
  // A shape's default is its chord, so clearing the field or typing that chord
  // returns to the automatic name.
  input.placeholder = kind === "motif" ? motifLabel(motifOf(lane, ref)[0])
    : kind === "shape" ? shapeDefaultName(shapeNotes(lane, ref)) : `Reference #${ref}`;
  input.setAttribute("aria-label", "Name");
  input.style.left = rect.left + "px"; input.style.top = rect.top + rect.height / 2 + "px";
  input.style.width = Math.max(160, rect.width) + "px";
  let done = false;
  const finish = (save) => {
    if (done) return; done = true;
    const name = input.value.trim(), defaultName = input.placeholder;
    input.remove();
    if (save && name !== artifactName(kind, lane, ref)) setName(kind, lane, ref, name === defaultName ? "" : name);
  };
  input.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    else if (e.key === "Escape") { e.preventDefault(); finish(false); }
  });
  input.addEventListener("blur", () => finish(true));
  document.body.append(input);
  input.focus(); input.select();
}
