import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rs_studio import updates


class UpdateTests(unittest.TestCase):
    def test_channel_api_saves_preferences_and_rejects_unknown_channels(self):
        from fastapi.testclient import TestClient
        from rs_studio.server import app
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"RS_STUDIO_DATA_ROOT": tmp}, clear=True):
            client = TestClient(app, base_url="http://127.0.0.1:8000")
            self.assertEqual(client.get("/api/update/channel").json()["channel"], "stable")
            response = client.post("/api/update/channel", json={"channel": "preview"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(client.get("/api/update/channel").json()["channel"], "preview")
            self.assertEqual(client.post("/api/update/channel", json={"channel": []}).status_code, 400)
            self.assertEqual(client.get("/api/update/channel").json()["channel"], "preview")

    def test_versions_compare_as_releases(self):
        self.assertTrue(updates._newer("0.1.2-alpha", "0.1.1-alpha"))
        self.assertTrue(updates._newer("0.2.0", "0.1.9"))
        self.assertFalse(updates._newer("0.1.1-alpha", "0.1.1-alpha"))
        self.assertFalse(updates._newer("0.1.0", "0.1.1-alpha"))

    def test_source_runs_cannot_install_but_learn_of_a_new_release(self):
        for latest, available in (("9.0.0", True), (updates.__version__, False)):
            with patch.dict(os.environ, {}, clear=True), \
                    patch.object(updates, "_latest_release", return_value={"latest": latest, "notes": "New"}):
                state = updates.check()
            self.assertEqual((state["supported"], state["can_install"], state["available"]), (False, False, available))

    def test_an_installation_learns_of_a_newer_release_which_its_window_installs(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"RS_STUDIO_INSTALL_ROOT": tmp}, clear=True):
            Path(tmp, "bootstrap-release.json").write_text(json.dumps({"launcher_version": 4, "channel": "stable"}))
            with patch.object(updates, "_installer") as installer:
                for latest, available in (("99.0.0", True), (updates.__version__, False), ("0.0.1", False)):
                    installer.return_value.fetch_manifest.return_value = {"payload": {"version": latest, "notes": "New"}}
                    state = updates.check()
                    self.assertEqual((state["supported"], state["can_install"], state["available"]), (True, True, available))

    def test_channel_is_persisted_without_changing_installer_trust(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"RS_STUDIO_INSTALL_ROOT": tmp}, clear=True):
            path = Path(tmp, "bootstrap-release.json")
            config = {"launcher_version": 4, "manifest_url": "https://example.com/m.json", "public_key": {"n": "trusted"}}
            path.write_text(json.dumps(config))
            self.assertEqual(updates.channel_state()["channel"], "stable")
            self.assertEqual(updates.set_channel("preview")["channel"], "preview")
            self.assertEqual(json.loads(path.read_text()), {**config, "channel": "preview"})
            self.assertEqual(updates.set_channel("stable")["channel"], "stable")

    def test_an_invalid_channel_is_rejected(self):
        for invalid in ("nightly", None, []):
            with self.assertRaises(ValueError):
                updates.set_channel(invalid)

    def test_source_channel_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"RS_STUDIO_DATA_ROOT": tmp}, clear=True):
            updates.set_channel("preview")
            self.assertEqual(updates.channel_state(), {"channel": "preview"})

if __name__ == "__main__":
    unittest.main()
