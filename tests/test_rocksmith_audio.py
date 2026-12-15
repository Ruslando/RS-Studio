import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from rs_studio.rocksmith import builder


def _sine(sr, seconds, amp=1.0, channels=1):
    t = np.arange(int(sr * seconds)) / sr
    return np.repeat((amp * np.sin(2 * np.pi * 997 * t))[:, None], channels, axis=1)


class LoudnessTest(unittest.TestCase):
    def test_bs1770_reference_tone(self):
        # A full-scale 997 Hz sine reads -3.01 LUFS mono, 0 LUFS stereo, at any rate.
        for sr in (44100, 48000):
            self.assertAlmostEqual(builder.integrated_loudness(_sine(sr, 5), sr), -3.01, places=1)
            self.assertAlmostEqual(builder.integrated_loudness(_sine(sr, 5, channels=2), sr), 0.0, places=1)

    def test_auto_volume_levels_to_minus_16(self):
        self.assertEqual(builder.auto_volume(_sine(48000, 5, 0.1), 48000), 7.0)   # -23 LUFS -> +7 dB
        self.assertEqual(builder.auto_volume(np.zeros((48000 * 2, 2)), 48000), 0.0)


class LeadInAudioTest(unittest.TestCase):
    def test_prepare_audio_pads_the_lead_in(self):
        sr, lead = 44100, 10.0
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "song.wav"
            song = _sine(sr, 5, 0.05, 2)
            sf.write(str(src), song, sr)
            main, _, length, _, _ = builder._prepare_audio(src, 0.0, Path(tmp), [], lead, {})
            self.assertAlmostEqual(length, 15.0, places=2)
            padded, read_sr = sf.read(str(main), always_2d=True)
            self.assertEqual(read_sr, sr)
            self.assertEqual(padded.shape[0], len(song) + int(round(lead * sr)))
            self.assertFalse(np.any(padded[:int(round(lead * sr))]), "the lead-in is silence")
            self.assertTrue(np.allclose(padded[int(round(lead * sr)):], song, atol=1e-3),
                            "the song follows the silence unchanged")

    def test_prepare_audio_cuts_audio_moved_before_the_song(self):
        sr, lead = 44100, 10.0
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "song.wav"
            song = _sine(sr, 5, 0.05, 2)
            sf.write(str(src), song, sr)
            main, _, length, _, _ = builder._prepare_audio(src, 0.0, Path(tmp), [], lead, {"audioOffset": -1.5})
            self.assertAlmostEqual(length, 13.5, places=2)   # 10 s lead + the 3.5 s left
            padded, _ = sf.read(str(main), always_2d=True)
            self.assertTrue(np.allclose(padded[int(round(lead * sr)):], song[int(round(1.5 * sr)):], atol=1e-3),
                            "the song starts 1.5 s into the file")

    def test_prepare_audio_pads_audio_moved_after_the_song_start(self):
        sr, lead = 44100, 10.0
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "song.wav"
            song = _sine(sr, 5, 0.05, 2)
            sf.write(str(src), song, sr)
            main, _, length, _, _ = builder._prepare_audio(src, 0.0, Path(tmp), [], lead, {"audioOffset": 2.0})
            self.assertAlmostEqual(length, 17.0, places=2)   # 10 s lead + 2 s before the audio + 5 s
            padded, _ = sf.read(str(main), always_2d=True)
            self.assertFalse(np.any(padded[:int(round((lead + 2) * sr))]), "silence until the audio starts")
            self.assertTrue(np.allclose(padded[int(round((lead + 2) * sr)):], song, atol=1e-3))

    def test_audio_offset_caps_extreme_values_and_rejects_full_trim(self):
        self.assertEqual(builder._audio_offset({"audioOffset": 1e9}), builder.MAX_AUDIO_OFFSET)
        self.assertEqual(builder._audio_offset({"audioOffset": -1e9}), -builder.MAX_AUDIO_OFFSET)
        self.assertEqual(builder._audio_offset({"audioOffset": float("nan")}), 0.0)
        with self.assertRaises(ValueError):
            builder._placed(_sine(44100, 5, 0.05, 2), 44100, -5.0)


