// Pure helpers for marker-clipboard.js and marker drag-and-drop.

export const DRAGGABLE_MARKER_KINDS = new Set(["tempo", "section", "phrase", "tone", "comment"]);

// The copied flags with the earliest one at `at`, the rest at their distance from it.
export function landMarkers(clip, at) {
  const first = Math.min(...clip.map((c) => c.t));
  return clip.map((c) => ({ ...c, t: at + c.t - first }));
}

// The flags from time a to time b, both included, in either order.
export function markerRange(flags, a, b) {
  const lo = Math.min(a, b) - 1e-6, hi = Math.max(a, b) + 1e-6;
  return flags.filter((f) => f.t >= lo && f.t <= hi);
}

// Cloned payload for dropping a copy of a single marker artifact at `at` (and `pitch` for comments).
export function markerDragPayload(entry, at, pitch = null) {
  if (!entry || !DRAGGABLE_MARKER_KINDS.has(entry.kind)) return null;
  if (entry.kind === "tempo") {
    const { bpm, tsNum, tsDen, subdiv } = entry.marker;
    return { kind: "tempo", t: at, bpm, tsNum, tsDen, subdiv: subdiv || 1 };
  }
  if (entry.kind === "comment") {
    return { kind: "comment", t: at, pitch, text: String(entry.marker?.text || "") };
  }
  const { id, ...rest } = entry.marker;
  return { ...structuredClone(rest), kind: entry.kind, t: at };
}

// Preview label for a dragged marker flag (a dropped copy of the start tempo is a regular tempo flag).
export function markerPreviewLabel(entry) {
  if (!entry) return "";
  if (entry.kind === "tempo") return entry.name.replace(/ · Start$/, "");
  return entry.name;
}
