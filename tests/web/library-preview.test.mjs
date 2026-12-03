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

// Verify fillPreview renders 2-line layer summary with resolved arrangement, tuning, capo, and note count
const previewPayload = {
  duration: 185,
  image: false,
  frames: 0,
  view: {},
  stem: null,
  stems: [],
  sections: [],
  export_version: 2,
  layers: [
    { name: "Main Guitar", color: "#6ee7b7", instrument: "electric", tuning: "guitar6", capo: 2, notes: 124 },
    { name: "Rhythm", color: "#70c0ff", instrument: "electric", tuning: "drop_d", capo: 0, rocksmithArrangement: "alt_rhythm", notes: 1 },
    { name: "Reference", color: "#f59e0b", instrument: "electric", tuning: "guitar6", tablatureEnabled: false, notes: 40 },
  ],
};

const stubEl = () => ({ getContext: () => ({}), addEventListener() {}, style: {}, classList: { toggle() {}, add() {}, remove() {} }, querySelector: () => null, querySelectorAll: () => [] });
globalThis.window = { devicePixelRatio: 1, addEventListener() {} };
globalThis.document = { getElementById: stubEl, createElement: stubEl, addEventListener() {} };
globalThis.fetch = async () => ({ ok: true, json: async () => previewPayload });

const { fillPreview } = await import("../../web/library-preview.js");

const pane = {
  dataset: {},
  innerHTML: "",
  classList: { toggle() {} },
  replaceChildren() { this.innerHTML = ""; },
  querySelector() { return null; },
};

await fillPreview(pane, { job: "job1", name: "Test Song", saved_at: "2026-12-03T12:00:00Z" });

assert.ok(pane.innerHTML.includes('<span class="lp-name">Main Guitar</span><span class="lp-n">124 notes</span><span class="lp-sub" title="Lead · E Standard · Capo 2">Lead · E Standard · Capo 2</span>'));
assert.ok(pane.innerHTML.includes('<span class="lp-name">Rhythm</span><span class="lp-n">1 note</span><span class="lp-sub" title="Alt Rhythm · Drop D">Alt Rhythm · Drop D</span>'));
assert.ok(pane.innerHTML.includes('<span class="lp-name">Reference</span><span class="lp-n">40 notes</span><span class="lp-sub" title="No export · E Standard">No export · E Standard</span>'));

console.log("library-preview markup and arrangement rendering passed");
