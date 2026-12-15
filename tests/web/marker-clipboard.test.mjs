import test from "node:test";
import assert from "node:assert/strict";
import {
  DRAGGABLE_MARKER_KINDS,
  landMarkers,
  markerDragPayload,
  markerPreviewLabel,
  markerRange,
} from "../../web/marker-clipboard-core.js";

test("pasted markers keep their spacing from the earliest one", () => {
  const out = landMarkers([{ kind: "section", t: 12 }, { kind: "tempo", t: 10 }], 30);
  assert.deepEqual(out.map((c) => [c.kind, c.t]), [["section", 32], ["tempo", 30]]);
});

test("a shift-click range takes both ends, in either order", () => {
  const flags = [1, 2, 3, 4].map((t) => ({ t }));
  assert.deepEqual(markerRange(flags, 3, 2).map((f) => f.t), [2, 3]);
  assert.deepEqual(markerRange(flags, 1, 4).length, 4);
});

test("draggable marker kinds include tempo, section, phrase, tone, and comment, excluding rocksmith events", () => {
  for (const kind of ["tempo", "section", "phrase", "tone", "comment"]) {
    assert.equal(DRAGGABLE_MARKER_KINDS.has(kind), true, `${kind} should be draggable`);
  }
  for (const kind of ["rocksmith", "crowd"]) {
    assert.equal(DRAGGABLE_MARKER_KINDS.has(kind), false, `${kind} should not be draggable`);
  }
});

test("markerDragPayload builds cloned payloads for draggable markers and ignores rocksmith events", () => {
  const tempo = markerDragPayload(
    { kind: "tempo", marker: { t: 0, bpm: 128, tsNum: 4, tsDen: 4, seg0: true, ref: {} } },
    16,
  );
  assert.deepEqual(tempo, { kind: "tempo", t: 16, bpm: 128, tsNum: 4, tsDen: 4, subdiv: 1 });

  const sourceTone = { id: "tone_1", t: 4, tone: "lead", toneData: { name: "Lead" } };
  const tone = markerDragPayload({ kind: "tone", marker: sourceTone }, 20);
  assert.deepEqual(tone, { kind: "tone", t: 20, tone: "lead", toneData: { name: "Lead" } });
  tone.toneData.name = "Changed";
  assert.equal(sourceTone.toneData.name, "Lead");

  const section = markerDragPayload(
    { kind: "section", marker: { id: "sec_1", t: 8, sectionType: "chorus", text: "Chorus" } },
    32,
  );
  assert.deepEqual(section, { kind: "section", t: 32, sectionType: "chorus", text: "Chorus" });

  const phrase = markerDragPayload(
    { kind: "phrase", marker: { id: "phr_1", t: 10, name: "Verse 1" } },
    40,
  );
  assert.deepEqual(phrase, { kind: "phrase", t: 40, name: "Verse 1" });

  const comment = markerDragPayload(
    { kind: "comment", marker: { id: "c_1", t: 2, pitch: 60, text: "Slide in" } },
    12.5,
    64,
  );
  assert.deepEqual(comment, { kind: "comment", t: 12.5, pitch: 64, text: "Slide in" });

  assert.equal(markerDragPayload({ kind: "rocksmith", code: "COUNT" }, 5), null);
  assert.equal(markerDragPayload({ kind: "crowd", marker: { id: "cr_1", code: "E3" } }, 5), null);
});

test("markerPreviewLabel strips the Start suffix from the initial tempo flag", () => {
  assert.equal(markerPreviewLabel({ kind: "tempo", name: "120 BPM · 4/4 · Start" }), "120 BPM · 4/4");
  assert.equal(markerPreviewLabel({ kind: "tempo", name: "140 BPM · 3/4" }), "140 BPM · 3/4");
  assert.equal(markerPreviewLabel({ kind: "section", name: "Chorus" }), "Chorus");
});
