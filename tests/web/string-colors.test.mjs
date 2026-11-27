// Run: node tests/web/string-colors.test.mjs
import assert from 'node:assert/strict';
import { rsStringKey } from '../../web/string-colors.js';

const keys = (strings) => Array.from({ length: strings }, (_, i) => rsStringKey(i, strings));
assert.deepEqual(keys(6), ['string5', 'string4', 'string3', 'string2', 'string1', 'string0'], 'guitar: low E is red (0), high e purple (5)');
assert.deepEqual(keys(4), ['string3', 'string2', 'string1', 'string0'], 'bass: E red, A yellow, D blue, G orange');
assert.deepEqual(keys(7), ['string5', 'string4', 'string3', 'string2', 'string1', 'string0', 'stringLow'], 'seven: E to e keep theirs, the low B is teal');
assert.deepEqual(keys(8), ['string5', 'string4', 'string3', 'string2', 'string1', 'string0', 'stringLow', null], 'eight: nothing for the second added string');
assert.deepEqual([0, 1, 2, 3, 4].map((i) => rsStringKey(i, 5, 1)), ['string3', 'string2', 'string1', 'string0', 'stringLow'], 'five-string bass: the low B is teal');
assert.equal(rsStringKey(1.4, 6), 'string4', 'a string mid-lift counts as its nearest one');
console.log('string colours passed');
