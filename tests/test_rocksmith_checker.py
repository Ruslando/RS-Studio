"""The port of DLC Builder's arrangement checker (rocksmith/checker.py).

Parity with DLC Builder itself was established by building packages and running
Rocksmith2014.NET's own checker on them; these tests pin the cases down. The
first group goes through the exporter, the second builds SNG data by hand for
the issues the exporter cannot produce on its own.
"""
import json
import unittest

from rs_studio.rocksmith import builder, checker
from rs_studio.rocksmith import sng as S
from rs_studio.rocksmith.psarc import read_psarc

GUITAR = [64, 59, 55, 50, 45, 40]


def _note(start, end, string, fret, **effects):
    """string: 1 = highest, as the export spec has it."""
    return {"start": start, "end": end, "pitch": GUITAR[string - 1] + fret,
            "string": string, "fret": fret, **effects}


def _spec(notes, lead=0, **track):
    return {"metadata": {"title": "Song", "artist": "Band"},
            "grid": {"bpm": 120, "offset": 0.0, "tsNum": 4, "tsDen": 4},
            "duration": 20.0,
            "tracks": [{"name": "Gtr", "tuning": GUITAR, "notes": notes, **track}],
            "rocksmith": {"arrangements": [{"track": 0, "kind": "lead"}], "leadingSilence": lead}}


def _codes(spec):
    [found] = builder.check_spec(spec)
    return [(i["code"], i["time"]) for i in found["issues"]]


