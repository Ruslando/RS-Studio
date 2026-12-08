"""Settings → Folders on the server: moving the projects folder, and never touching what is not a project."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from rs_studio import server


class ProjectsFolderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rs-folders-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.default = self.root / "data" / ".runs"
        self.default.mkdir(parents=True)
        for patcher in (patch.object(server, "RUNS_DIR", self.default), patch.object(server, "DEFAULT_RUNS_DIR", self.default),
                        patch.object(server, "_DATA_ROOT", self.root / "data"),
                        patch.object(server, "_FOLDERS_FILE", self.root / "data" / "folders.json")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(server.app, base_url="http://127.0.0.1")
        self.job = self.client.post("/api/projects/new").json()["job"]

    def use(self, folder, move=True):
        return self.client.post("/api/folders", json={"projects": folder and str(folder), "move": move})

    def test_moving_takes_the_projects_and_is_remembered(self):
        target = self.root / "elsewhere"
        self.assertEqual(self.use(target).json()["projects"], str(target))
        self.assertTrue((target / self.job / "project.json").is_file())
        self.assertFalse((self.default / self.job).exists())
        self.assertEqual(server._starting_projects_dir(), target)
        self.assertTrue(self.use(None).json()["isDefault"])
        self.assertTrue((self.default / self.job / "project.json").is_file())

    def test_leaving_them_only_switches(self):
        self.use(self.root / "elsewhere", move=False)
        self.assertTrue((self.default / self.job / "project.json").is_file())
        self.assertEqual(self.client.get("/api/projects").json(), [])

    def test_a_folder_with_other_files_gets_one_of_its_own_which_alone_is_ever_deleted(self):
        documents = self.root / "documents"
        (documents / "Photos").mkdir(parents=True)
        (documents / "letter.txt").write_text("mine")
        inside = Path(self.use(documents).json()["projects"])
        self.assertEqual(inside, documents / "RS Studio Projects")
        (inside / "notes.txt").write_text("mine too")
        self.client.delete("/api/projects/Photos")
        self.client.post("/api/cache/clear")
        self.assertEqual((documents / "letter.txt").read_text(), "mine")
        self.assertEqual([p.name for p in inside.iterdir()], ["notes.txt"])

    def test_a_move_that_fails_leaves_everything_where_it_was(self):
        with patch.object(server.shutil, "copytree", side_effect=OSError("disk full")):
            self.assertEqual(self.use(self.root / "elsewhere").status_code, 500)
        self.assertEqual(server.RUNS_DIR, self.default)
        self.assertTrue((self.default / self.job / "project.json").is_file())
        self.assertFalse(server._FOLDERS_FILE.exists())

    def test_folders_that_cannot_hold_projects_are_refused(self):
        self.assertEqual(self.use(self.default / "inner").status_code, 400)
        self.assertEqual(self.use("relative").status_code, 400)
        with patch.dict(os.environ, {"RS_STUDIO_INSTALL_ROOT": str(self.root)}):
            self.assertEqual(self.use(self.root / "downloads").status_code, 400, "an update deletes it")


if __name__ == "__main__":
    unittest.main()
