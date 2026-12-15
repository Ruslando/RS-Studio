import base64
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bootstrap"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import installer
import test_electron_shell


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    ranges = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.ranges.append(self.headers.get("Range"))
        super().do_GET()


# Where a virtual environment keeps its libraries; the installer reads the same layout.
SITE = "Lib/site-packages" if os.name == "nt" else "lib/python3.12/site-packages"


def fake_environment(root, runtime, environment, app, wheels, payload, cancel, progress):
    """Stands in for uv: installs the downloaded wheels as .dist-info folders."""
    python = installer.environment_python(environment)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_bytes(b"python")
    (environment / "pyvenv.cfg").write_text(f"version_info = {payload['python']}")
    site = environment / SITE
    for wheel in payload["runtimes"][runtime]["wheels"]:
        name, version = installer.distribution_key(wheel["name"])
        if (site / f"{name}-{version}.dist-info").is_dir():
            continue
        assert (wheels / wheel["name"]).is_file(), wheel["name"]
        (site / f"{name}-{version}.dist-info").mkdir(parents=True)


class InstallerTests(unittest.TestCase):

    def test_preview_version_order_matches_release_progression(self):
        versions = ["0.3.0-alpha", "0.5.0.dev20261018190000", "0.5.0.dev20261018190100", "0.5.0-alpha", "0.5.0-beta.2", "0.5.0-rc.1", "0.5.0"]
        self.assertEqual(sorted(reversed(versions), key=installer.release_version), versions)

    def test_preview_discovery_ignores_drafts_and_incomplete_releases(self):
        releases = [
            {"tag_name": "v0.5.0rc1", "assets": [{"name": "bootstrap-manifest.json", "browser_download_url": "https://example.com/rc"}]},
            {"tag_name": "v0.6.0", "draft": True, "assets": [{"name": "bootstrap-manifest.json", "browser_download_url": "https://example.com/draft"}]},
            {"tag_name": "v0.7.0", "assets": []},
            {"tag_name": "v0.5.0", "assets": [{"name": "bootstrap-manifest.json", "browser_download_url": "https://example.com/stable"}]},
        ]
        with patch.object(installer, "opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(releases).encode()
            self.assertEqual(installer.preview_release()["manifest_url"], "https://example.com/stable")

    def test_preview_fetch_still_checks_signature(self):
        config = {**self.config, "channel": "preview"}
        with patch.object(installer, "preview_release", return_value={"manifest_url": self.base + "/manifest.json"}):
            self.assertEqual(installer.fetch_manifest(config, allow_local=True), self.envelope)
            tampered = {**self.envelope, "payload": {**self.payload, "version": "9.0.0"}}
            (self.server_root / "manifest.json").write_text(json.dumps(tampered))
            with self.assertRaises(installer.InstallError):
                installer.fetch_manifest(config, allow_local=True)

    def test_regular_channel_never_queries_preview_feed(self):
        with patch.object(installer, "preview_release") as preview:
            self.assertEqual(installer.fetch_manifest(self.config, allow_local=True), self.envelope)
        preview.assert_not_called()

    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        numbers = cls.key.public_key().public_numbers()
        cls.public = {"n": format(numbers.n, "x"), "e": numbers.e}

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.server_root = self.root / "server"
        self.server_root.mkdir()
        def handler(*args, **kwargs):
            return QuietHandler(*args, directory=str(self.server_root), **kwargs)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.destination = self.root / "installation"
        self.cancel = threading.Event()
        self.config = {"launcher_version": 2, "public_key": self.public, "manifest_url": self.base + "/manifest.json"}
        self.payload = {"schema": 2, "launcher_min": 2, "platform": installer.platform_id(), "version": "1.0.0", "python": "3.12.13",
                        "app": self.package("app", {"src/rs_studio/__init__.py": b"__version__ = '1.0'", "web/index.html": b"<html></html>",
                                                    "requirements/core.txt": b"numpy==1.26.4", "requirements/cuda.txt": b"torch @ cuda"}),
                        "ffmpeg": self.package("ffmpeg", {"ffmpeg.exe": b"ffmpeg", "avcodec.dll": b"codec"}),
                        "runtimes": {"core": self.runtime("core.txt", {"numpy-1.0-py3-none-any.whl": b"numpy" * 40, "torch-2.0-py3-none-any.whl": b"cpu torch" * 30}),
                                     "cuda": dict(self.runtime("cuda.txt", {"numpy-1.0-py3-none-any.whl": b"numpy" * 40, "torch-2.0+cu-py3-none-any.whl": b"cuda torch" * 90}), cuda_archs=[75, 86])}}
        self.envelope = self.sign(self.payload)
        (self.server_root / "manifest.json").write_text(json.dumps(self.envelope), encoding="utf-8")

    def package(self, name, files):
        archive = self.server_root / (name + ".zip")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
            for filename, value in files.items():
                output.writestr(filename, value)
        return {"id": name, "url": self.base + "/" + name + ".zip", "bytes": archive.stat().st_size,
                "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(), "unpacked_bytes": sum(map(len, files.values())), "files": len(files)}

    def runtime(self, requirements, wheels):
        listed = []
        for name, data in wheels.items():
            (self.server_root / name).write_bytes(data)
            listed.append({"name": name, "url": self.base + "/" + name.replace("+", "%2B"), "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
        return {"requirements": "requirements/" + requirements, "wheels": listed, "download_bytes": sum(len(data) for data in wheels.values())}

    def sign(self, payload):
        signature = self.key.sign(installer.canonical(payload), padding.PKCS1v15(), hashes.SHA256())
        return {"payload": payload, "signature": base64.b64encode(signature).decode()}

    def install(self, probe=lambda *args: None, runtime="core"):
        return installer.install(self.destination, self.envelope, self.config, self.cancel, lambda *args, **detail: None,
                                 runtime=runtime, allow_local=True, probe=probe, prepare=fake_environment)


    def test_installation_keeps_setup_configuration_for_update_checks(self):
        self.install()
        self.assertEqual(json.loads((self.destination / "bootstrap-release.json").read_text()), self.config)


    def offer_models(self):
        self.payload["models"] = [{"id": "demucs", "label": "Demucs", "kind": "Stem separation", "size": 5},
                                  {"id": "roformer", "label": "BS-RoFormer", "kind": "Stem separation", "size": 7}]
        self.envelope = self.sign(self.payload)
        (self.server_root / "manifest.json").write_text(json.dumps(self.envelope), encoding="utf-8")

    def test_manifest_model_list_is_validated(self):
        self.offer_models()
        self.assertEqual(len(installer.validate_manifest(self.envelope, self.config, allow_local=True)["models"]), 2)
        for bad in ({"id": "../x", "label": "X", "kind": "K", "size": 1}, {"id": "x", "label": "", "kind": "K", "size": 1},
                    {"id": "x", "label": "X", "kind": "K", "size": 0}):
            with self.subTest(bad=bad), self.assertRaises(installer.InstallError):
                installer.validate_manifest(self.sign({**self.payload, "models": [bad]}), self.config, allow_local=True)


    def test_cuda_environment_is_separate_and_remembered(self):
        core = self.install()
        cuda = self.install(runtime="cuda")
        self.assertNotEqual(core["environment"], cuda["environment"])
        self.assertTrue(Path(cuda["environment"]).name.startswith("cuda-"))
        self.assertEqual(installer.installed_release(self.destination, self.config, allow_local=True), cuda)
        with self.assertRaises(installer.InstallError):
            self.install(runtime="rocm")

    def test_cuda_check_advises_without_blocking(self):
        runtime = {"cuda_archs": [50, 60, 61, 70, 75, 80, 86, 90]}
        def smi(output):
            return lambda: output
        def missing():
            raise FileNotFoundError("nvidia-smi")
        cases = [
            (missing, False, "No NVIDIA"),
            (smi("NVIDIA GeForce RTX 3070, 560.94, 8192, 8.6\n"), True, "3070 · 8 GB"),
            # sm_89 has no kernels of its own in the list but runs the sm_86 ones.
            (smi("NVIDIA GeForce RTX 4090, 560.94, 24564, 8.9\n"), True, "4090"),
            (smi("NVIDIA GeForce GTX 1050, 560.94, 2048, 6.1\n"), True, "low VRAM"),
            (smi("NVIDIA GeForce RTX 5080, 576.02, 16303, 12.0\n"), False, "not supported"),
            (smi("NVIDIA GeForce GTX 680, 472.12, 2048, 3.0\n"), False, "too old for CUDA"),
            (smi("NVIDIA GeForce RTX 3070, 516.94, 8192, 8.6\n"), False, "driver too old"),
            # The supported card wins over a faster unsupported one.
            (smi("NVIDIA GeForce RTX 5090, 576.02, 32607, 12.0\nNVIDIA GeForce RTX 3060, 576.02, 12288, 8.6\n"), True, "3060"),
        ]
        for query, useful, text in cases:
            with self.subTest(text=text):
                result = installer.cuda_check(runtime, query)
                self.assertEqual(result["useful"], useful)
                self.assertIn(text, result["reason"])
        self.assertFalse(installer.cuda_check(None)["useful"])

    def test_download_resumes_from_valid_range_response(self):
        data = (self.server_root / 'ffmpeg.zip').read_bytes()
        class RangeHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                start = int(self.headers['Range'].removeprefix('bytes=').removesuffix('-'))
                self.send_response(206)
                self.send_header('Content-Range', f'bytes {start}-{len(data)-1}/{len(data)}')
                self.send_header('Content-Length', str(len(data)-start))
                self.end_headers()
                self.wfile.write(data[start:])
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), RangeHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        package = dict(self.payload['ffmpeg'], url=f'http://127.0.0.1:{server.server_port}/ffmpeg.zip')
        target = self.root / 'range-cache' / 'ffmpeg.zip'
        target.parent.mkdir()
        target.with_name('ffmpeg.zip.part').write_bytes(data[:20])
        installer.download(package, target, self.cancel, lambda *args: None, allow_local=True)
        self.assertEqual(target.read_bytes(), data)

    def test_interrupted_install_keeps_finished_files_and_resumes_partial_ones(self):
        wheels = self.payload["runtimes"]["core"]["wheels"]
        downloads = self.destination / "downloads" / "wheels"
        downloads.mkdir(parents=True)
        # One wheel finished before the interruption, the other stopped halfway.
        (downloads / wheels[0]["name"]).write_bytes((self.server_root / wheels[0]["name"]).read_bytes())
        (downloads / (wheels[1]["name"] + ".part")).write_bytes((self.server_root / wheels[1]["name"]).read_bytes()[:100])
        QuietHandler.ranges.clear()
        reports = []
        installer.install(self.destination, self.envelope, self.config, self.cancel, lambda *args, **detail: reports.append((args, detail)),
                          allow_local=True, probe=lambda *args: None, prepare=fake_environment)
        # app + ffmpeg fetched whole, the finished wheel not at all, the partial one from byte 100.
        self.assertEqual(sorted(QuietHandler.ranges, key=str), sorted([None, None, "bytes=100-"], key=str))
        downloading = [(args, detail) for args, detail in reports if args[0] == "Downloading"]
        self.assertTrue(all("file" in detail and "speed" in detail for _, detail in downloading))
        self.assertEqual(downloading[-1][0][1], downloading[-1][0][2])  # ends at 100 %
        # Installed and verified: downloads are no longer needed.
        self.assertFalse((self.destination / "downloads").exists())

    def test_existing_installation_is_reused_without_downloading(self):
        self.install()
        (self.destination / "current.json").unlink()  # e.g. setup started again
        QuietHandler.ranges.clear()
        self.install()
        self.assertEqual(QuietHandler.ranges, [])
        self.assertIsNotNone(installer.installed_release(self.destination, self.config, allow_local=True))

    def test_only_missing_libraries_are_downloaded(self):
        active = self.install()
        environment = Path(active["environment"])
        shutil.rmtree(next((environment / SITE).glob("torch-*.dist-info")))
        (environment / "rs-studio-environment.json").unlink()
        QuietHandler.ranges.clear()
        fetched = []
        installer.install(self.destination, self.envelope, self.config, self.cancel,
                          lambda stage, done, total, **detail: fetched.append(detail.get("file")) if stage == "Downloading" else None,
                          allow_local=True, probe=lambda *args: None, prepare=fake_environment)
        self.assertEqual(set(fetched), {"torch-2.0-py3-none-any.whl"})

    def test_libraries_that_are_all_there_need_no_downloads(self):
        wheels = self.destination / "downloads" / "wheels"   # made only by a download
        def uv(arguments, *args):
            if "--find-links" in arguments:
                self.assertTrue(wheels.is_dir(), "uv fails on a --find-links folder that is not there")
        with patch.object(installer, "run_uv", side_effect=uv) as run,                 patch.object(installer, "environment_python_version", return_value=self.payload["python"]):
            installer.install_environment(self.destination, "core", self.destination / "envs" / "core", self.destination / "app",
                                          wheels, self.payload, self.cancel, lambda *args, **detail: None)
        run.assert_called()

    def test_new_release_downloads_only_changed_libraries(self):
        self.install()
        self.payload["runtimes"]["core"] = self.runtime("core.txt", {"numpy-1.0-py3-none-any.whl": b"numpy" * 40,
                                                                     "torch-2.1-py3-none-any.whl": b"new torch" * 30})
        self.envelope = self.sign(self.payload)
        fetched = []
        installer.install(self.destination, self.envelope, self.config, self.cancel,
                          lambda stage, done, total, **detail: fetched.append(detail.get("file")) if stage == "Downloading" else None,
                          allow_local=True, probe=lambda *args: None, prepare=fake_environment)
        self.assertEqual(set(fetched), {"torch-2.1-py3-none-any.whl"})

    def test_failed_check_after_setting_up_libraries_rebuilds_them_next_time(self):
        active = self.install()
        (self.destination / "current.json").unlink()
        with self.assertRaises(installer.InstallError):   # a repair sets the libraries up again
            installer.install(self.destination, self.envelope, self.config, self.cancel, lambda *args, **detail: None,
                              repair=True, allow_local=True, prepare=fake_environment,
                              probe=lambda *args: (_ for _ in ()).throw(installer.InstallError("DLL load failed")))
        self.assertEqual(len(installer.missing_wheels(Path(active["environment"]), self.payload, "core")), 2)

    def test_repair_restores_a_library_the_receipt_still_lists(self):
        active = self.install()
        environment = Path(active["environment"])
        shutil.rmtree(next((environment / SITE).glob("numpy-*.dist-info")))
        self.install()                                   # trusts the receipt: nothing is checked
        self.assertEqual(len(installer.missing_wheels(environment, self.payload, "core")), 1)
        installer.install(self.destination, self.envelope, self.config, self.cancel, lambda *args, **detail: None,
                          repair=True, allow_local=True, probe=lambda *args: None, prepare=fake_environment)
        self.assertEqual(installer.missing_wheels(environment, self.payload, "core"), [])

    def test_damaged_finished_download_is_fetched_again(self):
        wheel = self.payload["runtimes"]["core"]["wheels"][0]
        target = self.destination / "downloads" / "wheels" / wheel["name"]
        target.parent.mkdir(parents=True)
        target.write_bytes(b"x" * wheel["bytes"])
        self.install()
        self.assertIsNotNone(installer.installed_release(self.destination, self.config, allow_local=True))

    def test_signature_is_required_and_tampering_is_rejected(self):
        envelope = installer.fetch_manifest(self.config, allow_local=True)
        self.assertEqual(envelope, self.envelope)
        changed = json.loads(json.dumps(envelope))
        changed["payload"]["runtimes"]["core"]["requirements"] = "requirements/cuda.txt"
        with self.assertRaises(installer.InstallError):
            installer.validate_manifest(changed, self.config, allow_local=True)
        self.assertFalse((self.destination / "current.json").exists())

    def test_complete_install_opens_gate_and_survives_offline(self):
        probes = []
        active = self.install(probe=lambda *args: probes.append(args))
        self.assertEqual(len(probes), 1)
        with patch.object(installer, "fetch_manifest", side_effect=AssertionError("Must not fetch when ready")):
            self.assertEqual(installer.installed_release(self.destination, self.config, allow_local=True), active)
        self.assertFalse(list((self.destination / "downloads").glob("*.zip")))
        ffmpeg = Path(active["ffmpeg_dir"])  # the environment stays; only ffmpeg is fetched again
        (ffmpeg / "avcodec.dll").unlink()
        self.assertIsNone(installer.installed_release(self.destination, self.config, allow_local=True))
        self.install()
        self.assertTrue((ffmpeg / "avcodec.dll").exists())

    def test_malformed_receipt_returns_to_setup(self):
        active = self.install()
        app = Path(active["app_dir"])
        (app / 'installed.json').write_text(json.dumps({'sha256': self.payload['app']['sha256'], 'inventory': []}))
        self.assertIsNone(installer.installed_release(self.destination, self.config, allow_local=True))

    def test_failed_probe_never_activates_release(self):
        def fail(*args):
            raise installer.InstallError("A DLL could not load")
        with self.assertRaisesRegex(installer.InstallError, "DLL"):
            self.install(probe=fail)
        self.assertFalse((self.destination / "current.json").exists())
        self.assertIsNone(installer.installed_release(self.destination, self.config, allow_local=True))
        self.install()
        self.assertIsNotNone(installer.installed_release(self.destination, self.config, allow_local=True))

    def test_failed_replacement_keeps_previous_active_release(self):
        self.install()
        original = (self.destination / "current.json").read_bytes()
        self.payload["app"] = self.package("app2", {"src/rs_studio/__init__.py": b"new", "web/index.html": b"new",
                                                    "requirements/core.txt": b"numpy==2", "requirements/cuda.txt": b"torch"})
        self.envelope = self.sign(self.payload)
        with self.assertRaises(installer.InstallError):
            self.install(probe=lambda *args: (_ for _ in ()).throw(installer.InstallError("failure")))
        self.assertEqual((self.destination / "current.json").read_bytes(), original)

    def test_download_resume_when_server_ignores_range(self):
        package = self.payload["ffmpeg"]
        target = self.root / "cache" / "ffmpeg.zip"
        target.parent.mkdir()
        target.with_name("ffmpeg.zip.part").write_bytes((self.server_root / "ffmpeg.zip").read_bytes()[:20])
        QuietHandler.ranges.clear()
        installer.download(package, target, self.cancel, lambda *args: None, allow_local=True)
        self.assertIn("bytes=20-", QuietHandler.ranges)
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), package["sha256"])

    def test_checksum_failure_and_cancellation_never_activate(self):
        archive = self.server_root / "ffmpeg.zip"
        content = bytearray(archive.read_bytes())
        content[5] ^= 1
        archive.write_bytes(content)
        with self.assertRaisesRegex(installer.InstallError, "damaged"):
            self.install()
        self.assertFalse((self.destination / "current.json").exists())
        self.cancel.set()
        with self.assertRaises(installer.Cancelled):
            self.install()

    def test_uv_failure_and_cancel_are_reported(self):
        with patch.object(installer, "uv_executable", return_value=Path(sys.executable)):
            with self.assertRaisesRegex(installer.InstallError, "Installing libraries failed"):
                installer.run_uv(["-c", "import sys; print('error: no matching wheel'); sys.exit(2)"], self.root, self.cancel)
            self.cancel.set()
            with self.assertRaises(installer.Cancelled):
                installer.run_uv(["-c", "import time; time.sleep(30)"], self.root, self.cancel)

    def test_unsafe_archive_paths_links_and_duplicates_rejected(self):
        for name in ("../outside", "/absolute", "C:/outside", "a\\b", "a/../b", "CON", "a./b", "a//b", "a/b:stream"):
            with self.subTest(name=name), self.assertRaises(installer.InstallError):
                installer.archive_path(name)
        for names, link in [(["same", "SAME"], False), (["link"], True), (["installed.json"], False)]:
            archive = self.server_root / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as output:
                for name in names:
                    info = zipfile.ZipInfo(name)
                    if link:
                        info.create_system = 3
                        info.external_attr = 0o120777 << 16
                    output.writestr(info, b"x")
            package = {"unpacked_bytes": len(names), "files": len(names)}
            destination = self.root / ("extract-" + str(len(names)) + str(link) + names[0])
            destination.mkdir()
            with self.assertRaises(installer.InstallError):
                installer.extract(archive, destination, package, self.cancel, lambda *args: None)

    def test_https_and_version_compatibility_required(self):
        with self.assertRaises(installer.InstallError):
            installer.fetch_manifest(self.config)
        for url in ("file:///tmp/a", "http://example.com/a", "https://user:pass@example.com/a"):
            with self.subTest(url=url), self.assertRaises(installer.InstallError):
                installer.checked_url(url, allow_local=True)
        with self.assertRaisesRegex(installer.InstallError, "newer RS Studio installer"):
            installer.validate_manifest(self.envelope, dict(self.config, launcher_version=1), allow_local=True)
        self.assertIn(2, installer.SCHEMAS, "an installation from before 1.0 is still read, to update it")
        for field, value in (("platform", "another-system"), ("schema", max(installer.SCHEMAS) + 1)):
            with self.subTest(field), self.assertRaisesRegex(installer.InstallError, "not compatible with this computer"):
                installer.validate_manifest(self.sign({**self.payload, field: value}), self.config, allow_local=True)
        self.payload["runtimes"]["core"]["requirements"] = "../outside.txt"
        with self.assertRaises(installer.InstallError):
            installer.validate_manifest(self.sign(self.payload), self.config, allow_local=True)

    def release(self, version, torch=b"cpu torch" * 30, app=None):
        """Sign another release; a torch of other bytes is another library set."""
        self.payload["version"] = version
        self.payload["runtimes"]["core"] = self.runtime("core.txt", {"numpy-1.0-py3-none-any.whl": b"numpy" * 40,
                                                                     f"torch-{len(torch)}-py3-none-any.whl": torch})
        if app:
            self.payload["app"] = self.package(app, {"src/rs_studio/__init__.py": app.encode(), "web/index.html": b"<html></html>",
                                                     "requirements/core.txt": b"numpy", "requirements/cuda.txt": b"torch"})
        self.envelope = self.sign(self.payload)

    def install_kept(self, activate=False, fetched=None):
        report = (lambda stage, done, total, **detail: fetched.append(detail.get("file")) if stage == "Downloading" else None) \
            if fetched is not None else (lambda *args, **detail: None)
        return installer.install(self.destination, self.envelope, self.config, self.cancel, report, activate=activate,
                                 allow_local=True, probe=lambda *args: None, prepare=fake_environment)

    def versions(self):
        return [(row["version"], row["default"], row["ready"])
                for row in installer.installed_versions(self.destination, self.config, allow_local=True)]

    def test_versions_are_kept_side_by_side_without_changing_each_other(self):
        self.release("1.0.0")
        first = self.install_kept()
        self.release("1.1.0", torch=b"new torch" * 40)
        fetched = []
        second = self.install_kept(fetched=fetched)
        self.assertEqual(set(fetched), {"torch-360-py3-none-any.whl"}, "only the changed library; the rest is linked")
        self.assertNotEqual(first["environment"], second["environment"])
        site = Path(first["environment"]) / SITE
        self.assertEqual(sorted(path.name for path in site.iterdir()), ["numpy-1.0.dist-info", "torch-270.dist-info"])
        self.assertEqual(self.versions(), [("1.1.0", False, True), ("1.0.0", True, True)], "the first stays the default")
        installer.set_default(self.destination, "1.1.0", self.config, allow_local=True)
        self.assertEqual(installer.installed_release(self.destination, self.config, allow_local=True)["version"], "1.1.0")
        with self.assertRaises(installer.InstallError):
            installer.set_default(self.destination, "9.9.9", self.config, allow_local=True)

    def test_a_failed_update_leaves_the_libraries_it_shares_with_the_running_version(self):
        self.release("1.0.0", app="app-1")
        running = self.install_kept()
        self.release("1.1.0", app="app-2")   # the same libraries, a new app package that fails its check
        with self.assertRaises(installer.InstallError):
            installer.install(self.destination, self.envelope, self.config, self.cancel, lambda *args, **detail: None,
                              activate=False, allow_local=True, prepare=fake_environment,
                              probe=lambda *args: (_ for _ in ()).throw(installer.InstallError("DLL load failed")))
        self.assertEqual(self.versions(), [("1.0.0", True, True)], "the running version is still complete")
        self.assertTrue((Path(running["environment"]) / SITE / "numpy-1.0.dist-info").is_dir())

    def test_removing_a_version_deletes_only_what_no_other_uses(self):
        self.release("1.0.0", app="app-1")
        first = self.install_kept()
        self.release("1.1.0", torch=b"new torch" * 40, app="app-2")
        second = self.install_kept()
        self.assertEqual(first["ffmpeg_dir"], second["ffmpeg_dir"])
        self.assertEqual(installer.remove(self.destination, "1.0.0", self.config, allow_local=True), [])
        self.assertEqual(self.versions(), [("1.1.0", True, True)], "the default falls to the one left")
        self.assertFalse(Path(first["app_dir"]).exists())
        self.assertFalse(Path(first["environment"]).exists())
        self.assertTrue(Path(second["ffmpeg_dir"]).exists(), "still used by 1.1.0")
        installer.remove(self.destination, "1.1.0", self.config, allow_local=True)
        self.assertEqual(self.versions(), [])
        self.assertFalse((self.destination / "current.json").exists())
        self.assertEqual([path for kind in ("versions/app", "versions/ffmpeg", "envs") for path in (self.destination / kind).iterdir()], [])
        with self.assertRaisesRegex(installer.InstallError, "not installed"):
            installer.remove(self.destination, "1.1.0", self.config, allow_local=True)

    def test_a_manifest_that_cannot_be_read_keeps_every_folder(self):
        self.release("1.0.0", app="app-1")
        first = self.install_kept()
        self.release("1.1.0", app="app-2")
        self.install_kept()
        (self.destination / "versions/manifests/broken.json").write_text("{")
        installer.remove(self.destination, "1.0.0", self.config, allow_local=True)
        self.assertTrue(Path(first["app_dir"]).exists())

    def old_installation(self):
        """A folder as setup left it before 1.0: one environment per runtime (envs/core), the
        version only in current.json, its pywebview launcher beside it, a project in data/."""
        self.release("0.5.0-rc.4", app="app-old")
        old = self.install_kept(activate=True)
        os.replace(old["environment"], self.destination / "envs/core")
        shutil.rmtree(self.destination / "versions/manifests")
        (self.destination / "RS Studio.exe").write_bytes(b"old launcher")
        (self.destination / "data").mkdir(exist_ok=True)
        (self.destination / "data/song.chart").write_text("my song")
        return old

    def test_an_installation_from_before_1_0_is_updated_in_place(self):
        old = self.old_installation()
        self.assertEqual(self.versions(), [("0.5.0-rc.4", True, False)], "listed, but not started by the window")
        self.release("1.0.0", torch=b"new torch" * 40, app="app-new")
        fetched = []
        new = self.install_kept(activate=True, fetched=fetched)
        self.assertEqual(set(fetched), {"app-new.zip", "torch-360-py3-none-any.whl"},
                         "the old libraries are the new environment's start: only what changed is downloaded")
        self.assertEqual(self.versions(), [("1.0.0", True, True)])
        for gone in (old["app_dir"], self.destination / "envs/core", self.destination / "RS Studio.exe"):
            self.assertFalse(Path(gone).exists(), gone)
        self.assertTrue(Path(new["ffmpeg_dir"]).exists(), "the same FFmpeg, still used")
        self.assertEqual((self.destination / "data/song.chart").read_text(), "my song")

    def test_the_windows_program_in_the_same_folder_is_not_taken_for_the_old_launcher(self):
        self.old_installation()
        (self.destination / "resources").mkdir()
        (self.destination / "resources/app.asar").write_bytes(b"window")
        self.release("1.0.0", app="app-new")
        self.install_kept(activate=True)
        self.assertTrue((self.destination / "RS Studio.exe").exists())

    def test_offered_versions_start_at_the_first_with_the_format_guard(self):
        def published(tag, prerelease=False, draft=False):
            return {"tag_name": tag, "prerelease": prerelease, "draft": draft,
                    "assets": [{"name": "bootstrap-manifest.json", "browser_download_url": f"https://example.com/{tag}"}]}
        feed = [published("v0.5.0-rc.4", True), published("v0.5.0-rc.5", True), published("v0.6.0"), published("v0.7.0", draft=True)]
        with patch.object(installer, "opener") as opener, patch.object(installer, "FIRST_VERSION", "0.5.0-rc.5"):
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(feed).encode()
            self.assertEqual([row["version"] for row in installer.available_versions("preview")], ["0.6.0", "0.5.0-rc.5"])
            self.assertEqual([row["version"] for row in installer.available_versions("stable")], ["0.6.0"])

    def test_the_command_line_installs_lists_and_removes_versions(self):
        config = self.root / "launcher-config.json"
        config.write_text(json.dumps({**self.config, "launcher_version": installer.LAUNCHER_VERSION}))
        def run(*args):
            out = io.StringIO()
            with redirect_stdout(out), patch.object(installer, "health_check"), \
                    patch.object(installer, "install_environment", fake_environment):
                code = installer.main(["--root", str(self.destination), "--config", str(config), "--allow-local", *args])
            return code, [json.loads(line) for line in out.getvalue().splitlines()]
        code, lines = run("install", "2.0", "--from", self.base + "/manifest.json")
        self.assertEqual((code, lines[-1]), (1, {"error": "That manifest is for RS Studio 1.0.0, not 2.0.", "cancelled": False}))
        code, lines = run("install", "1.0.0", "--from", self.base + "/manifest.json")
        self.assertEqual(code, 0)
        self.assertTrue({"progress", "done", "total", "file", "speed"} <= set(lines[0]))
        self.assertEqual(lines[-1], {"result": {"version": "1.0.0", "runtime": "core", "default": True}})
        self.assertEqual(run("installed")[1][-1]["result"][0]["version"], "1.0.0")
        self.assertEqual(run("verify", "1.0.0")[1][-1], {"result": {"version": "1.0.0", "ready": True}})
        self.assertEqual(run("models", "1.0.0", "not-in-this-release")[1][-1], {"result": {"failed": []}},
                         "only the models the release offers are fetched")
        command = run("command")[1][-1]["result"]
        active = installer.installed_release(self.destination, self.config, allow_local=True)
        self.assertEqual((command["version"], command["python"], command["args"][1:], command["cwd"]),
                         ("1.0.0", str(installer.environment_python(Path(active["environment"]))), ["--serve"], active["app_dir"]))
        self.assertEqual(command["env"]["RS_STUDIO_DATA_ROOT"], str(self.destination.resolve() / "data"))
        self.assertIn("PYTHONHOME", command["unset"])
        self.assertEqual(run("command", "9.9")[1][-1]["error"], "RS Studio 9.9 is not installed here.")
        self.assertEqual(run("remove", "1.0.0")[1][-1], {"result": {"version": "1.0.0", "in_use": []}})
        self.assertEqual(run("installed")[1][-1], {"result": []})

    # A version whose app is a stand-in server, reporting how it was started.
    STUB_APP = b"""import http.server, json, os, sys, threading
assert sys.argv[1:] == ["--serve"], sys.argv
seen = {name: os.environ.get(name) for name in ("RS_STUDIO_APP_ROOT", "RS_STUDIO_DATA_ROOT", "RS_STUDIO_SHELL_PID")}
class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = ("<title>stub</title><pre id=seen>" + json.dumps({**seen, "prefix": sys.prefix, "cwd": os.getcwd()}) + "</pre>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
print("RS_STUDIO_READY", server.server_address[1], flush=True)
threading.Timer(120, os._exit, [0]).start()
server.serve_forever()
"""

    def stub_release(self, version, torch=None, app=None):
        """A signed release of the stand-in app, served as the newest one, and the launcher's
        config for it (in a file, as the window takes it). Another torch is another
        environment; app, another standalone.py."""
        if torch:
            self.release(version, torch=torch)
        self.payload["version"] = version
        self.payload["app"] = self.package("app-" + version, {"standalone.py": app or self.STUB_APP,
                                                              "src/rs_studio/__init__.py": b"", "web/index.html": b""})
        self.config["launcher_version"] = installer.LAUNCHER_VERSION
        self.envelope = self.sign(self.payload)
        (self.server_root / "manifest.json").write_text(json.dumps(self.envelope), encoding="utf-8")
        config = self.root / "launcher-config.json"
        config.write_text(json.dumps(self.config))
        return config

    def electron_window(self, env=None):
        """window(*launcher args, wait_for_app) -> (electron, inspector port, page)."""
        from playwright.sync_api import sync_playwright
        env = {**test_electron_shell._isolated_env(self.root / "electron"), "RS_STUDIO_ALLOW_LOCAL": "1", **(env or {})}
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)

        def window(*args, wait_for_app=True):
            electron, inspect, _browser, page = test_electron_shell.start_electron(env, playwright, args=args, wait_for_app=wait_for_app)
            self.addCleanup(lambda: electron.poll() is None and (electron.kill(), electron.wait(15)))
            return electron, inspect, page
        return window

    @staticmethod
    def real_environment(root, runtime, environment, app, wheels, payload, cancel, progress):
        """A real (empty) virtual environment, for the stand-in app; no uv, no downloads. One
        that is there (linked from another) is kept, as uv keeps it for the same Python."""
        if not (environment / "pyvenv.cfg").is_file():
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(environment)], check=True)

    @unittest.skipUnless(test_electron_shell.ELECTRON.is_file(), "Electron is not installed in launcher/")
    def test_the_window_starts_the_installed_default_version(self):
        self.stub_release("1.0.0")
        active = installer.install(self.destination, self.envelope, self.config, self.cancel, lambda *args, **detail: None,
                                   allow_local=True, probe=lambda *args: None, prepare=self.real_environment)
        window = self.electron_window()
        electron, inspect, page = window("--install-root", str(self.destination))
        seen = json.loads(page.text_content("#seen"))
        self.assertEqual(Path(seen["prefix"]).resolve(), Path(active["environment"]).resolve(), "the version's own Python")
        self.assertEqual((seen["RS_STUDIO_APP_ROOT"], seen["cwd"]), (active["app_dir"], active["app_dir"]))
        self.assertEqual(seen["RS_STUDIO_DATA_ROOT"], str(self.destination / "data"))
        self.assertEqual(seen["RS_STUDIO_SHELL_PID"], str(electron.pid), "it goes when the window goes")
        self.assertEqual(test_electron_shell.main_eval(inspect, "electron.app.getPath('userData')"),
                         str(self.destination / "data" / ".electron"))
        electron.kill()
        electron.wait(15)

        # A version that is not there: the window says so instead of starting anything.
        _electron, _inspect, page = window("--install-root", str(self.destination), "--version", "9.9", wait_for_app=False)
        page.wait_for_selector("text=RS Studio 9.9 is not installed here.", timeout=30000)
        self.assertTrue(page.url.startswith("data:"))

    def setup_window(self, config):
        """The window on self.destination, in setup."""
        window = self.window_with_installer()
        _electron, _inspect, page = window("--install-root", str(self.destination), "--config", str(config), wait_for_app=False)
        page.wait_for_selector("#install:not([disabled])", timeout=60000)
        return page

    def window_with_installer(self):
        """window(...) as electron_window's, running the real installer command line with
        only uv and the startup check stood in for."""
        wrapper = self.root / "installer-without-uv.py"
        wrapper.write_text(f"""import sys
sys.path[:0] = [{str(Path(installer.__file__).parent)!r}, {str(Path(__file__).parent)!r}]
import installer, test_bootstrap_installer
installer.install_environment = test_bootstrap_installer.InstallerTests.real_environment
installer.health_check = lambda *args, **kwargs: None
installer.cuda_check = lambda runtime, query=None: {{"useful": runtime is not None, "reason": "stand-in card"}}
# A test names a version here whose server cannot be spawned: its folder is not there.
unstartable = __import__("pathlib").Path({str(self.root / "unstartable")!r})
if unstartable.is_file() and sys.argv[-2:] == ["command", unstartable.read_text()]:
    ready = installer.ready_release
    installer.ready_release = lambda *args, **kwargs: {{**ready(*args, **kwargs), "app_dir": str(unstartable) + "-folder"}}
sys.exit(installer.main())
""")
        return self.electron_window({"RS_STUDIO_INSTALLER": str(wrapper)})

    def finish_setup_and_open(self, page):
        page.click("#install")
        page.wait_for_selector("#install:has-text('Finish'):not([disabled])", timeout=120000)
        page.click("#install")   # Open RS Studio now
        page.wait_for_url("http://127.0.0.1:*/", timeout=60000)
        seen = json.loads(page.text_content("#seen"))
        active = installer.installed_release(self.destination, self.config, allow_local=True)
        self.assertEqual(active["version"], installer.FIRST_VERSION)
        self.assertEqual(Path(seen["prefix"]).resolve(), Path(active["environment"]).resolve())

    @unittest.skipUnless(test_electron_shell.ELECTRON.is_file(), "Electron is not installed in launcher/")
    def test_an_update_installs_only_when_asked_and_takes_over_on_the_next_start(self):
        config = self.stub_release("1.0.0")
        installer.install(self.destination, self.envelope, self.config, self.cancel, lambda *args, **detail: None,
                          allow_local=True, probe=lambda *args: None, prepare=self.real_environment)
        self.stub_release("1.1.0", torch=b"new torch" * 40)
        window, previous = self.window_with_installer(), []

        def started(expected):
            for electron in previous:   # one RS Studio at a time: a second start only brings it forward
                electron.kill()
                electron.wait(15)
            electron, _inspect, page = window("--install-root", str(self.destination), "--config", str(config))
            previous[:] = [electron]
            seen = json.loads(page.text_content("#seen"))
            row = next(row for row in installer.installed_versions(self.destination, self.config, allow_local=True)
                       if row["version"] == expected)
            active = installer.ready_release(self.destination, installer.kept_versions(
                self.destination, self.config, allow_local=True)[expected], self.config, allow_local=True)
            self.assertEqual(Path(seen["prefix"]).resolve(), Path(active["environment"]).resolve(), expected)
            return page, row

        def update_state(page):
            return page.evaluate("() => window.desktop.app_update(() => {})")

        page, _ = started("1.0.0")
        self.assertEqual(update_state(page)["state"], "idle", "a start downloads nothing")
        self.assertEqual(self.versions(), [("1.0.0", True, True)])
        page.evaluate("() => window.desktop.update_now()")
        test_electron_shell._until(lambda: update_state(page)["state"] == "ready", 120, "the update was not installed")
        self.assertEqual(self.versions(), [("1.1.0", False, True), ("1.0.0", True, True)], "beside it, not yet the default")

        # The next start opens the update; once it is up, it is the only version.
        page, _ = started("1.1.0")
        test_electron_shell._until(lambda: self.versions() == [("1.1.0", True, True)], 30, "the old version stayed")

        # An update that cannot start: the version before it starts instead, and stays.
        self.stub_release("1.2.0", torch=b"bad torch" * 50, app=b"raise SystemExit(3)")
        page.evaluate("() => window.desktop.update_now()")
        test_electron_shell._until(lambda: update_state(page)["state"] == "ready", 120, "the update was not installed")
        started("1.1.0")
        self.assertEqual(json.loads((self.destination / "update-failed.json").read_text())["version"], "1.2.0")
        self.assertEqual(self.versions(), [("1.2.0", False, True), ("1.1.0", True, True)])

        # One whose server cannot even be spawned: the same.
        page, _ = started("1.1.0")
        self.stub_release("1.3.0", torch=b"more torch" * 60)
        page.evaluate("() => window.desktop.update_now()")
        test_electron_shell._until(lambda: update_state(page)["state"] == "ready", 120, "the update was not installed")
        (self.root / "unstartable").write_text("1.3.0")
        started("1.1.0")
        self.assertEqual(json.loads((self.destination / "update-failed.json").read_text())["version"], "1.3.0")

    @unittest.skipUnless(sys.platform == "win32" and test_electron_shell.ELECTRON.is_file(), "Windows, with Electron in launcher/")
    def test_cuda_is_added_from_the_app_beside_the_running_environment(self):
        config = self.stub_release("1.0.0")
        core = installer.install(self.destination, self.envelope, self.config, self.cancel, lambda *args, **detail: None,
                                 allow_local=True, probe=lambda *args: None, prepare=self.real_environment)
        window = self.window_with_installer()
        electron, _inspect, page = window("--install-root", str(self.destination), "--config", str(config))
        cuda = lambda action=None: page.evaluate("(action) => window.desktop.cuda(action)", action)
        self.assertEqual(cuda()["state"], "idle")
        update = lambda: page.evaluate("() => window.desktop.app_update(() => {})")
        self.stub_release("1.1.0")
        self.assertEqual(cuda("install")["state"], "downloading")
        # An update asked for meanwhile waits its turn (the installer's lock) and gets CUDA too.
        page.evaluate("() => window.desktop.update_now()")
        test_electron_shell._until(lambda: cuda()["state"] != "downloading" and update()["state"] in ("ready", "failed"),
                                   120, "CUDA and the update were not installed")
        self.assertEqual(cuda()["state"], "installed", cuda().get("message"))
        self.assertEqual(update()["state"], "ready", update().get("message"))
        self.assertTrue(Path(core["environment"]).is_dir(), "the running environment stays")
        self.assertEqual([row["runtime"] for row in installer.installed_versions(
            self.destination, self.config, allow_local=True)], ["cuda", "cuda"])

        electron.kill()
        electron.wait(15)
        _electron, _inspect, page = window("--install-root", str(self.destination), "--config", str(config))
        self.assertTrue(Path(json.loads(page.text_content("#seen"))["prefix"]).name.startswith("cuda-"))

    @unittest.skipUnless(test_electron_shell.ELECTRON.is_file(), "Electron is not installed in launcher/")
    def test_setup_updates_an_installation_from_before_1_0_keeping_its_projects(self):
        self.release("0.5.0-rc.4", app="app-old")
        old = installer.install(self.destination, self.envelope, self.config, self.cancel, lambda *args, **detail: None,
                                allow_local=True, probe=lambda *args: None, prepare=self.real_environment)
        os.replace(old["environment"], self.destination / "envs/core")   # as setup left it before 1.0
        shutil.rmtree(self.destination / "versions/manifests")
        (self.destination / "data").mkdir(exist_ok=True)
        (self.destination / "data/song.chart").write_text("my song")
        page = self.setup_window(self.stub_release(installer.FIRST_VERSION))
        self.assertEqual((page.text_content("#heading"), page.text_content("#install")), ("Update RS Studio", "Update"))
        self.assertIn("0.5.0-rc.4 is installed", page.text_content("#status"))
        self.finish_setup_and_open(page)
        self.assertEqual((self.destination / "data/song.chart").read_text(), "my song")
        self.assertFalse((self.destination / "envs/core").exists())

    @unittest.skipUnless(test_electron_shell.ELECTRON.is_file(), "Electron is not installed in launcher/")
    def test_setup_in_the_window_installs_the_newest_version_and_opens_it(self):
        page = self.setup_window(self.stub_release(installer.FIRST_VERSION))
        self.assertEqual((page.text_content("#heading"), page.text_content("#version")), ("Install RS Studio", installer.FIRST_VERSION))
        self.assertEqual(page.text_content("#folder"), str(self.destination))
        self.assertEqual(page.evaluate("() => document.querySelector('header').offsetHeight"), 32, "the header is the window's title bar")
        page.click("#install")   # Folder -> Components
        self.assertEqual(page.text_content("#heading"), "Components")
        self.assertTrue(page.is_visible("#choose") and not page.is_visible("#where"))
        page.click("#back")
        self.assertTrue(page.is_visible("#where"))
        page.click("#install")
        page.click("#install")   # no models in this release: Install
        page.wait_for_selector("#install:has-text('Finish'):not([disabled])", timeout=120000)
        page.click("#details")
        self.assertIn("Checking installation", page.inner_text("#lines"))
        page.click("#install")   # Open RS Studio now
        page.wait_for_url("http://127.0.0.1:*/", timeout=60000)
        seen = json.loads(page.text_content("#seen"))
        active = installer.installed_release(self.destination, self.config, allow_local=True)
        self.assertEqual(active["version"], installer.FIRST_VERSION)
        self.assertEqual(Path(seen["prefix"]).resolve(), Path(active["environment"]).resolve())

    @unittest.skipUnless(test_electron_shell.ELECTRON.is_file(), "Electron is not installed in launcher/")
    def test_setup_applies_other_components_and_retry_repeats_it(self):
        # The page of an installation, which setup reaches only through Browse's dialog: shown
        # by the preview (tools/setup-preview.js), its calls recorded.
        _electron, _inspect, page = self.electron_window()("--setup-preview", wait_for_app=False)
        page.wait_for_selector("#scenario")
        page.evaluate("""() => { window.calls = [];
            for (const name of ["open", "repair", "install"])
                window.setupFake[name] = async (cuda) => { window.calls.push([name, cuda]); }; }""")
        page.select_option("#scenario", "Already installed")
        page.wait_for_selector("#install:has-text('Open')")
        page.uncheck("#cuda")
        page.wait_for_selector("#install:has-text('Apply')")
        page.click("#install")
        page.select_option("#scenario", "Setup stopped")
        page.click("#install:has-text('Retry')")
        self.assertEqual(page.evaluate("() => window.calls"), [["repair", False], ["repair", False]])

    def test_concurrent_installation_is_rejected(self):
        with installer.installation_lock(self.destination):
            with self.assertRaisesRegex(installer.InstallError, "already running"):
                with installer.installation_lock(self.destination):
                    pass


if __name__ == "__main__":
    unittest.main()