class ThroughTheExporter(unittest.TestCase):
    def test_check_reports_each_notes_exported_tail_in_editor_time(self):
        # A half second gets a single note a tail, a quarter of one does not; chords report each string.
        spec = _spec([_note(2.0, 2.5, 1, 5), _note(3.0, 3.25, 1, 5),
                      _note(4.0, 5.0, 1, 5), _note(4.0, 5.0, 2, 5)], lead=10)
        [found] = builder.check_spec(spec)
        self.assertEqual(sorted(found["tails"]),
                         [[2.0, 5, 0.5], [3.0, 5, 0.0], [4.0, 4, 1.0], [4.0, 5, 1.0]])

    def test_generated_end_follows_audio_instead_of_last_note(self):
        arr = _compiled([_note(2.0, 2.125, 1, 5)])
        end = next(pi.start_time for pi in arr.phrase_iterations if arr.phrases[pi.phrase_id].name == "END")
        self.assertAlmostEqual(end, 25.0)  # 20 seconds of audio + 5 second lead-in

    def test_a_note_after_the_original_audio_is_still_reported_without_an_end_marker(self):
        spec = _spec([_note(19.0, 19.5, 3, 5), _note(21.0, 21.5, 3, 5)], lead=10)
        codes = _codes(spec)
        self.assertNotIn(("I39", 19.0), codes)
        self.assertIn(("I39", 21.0), codes)

    def test_an_end_marker_past_the_audio_cannot_hide_a_note_after_it(self):
        spec = _spec([_note(24.5, 24.8, 3, 5)], lead=10,
                     sections=[{"t": 25.0, "sectionType": "end"}])
        self.assertIn(("I39", 24.5), _codes(spec))

    def test_explicit_song_end_drives_the_checker_with_lead_in(self):
        for lead in (0, 5):
            with self.subTest(lead=lead):
                spec = _spec([_note(2, 2.125, 1, 5), _note(8, 8.125, 1, 7)], lead=lead)
                spec["songEnd"] = 7.5
                codes = _codes(spec)
                self.assertIn(("I16", 8.0), codes)
                self.assertIn(("I39", 8.0), codes)
                spec["songEnd"] = 10
                self.assertNotIn("I16", [code for code, _ in _codes(spec)])
                self.assertNotIn("I39", [code for code, _ in _codes(spec)])

    def test_end_section_sets_exact_terminal_time_without_becoming_riff(self):
        sections = [{"t": 7.537, "text": "End", "sectionType": "end"}]
        for lead in (0, 5):
            with self.subTest(lead=lead):
                built = _built([_note(2, 2.125, 1, 5), _note(8, 8.125, 1, 7)], lead=lead, sections=sections)
                arr = built.compiled.sng
                end = next(pi.start_time for pi in arr.phrase_iterations if arr.phrases[pi.phrase_id].name == "END")
                self.assertAlmostEqual(end, 7.537 + lead)
                self.assertFalse(any('not recognized' in text for text in built.compiled.warnings))
                spec = _spec([_note(2, 2.125, 1, 5), _note(8, 8.125, 1, 7)], lead=lead, sections=sections)
                self.assertIn(("I39", 8.0), _codes(spec))
                self.assertIn(("I16", 8.0), _codes(spec))
                spec["tracks"][0]["sections"] = [{"t": 10.123, "text": "End", "sectionType": "end"}]
                self.assertNotIn("I39", [code for code, _ in _codes(spec)], 'own-timing End takes precedence')

    def test_short_last_note_on_measure_boundary_precedes_generated_end(self):
        for chord in (False, True):
            for lead in (0, 5):
                with self.subTest(chord=chord, lead=lead):
                    notes = [_note(2.0, 2.125, 1, 5), _note(4.0, 4.125, 1, 7)]
                    if chord:
                        notes.append(_note(4.0, 4.125, 2, 7))
                    spec = _spec(notes, lead=lead, toneMarkers=[{"t": 0.0, "tone": "lead"}])
                    codes = [code for code, _ in _codes(spec)]
                    self.assertNotIn("I16", codes, "generated No Guitar must start after the last onset")
                    self.assertNotIn("I39", codes, "generated END must start after the last onset")

    def test_the_export_keeps_the_first_phrase_empty(self):
        """However little silence is asked for, the first note leaves an empty COUNT measure."""
        notes = [_note(0.0, 0.5, 6, 3), _note(4.0, 4.5, 6, 5)]
        self.assertNotIn("I25", [c for c, _ in _codes(_spec(notes))])

    def test_times_come_back_in_editor_time(self):
        notes = [_note(2.0, 2.5, 4, 5), _note(4.0, 4.5, 3, 12, harmonic="natural", bend="full")]
        spec = _spec(notes, lead=5, toneMarkers=[{"t": 4.0, "tone": "lead"}])
        codes = _codes(spec)
        self.assertIn(("I35", 4.0), codes)
        # The switch on that note's onset goes out just ahead of it.
        self.assertNotIn("I15", [code for code, _ in codes])

    def test_content_issues(self):
        notes = [
            _note(2.0, 2.5, 3, 5), _note(2.5, 3.0, 3, 5, fx={"hammer": True}),   # I31
            _note(4.0, 5.0, 3, 12, harmonic="natural", bend="full"),             # I35
            _note(6.5, 7.0, 4, 5),                                               # I16
            _note(8.0, 9.0, 4, 7),
        ]
        spec = _spec(notes, lead=5, sections=[
            {"t": 2.0, "sectionType": "riff"}, {"t": 6.0, "sectionType": "noguitar"},
            {"t": 8.0, "sectionType": "riff"}])
        codes = _codes(spec)
        for expected in [("I31", 2.5), ("I35", 4.0), ("I16", 6.5)]:
            self.assertIn(expected, codes)

    def test_one_failing_arrangement_does_not_hide_the_others(self):
        spec = _spec([_note(2.0, 2.5, 6, 3)])
        spec["tracks"].append({"name": "Empty", "tuning": GUITAR, "notes": []})
        spec["rocksmith"]["arrangements"].append({"track": 1, "kind": "rhythm"})
        lead, rhythm = builder.check_spec(spec)
        self.assertIsNone(lead["error"])
        self.assertEqual(rhythm["errorId"], "export.no-voiced-notes")
        self.assertIn("No playable notes to export", rhythm["error"])

    def test_the_check_marks_the_crowd_events_it_added(self):
        spec = _spec([_note(2.0, 2.5, 6, 3)], lead=5)
        spec["tracks"][0]["crowdEvents"] = [{"t": 1.0, "code": "e2"}]
        [found] = builder.check_spec(spec)
        crowd = {(round(e["t"], 3), e["code"]): e.get("auto", False) for e in found["events"] if e["code"] in ("e0", "e1", "e2", "E3")}
        self.assertEqual(crowd[(1.0, "e2")], False, "the layer's own")
        self.assertTrue(crowd[(2.6, "E3")], "the export's intro applause")

    def test_export_warnings_carry_the_issues_in_editor_time(self):
        notes = [_note(4.0, 5.0, 3, 12, harmonic="natural", bend="full")]
        spec = _spec(notes)
        spec["rocksmith"]["validate"] = False
        _, warnings, _ = builder.build_cdlc(spec, None, _wems=(b"a", b"b"), _song_length=20.0)
        self.assertIn("Lead: I35 at 0:04.000: Rocksmith: Natural harmonic with bend", warnings)

    def test_an_issue_stops_the_export_until_ignored_or_the_check_is_off(self):
        """As DLC Builder's release build: fix it, ignore its code, or turn the check off."""
        notes = [_note(4.0, 5.0, 3, 12, harmonic="natural", bend="full")]
        build = lambda spec: builder.build_cdlc(spec, None, _wems=(b"a", b"b"), _song_length=20.0)
        with self.assertRaisesRegex(ValueError, r"I35"):
            build(_spec(notes))
        ignored = _spec(notes)
        ignored["rocksmith"]["ignoredIssues"] = ["I35"]
        self.assertIn("Lead: I35 at 0:04.000: Rocksmith: Natural harmonic with bend", build(ignored)[1])


def _chord(start, end, frets_lo_hi, **effects_by_string):
    """frets low->high like '022000'; effects keyed 's1'..'s6' (1 = highest)."""
    return [_note(start, end, 6 - i, int(f), **effects_by_string.get(f"s{6 - i}", {}))
            for i, f in enumerate(frets_lo_hi) if f != "x"]


def _built(notes, lead=5, kind="lead", **track):
    """What the export would ship for one lane."""
    spec = builder._with_lead_in(_spec(notes, lead, **track), lead)
    return builder._compile_arrangement(spec, spec["tracks"][0], {"kind": kind}, 20.0 + lead, "KEY", [])


def _compiled(notes, lead=5, **track):
    return _built(notes, lead, **track).compiled.sng


