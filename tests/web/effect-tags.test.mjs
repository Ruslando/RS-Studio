// Run: node tests/web/effect-tags.test.mjs
import assert from 'node:assert/strict';
import { effectRanges, effectTags } from '../../web/effect-tags.js';
import { noteTagWords, tagShort } from '../../web/note-effects.js';

const note = (start, end, ...tags) => ({ start, end, tags });
const tagsOf = (n) => n.tags;
const names = (ranges) => ranges.map((r) => `${r.name}x${r.chords.length}`);

const run = [note(0, .5, 'PM'), note(.5, 1, 'PM'), note(1, 1.5, 'PM'), note(1.5, 2)];
assert.deepEqual(names(effectRanges(run, tagsOf)), ['PMx3'], 'repeated palm mutes share one tag');
assert.equal(effectRanges(run, tagsOf)[0].t1, 1.5);

assert.deepEqual(names(effectRanges([note(0, .5, 'PM'), note(.5, 1), note(1, 1.5, 'PM')], tagsOf)), ['PMx1', 'PMx1'],
  'a plain note between two ends the run');
assert.deepEqual(names(effectRanges([note(0, .5, 'PM'), note(4, 4.5, 'PM')], tagsOf)), ['PMx1', 'PMx1'], 'a long rest ends it');
assert.deepEqual(names(effectRanges([note(0, .5, 'PM', '>'), note(.5, 1, 'PM')], tagsOf)), ['PMx2', '>x1'],
  'each tag runs on its own');
assert.equal(effectRanges([note(0, 1, 'PM'), note(0, 1, 'PM'), note(1, 2, 'PM')], tagsOf)[0].chords.length, 2,
  'a chord (same onset) is one column');
assert.deepEqual(effectRanges([], tagsOf), []);
{
  const { runs, blocks } = effectTags([note(0, .5, 'Slap', 'Pop'), note(.5, 1, 'Slap'), note(1, 1.5, 'PM'), note(1.5, 2, 'PM'), note(2, 2.5, 'PM')], tagsOf, undefined, 3);
  assert.deepEqual(runs.map((r) => r.name), ['PM'], 'a run of three shares one tag');
  assert.deepEqual(blocks.map((b) => b.names), [['Slap', 'Pop'], ['Slap']], 'shorter runs stay with their own notes, one block per note');
  const each = effectTags([note(0, .5, 'Slap'), note(.5, 1, 'Slap'), note(1, 1.5, 'Slap')], tagsOf);
  assert.equal(each.runs.length, 0, 'by default no run is shared');
  assert.deepEqual(each.blocks.map((b) => b.names), [['Slap'], ['Slap'], ['Slap']], 'each note carries its own tag');
}
{
  // Every name a note can carry has a short form no longer than the name; the long ones are much shorter.
  const everything = { fx: { hammer: true, palmMute: true, ghost: true, letRing: true, vibrato: true, staccato: true, accent: true, dead: true },
    grace: true, trill: true, tremPick: true, slap: 'pop', ornament: 'upperMordent', linkNext: true, ignore: true, fingerless: true,
    gripOnly: true, slide: 'shift', slideIn: 'inBelow', harmonic: 'artificial' };
  const words = [...noteTagWords(everything, { slide: true }), 'Pull-off', 'Legato slide', 'Tap', 'Slap', 'Natural harmonic', 'Pinch harmonic',
    'Lower Mordent', 'Turn', 'Inverted Turn', 'Slide'];
  for (const word of words) assert.ok(tagShort(word).length <= word.length, word);
  assert.equal(tagShort('Palm mute'), 'PM'); assert.equal(tagShort('Accent'), 'Acc.'); assert.equal(tagShort('Pop'), 'Pop');
  assert.equal(tagShort('Artificial harmonic'), 'AH');
  for (const word of words.filter((w) => w.length > 6)) assert.notEqual(tagShort(word), word, `${word} has a short form`);
}
console.log('effect tags passed');
