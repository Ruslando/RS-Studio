"""Sustain tails follow the note value at the song's main tempo, not the raw length."""
import unittest

from rs_studio.rocksmith import chart

STANDARD = [64, 59, 55, 50, 45, 40]


def _tails(bpm, beats, tempo_map=None, gap=0.0):
    """Sustain of a run of notes `beats` long each, ended `gap` seconds early."""
    grid = {"bpm": bpm, "offset": 0.0, "tsNum": 4, "tsDen": 4, "tempoMap": tempo_map or []}
    step = 60.0 / bpm * beats
    notes = [{"start": 1 + i * 2 * step, "end": 1 + i * 2 * step + step - gap, "pitch": 45 + i % 5,
              "string": 5, "fret": i % 5} for i in range(8)]
    sng = chart.compile_track({"name": "G", "tuning": STANDARD, "notes": notes}, grid, 30.0).sng
    return [n.sustain > 0 for n in sng.levels[-1].notes]


class SustainTests(unittest.TestCase):
    def test_a_single_note_needs_half_a_second(self):
        self.assertTrue(all(_tails(60, 0.5)))
        self.assertFalse(any(_tails(120, 0.5)))
        self.assertTrue(all(_tails(120, 1)))
        self.assertFalse(any(_tails(160, 1)))

    def test_a_chord_needs_a_whole_second(self):
        def chord(beats):   # at 120 BPM
            return _sustains([_note(1, 1 + beats / 2, 5), _note(1, 1 + beats / 2, 4)])
        self.assertEqual(chord(1.5), [0.0])
        self.assertEqual(chord(2), [1.0])

    def test_a_short_bend_or_slide_keeps_its_written_length(self):
        for effect in ({"bend": "full"}, {"slide": "shift"}, {"slide": "outDown"}):
            with self.subTest(effect):
                notes = [{**_note(1, 1.45, 5), **effect}, _note(2, 3, 5, fret=7)]
                self.assertEqual(_sustains(notes)[0], 0.45)

    def test_the_short_end_of_a_linked_hold_keeps_its_tail(self):
        notes = [{**_note(1, 3, 5), "fx": {"vibrato": True}, "vibratoEnd": 0.8}]
        self.assertEqual(_sustains(notes), [1.6, 0.4])

    def test_a_few_ms_short_does_not_flip_the_note(self):
        self.assertTrue(all(_tails(120, 1, gap=0.008)))
        self.assertFalse(any(_tails(160, 1, gap=-0.008)), "nor does a few ms long")

    def test_a_brief_tempo_change_does_not_split_the_song(self):
        # 160 BPM with one short stretch at 100: quarters stay plain throughout.
        self.assertFalse(any(_tails(160, 1, tempo_map=[{"t": 3.0, "bpm": 100}, {"t": 5.0, "bpm": 160}])))


def _sustains(notes, bpm=120):
    grid = {"bpm": bpm, "offset": 0.0, "tsNum": 4, "tsDen": 4, "tempoMap": []}
    sng = chart.compile_track({"name": "G", "tuning": STANDARD, "notes": notes}, grid, 30.0).sng
    return [round(n.sustain, 4) for n in sng.levels[-1].notes]


def _note(start, end, string, fret=3):
    return {"start": start, "end": end, "pitch": STANDARD[5 - string] + fret, "string": string, "fret": fret}


class NoteGapTests(unittest.TestCase):
    # 120 BPM, 4/4: a measure is 2 s, so the gap is 1/32 of it, 62.5 ms.
    def test_a_tail_played_up_to_the_next_note_ends_a_32nd_early(self):
        self.assertEqual(_sustains([_note(1, 2, 5), _note(2, 3, 4)])[0], 0.9375)

    def test_a_tail_into_the_same_string_is_cut(self):
        self.assertEqual(_sustains([_note(1, 2.5, 5), _note(2, 3, 5, fret=5)])[0], 0.9375)

    def test_a_tail_ringing_over_other_strings_rings(self):
        self.assertEqual(_sustains([_note(1, 3, 5), _note(2, 3, 4)])[0], 2.0)

    def test_a_tail_ending_well_before_the_next_note_is_kept(self):
        self.assertEqual(_sustains([_note(1, 1.8, 5), _note(2, 3, 4)])[0], 0.8)


if __name__ == "__main__":
    unittest.main()
