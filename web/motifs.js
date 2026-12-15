// Motifs only label authored notes. They impose no fingering, timing, pitch,
// chord, or repeat constraints and remain meaningful with a single member.
// Notes sharing a motifId are one instance; instances of the same shape are one
// motif (motifShapes), whatever their time, pitch and place on the neck.
const validMotifId = value => typeof value === "string" && /^motif_(?:legacy_|v2_)?\d+$/.test(value);
export const motifLabel = id => `Motif #${id.split("_").at(-1)}`;
// A motif's own name rides on its notes (motifName), so save, undo and deletion
// need nothing extra; any member of any instance carrying one names the motif.
export const motifName = (ref, instances) =>
  instances.flatMap(instance => instance.notes).find(note => note.motifName)?.motifName || motifLabel(ref);
export function renameMotif(instances, name) {
  for (const instance of instances) for (const note of instance.notes) {
    if (name) note.motifName = name; else delete note.motifName;
  }
}

// The first format used the note/lane counter as its visible number. Upgrade
// those ids once, across the whole project (including written alternatives).
// v2 ids retain their numbers on later loads, even when earlier motifs are gone.
export function normalizeMotifIds(lanes) {
  const notes = [];
  const visit = list => {
    for (const note of list || []) {
      notes.push(note);
      visit(note.written);
    }
  };
  for (const lane of lanes) visit(lane.notes);
  let next = 1;
  for (const note of notes) {
    if (/^motif_v2_\d+$/.test(note.motifId || ''))
      next = Math.max(next, Number(note.motifId.split('_').at(-1)) + 1);
  }
  const replacements = new Map();
  for (const note of notes) {
    const id = note.motifId;
    if (!validMotifId(id) || id.startsWith('motif_v2_')) continue;
    if (!replacements.has(id)) replacements.set(id, `motif_v2_${next++}`);
    note.motifId = replacements.get(id);
  }
  return next;
}

export function motifGroups(notes) {
  const groups = new Map();
  for (const note of notes || []) {
    if (!validMotifId(note.motifId)) continue;
    if (!groups.has(note.motifId)) groups.set(note.motifId, []);
    groups.get(note.motifId).push(note);
  }
  return groups;
}

// The shape is the intervals and the rhythm in beats, not the notes' lengths.
const BEAT_TOLERANCE = 1 / 8;   // a copy snapped to the grid keeps its rhythm
function shapeOf(notes, beatAt) {
  const marks = notes.map(note => [note.pitch, beatAt(note.start)]).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const first = Math.min(...marks.map(mark => mark[1]));
  return marks.map(([pitch, beat]) => [pitch - marks[0][0], beat - first]);
}
const sameShape = (a, b) => a.length === b.length
  && a.every(([pitch, beat], i) => pitch === b[i][0] && Math.abs(beat - b[i][1]) <= BEAT_TOLERANCE);

// Instances (id -> notes) of motifs, arpeggios or handshapes by their shape:
// ref (the lowest-numbered instance's id) -> [{ id, notes }], in the order they are played.
export function byShape(groups, beatAt) {
  const number = id => Number(id.split("_").at(-1));
  const found = [];
  for (const [id, members] of [...groups].sort((a, b) => number(a[0]) - number(b[0]))) {
    const shape = shapeOf(members, beatAt), instance = { id, notes: members };
    const motif = found.find(item => sameShape(item.shape, shape));
    if (motif) motif.instances.push(instance); else found.push({ ref: id, shape, instances: [instance] });
  }
  const start = instance => Math.min(...instance.notes.map(note => note.start));
  return new Map(found.map(({ ref, instances }) => [ref, instances.sort((a, b) => start(a) - start(b))]));
}

export const motifShapes = (notes, beatAt) => byShape(motifGroups(notes), beatAt);

export function markMotif(notes, id) {
  if (!validMotifId(id)) return;
  for (const note of notes) note.motifId = id;
}

// Reuse an unambiguous, fully selected motif when adding more marked notes.
// Partial selections and selections spanning several motifs create a new one.
export function motifToExtend(notes, selected) {
  const selection = new Set(selected);
  const ids = new Set([...selection].map(note => note.motifId).filter(validMotifId));
  if (ids.size !== 1) return null;
  const [id] = ids;
  return notes.filter(note => note.motifId === id).every(note => selection.has(note)) ? id : null;
}

export function unmarkMotif(notes, id) {
  for (const note of notes) if (note.motifId === id) { delete note.motifId; delete note.motifName; }
}

export function migrateMotifs(notes) {
  for (const note of notes) {
    if (!validMotifId(note.motifId)) delete note.motifId;
    if (Array.isArray(note.written)) migrateMotifs(note.written);
  }
}
