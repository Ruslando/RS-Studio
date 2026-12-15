// Effect tags stand above the notes, like chord names, instead of inside them: a note
// is rarely wide enough for its name and its effects both. Consecutive attacks that
// carry the same tag (a run of palm mutes) share one tag and one bracket.

// Notes sharing an onset are one column; `tagsOf(note)` lists the tags they carry.
// A tag's run continues while each next column carries it too and starts within `maxGap`
// of the previous one's end; a column without it, or a long rest, ends the run.
export function effectRanges(notes, tagsOf, maxGap = () => .25) {
  const columns = [];
  for (const note of [...notes].sort((a, b) => a.start - b.start)) {
    const last = columns.at(-1);
    if (last && Math.abs(note.start - last.t0) < 1e-6) { last.notes.push(note); last.t1 = Math.max(last.t1, note.end); }
    else columns.push({ t0: note.start, t1: note.end, notes: [note] });
  }
  for (const column of columns) column.tags = new Set(column.notes.flatMap(tagsOf));
  const ranges = [], open = new Map();   // tag -> its run still being extended
  for (const column of columns) {
    for (const [tag, run] of open) {
      const last = run.chords.at(-1);
      if (!column.tags.has(tag) || column.t0 - last.t1 > maxGap(column.t0) + 1e-6) open.delete(tag);
    }
    for (const tag of column.tags) {
      let run = open.get(tag);
      if (!run) { run = { name: tag, t0: column.t0, t1: column.t1, chords: [], notes: [] }; open.set(tag, run); ranges.push(run); }
      run.chords.push(column); run.notes.push(...column.notes); run.t1 = Math.max(run.t1, column.t1);
    }
  }
  return ranges.sort((a, b) => a.t0 - b.t0);
}

// A tag is shared only by a run of `minRun` attacks or more; the rest belong to their notes,
// so each column's remaining tags are stacked in one block: `{ names, column }`. Runs are off
// (every note carries its own tags); `RUN_MIN = 3` brings back one tag and bracket per run.
export const RUN_MIN = Infinity;
// Effects that hold across notes keep one tag and one dotted line for a run of this many (`runNames`).
export const RUN_NAMED_MIN = 3;
export function effectTags(notes, tagsOf, maxGap = () => .25, minRun = RUN_MIN, runNames = new Set()) {
  const runs = [], single = new Map();   // column -> tags left to the column itself
  for (const range of effectRanges(notes, tagsOf, maxGap)) {
    if (range.chords.length >= minRun || (runNames.has(range.name) && range.chords.length >= RUN_NAMED_MIN)) runs.push(range);
    else for (const column of range.chords) single.set(column, [...(single.get(column) || []), range.name]);
  }
  const blocks = [...single].map(([column, names]) => ({ column, names, t0: column.t0, notes: column.notes }));
  return { runs, blocks };
}