class ExporterFixes(unittest.TestCase):
    """Problems DLC Builder found in our packages, fixed at the source."""

    def test_chord_fingers_are_the_editors(self):
        """Em as the editor fingers it (2 and 3); open strings carry no finger (0 would be the thumb)."""
        em = _chord(2.0, 3.0, "022000", s5={"finger": 2}, s4={"finger": 3})
        song = _compiled(em)
        self.assertEqual(song.chords[0].fingers, [-1, 2, 3, -1, -1, -1])
        self.assertNotIn("I28", [c for c, _ in _codes(_spec(em, lead=5))])
        # The same grip fingered another way is another chord template. Difficulty
        # levels may add easier voicings after the editor's own.
        other = _chord(4.0, 5.0, "022000", s5={"finger": 1}, s4={"finger": 2})
        song = _compiled(em + other)
        self.assertEqual([c.fingers[1:3] for c in song.chords[:2]], [[2, 3], [1, 2]])

    def test_a_chosen_thumb_is_rocksmiths_thumb(self):
        """D/F# with the thumb on the low E: finger 0 there, -1 on the open D."""
        d = _chord(2.0, 3.0, "2x0232", s6={"finger": 0}, s3={"finger": 1}, s2={"finger": 3}, s1={"finger": 2})
        self.assertEqual(_compiled(d).chords[0].fingers, [0, -1, -1, 1, 3, 2])
        self.assertNotIn("I28", [c for c, _ in _codes(_spec(d, lead=5))])

    def test_a_chord_without_fingers_is_reported(self):
        warnings = []
        spec = builder._with_lead_in(_spec(_chord(2.0, 3.0, "022000")), 5)
        built = builder._compile_arrangement(spec, spec["tracks"][0], {"kind": "lead"}, 25.0, "KEY", warnings)
        self.assertEqual(built.compiled.sng.chords[0].fingers, [-1] * 6)
        self.assertIn(("finger", 7.0), built.compiled.fixes)

    def test_every_phrase_starts_with_an_anchor(self):
        # One hand position across two phrases (120 BPM: a phrase every 8 measures = 16 s).
        notes = [_note(2.0 + i, 2.5 + i, 3, 5) for i in range(20)]
        song = _compiled(notes, phraseBoundaries=[{"t": 10.0}])
        starts = [round(pi.start_time, 3) for pi in song.phrase_iterations]
        anchors = [round(a.start_time, 3) for a in song.levels[0].anchors]
        for start in starts[1:-1]:
            self.assertIn(start, anchors)

    def test_repeated_chords_restart_their_shape_at_a_phrase(self):
        chords = [n for i in range(12) for n in _chord(2.0 + i, 2.9 + i, "x355xx")]
        spec = _spec(chords, lead=5, phraseBoundaries=[{"t": 8.0}])
        codes = [c for c, _ in _codes(spec)]
        self.assertFalse({"I21", "I22"} & set(codes), codes)
        song = _compiled(chords, phraseBoundaries=[{"t": 8.0}])
        self.assertEqual(len(song.levels[0].handshapes), 2)

    def test_short_vibrato_and_tremolo_keep_a_tail(self):
        notes = [_note(2.0, 2.1, 3, 7, fx={"vibrato": True}), _note(3.0, 3.1, 3, 7, tremPick=True),
                 *_chord(4.0, 4.1, "x355xx", s4={"fx": {"vibrato": True}})]
        self.assertNotIn("I40", [c for c, _ in _codes(_spec(notes, lead=5))])
        sustains = [round(n.sustain, 3) for n in _compiled(notes).levels[0].notes]
        self.assertEqual(sustains, [0.1, 0.1, 0.1])

    def test_unscorable_notes_are_ignored(self):
        notes = [_note(2.0, 3.0, 3, 7, harmonic="natural"),       # held 7th fret harmonic
                 _note(4.0, 4.5, 1, 23),                          # fret 23
                 _note(6.0, 6.5, 2, 21), _note(6.0, 6.5, 1, 23),  # chord reaching fret 23
                 _note(8.0, 9.0, 3, 7, harmonic="pinch"),         # pinch: scored
                 _note(10.0, 10.5, 3, 5)]
        song = _compiled(notes)
        ignored = [bool(n.mask & S.IGNORE) for n in song.levels[0].notes]
        self.assertEqual(ignored, [True, True, True, False, False])
        self.assertEqual(song.metadata.max_notes_and_chords_real, 2.0)
        self.assertEqual(sum(song.levels[0].notes_in_pi_excl_ignored), 2)
        self.assertNotIn("I13", [c for c, _ in _codes(_spec(notes, lead=5))])

    def test_legato_slide_into_a_chord_links_to_its_note(self):
        # As EOF writes it: the chord goes out as single notes, so the slide's target is a Child.
        notes = [_note(2.0, 2.5, 3, 5, slide="legato"), *_chord(3.0, 4.0, "x02270")]
        [found] = builder.check_spec(_spec(notes, lead=5))
        self.assertEqual([i["code"] for i in found["issues"] if i["code"] not in ("hand", "finger")], [])
        source, *rest = _compiled(notes).levels[0].notes
        self.assertTrue(source.mask & S.SLIDE and source.mask & S.PARENT)
        self.assertEqual(source.slide_to, 2)     # the G string of x02270
        self.assertEqual(len(rest), 5, "the chord's five notes, one by one")
        self.assertEqual([n.parent_prev_note for n in rest].count(0), 1)

    def test_the_check_reports_the_silence_the_package_starts_with(self):
        # The editor shows it: ten seconds, or two measures when they need more.
        [found] = builder.check_spec(_spec([_note(12.0, 12.5, 3, 5)], lead=5))
        self.assertEqual(found["leadIn"], 10.0)
        [found] = builder.check_spec(_spec([_note(2.0, 2.5, 3, 5)], lead=0))
        self.assertEqual(found["leadIn"], 10.0)
        slow = _spec([_note(2.0, 2.5, 3, 5)], lead=0)
        slow["grid"] = {"bpm": 20, "offset": 0.0, "tsNum": 4, "tsDen": 4}
        [found] = builder.check_spec(slow)
        self.assertEqual(found["leadIn"], 24.0)    # two 12 s measures

    def test_the_silence_ends_with_a_count_in_measure(self):
        # As EOF's Add silence: a high tick on the downbeat of the measure before
        # the song's first beat, low ticks on the rest; COUNT a measure before.
        [found] = builder.check_spec(_spec([_note(12.0, 12.5, 3, 5)], lead=10))
        self.assertEqual(found["count"], -4.0)
        ticks = [e for e in found["events"] if e["code"] in ("B0", "B1")]
        self.assertEqual(ticks, [{"t": -2.0, "code": "B0"}, {"t": -1.5, "code": "B1"},
                                 {"t": -1.0, "code": "B1"}, {"t": -0.5, "code": "B1"}])
        song = _compiled([_note(12.0, 12.5, 3, 5)], lead=10)
        self.assertEqual([code for _, code in song.events if code in ("B0", "B1")], ["B0", "B1", "B1", "B1"])

    def test_a_count_in_even_when_no_silence_is_asked_for(self):
        [found] = builder.check_spec(_spec([_note(12.0, 12.5, 3, 5)], lead=0))
        self.assertEqual(found["count"], -4.0)
        self.assertEqual([e["t"] for e in found["events"] if e["code"] in ("B0", "B1")], [-2.0, -1.5, -1.0, -0.5])

    def test_a_slide_off_its_string_is_shown_where_it_is(self):
        notes = [_note(2.0, 2.5, 3, 5, slide="shift"), _note(2.5, 3.0, 2, 7)]
        [found] = builder.check_spec(_spec(notes, lead=5))
        self.assertIn(("slide", 2.0), [(i["code"], i["time"]) for i in found["issues"]])

    def test_dead_notes_leave_chords_that_are_not_muted(self):
        partly = _chord(2.0, 3.0, "355xxx") + [_note(2.0, 3.0, 3, 5, fx={"dead": True})]
        fully = _chord(4.0, 5.0, "355xxx", s6={"fx": {"dead": True}}, s5={"fx": {"dead": True}},
                       s4={"fx": {"dead": True}})
        [found] = builder.check_spec(_spec(partly + fully, lead=5))
        self.assertEqual([(i["code"], i["time"], i["title"], i["important"]) for i in found["issues"]
                          if i["code"] not in ("hand", "finger")],
                         [("I29", 2.0, "Rocksmith: Dead note removed from the chord", False)])
        song = _compiled(partly + fully)
        first, second = song.levels[0].notes
        self.assertEqual(song.chords[first.chord_id].frets, [3, 5, 5, -1, -1, -1])
        self.assertTrue(second.mask & S.FRETHANDMUTE, "a fully muted chord stays")

    def test_bend_points_at_the_same_moment_collapse(self):
        notes = [_note(2.0, 3.0, 3, 7, bend="custom", bendPoints=[[0, 0], [0.5, 2], [0.5, 2], [0.5004, 1], [1, 2]])]
        self.assertNotIn("I34", [c for c, _ in _codes(_spec(notes, lead=5))])
        values = _compiled(notes).levels[0].notes[0].bend_values
        self.assertEqual([(round(b.time, 3), b.step) for b in values], [(7.5, 2.0), (8.0, 2.0)])

    def test_bend_step_counts_semitones(self):
        """RS `step` is in semitones, as EOF writes it: a full bend is 2.0, not 1.0."""
        notes = [_note(2.0, 3.0, 3, 7, bend="full"), _note(4.0, 5.0, 3, 7, bend="half")]
        full, half = _compiled(notes).levels[0].notes
        self.assertEqual((max(b.step for b in full.bend_values), full.max_bend), (2.0, 2.0))
        self.assertEqual((max(b.step for b in half.bend_values), half.max_bend), (1.0, 1.0))

    def test_hand_positions_are_the_editors(self):
        """Every hand position comes from the editor; the export only translates it."""
        hands = [5, 5, 10, 10, 2]
        notes = [_note(2.0 + i * 0.5, 2.4 + i * 0.5, 2, fret, hand=hand)
                 for i, (fret, hand) in enumerate(zip([5, 8, 12, 14, 2], hands))]
        anchors = _compiled(notes).levels[0].anchors
        self.assertEqual([(round(a.start_time, 3), a.fret, a.width) for a in anchors],
                         [(7.0, 5, 4), (8.0, 10, 5), (9.0, 2, 4)],   # 5 s of lead-in
                         "a position where the hand moves, four frets wide or as far as a note reaches")
        song = _compiled(notes)
        for note, hand in zip(song.levels[0].notes, hands):
            self.assertEqual(note.anchor_fret, hand)

    def test_hand_positions_count_from_the_nut_and_start_every_phrase(self):
        notes = [_note(2.0, 2.4, 2, 3, hand=3), _note(9.0, 9.4, 2, 3, hand=3)]
        song = _compiled(notes, capo=2, phraseBoundaries=[{"t": 8.0}])
        self.assertEqual([(round(a.start_time, 3), a.fret) for a in song.levels[0].anchors],
                         [(7.0, 5), (13.0, 5)], "capo added; the phrase at 8 s (13 s after the lead-in) starts with the hand in force")

    def test_a_note_without_a_hand_is_reported(self):
        built = builder._compile_arrangement(_spec([_note(2.0, 2.4, 2, 5)]),
                                             _spec([_note(2.0, 2.4, 2, 5)])["tracks"][0],
                                             {"track": 0, "kind": "lead"}, 20.0, "KEY", warnings := [])
        self.assertEqual(built.compiled.sng.levels[0].anchors[0].fret, 5)
        self.assertIn("hand", [code for code, _ in built.compiled.fixes])

    def test_slide_out_ends_before_the_next_position(self):
        notes = [_note(2.0, 2.5, 1, 3, slide="outUp"), _note(2.5, 3.0, 1, 12)]
        self.assertNotIn("I23", [c for c, _ in _codes(_spec(notes, lead=5))])
        # 1/32 of a 2 s measure before the next note, like every tail (chart._leave_note_gaps).
        self.assertAlmostEqual(_compiled(notes).levels[0].notes[0].sustain, 0.4375)

    def test_low_tunings_stay_low(self):
        """A standard is seven steps down, not five up."""
        a_std = [p - 7 for p in GUITAR]
        notes = [{"start": 2.0, "end": 2.5, "pitch": a_std[5], "string": 6, "fret": 0}]
        self.assertEqual(_compiled(notes, tuning=a_std).metadata.tuning, (-7,) * 6)

    def test_low_bass_gets_dlc_builders_low_tuning_fix(self):
        b_std = [38, 33, 28, 23]
        notes = [{"start": 2.0, "end": 2.5, "pitch": 23, "string": 4, "fret": 0},
                 {"start": 3.0, "end": 3.5, "pitch": 28, "string": 4, "fret": 5},
                 {"start": 3.0, "end": 3.5, "pitch": 35, "string": 3, "fret": 7}]
        built = _built(notes, kind="bass", tuning=b_std)
        self.assertEqual(built.compiled.sng.metadata.tuning, (7,) * 6)
        self.assertEqual(built.cent_offset, -1200.0)
        self.assertEqual([i for i in built.issues() if i.code not in ("hand", "finger")], [])
        # Template pitches follow the reported tuning, as DLC Builder writes them.
        self.assertEqual(built.compiled.sng.chords[0].notes, [40, 47, -1, -1, -1, -1])
        spec = _spec(notes, lead=5, tuning=b_std)
        spec["rocksmith"]["arrangements"] = [{"track": 0, "kind": "bass"}]
        files, _, _ = builder.build_cdlc(spec, None, _wems=(b"a", b"b"), _song_length=20.0)
        [attrs] = [next(iter(json.loads(blob)["Entries"].values()))["Attributes"]
                   for path, blob in read_psarc(files).items() if path.endswith(".json")]
        self.assertEqual(attrs["CentOffset"], -1200.0)

    def test_last_beat_lands_on_the_audio_end(self):
        """ExtraBeatRemover: of the beats around the end, the closer one moves onto it."""
        def beats(length):
            spec = builder._with_lead_in(_spec([_note(2.0, 2.5, 3, 7)], 5), 5)
            built = builder._compile_arrangement(spec, spec["tracks"][0], {"kind": "lead"}, length, "KEY", [])
            return [round(b.time, 3) for b in built.compiled.sng.beats[-2:]]
        self.assertEqual(beats(25.3), [25.0, 25.3], "the beat after the end moves back")
        self.assertEqual(beats(25.2), [24.5, 25.2], "the beat before the end moves on")
        self.assertEqual(beats(25.0), [24.5, 25.0])

    def test_measures_count_from_one(self):
        """As EOF numbers them: measure 1 is odd, so only measure 2, 4 … carry the even bit."""
        beats = _compiled([_note(2.0, 2.5, 3, 7)]).beats
        downbeats = [(b.measure, b.mask) for b in beats if b.beat == 0][:3]
        self.assertEqual(downbeats, [(1, 1), (2, 3), (3, 1)])

    def test_average_tempo_is_eofs(self):
        """EOF: 60 s over (span / number of beats), so at 120 BPM a little over 120."""
        compiled = _built([_note(2.0, 2.5, 3, 7)]).compiled
        n = len(compiled.sng.beats)
        self.assertAlmostEqual(compiled.average_tempo, 120.0 * n / (n - 1), places=3)

    def test_handshapes_keep_a_32nd_apart(self):
        """shortenHandshapes: a chord held into the next ends a 32nd note (at 120 bpm) before it."""
        song = _compiled(_chord(2.0, 3.0, "x02210") + _chord(3.0, 3.4, "x32010"))
        first, second = song.levels[0].handshapes
        self.assertAlmostEqual(second.start_time - first.end_time, 0.5 / 8)
        self.assertEqual([n.finger_print_id[0] for n in song.levels[0].notes], [0, 1])

    def test_section_carries_the_next_sections_strings(self):
        """processStringMasks: one step forward only, as DLC Builder walks the sections."""
        sections = [{"t": 2.0, "sectionType": "intro"}, {"t": 4.0, "sectionType": "verse"},
                    {"t": 6.0, "sectionType": "chorus"}]
        notes = [_note(2.0, 2.2, 6, 3), _note(4.0, 4.2, 5, 3), _note(6.0, 6.2, 1, 3)]
        masks = [s.string_mask[0] for s in _compiled(notes, sections=sections).sections]
        low_e, a, high_e = 1 << 0, 1 << 1, 1 << 5
        self.assertEqual(masks[:3], [low_e | a, a | high_e, high_e])

    def test_bass_names_its_tuning_by_all_six_strings(self):
        """The missing 5th and 6th string take the 4th's offset, as DLC Builder sets them."""
        eb = [42, 37, 32, 27]
        notes = [{"start": 2.0, "end": 2.5, "pitch": 27, "string": 4, "fret": 0}]
        self.assertEqual(_built(notes, kind="bass", tuning=eb).compiled.sng.metadata.tuning, (-1,) * 6)
        drop_d = [43, 38, 33, 26]
        notes = [{"start": 2.0, "end": 2.5, "pitch": 26, "string": 4, "fret": 0}]
        self.assertEqual(_built(notes, kind="bass", tuning=drop_d).compiled.sng.metadata.tuning, (-2, 0, 0, 0, 0, 0))

    def test_an_anchor_after_a_slide_starts_its_note_time_with_itself(self):
        """DLC Builder: the first note time of an anchor right after a slide is the anchor's start."""
        sections = [{"t": 2.0, "sectionType": "intro"}, {"t": 4.0, "sectionType": "verse"}]
        notes = [_note(2.0, 2.5, 3, 5), _note(2.5, 3.0, 3, 5, slide="shift"), _note(4.5, 4.7, 3, 7)]
        anchors = _compiled(notes, sections=sections).levels[0].anchors
        phrase_anchor = next(a for a in anchors if abs(a.start_time - 9.0) < 1e-6)
        self.assertAlmostEqual(phrase_anchor.first_note_time, 9.0, msg="not the note at 9.5")

    def test_song_never_outlasts_its_audio(self):
        """EOF: a song longer than its audio never reaches an end in the game."""
        notes = [_note(2.0, 2.5, 3, 7), _note(19.8, 19.9, 3, 7)]   # ends 0.1 s before the 20 s of audio
        self.assertAlmostEqual(_compiled(notes).metadata.song_length, 25.0, "20 s of audio behind 5 s of silence")


