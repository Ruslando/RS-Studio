"""Editor preferences survive a change of port: they live in a file, not only in the browser."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from rs_studio import server


class PrefsTest(unittest.TestCase):
    def test_round_trip_keeps_only_strings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(server, "_CONFIG_ROOT", root), patch.object(server, "_PREFS", root / "prefs.json"):
                client = TestClient(server.app, base_url="http://127.0.0.1:8000")
                self.assertEqual(client.get("/api/prefs").json(), {})
                saved = client.post("/api/prefs", json={"cw.theme": "light", "bad": 3})
                self.assertEqual(saved.json(), {"saved": 1})
                # Another port is another origin to the browser, not to the server.
                other = TestClient(server.app, base_url="http://127.0.0.1:41234")
                self.assertEqual(other.get("/api/prefs").json(), {"cw.theme": "light"})
                # The editor sends only what changed.
                changed = client.patch("/api/prefs", json={"set": {"cw.keys": "x", "bad": 3}, "remove": ["cw.theme", 4]})
                self.assertEqual(changed.status_code, 200)
                self.assertEqual(client.get("/api/prefs").json(), {"cw.keys": "x"})

    def test_a_file_that_cannot_be_read_is_never_saved_over(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prefs = root / "prefs.json"
            with patch.object(server, "_CONFIG_ROOT", root), patch.object(server, "_PREFS", prefs):
                client = TestClient(server.app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)
                client.post("/api/prefs", json={"cw.theme": "light"})
                with patch.object(Path, "read_bytes", side_effect=PermissionError("locked")):
                    self.assertEqual(client.patch("/api/prefs", json={"set": {"cw.keys": "x"}}).status_code, 500)
                self.assertEqual(client.get("/api/prefs").json(), {"cw.theme": "light"})
                # A damaged file is kept aside, and saving works again.
                prefs.write_bytes(b'{"cw.theme": "li')
                self.assertEqual(client.patch("/api/prefs", json={"set": {"cw.keys": "x"}}).status_code, 200)
                self.assertEqual(client.get("/api/prefs").json(), {"cw.keys": "x"})
                self.assertEqual((root / "prefs.json.bad").read_bytes(), b'{"cw.theme": "li')


if __name__ == "__main__":
    unittest.main()
