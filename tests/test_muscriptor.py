"""MuScriptor instrument conditioning, lag correction, deduplication, and lossless detect input."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf
from fastapi import HTTPException

from rs_studio import models, pipeline, server


class MuScriptorTests(unittest.TestCase):
    def test_removed_detectors_are_absent_and_all_muscriptor_variants_are_registered(self):
        detectors = {d["id"]: d for d in pipeline.list_detectors()}
        catalog = {m["id"]: m for m in models.status()}
        for removed in ("mt3", "torchcrepe", "piano"):
            self.assertNotIn(removed, detectors)
            self.assertNotIn(removed, catalog)
        for model_id, folder in (
            ("muscriptor_small", "muscriptor-small"),
            ("muscriptor_medium", "muscriptor-medium"),
            ("muscriptor", "muscriptor-large"),
        ):
            self.assertIn(model_id, detectors)
            self.assertIn(model_id, catalog)
            self.assertFalse(catalog[model_id]["downloadable"])
            self.assertEqual(catalog[model_id]["manual_url"], f"https://huggingface.co/MuScriptor/{folder}")
            self.assertTrue(catalog[model_id]["dir"].endswith(folder))
            option_ids = [opt["id"] for opt in detectors[model_id].get("instruments", [])]
            self.assertIn("all", option_ids)
            self.assertIn("guitar", option_ids)
            self.assertIn("bass", option_ids)

    def test_resolve_muscriptor_instruments_handles_presets_groups_and_errors(self):
        self.assertIsNone(pipeline.resolve_muscriptor_instruments(None))
        self.assertIsNone(pipeline.resolve_muscriptor_instruments(""))
        self.assertIsNone(pipeline.resolve_muscriptor_instruments("all"))
        self.assertEqual(
            pipeline.resolve_muscriptor_instruments("guitar"),
            ["acoustic_guitar", "clean_electric_guitar", "distorted_electric_guitar"],
        )
        self.assertEqual(
            pipeline.resolve_muscriptor_instruments("bass"),
            ["electric_bass", "acoustic_bass"],
        )
        self.assertEqual(
            pipeline.resolve_muscriptor_instruments(["electric_bass", "bass"]),
            ["electric_bass", "acoustic_bass"],
        )
        with self.assertRaises(ValueError):
            pipeline.resolve_muscriptor_instruments("kazoo")

    def test_deduplicate_merges_cross_program_doubles_and_trims_overlaps(self):
        raw = [
            # Same attack from clean + distorted guitar -> merge, keeping longer sustain.
            {"start": 1.00, "end": 1.40, "pitch": 52, "name": "E3", "confidence": 1.0},
            {"start": 1.02, "end": 1.60, "pitch": 52, "name": "E3", "confidence": 1.0},
            # Separate attack later while previous is ringing -> trim earlier note's tail.
            {"start": 1.50, "end": 1.90, "pitch": 52, "name": "E3", "confidence": 1.0},
            # Simultaneous different pitch (chord) stays untouched.
            {"start": 1.00, "end": 1.60, "pitch": 59, "name": "B3", "confidence": 1.0},
        ]
        cleaned = pipeline._deduplicate_muscriptor_notes(raw)
        self.assertEqual(
            [(round(n["start"], 3), round(n["end"], 3), n["pitch"]) for n in cleaned],
            [(1.0, 1.5, 52), (1.0, 1.6, 59), (1.5, 1.9, 52)],
        )

    def test_detect_notes_muscriptor_passes_instruments_dedups_and_keeps_raw_timing(self):
        from muscriptor.events import NoteEndEvent, NoteStartEvent, ProgressEvent

        seen = {}

        class FakeModel:
            def _program_for_instrument(self, name):
                return {"clean_electric_guitar": 26, "distorted_electric_guitar": 29}[name]

            def transcribe(self, audio, instruments=None):
                seen["instruments"] = instruments
                yield ProgressEvent(completed=0, total=1)
                s1 = NoteStartEvent(pitch=52, start_time=0.523, index=0, instrument="clean_electric_guitar")
                s2 = NoteStartEvent(pitch=52, start_time=0.533, index=1, instrument="distorted_electric_guitar")
                s_drum = NoteStartEvent(pitch=36, start_time=0.523, index=2, instrument="drums")
                yield s1
                yield s2
                yield s_drum
                yield NoteEndEvent(end_time=0.923, start_event=s1)
                yield NoteEndEvent(end_time=1.023, start_event=s2)
                yield NoteEndEvent(end_time=0.533, start_event=s_drum)
                yield ProgressEvent(completed=1, total=1)

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ckpt = folder / "model.safetensors"
            ckpt.write_bytes(b"fake")
            wav = folder / "guitar.wav"
            sf.write(wav, np.zeros(16000, dtype=np.float32), 16000)

            with (
                patch.object(pipeline, "muscriptor_checkpoint_path", return_value=ckpt),
                patch("muscriptor.TranscriptionModel.load_model", return_value=FakeModel()),
            ):
                notes, warn = pipeline.detect(wav, "muscriptor", instruments="guitar")

        self.assertIsNone(warn)
        self.assertEqual(
            seen["instruments"],
            ["acoustic_guitar", "clean_electric_guitar", "distorted_electric_guitar"],
        )
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["pitch"], 52)
        self.assertAlmostEqual(notes[0]["start"], 0.523, places=4)
        self.assertAlmostEqual(notes[0]["end"], 1.023, places=4)

    def test_small_and_medium_variants_load_their_own_checkpoints(self):
        from muscriptor.events import NoteEndEvent, NoteStartEvent

        loaded_paths = []

        class FakeModel:
            def _program_for_instrument(self, name):
                return 33

            def transcribe(self, audio, instruments=None):
                s = NoteStartEvent(pitch=40, start_time=0.25, index=0, instrument="electric_bass")
                yield s
                yield NoteEndEvent(end_time=0.75, start_event=s)

        def fake_load(ckpt, device=None):
            loaded_paths.append(Path(ckpt))
            return FakeModel()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wav = root / "bass.wav"
            sf.write(wav, np.zeros(16000, dtype=np.float32), 16000)

            with (
                patch.object(pipeline, "data_root", return_value=root),
                patch("muscriptor.TranscriptionModel.load_model", side_effect=fake_load),
            ):
                for model_id, variant in (("muscriptor_small", "small"), ("muscriptor_medium", "medium")):
                    ckpt = root / "models" / f"muscriptor-{variant}" / "model.safetensors"
                    # Before dropping weights in, detector is unavailable and returns a folder hint.
                    det = next(d for d in pipeline.list_detectors() if d["id"] == model_id)
                    self.assertFalse(det["available"])
                    notes, warn = pipeline.detect(wav, model_id, instruments="bass")
                    self.assertEqual(notes, [])
                    self.assertIn(f"muscriptor-{variant}", warn)

                    ckpt.parent.mkdir(parents=True, exist_ok=True)
                    ckpt.write_bytes(b"fake")
                    det = next(d for d in pipeline.list_detectors() if d["id"] == model_id)
                    self.assertTrue(det["available"])
                    notes, warn = pipeline.detect(wav, model_id, instruments="bass")
                    self.assertIsNone(warn)
                    self.assertEqual(len(notes), 1)
                    self.assertEqual(notes[0]["pitch"], 40)

        self.assertEqual([p.parent.name for p in loaded_paths], ["muscriptor-small", "muscriptor-medium"])

    def test_stem_detection_audio_prefers_lossless_sources_over_opus(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp)
            input_wav = job_dir / "input.wav"
            input_wav.write_bytes(b"lossless-mix")
            mix_opus = job_dir / "playback_mix.opus"
            mix_opus.write_bytes(b"opus-mix")

            rofo_guitar = job_dir / "stems" / "roformer" / "guitar.wav"
            rofo_guitar.parent.mkdir(parents=True)
            rofo_guitar.write_bytes(b"lossless-guitar")
            guitar_opus = job_dir / "playback_guitar.opus"
            guitar_opus.write_bytes(b"opus-guitar")

            upload_bass = job_dir / "upload_bass.flac"
            upload_bass.write_bytes(b"lossless-upload")
            bass_opus = job_dir / "playback_bass.opus"
            bass_opus.write_bytes(b"opus-bass")

            manifest = {
                "inputRel": "input.wav",
                "separated": True,
                "separator": "roformer",
                "stems": [
                    {"id": "mix", "audio_rel": "playback_mix.opus"},
                    {"id": "guitar", "audio_rel": "playback_guitar.opus",
                     "separation": {"backend": "roformer", "part": "guitar", "source": "song"}},
                    {"id": "bass", "audio_rel": "playback_bass.opus"},
                    {"id": "piano", "audio_rel": "playback_piano.opus"},
                ],
            }
            piano_opus = job_dir / "playback_piano.opus"
            piano_opus.write_bytes(b"opus-piano")

            with patch.object(server, "_job_dir", return_value=job_dir):
                self.assertEqual(server._stem_detection_audio("proj", manifest, manifest["stems"][0]), input_wav)
                self.assertEqual(server._stem_detection_audio("proj", manifest, manifest["stems"][1]), rofo_guitar)
                self.assertEqual(server._stem_detection_audio("proj", manifest, manifest["stems"][2]), upload_bass)
                self.assertEqual(server._stem_detection_audio("proj", manifest, manifest["stems"][3]), piano_opus)

    def test_api_detect_validates_and_forwards_muscriptor_instruments(self):
        muscriptor_row = {
            "id": "muscriptor",
            "label": "MuScriptor Large",
            "available": True,
            "instruments": [{"id": "guitar", "label": "Guitar (all)"}],
        }
        with (
            patch.object(server, "_read_manifest", return_value={}),
            patch.object(server, "_find_stem", return_value={"id": "mix", "audio_rel": "mix.wav"}),
            patch.object(server, "_project_file_or_404", return_value=Path("mix.wav")),
            patch.object(server.pipeline, "list_detectors", return_value=[muscriptor_row]),
        ):
            with self.assertRaises(HTTPException) as bad:
                server.api_detect({"job": "job", "stem": "mix", "model": "muscriptor", "instruments": "bogus"})
            self.assertEqual(bad.exception.status_code, 400)

            with patch.object(server.processing, "run", return_value=([], None)) as run_mock:
                resp = server.api_detect({"job": "job", "stem": "mix", "model": "muscriptor", "instruments": "guitar"})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(run_mock.call_args.kwargs.get("instruments"), "guitar")

    def test_mask_muscriptor_drums_forbids_only_drum_tokens_when_unconstrained(self):
        from muscriptor.events import NoteEndEvent, NoteStartEvent

        seen = {}

        class FakeLM:
            def generate(self, **kwargs):
                seen["forbidden_tokens"] = kwargs.get("forbidden_tokens")
                return []

        class FakeModel:
            def __init__(self):
                self._device = "cpu"
                self._tokenizer = SimpleNamespace(
                    _vocab=[
                        SimpleNamespace(type="shift", value=1),
                        SimpleNamespace(type="program", value=25),
                        SimpleNamespace(type="drum", value=36),
                        SimpleNamespace(type="drum", value=38),
                        SimpleNamespace(type="pitch", value=60),
                    ]
                )
                self._model = FakeLM()

            def _program_for_instrument(self, name):
                return 25

            def transcribe(self, audio, instruments=None):
                seen["instruments"] = instruments
                self._model.generate(forbidden_tokens=None)
                s = NoteStartEvent(pitch=60, start_time=0.25, index=0, instrument="acoustic_guitar")
                yield s
                yield NoteEndEvent(end_time=0.75, start_event=s)

        fake_model = FakeModel()
        orig_generate = fake_model._model.generate

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            ckpt = folder / "model.safetensors"
            ckpt.write_bytes(b"fake")
            wav = folder / "mix.wav"
            sf.write(wav, np.zeros(16000, dtype=np.float32), 16000)

            with (
                patch.object(pipeline, "muscriptor_checkpoint_path", return_value=ckpt),
                patch("muscriptor.TranscriptionModel.load_model", return_value=fake_model),
            ):
                notes, warn = pipeline.detect(wav, "muscriptor", instruments="all")

        self.assertIsNone(warn)
        self.assertIsNone(seen["instruments"])
        self.assertEqual(seen["forbidden_tokens"].tolist(), [2, 3])
        self.assertEqual(fake_model._model.generate, orig_generate)
        self.assertNotIn("generate", fake_model._model.__dict__)
        self.assertEqual(len(notes), 1)

    def test_align_muscriptor_onsets_removes_uniform_lag_without_touching_spacing(self):
        sr = 16000
        y = np.zeros(sr * 6, dtype=np.float32)
        true_onsets = [0.40, 0.93, 1.31, 1.87, 2.52, 3.05, 3.68, 4.21, 4.79]
        for t in true_onsets:
            s = int(round(t * sr))
            n = int(0.25 * sr)
            tt = np.arange(n, dtype=np.float32) / sr
            y[s : s + n] += 0.4 * np.exp(-tt * 10.0) * np.sin(2 * np.pi * 220 * tt)

        lag = 0.022
        lagged = [
            {"start": t + lag, "end": t + lag + 0.25, "pitch": 57, "name": "A3", "confidence": 1.0}
            for t in true_onsets
        ]
        aligned = pipeline._align_muscriptor_onsets(lagged, y, sr)
        shifts = [orig["start"] - fixed["start"] for orig, fixed in zip(lagged, aligned)]
        # Every note moves by the exact same constant, within 3 ms of the true lag.
        self.assertAlmostEqual(min(shifts), max(shifts), places=6)
        self.assertAlmostEqual(shifts[0], lag, delta=0.003)
        for orig, fixed in zip(lagged, aligned):
            self.assertAlmostEqual(fixed["end"] - fixed["start"], orig["end"] - orig["start"], places=6)

        # Already-aligned notes receive zero shift.
        on_time = [
            {"start": t, "end": t + 0.25, "pitch": 57, "name": "A3", "confidence": 1.0}
            for t in true_onsets
        ]
        untouched = pipeline._align_muscriptor_onsets(on_time, y, sr)
        self.assertEqual([n["start"] for n in untouched], [n["start"] for n in on_time])

    def test_basic_pitch_frequency_bounds_and_server_stem_forwarding(self):
        self.assertEqual(pipeline.basic_pitch_frequency_bounds("bass"), (27.5, 530.0))
        self.assertEqual(pipeline.basic_pitch_frequency_bounds("guitar"), (55.0, 1400.0))
        self.assertEqual(pipeline.basic_pitch_frequency_bounds("Lead Guitar"), (55.0, 1400.0))
        self.assertEqual(pipeline.basic_pitch_frequency_bounds("vocals"), (65.0, 1100.0))
        self.assertEqual(pipeline.basic_pitch_frequency_bounds("mix"), (27.5, 2093.0))
        self.assertEqual(pipeline.basic_pitch_frequency_bounds(None), (27.5, 2093.0))

        bp_row = {"id": "basic_pitch", "label": "Basic Pitch", "available": True}
        stem_obj = {
            "id": "bass",
            "name": "Bass",
            "audio_rel": "playback_bass.opus",
            "separation": {"backend": "roformer", "part": "bass", "source": "song"},
        }
        with (
            patch.object(server, "_read_manifest", return_value={}),
            patch.object(server, "_find_stem", return_value=stem_obj),
            patch.object(server, "_project_file_or_404", return_value=Path("bass.wav")),
            patch.object(server.pipeline, "list_detectors", return_value=[bp_row]),
            patch.object(server.processing, "run", return_value=([], None)) as run_mock,
        ):
            resp = server.api_detect({"job": "job", "stem": "bass", "model": "basic_pitch"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(run_mock.call_args.kwargs.get("stem"), "bass")


if __name__ == "__main__":
    unittest.main()