def _song(notes=(), chords=(), anchors=(), handshapes=(), phrases=("COUNT", "p1", "END"),
          iterations=(0.0, 1.0, 10.0), templates=(), tuning=(0,) * 6):
    return S.SNG(
        phrases=[S.Phrase(name=n) for n in phrases],
        phrase_iterations=[S.PhraseIteration(phrase_id=min(i, len(phrases) - 1), start_time=t, end_time=0.0)
                           for i, t in enumerate(iterations)],
        sections=[S.Section(name="riff", number=1, start_time=1.0, end_time=10.0, start_pi=1, end_pi=1,
                            string_mask=[0] * 36)],
        chords=list(templates),
        levels=[S.Level(notes=sorted([*notes, *chords], key=lambda n: n.time),
                        anchors=[S.Anchor(start_time=t, end_time=0, first_note_time=0, last_note_time=0,
                                          fret=f, width=4, phrase_iteration_id=0) for t, f in anchors],
                        handshapes=[S.FingerPrint(chord_id=c, start_time=a, end_time=b, first_note_time=a,
                                                  last_note_time=-1) for c, a, b in handshapes])],
        metadata=S.MetaData(song_length=12.0, tuning=tuning),
    )


def _single(time, string, fret, mask=0, sustain=0.0, **fields):
    return S.Note(mask=S.SINGLE | mask, time=time, string=string, fret=fret, sustain=sustain, **fields)


