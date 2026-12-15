import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rs_studio import cli, runtime


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        (self.repo / "pyproject.toml").write_text("[project]\nname = 'rs-studio'\n", encoding="utf-8")
        (self.repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        self.cpu_py = runtime.venv_python(self.repo / ".venv")
        self.cpu_py.parent.mkdir(parents=True, exist_ok=True)
        self.cpu_py.write_text("", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _make_cuda_venv(self, *, stamped: bool = True, lock_hash: str | None = None):
        cuda_py = runtime.venv_python(self.repo / ".venv-cuda")
        cuda_py.parent.mkdir(parents=True, exist_ok=True)
        cuda_py.write_text("", encoding="utf-8")
        if stamped:
            if lock_hash is None:
                runtime.write_cuda_stamp(self.repo)
            else:
                stamp = self.repo / ".venv-cuda" / runtime.CUDA_STAMP_NAME
                stamp.write_text(json.dumps({"lock_sha256": lock_hash}), encoding="utf-8")
        return cuda_py

    def test_detect_nvidia_gpu_handles_supported_old_and_missing(self):
        ok = runtime.detect_nvidia_gpu(
            lambda: "NVIDIA GeForce RTX 4070 Ti SUPER, 620.85.02, 16376, 8.9\n",
            platform="linux",
        )
        self.assertTrue(ok["useful"])
        self.assertEqual(ok["gpu"], "NVIDIA GeForce RTX 4070 Ti SUPER")
        self.assertIn("16 GB", ok["reason"])

        low_vram = runtime.detect_nvidia_gpu(
            lambda: "NVIDIA GeForce GTX 1650, 560.35.03, 3900, 7.5\n",
            platform="linux",
        )
        self.assertTrue(low_vram["useful"])
        self.assertIn("low VRAM", low_vram["reason"])

        old_driver = runtime.detect_nvidia_gpu(
            lambda: "NVIDIA GeForce RTX 3060, 515.00, 12288, 8.6\n",
            platform="linux",
        )
        self.assertFalse(old_driver["useful"])
        self.assertIn("driver too old", old_driver["reason"])

        old_arch = runtime.detect_nvidia_gpu(
            lambda: "NVIDIA GeForce GTX 780, 560.35, 3072, 3.5\n",
            platform="linux",
        )
        self.assertFalse(old_arch["useful"])
        self.assertIn("too old", old_arch["reason"])

        missing = runtime.detect_nvidia_gpu(
            lambda: (_ for _ in ()).throw(FileNotFoundError("nvidia-smi")),
            platform="linux",
        )
        self.assertFalse(missing["useful"])
        self.assertIn("No NVIDIA", missing["reason"])

        macos = runtime.detect_nvidia_gpu(lambda: "", platform="darwin")
        self.assertFalse(macos["useful"])

    def test_cuda_ready_requires_completed_stamp_and_detects_lock_changes(self):
        self.assertFalse(runtime.cuda_ready(self.repo))
        self._make_cuda_venv(stamped=False)
        self.assertFalse(runtime.cuda_ready(self.repo))

        self._make_cuda_venv(stamped=True)
        self.assertTrue(runtime.cuda_ready(self.repo))
        self.assertTrue(runtime.cuda_up_to_date(self.repo))

        (self.repo / "uv.lock").write_text("version = 2\n", encoding="utf-8")
        self.assertTrue(runtime.cuda_ready(self.repo))
        self.assertFalse(runtime.cuda_up_to_date(self.repo))

    def test_preferred_source_python_respects_preference_and_override(self):
        cuda_py = self._make_cuda_venv(stamped=True)

        # Auto picks ready CUDA env
        py, variant = runtime.preferred_source_python(self.repo, env={})
        self.assertEqual((py, variant), (cuda_py, "cuda"))

        # Saved CPU preference overrides ready CUDA env
        runtime.write_preference(self.repo, "cpu")
        py, variant = runtime.preferred_source_python(self.repo, env={})
        self.assertEqual((py, variant), (self.cpu_py, "cpu"))

        # Explicit RS_STUDIO_PYTHON always wins
        custom = self.repo / "custom-python"
        py, variant = runtime.preferred_source_python(self.repo, env={"RS_STUDIO_PYTHON": str(custom)})
        self.assertEqual((py, variant), (custom, "cpu"))

    def test_repo_managed_python_handles_symlinked_binaries(self):
        if os.name == "nt":
            self.skipTest("POSIX symlink test")
        external = self.repo / "external-python"
        external.write_text("", encoding="utf-8")
        self.cpu_py.unlink()
        self.cpu_py.symlink_to(external)
        self.assertTrue(runtime.is_repo_managed_python(self.cpu_py, self.repo))
        self.assertFalse(runtime.is_cuda_venv_python(self.cpu_py, self.repo))
        self.assertFalse(runtime.is_repo_managed_python(external, self.repo))

    def test_ensure_runtime_auto_selects_based_on_gpu(self):
        with patch.object(runtime, "detect_nvidia_gpu", return_value={"useful": False, "gpu": None, "reason": "No GPU"}):
            result = runtime.ensure_runtime(self.repo, "auto")
            self.assertEqual(result["runtime"], "cpu")
            self.assertEqual(runtime.read_preference(self.repo), "cpu")

        with (
            patch.object(runtime, "detect_nvidia_gpu", return_value={"useful": True, "gpu": "RTX 4070", "reason": "RTX 4070 · 16 GB"}),
            patch.object(runtime, "sync_cuda", side_effect=lambda repo: self._make_cuda_venv(stamped=True)) as sync_mock,
        ):
            result = runtime.ensure_runtime(self.repo, "auto")
            self.assertEqual(result["runtime"], "cuda")
            self.assertEqual(runtime.read_preference(self.repo), "cuda")
            sync_mock.assert_called_once_with(self.repo)

            # Second call is a no-op when lock hash matches
            result2 = runtime.ensure_runtime(self.repo, "auto")
            self.assertEqual(result2["runtime"], "cuda")
            sync_mock.assert_called_once()

    def test_cli_parses_runtime_subcommand(self):
        parser = cli.build_parser()
        self.assertEqual(parser.parse_args(["runtime"]).mode, None)
        self.assertEqual(parser.parse_args(["runtime", "auto"]).mode, "auto")
        self.assertEqual(parser.parse_args(["runtime", "cuda"]).mode, "cuda")
        self.assertEqual(parser.parse_args(["runtime", "cpu"]).mode, "cpu")
