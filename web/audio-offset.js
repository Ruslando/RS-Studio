// Where each audio layer sits on the song's timeline: song time = file time + stem.offset.
// Positive: the layer starts later (silence before it); negative: it starts earlier
// (its leading part lies before the song). The master layer (stems[0]) is the clock.
// No imports, so tests that mock everything else run it for real (mock-import.mjs).

export const stemOffset = (stem) => {
  const offset = Number(stem?.offset);
  return Number.isFinite(offset) ? offset : 0;
};
export const songTimeOf = (fileTime, stem) => fileTime + stemOffset(stem);
export const fileTimeOf = (songTime, stem) => songTime - stemOffset(stem);

export const masterOf = (state) => state?.stems?.[0] || null;
/** The layer the spectrogram shows. */
export const shownStem = (state) => state?.stems?.find((stem) => stem.id === state.curStem) || masterOf(state);
/** A layer's file length; the master's is the project's audio length. */
export const fileLength = (stem, state) => Number(stem?.spec?.duration) || Number(stem?.spectrogram?.duration)
  || Number(state?.audioDuration) || Number(state?.duration) || 0;
/** Where a layer's audio ends, in song time. */
export const audioEnd = (stem, state) => fileLength(stem, state) + stemOffset(stem);
/** The timeline's length: the master's file, plus the silence a later start puts before it. */
export const timelineLength = (state) => (Number(state?.audioDuration) || Number(state?.duration) || 0)
  + Math.max(0, stemOffset(masterOf(state)));
/** The spectrogram image's x for a song time (the image spans the shown layer's whole file). */
export const imageX = (t, width, state, stem = shownStem(state)) => {
  return fileTimeOf(t, stem) / (fileLength(stem, state) || 1) * width;
};

/** A grid detected on the master's file, in song time: markers before the song's 0
 * go, and a first beat before 0 steps forward by whole bars. */
export function gridInSongTime(grid, state) {
  const offset = stemOffset(masterOf(state));
  if (!offset) return grid;
  const bar = 60 / grid.bpm * grid.tsNum * 4 / grid.tsDen;
  let first = grid.offset + offset;
  if (first < 0) first += Math.ceil(-first / bar - 1e-9) * bar;
  return { ...grid, offset: first, tempoMap: (grid.tempoMap || []).map(m => ({ ...m, t: m.t + offset })).filter(m => m.t > 0) };
}
