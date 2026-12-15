// A layer's tuning is named the same in the editor and the library: by its full name.
import assert from "node:assert/strict";
import { resolveTuning, tuningLabel } from "../../web/lane-tuning.js";

const named = (saved) => tuningLabel({ ...saved, tuning: resolveTuning(saved) });

assert.equal(named({ instrument: "guitar", tuning: "guitar6" }), "E Standard");
assert.equal(named({ instrument: "bass", tuning: "bass4" }), "E Standard");
assert.equal(named({ instrument: "guitar", tuning: "guitar7" }), "B Standard");
assert.equal(named({ instrument: "bass", tuning: "bass5" }), "B Standard");
assert.equal(named({ instrument: "electric", tuning: "ds_standard" }), "D# Standard");
assert.equal(named({ instrument: "electric", tuning: "drop_d" }), "Drop D");
// older projects saved no tuning: the instrument's default
assert.equal(named({ instrument: "bass" }), "E Standard");
// your own tuning was deleted since: its strings still name it, or show as notes
assert.equal(named({ instrument: "electric", tuning: "ct_gone", customTuning: "E4 B3 G3 D3 A2 E2" }), "E Standard");
assert.equal(named({ instrument: "electric", tuning: "ct_gone", customTuning: "B3 F#3 D3 A2 E2 A1" }), "A E A D F# B");

console.log("tuning-label: ok");
