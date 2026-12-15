import { findRepeats } from './repeats-core.js';
self.onmessage = ({ data }) => {
  const notes = Array.isArray(data) ? data : data.notes;
  const mode = Array.isArray(data) ? undefined : data.mode;
  const repeats = findRepeats(notes, undefined, { mode });
  self.postMessage(repeats.map(r => ({ ...(r.phraseLength > 0 ? { phraseLength: r.phraseLength,
    offsets: r.copies.map(c => c.notes[0].beat) } : {}), copies: r.copies.map(c => c.notes.map(({ note }) => note.id)) })));
};