def _found(song, is_bass=False):
    return [(i.code, i.time) for i in checker.check(song, is_bass=is_bass)]


class HandBuiltArrangements(unittest.TestCase):
    def test_link_next_targets(self):
        missing = _single(2.0, 1, 5, S.PARENT, 0.5)
        self.assertIn(("I04", 2.0), _found(_song([missing])))
        gap = [_single(2.0, 1, 5, S.PARENT, 0.5), _single(3.0, 1, 5)]
        self.assertIn(("I08", 2.0), _found(_song(gap)))
        fret = [_single(2.0, 1, 5, S.PARENT, 1.0), _single(3.0, 1, 7)]
        self.assertIn(("I06", 3.0), _found(_song(fret)))
        slide = [_single(2.0, 1, 5, S.PARENT, 1.0, slide_to=9), _single(3.0, 1, 7)]
        self.assertIn(("I05", 2.0), _found(_song(slide)))
        fine = [_single(2.0, 1, 5, S.PARENT, 1.0, slide_to=7), _single(3.0, 1, 7)]
        self.assertEqual([c for c, _ in _found(_song(fine))], [])

    def test_linked_chord_without_linked_notes(self):
        template = S.ChordTemplate(frets=[3, 5, -1, -1, -1, -1], fingers=[1, 3, -1, -1, -1, -1], notes=[0] * 6)
        chord = S.Note(mask=S.CHORD | S.PARENT | S.CHORDPANEL, time=2.0, chord_id=0)
        self.assertIn(("I18", 2.0), _found(_song(chords=[chord], templates=[template])))

    def test_a_repeat_with_chord_notes_is_checked_by_them(self):
        """A forced repeat keeps its chord notes, as the Toolkit builds it: no I18 for its link."""
        template = S.ChordTemplate(frets=[3, 5, -1, -1, -1, -1], fingers=[1, 3, -1, -1, -1, -1], notes=[0] * 6)
        chord = S.Note(mask=S.CHORD | S.PARENT | S.HIGHDENSITY | S.CHORDNOTES, time=2.0, chord_id=0,
                       chord_notes_id=0, sustain=1.0)
        song = _song([_single(3.0, 0, 3)], chords=[chord], templates=[template])
        song.chord_notes = [S.ChordNotes(mask=[S.PARENT | S.SUSTAIN, S.SUSTAIN, 0, 0, 0, 0], slide_to=[-1] * 6,
                                         slide_unpitch_to=[-1] * 6, vibrato=[0] * 6, bend_data=[[]] * 6)]
        self.assertNotIn("I18", [c for c, _ in _found(song)])

    def test_anchor_inside_handshape(self):
        template = S.ChordTemplate(frets=[3, 5, -1, -1, -1, -1], fingers=[1, 3, -1, -1, -1, -1], notes=[0] * 6)
        song = _song(anchors=[(1.0, 3), (3.0, 5)], handshapes=[(0, 2.0, 4.0)], templates=[template])
        self.assertIn(("I21", 3.0), _found(song))
        song = _song(anchors=[(1.0, 3), (3.0, 5)], handshapes=[(0, 2.0, 4.0)], templates=[template],
                     phrases=("COUNT", "p1", "p2", "END"), iterations=(0.0, 1.0, 3.0, 10.0))
        self.assertIn(("I22", 3.0), _found(song))

    def test_fingering_against_anchor(self):
        template = S.ChordTemplate(frets=[-1, 5, 7, 7, -1, -1], fingers=[-1, 2, 3, 4, -1, -1], notes=[0] * 6)
        song = _song(anchors=[(1.0, 5)], handshapes=[(0, 2.0, 3.0)], templates=[template])
        self.assertIn(("I20", 2.0), _found(song))

    def test_open_strings_are_not_fingered(self):
        """Finger 0 is the thumb: an open string marked 0 reads as a thumb barre."""
        template = S.ChordTemplate(frets=[0, 2, 2, 0, 0, 0], fingers=[0, 2, 3, 0, 0, 0], notes=[0] * 6)
        chord = S.Note(mask=S.CHORD | S.CHORDPANEL, time=2.0, chord_id=0)
        self.assertIn(("I28", 2.0), _found(_song(chords=[chord], templates=[template])))
        template.fingers = [-1, 2, 3, -1, -1, -1]
        self.assertNotIn(("I28", 2.0), _found(_song(chords=[chord], templates=[template])))

    def test_first_phrase_with_notes(self):
        self.assertIn(("I25", 0.5), _found(_song([_single(0.5, 1, 5)])))
        self.assertNotIn("I25", [c for c, _ in _found(_song([_single(2.0, 1, 5)]))])

    def test_strings_frets_and_phrases(self):
        self.assertIn(("I36", 2.0), _found(_song([_single(2.0, 4, 5)]), is_bass=True))
        self.assertIn(("I38", 2.0), _found(_song([_single(2.0, 1, 25)])))
        self.assertIn(("I26", None), _found(_song([_single(2.0, 1, 5)], phrases=("COUNT", "p1"))))
        many = tuple(float(i) for i in range(102))
        self.assertIn(("I30", None), _found(_song([_single(2.5, 1, 5)], iterations=many)))

    def test_low_bass_tuning(self):
        self.assertEqual([i.code for i in checker.check_bass_tuning([-5, -5, -5, -5], 0.0)], ["I41"])
        self.assertEqual(checker.check_bass_tuning([7, 7, 7, 7], -1200.0), [])
        self.assertEqual([i.code for i in checker.check_bass_tuning([-1, 0, 0, 0], -1200.0)], ["I42"])

    def test_times_round_like_dlc_builder(self):
        """Through float32, as the SNG stores them: 1.0005 s is 1000 ms, not 1001."""
        self.assertEqual(checker._ms(1.0005), 1000)
        self.assertEqual(checker._ms(2.25), 2250)


