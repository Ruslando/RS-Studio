import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from rs_studio import server


class SavePolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rs-save-policy-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.patch = patch.object(server, "RUNS_DIR", self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.job = "policy-project"
        (self.root / self.job).mkdir()
        server._write_manifest(self.job, server._blank_manifest(self.job))

    def test_project_save_keeps_each_audio_layer_offset(self):
        manifest = server._read_manifest(self.job)
        manifest["stems"] = [{"id": key, "name": key, "spectrogram": {}} for key in ["mix", "bass"]]
        server._write_manifest(self.job, manifest)
        server._apply_save_payload(self.job, {"stemSettings": [{"id": "mix", "offset": -2.5}, {"id": "bass", "offset": 1.25}]})
        server._apply_save_payload(self.job, {"stemSettings": [{"id": "mix", "offset": "x"}, {"id": "bass", "offset": float("inf")}]})
        stems = server._response_from_manifest(server._read_manifest(self.job))["stems"]
        self.assertEqual([stem["offset"] for stem in stems], [-2.5, 1.25])

    def test_project_save_round_trips_view_and_audio_order(self):
        manifest = server._read_manifest(self.job)
        manifest["stems"] = [{"id": key, "name": key, "spectrogram": {}} for key in ["mix", "bass", "guitar"]]
        server._write_manifest(self.job, manifest)
        view = {"zoomX": 3, "zoomY": 2, "left": 120, "top": 40, "time": 15, "activeLane": "second"}
        server._apply_save_payload(self.job, {"view": view, "stemSettings": [{"id": key} for key in ["guitar", "mix", "bass"]]})
        restored = server._response_from_manifest(server._read_manifest(self.job))
        self.assertEqual(restored["view"], view)
        self.assertEqual([stem["id"] for stem in restored["stems"]], ["mix", "guitar", "bass"])

    def test_newer_project_format_is_written_only_when_the_user_agrees(self):
        self.assertEqual(server._read_manifest(self.job)["format"], server.PROJECT_FORMAT)
        newer = {**server._read_manifest(self.job), "format": server.PROJECT_FORMAT + 1, "name": "theirs"}
        server._write_manifest(self.job, newer, opening=True)   # unpacking an imported .chart
        self.assertTrue(server._response_from_manifest(server._read_manifest(self.job))["newerFormat"])
        with self.assertRaises(server.HTTPException) as refused:
            server._apply_save_payload(self.job, {"name": "mine"})
        self.assertEqual(refused.exception.status_code, 409)
        self.assertEqual(server._read_manifest(self.job), newer)
        server._apply_save_payload(self.job, {"name": "mine"}, overwrite=True)
        saved = server._read_manifest(self.job)
        self.assertEqual((saved["name"], saved["format"]), ("mine", server.PROJECT_FORMAT))

    def test_a_newer_project_keeps_its_files_when_a_change_is_refused(self):
        folder = self.root / self.job
        for name in ("playback_mix.opus", "input.wav", "upload_mix.wav", "cover_art.png"):
            (folder / name).write_bytes(b"keep")
        newer = {**server._read_manifest(self.job), "format": server.PROJECT_FORMAT + 1, "inputRel": "input.wav",
                 "stems": [{"id": "mix", "name": "Mix", "audio_rel": "playback_mix.opus", "spectrogram": {}}],
                 "metadata": {"coverArt": "cover_art.png"}}
        server._write_manifest(self.job, newer, opening=True)
        before = {path.name: path.read_bytes() for path in folder.iterdir()}
        client = TestClient(server.app, base_url="http://127.0.0.1:8000")
        base = f"/api/projects/{self.job}"
        file = {"file": ("new.mp3", b"new")}
        image = io.BytesIO()
        Image.new("RGB", (16, 16), "blue").save(image, "PNG")
        for method, url, request in (
            ("DELETE", f"{base}/stems/mix", {}),
            ("POST", f"{base}/stems/mix/replace", {"files": file}),
            ("POST", f"{base}/stems/upload", {"files": file}),
            ("POST", f"{base}/stems/bass/separate", {"json": {"part": "bass"}}),
            ("POST", f"{base}/stems/mix/source", {"files": file}),
            ("POST", "/api/stems/add", {"json": {"job": self.job, "stem": "bass"}}),
            ("POST", f"{base}/cover", {"files": {"file": ("new.png", image.getvalue())}}),
            ("DELETE", f"{base}/cover", {}),
            ("POST", f"{base}/tuning", {"json": {"shift": 10}}),
            ("POST", f"{base}/rocksmith/name", {"json": {}}),
            ("POST", f"{base}/rocksmith", {"json": {}}),
        ):
            with self.subTest(url=url, method=method):
                response = client.request(method, url, **request)
                self.assertEqual((response.status_code, response.json()["detail"]), (409, server.NEWER_FORMAT_DETAIL))
                self.assertEqual({path.name: path.read_bytes() for path in folder.iterdir()}, before)

    def test_an_interrupted_tunings_save_keeps_the_old_tunings(self):
        with patch.object(server, "CUSTOM_TUNINGS", self.root / "tunings.json"):
            server.api_tunings_save([{"name": "Mine"}])
            with patch.object(server.os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
                server.api_tunings_save([{"name": "Other"}])
            self.assertEqual(server.api_tunings_get(), [{"name": "Mine"}])
            self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_a_chart_without_a_format_number_opens_and_saves_as_always(self):
        """Every .chart from before the number existed has none: it is the oldest format, never "newer"."""
        project = {**server._blank_manifest("old"), "name": "From an older version"}
        project.pop("format", None)
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("project.json", json.dumps(project))
        client = TestClient(server.app, base_url="http://127.0.0.1:8000")
        opened = client.post("/api/projects/import", files={"file": ("old.chart", bundle.getvalue())})
        self.assertEqual(opened.status_code, 200)
        self.assertFalse(opened.json()["newerFormat"])
        job = opened.json()["job"]
        saved = client.post(f"/api/projects/{job}", json={"name": "Edited"})   # no question, no refusal
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(server._read_manifest(job)["format"], server.PROJECT_FORMAT)

    def test_cover_draft_preserves_saved_cover_until_applied(self):
        def image(color):
            data = io.BytesIO()
            Image.new("RGB", (16, 16), color).save(data, "PNG")
            data.seek(0)
            return data

        manifest = server._read_manifest(self.job)
        server._store_cover_art(self.job, manifest, image("red"), "old.png")
        before = server._read_manifest(self.job)
        original_bytes = (self.root / self.job / "cover_art.png").read_bytes()
        staged = json.loads(server._store_cover_art(self.job, before, image("blue"), "new.png", draft=True).body)["metadata"]
        self.assertEqual(server._read_manifest(self.job), before)
        self.assertEqual((self.root / self.job / "cover_art.png").read_bytes(), original_bytes)
        self.assertTrue(Path(server.api_project_cover_get(self.job, staged["coverArt"]).path).exists())
        server._apply_save_payload(self.job, {"metadata": staged})
        self.assertEqual(server._read_manifest(self.job)["metadata"]["coverArt"], staged["coverArt"])
        self.assertEqual(Path(server.api_project_cover_get(self.job).path).name, staged["coverArt"])
