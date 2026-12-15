import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from rs_studio import pipeline, server


class StemAddSourcesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rs-stem-add-sources-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.patch_runs = patch.object(server, "RUNS_DIR", self.root)
        self.patch_runs.start()
        self.addCleanup(self.patch_runs.stop)
        self.patch_proc = patch.object(
            server.processing,
            "run",
            side_effect=lambda op_id, fn, *args, output_dir=None, **kwargs: fn(*args, **kwargs),
        )
        self.patch_proc.start()
        self.addCleanup(self.patch_proc.stop)
        self.job = "stem-sources-project"
        self.job_dir = self.root / self.job
        self.job_dir.mkdir()
        (self.job_dir / "input.wav").write_bytes(b"full-song")
        (self.job_dir / "upload_guitar.wav").write_bytes(b"guitar-layer")
        (self.job_dir / "playback_mix.opus").write_bytes(b"mix-opus")
        (self.job_dir / "playback_guitar.opus").write_bytes(b"guitar-opus")
        manifest = server._blank_manifest(self.job)
        manifest["inputRel"] = "input.wav"
        manifest["stems"] = [
            {"id": "mix", "name": "Full song", "audio_rel": "playback_mix.opus", "spectrogram": {}},
            {"id": "guitar", "name": "Guitar", "audio_rel": "playback_guitar.opus", "spectrogram": {}},
        ]
        server._write_manifest(self.job, manifest)
        self.client = TestClient(server.app, base_url="http://127.0.0.1:8000")
        self.fake_separators = [{
            "id": "demucs",
            "label": "Demucs",
            "available": True,
            "stems": [{"id": "vocals", "label": "Vocals"}, {"id": "bass", "label": "Bass"}],
        }]

    def _fake_view(self, out_id: str, name: str) -> pipeline.StemView:
        audio = self.job_dir / f"playback_{out_id}.opus"
        audio.write_bytes(b"out-opus")
        spec_png = self.job_dir / f"{out_id}.png"
        spec_png.write_bytes(b"png")
        return pipeline.StemView(
            id=out_id,
            name=name,
            audio_path=audio,
            spectrogram={"duration": 10.0, "width": 100, "height": 48, "midi_low": 36, "midi_high": 84},
        )

    def test_add_stem_from_master_uses_full_song_cache_path(self):
        calls = []

        def fake_add(job_dir, src, sep, stem_id, out_id=None, work_dir=None):
            calls.append((src.name, sep, stem_id, out_id))
            return self._fake_view(out_id or stem_id, "Vocals"), None

        with patch.object(pipeline, "list_separators", return_value=self.fake_separators), \
             patch.object(pipeline, "add_stem", side_effect=fake_add):
            resp = self.client.post("/api/stems/add", json={
                "job": self.job, "stem": "vocals", "backend": "demucs", "source_stem": "mix",
            })
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()["stem"]
        self.assertEqual(body["separation"], {"backend": "demucs", "part": "vocals", "source": "song"})
        self.assertEqual(calls, [("input.wav", "demucs", "vocals", "vocals")])

    def test_add_stem_from_existing_layer_uses_separate_into_stem(self):
        calls = []

        def fake_sep(job_dir, src, sep, part, out_id, name, work_dir=None):
            calls.append((src.name, sep, part, out_id, name))
            return self._fake_view(out_id, name), None

        with patch.object(pipeline, "list_separators", return_value=self.fake_separators), \
             patch.object(pipeline, "separate_into_stem", side_effect=fake_sep):
            resp = self.client.post("/api/stems/add", json={
                "job": self.job, "stem": "vocals", "backend": "demucs", "source_stem": "guitar", "name": "Vocals",
            })
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()["stem"]
        self.assertEqual(body["separation"], {"backend": "demucs", "part": "vocals", "source": "layer"})
        self.assertEqual(calls, [("upload_guitar.wav", "demucs", "vocals", "vocals", "Vocals")])

    def test_add_stem_from_uploaded_file_stages_separates_and_cleans_up(self):
        calls = []

        def fake_sep(job_dir, src, sep, part, out_id, name, work_dir=None):
            calls.append((src.read_bytes(), sep, part, out_id, name))
            return self._fake_view(out_id, name), None

        up = self.client.post(
            f"/api/projects/{self.job}/stems/source",
            files={"file": ("custom_mix.wav", b"uploaded-bytes")},
        )
        self.assertEqual(up.status_code, 200, up.text)
        source_id = up.json()["source_id"]
        self.assertTrue(list(self.job_dir.glob(f"add_source_{source_id}.*")))

        with patch.object(pipeline, "list_separators", return_value=self.fake_separators), \
             patch.object(pipeline, "separate_into_stem", side_effect=fake_sep):
            resp = self.client.post("/api/stems/add", json={
                "job": self.job, "stem": "bass", "backend": "demucs", "source_file": source_id, "name": "Bass",
            })
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()["stem"]
        self.assertEqual(body["separation"], {"backend": "demucs", "part": "bass", "source": "layer"})
        self.assertEqual(calls, [(b"uploaded-bytes", "demucs", "bass", "bass", "Bass")])
        # Staged upload is removed after separation.
        self.assertEqual(list(self.job_dir.glob(f"add_source_{source_id}.*")), [])

    def test_add_stem_rejects_conflicting_or_missing_sources(self):
        with patch.object(pipeline, "list_separators", return_value=self.fake_separators):
            both = self.client.post("/api/stems/add", json={
                "job": self.job, "stem": "bass", "backend": "demucs",
                "source_stem": "guitar", "source_file": "abc123",
            })
            self.assertEqual(both.status_code, 400)

            missing = self.client.post("/api/stems/add", json={
                "job": self.job, "stem": "bass", "backend": "demucs", "source_file": "deadbeef1234",
            })
            self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()
