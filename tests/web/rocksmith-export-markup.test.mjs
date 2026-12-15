import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

// Difficulty levels are part of every export now: neither dialog offers a switch,
// and the export cannot send one. Old projects that turned them off still get them.
const html = readFileSync(new URL('../../web/index.html', import.meta.url), 'utf8');
const exportSource = readFileSync(new URL('../../web/rocksmith-export.js', import.meta.url), 'utf8');

assert.doesNotMatch(html, /Dynamic difficulty|rsDynamicDifficulty|setRsDynamicDifficulty/);
assert.doesNotMatch(exportSource, /dynamicDifficulty|rsDynamicDifficulty|setRsDynamicDifficulty|\bLS_DD\b/);
console.log('Rocksmith export has no dynamic difficulty switch');