class StableIssueIds(unittest.TestCase):
    def test_section_warning_occurrences_have_source_times_and_stable_targets(self):
        for lead in (0, 5):
            with self.subTest(lead=lead):
                spec = _spec([_note(2, 2.5, 1, 5), _note(12, 12.5, 1, 7)], lead=lead)
                spec["sections"] = [
                    {"id": "verse-a", "t": 4.15, "text": "Verse", "sectionType": "verse"},
                    {"id": "verse-b", "t": 8.25, "text": "Verse", "sectionType": "verse"},
                ]
                [result] = builder.check_spec(spec)
                snapped = [i for i in result["warningIssues"] if i["id"] == "export.section-snapped"]
                self.assertEqual(len(snapped), 2, "equal labels must not merge different marker occurrences")
                self.assertAlmostEqual(snapped[0]["time"], 4.15)
                self.assertAlmostEqual(snapped[1]["time"], 8.25)
                self.assertEqual([i["target"] for i in snapped], ["marker:verse-a", "marker:verse-b"])
                self.assertIn("moves it to the nearest bar start", snapped[0]["help"])
                # A layer's own timing and sections take precedence over the song's.
                spec["tracks"][0]["sections"] = [
                    {"id": "own-verse", "t": 6.2, "text": "Verse", "sectionType": "verse"},
                ]
                spec["tracks"][0]["phraseBoundaries"] = [
                    {"id": "phrase-a", "t": 4.15, "name": "riffA"},
                ]
                [result] = builder.check_spec(spec)
                snapped = [i for i in result["warningIssues"] if i["id"] == "export.section-snapped"]
                self.assertEqual(len(snapped), 1)
                self.assertEqual(snapped[0]["target"], "marker:own-verse")
                self.assertAlmostEqual(snapped[0]["time"], 6.2)
                phrase_snapped = [i for i in result["warningIssues"] if i["id"] == "export.phrase-snapped"]
                self.assertEqual(len(phrase_snapped), 1)
                self.assertEqual(phrase_snapped[0]["target"], "marker:phrase-a")
                self.assertAlmostEqual(phrase_snapped[0]["time"], 4.15)

    def test_instance_acknowledgement_is_scoped_to_arrangement_time_and_count(self):
        first = checker.Issue("I35", 3.0, "First", "", False)
        later = checker.Issue("I35", 4.0, "Later", "", False)
        spec = {"rocksmith": {"ignoredOccurrences": [{"track": 0, "id": "I35", "time": 1.0}]}}
        self.assertEqual(builder._blocking(spec, [first, later], 0, 2), [later])
        self.assertEqual(builder._blocking(spec, [first, later], 1, 2), [first, later])
        self.assertEqual(builder._blocking(spec, [first, first], 0, 2), [first])
        self.assertEqual(builder._blocking(spec, [first, later], 0, 0), [first, later])

    def test_a_kind_ignored_in_one_arrangement_still_blocks_the_others(self):
        issue = checker.Issue("I35", 3.0, "Problem", "", False)
        spec = {"rocksmith": {"ignoredTrackIssues": [{"track": 1, "id": "I35"}, "junk", {"track": 1}]}}
        self.assertEqual(builder._blocking(spec, [issue, issue], 1), [])
        self.assertEqual(builder._blocking(spec, [issue], 0), [issue])

    def test_correction_has_an_id_separate_from_the_dlc_builder_check(self):
        problem = checker._issue("I29", 2000)
        correction = checker.fixed("I29", 2)
        self.assertEqual(problem.id, "I29")
        self.assertEqual(correction.id, "export.chord-dead-note-removed")
        self.assertEqual(correction.in_editor(1).id, correction.id)
        self.assertEqual(builder._blocking({}, [problem, correction]), [problem])
        self.assertEqual(builder._blocking({"rocksmith": {"ignoredIssues": ["I29"]}}, [problem, correction]), [])
        self.assertTrue(correction.text().startswith("export.chord-dead-note-removed"))

    def test_all_checker_and_correction_ids_are_unique(self):
        checks = [checker._issue(code, None) for code in checker.ISSUES]
        corrections = [checker.fixed(code, 0) for code in checker.FIXED]
        ids = [issue.id for issue in checks + corrections]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual([i.id for i in checks], list(checker.ISSUES))

    def test_warning_id_does_not_depend_on_time_or_display_text(self):
        from rs_studio.rocksmith.messages import warning
        first = warning("tone-outside-song", time=25)
        second = warning("tone-outside-song", time=30)
        self.assertNotEqual(first, second)
        self.assertEqual(first.id, second.id)
        self.assertIsInstance(first, str)
        self.assertEqual(first.as_issue()["tone"], "warning")
        self.assertTrue(first.as_issue()["help"])

    def test_what_the_export_settles_itself_is_a_note(self):
        """A note does not stop the export window; nothing is lost or left to decide."""
        from rs_studio.rocksmith.messages import warning
        for code in ("I29", "late-fx", "vibrato-end", "grace", "shape-hand"):
            self.assertEqual(checker.fixed(code, 0).tone, "note", code)
        for code in ("slide", "trill", "fret", "link"):
            self.assertEqual(checker.fixed(code, 0).tone, "warning", code)
        self.assertEqual(warning("bass-reference").as_issue()["tone"], "note")
        self.assertEqual(warning("section-unknown", name="x").as_issue()["tone"], "note")
        self.assertEqual(warning("section-snapped", name="x").as_issue()["tone"], "warning")

    def test_live_check_supplies_ids_for_issues_and_compiler_warnings(self):
        spec = _spec([_note(4, 5, 3, 12, harmonic="natural", bend="full")],
                     toneMarkers=[{"t": 30, "tone": "clean"}])
        [result] = builder.check_spec(spec)
        self.assertTrue(all(i["id"] for i in result["issues"]))
        self.assertIn("I35", [i["id"] for i in result["issues"]])
        self.assertEqual(result["warningIssues"][0]["id"], "export.tone-outside-song")
        self.assertEqual(result["warningIssues"][0]["title"], result["warnings"][0])


if __name__ == "__main__":
    unittest.main()
