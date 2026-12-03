import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const html = readFileSync(new URL("../../web/index.html", import.meta.url), "utf8")
  .replace(/<!--[\s\S]*?-->/g, "");

// 1. Transport controls come before Start/Length inputs inside .rs-preview-fields
assert.match(
  html,
  /<div class="rs-preview-fields">[\s\S]*?<div class="rs-preview-transport">[\s\S]*?<div class="rs-preview-inputs">[\s\S]*?id="rsPreviewStart"[\s\S]*?id="rsPreviewLength"/,
  "Preview transport sits on the left before Start and Length",
);

// 2. Verify timeField supports tenths precision (decimals: 1) and custom playhead callback
const listeners = new WeakMap();
const makeNode = (tag = "div") => {
  const node = {
    tagName: tag.toUpperCase(),
    children: [],
    attributes: {},
    style: {},
    value: "",
    disabled: false,
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute(k, v) { this.attributes[k] = v; },
    toggleAttribute(k, on) { if (on) this.attributes[k] = ""; else delete this.attributes[k]; },
    append(...kids) { this.children.push(...kids); },
    after(sibling) { this.nextSibling = sibling; },
    closest: () => null,
    getContext: () => ({}),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener(type, fn) {
      const map = listeners.get(this) || {};
      (map[type] ||= []).push(fn);
      listeners.set(this, map);
    },
    dispatchEvent(ev) {
      for (const fn of listeners.get(this)?.[ev.type] || []) fn(ev);
    },
  };
  return node;
};

globalThis.HTMLInputElement = class {
  _val = "";
  get value() { return this._val; }
  set value(v) { this._val = String(v); }
};
globalThis.MutationObserver = class { observe() {} };
globalThis.window = { devicePixelRatio: 1, addEventListener() {} };
globalThis.document = {
  activeElement: null,
  getElementById: () => makeNode("canvas"),
  createElement: (tag) => Object.assign(new HTMLInputElement(), makeNode(tag)),
  addEventListener() {},
};

const { timeField } = await import("../../web/time-field.js");

let customPlayhead = 79.74;
const source = Object.assign(new HTMLInputElement(), makeNode("input"));
source.value = "79.7";

timeField(source, { decimals: 1, playhead: () => customPlayhead });

const wrap = source.nextSibling;
assert.ok(wrap, "timefield wrapper mounted after input");
const [minBox, secBox, playheadBtn] = wrap.children;
const minInput = minBox.children[0], secInput = secBox.children[0];

assert.equal(minInput.value, "1");
assert.equal(secInput.value, "19.7");

// Changing minutes & seconds updates the underlying seconds value cleanly without format errors
minInput.value = "2";
secInput.value = "5.4";
secInput.dispatchEvent(new Event("change"));
assert.equal(source.value, "125.4");
assert.equal(secInput.value, "05.4");

// Clicking Set to playhead reads the preview's own playhead rounded to 0.1s
customPlayhead = 42.36;
playheadBtn.dispatchEvent(new Event("click"));
assert.equal(source.value, "42.4");
assert.equal(minInput.value, "0");
assert.equal(secInput.value, "42.4");

console.log("Preview transport order and tenths timeField verified");