class TailAudioTest(unittest.TestCase):
    def test_prepare_audio_pads_two_seconds_after_the_reference(self):
        sr, lead = 44100, 10.0
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "song.wav"
            song = _sine(sr, 5, 0.05, 2)
            sf.write(str(src), song, sr)
            main, preview, length, _, _ = builder._prepare_audio(
                src, 0.0, Path(tmp), [], lead, {}, tail_from=4.0)
            self.assertAlmostEqual(length, 16.0, places=2)   # 4 s + 2 s tail + 10 s lead
            padded, read_sr = sf.read(str(main), always_2d=True)
            self.assertEqual(read_sr, sr)
            self.assertFalse(np.any(padded[:int(round(lead * sr))]), "the lead-in is silence")
            self.assertTrue(np.allclose(padded[int(round(lead * sr)):int(round((lead + 5) * sr))],
                                        song, atol=1e-3), "the song follows the silence unchanged")
            self.assertFalse(np.any(padded[int(round((lead + 5) * sr)):]), "the tail is silence")
            self.assertAlmostEqual(sf.info(str(preview)).duration, 5.0, places=2,
                                   msg="the preview is still the original audio")

    def test_audio_that_already_runs_longer_is_left_alone(self):
        sr, lead = 44100, 10.0
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "song.wav"
            sf.write(str(src), _sine(sr, 8, 0.05, 2), sr)
            _, _, length, _, _ = builder._prepare_audio(
                src, 0.0, Path(tmp), [], lead, {}, tail_from=4.0)
            self.assertAlmostEqual(length, 18.0, places=2)   # the 8 s audio already has 4 s after the reference

    def test_boundary_is_the_end_section_then_song_end_then_audio_end(self):
        track = {"notes": [{"start": 1.0, "end": 4.0}, {"start": 2.0, "end": 3.0}]}
        spec = {"tracks": [track]}
        self.assertEqual(builder._song_end_boundary(spec, spec["tracks"], [0], 20.0), 20.0)
        spec["songEnd"] = 7.5
        self.assertEqual(builder._song_end_boundary(spec, spec["tracks"], [0], 20.0), 7.5)
        spec["sections"] = [{"t": 6.0, "sectionType": "end"}]
        self.assertEqual(builder._song_end_boundary(spec, spec["tracks"], [0], 20.0), 6.0)
        track["sections"] = [{"t": 5.0, "text": "End"}]
        self.assertEqual(builder._song_end_boundary(spec, spec["tracks"], [0], 20.0), 5.0)

    def test_the_audio_end_caps_an_end_marker_past_it(self):
        track = {"notes": [{"start": 1.0, "end": 4.0}]}
        spec = {"tracks": [track], "sections": [{"t": 25.0, "sectionType": "end"}]}
        self.assertEqual(builder._song_end_boundary(spec, spec["tracks"], [0], 20.0), 20.0)

    def test_tail_length_keeps_audio_that_is_already_long_enough(self):
        self.assertEqual(builder._song_length_with_tail(20.0, 10.0), 20.0)
        self.assertEqual(builder._song_length_with_tail(20.0, 19.0), 21.0)
        self.assertEqual(builder._song_length_with_tail(20.0, 25.0), 27.0)


class PreviewTest(unittest.TestCase):
    def test_window_is_a_start_and_a_length(self):
        def window(start, length, song=200):
            return builder.preview_window({"rocksmith": {"preview": {"start": start, "length": length}}}, song, 0)
        self.assertEqual(window(10, 20), (10.0, 30.0))
        self.assertEqual(window(10, 90), (10.0, 40.0))       # at most 30 s
        self.assertEqual(window(10, 1), (10.0, 15.0))        # at least 5 s
        self.assertEqual(window(190, 28), (172.0, 200.0))    # kept inside the song
        self.assertEqual(window(0, 28, song=12), (0.0, 12.0))
        self.assertEqual(builder.preview_window({}, 240, 12), (11.0, 39.0))

    def test_prepare_audio_levels_song_and_clip_each(self):
        sr = 44100
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "song.wav"
            song = _sine(sr, 60, 0.05, 2)
            song[20 * sr:32 * sr] *= 4                         # a loud part in the clip
            sf.write(str(src), song, sr)
            spec = {"rocksmith": {"preview": {"start": 20, "length": 12}}}
            _, preview, length, volume, preview_volume = builder._prepare_audio(src, 0.0, Path(tmp), [], 0.0, spec)
            self.assertAlmostEqual(sf.info(str(preview)).duration, 12.0, places=2)
            self.assertAlmostEqual(length, 60.0, places=2)
            self.assertLess(preview_volume, volume)             # the louder clip is turned down more


if __name__ == "__main__":
    unittest.main()
