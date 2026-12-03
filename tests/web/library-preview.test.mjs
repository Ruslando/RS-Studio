import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// Verify welcome screen markup: no top RS Studio header; compact Settings & Updates inside .welcome-start
const html = readFileSync(new URL("../../web/index.html", import.meta.url), "utf8")
  .replace(/<!--[\s\S]*?-->/g, "");
assert.ok(!html.includes('class="welcome-head"'), "welcome-head removed");
assert.match(
  html,
  /<section class="welcome-start"[\s\S]*?<div class="welcome-tools">[\s\S]*?id="welcomeSettingsBtn"[\s\S]*?id="welcomeUpdateBtn"[\s\S]*?<\/section>/,
  "Settings and Updates live at the bottom of .welcome-start",
);

// Verify fillPreview renders version badge in header, 2-column stem tags with tooltips, no .lp-foot, and 2-line layer summary
const previewPayload = {
  duration: 185,
  image: false,
  frames: 0,
  view: {},
  stem: "mix",
  stems: [
    { id: "bass", name: "Bass" },
    { id: "rhythm", name: "spin-instrumental_lrg_mt_0_rhythm-guitar" },
  ],
  sections: [],
  export_version: 2,
  layers: [
    { name: "Main Guitar", color: "#6ee7b7", instrument: "electric", tuning: "guitar6", capo: 2, notes: 124 },
    { name: "Rhythm", color: "#70c0ff", instrument: "electric", tuning: "drop_d", capo: 0, rocksmithArrangement: "alt_rhythm", notes: 1 },
    { name: "Reference", color: "#f59e0b", instrument: "electric", tuning: "guitar6", tablatureEnabled: false, notes: 40 },
  ],
};

const stubEl = () => ({
  getContext: () => ({}),
  addEventListener() {},
  setAttribute() {},
  style: {},
  classList: { toggle() {}, add() {}, remove() {} },
  querySelector: () => stubEl(),
  querySelectorAll: () => [],
});
globalThis.window = { devicePixelRatio: 1, addEventListener() {} };
globalThis.document = { getElementById: stubEl, createElement: stubEl, addEventListener() {} };
globalThis.Audio = class { paused = true; pause() {} addEventListener() {} };
globalThis.cancelAnimationFrame = () => {};
globalThis.requestAnimationFrame = () => 0;
globalThis.fetch = async () => ({ ok: true, json: async () => previewPayload });

const { fillPreview } = await import("../../web/library-preview.js");

const makePane = () => ({
  dataset: {},
  innerHTML: "",
  classList: { toggle() {} },
  replaceChildren() { this.innerHTML = ""; },
  querySelector: (sel) => sel === ".lp-spec canvas" ? null : stubEl(),
});

// 1. Without player (e.g. Open Project dialog): version badge in header, duration in subtitle, no .lp-foot
const modalPane = makePane();
await fillPreview(modalPane, { job: "job1", name: "Test Song", metadata: { artist: "Artist" }, export_version: 2, saved_at: "2026-12-03T12:00:00Z" });
assert.ok(modalPane.innerHTML.includes('<div class="lp-title-row"><b>Test Song</b><span class="lp-ver" title="Version 2">v2</span></div><span>Artist · 3:05</span>'));
assert.ok(!modalPane.innerHTML.includes("lp-foot"));
assert.ok(modalPane.innerHTML.includes('<span class="lp-tag" title="spin-instrumental_lrg_mt_0_rhythm-guitar">spin-instrumental_lrg_mt_0_rhythm-guitar</span>'));
assert.ok(modalPane.innerHTML.includes('<span class="lp-name">Main Guitar</span><span class="lp-n">124 notes</span><span class="lp-sub" title="Lead · E Standard · Capo 2">Lead · E Standard · Capo 2</span>'));
assert.ok(modalPane.innerHTML.includes('<span class="lp-name">Rhythm</span><span class="lp-n">1 note</span><span class="lp-sub" title="Alt Rhythm · Drop D">Alt Rhythm · Drop D</span>'));
assert.ok(modalPane.innerHTML.includes('<span class="lp-name">Reference</span><span class="lp-n">40 notes</span><span class="lp-sub" title="No export · E Standard">No export · E Standard</span>'));

// 2. With player (Home screen): player shows length, so header subtitle does not repeat 3:05
const homePane = makePane();
await fillPreview(homePane, { job: "job1", name: "Test Song", metadata: { artist: "Artist" }, export_version: 2, saved_at: "2026-12-03T12:00:00Z" }, { player: true });
assert.ok(homePane.innerHTML.includes('<div class="lp-title-row"><b>Test Song</b><span class="lp-ver" title="Version 2">v2</span></div><span>Artist</span>'));
assert.ok(!homePane.innerHTML.includes("Artist · 3:05"));
assert.ok(!homePane.innerHTML.includes("lp-foot"));

console.log("library-preview markup, version badge, stem tags, and arrangement rendering passed");
