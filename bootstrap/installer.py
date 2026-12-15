"""Standard-library-only installation engine; RS Studio's window (launcher/) runs it as a
command line (main(), frozen by rs-installer.spec).

GitHub only hosts the signed manifest, the small app package and FFmpeg. The
Python libraries come from their original sources (PyPI, download.pytorch.org):
the bundled uv installs the exact, hash-pinned requirements shipped inside the
signed app package into a private virtual environment.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections import deque
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

# Releases from 1.0 on are schema 3 (tools/package-bootstrap.py), which the pywebview setup
# of the 0.x releases refuses: it would install one and start it without its window. 2 is
# still read, for an installation from before 1.0 that setup updates in place.
SCHEMAS = (2, 3)
LAUNCHER_VERSION = 4  # 3 added --runtime; 4 reads the installation's update channel
RELEASES_API = "https://api.github.com/repos/Ruslando/RS-Studio/releases"
MAX_MANIFEST = 1024 * 1024
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
SHA256 = re.compile(r"^[a-f0-9]{64}$")
PYTHON = re.compile(r"^3\.\d{1,2}\.\d{1,3}$")
DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
PACKAGES = ("app", "ffmpeg")
LABELS = {"app": "RS Studio application", "ffmpeg": "FFmpeg audio tools"}
RUNTIMES = ("core", "cuda")  # core is required; cuda swaps in GPU-enabled PyTorch
PYPI = "https://pypi.org/simple"
# ponytail: CUDA 12.x minimum Windows driver; move into the manifest if the CUDA major changes.
CUDA_DRIVER_MIN = (528, 33)
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
# The oldest version the launcher offers: the first made for the Electron window. Earlier
# releases stay with the old setup. It also knows the project format, so it asks before
# saving over a project from a newer version instead of losing what it lacks.
FIRST_VERSION = "0.5.0-rc.6"


class InstallError(Exception):
    pass


class Cancelled(InstallError):
    pass


def canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def verify_signature(payload: dict, signature: str, key: dict) -> None:
    """Verify RSA PKCS#1 v1.5 / SHA-256 without bundling a crypto dependency.

    Release generation signs with cryptography; only a public key ships here.
    The entire encoded block is compared, including padding and DigestInfo.
    """
    try:
        if len(key["n"]) > 2048:
            raise ValueError("Release public key is too large")
        n, e = int(key["n"], 16), int(key["e"])
        if n.bit_length() < 3072 or e != 65537:
            raise ValueError("Invalid release public key")
        width = (n.bit_length() + 7) // 8
        signed = base64.b64decode(signature, validate=True)
        if len(signed) != width or int.from_bytes(signed, "big") >= n:
            raise ValueError("Invalid signature size")
        actual = pow(int.from_bytes(signed, "big"), e, n).to_bytes(width, "big")
        digest = DIGEST_INFO + hashlib.sha256(canonical(payload)).digest()
        expected = b"\x00\x01" + b"\xff" * (width - len(digest) - 3) + b"\x00" + digest
        if actual != expected:
            raise ValueError("Signature mismatch")
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        raise InstallError("The release signature is not valid.") from exc


def platform_id() -> str:
    machine = platform.machine().lower()
    architecture = "x64" if machine in {"amd64", "x86_64"} else machine
    return f"{platform.system().lower()}-{architecture}"


def checked_url(url: str, *, allow_local: bool = False) -> str:
    parsed = urllib.parse.urlsplit(url)
    local = allow_local and parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if (parsed.scheme != "https" and not local) or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise InstallError("Release downloads require an HTTPS URL.")
    return url


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_local: bool):
        self.allow_local = allow_local

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        checked_url(newurl, allow_local=self.allow_local)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def opener(allow_local: bool = False):
    return urllib.request.build_opener(SafeRedirect(allow_local))


def validate_manifest(envelope: dict, config: dict, *, allow_local: bool = False) -> dict:
    try:
        payload = envelope["payload"]
        verify_signature(payload, envelope["signature"], config["public_key"])
        if payload["schema"] not in SCHEMAS or payload["platform"] != platform_id():
            raise InstallError("This release is not compatible with this computer.")
        if payload["launcher_min"] > config["launcher_version"]:
            raise InstallError("This release requires a newer RS Studio installer.")
        if not PYTHON.fullmatch(payload["python"]):
            raise InstallError("Invalid Python version in release.")
        if not isinstance(payload.get("notes", ""), str) or len(payload.get("notes", "")) > 20000:
            raise InstallError("Invalid release notes.")
        for kind in PACKAGES:
            package = payload[kind]
            if not ID.fullmatch(package["id"]) or not SHA256.fullmatch(package["sha256"]):
                raise InstallError("Invalid release package identity.")
            for field in ("bytes", "unpacked_bytes", "files"):
                if type(package[field]) is not int or package[field] <= 0:
                    raise InstallError("Invalid release package size.")
            if package["bytes"] > 2 * 1024**3 or package["files"] > 200000 or package["unpacked_bytes"] > 4 * 1024**3:
                raise InstallError("Release package exceeds installation limits.")
            checked_url(package["url"], allow_local=allow_local)
        if "core" not in payload["runtimes"] or set(payload["runtimes"]) - set(RUNTIMES):
            raise InstallError("Invalid runtime list in release.")
        for runtime in payload["runtimes"].values():
            archive_path(runtime["requirements"])
            if not 0 < len(runtime["wheels"]) <= 2000:
                raise InstallError("Invalid runtime wheel list.")
            for wheel in runtime["wheels"]:
                if len(archive_path(wheel["name"]).parts) != 1 or not wheel["name"].endswith(".whl") or not SHA256.fullmatch(wheel["sha256"]):
                    raise InstallError("Invalid runtime wheel.")
                if type(wheel["bytes"]) is not int or not 0 < wheel["bytes"] <= 4 * 1024**3:
                    raise InstallError("Invalid runtime wheel size.")
                checked_url(wheel["url"], allow_local=allow_local)
            if runtime["download_bytes"] != sum(wheel["bytes"] for wheel in runtime["wheels"]):
                raise InstallError("Invalid runtime size.")
        if "cuda" in payload["runtimes"] and not all(type(arch) is int for arch in payload["runtimes"]["cuda"]["cuda_archs"]):
            raise InstallError("Invalid CUDA runtime description.")
        # Optional model downloads setup may offer; the app fetches them from its own pinned URLs.
        models = payload.get("models", [])
        if type(models) is not list or len(models) > 50:
            raise InstallError("Invalid model list in release.")
        for model in models:
            if not ID.fullmatch(model["id"]) or type(model["size"]) is not int or model["size"] <= 0:
                raise InstallError("Invalid model in release.")
            if any(type(model[field]) is not str or not 0 < len(model[field]) <= 100 for field in ("label", "kind")):
                raise InstallError("Invalid model description in release.")
        return payload
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise InstallError("The release manifest is invalid.") from exc


def cuda_check(runtime: dict | None, query=None) -> dict:
    """Ask the NVIDIA driver whether the CUDA runtime would speed things up.

    Setup offers CUDA only when this says it is useful. Uses nvidia-smi, which
    ships with every NVIDIA driver, so the launcher needs no GPU library.
    """
    if runtime is None:
        return {"useful": False, "reason": "This release has no CUDA runtime."}
    if query is None:
        def query():
            tool = shutil.which("nvidia-smi") or str(Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/nvidia-smi.exe")
            return subprocess.run([tool, "--query-gpu=name,driver_version,memory.total,compute_cap", "--format=csv,noheader,nounits"],
                                  capture_output=True, text=True, timeout=15, check=True, creationflags=NO_WINDOW).stdout
    try:
        output = query()
    except (OSError, subprocess.SubprocessError):
        return {"useful": False, "reason": "No NVIDIA graphics card found."}
    archs = runtime["cuda_archs"]
    def runs(arch):
        # A kernel built for sm_XY runs on any GPU with the same major and minor >= Y (sm_86 on sm_89).
        return any(built // 10 == arch // 10 and built <= arch for built in archs)
    best = None
    for line in output.strip().splitlines():
        try:
            name, driver, memory, capability = (field.strip() for field in line.split(","))
            gpu = {"name": name, "driver": tuple(int(x) for x in driver.split(".")[:2]), "memory": int(float(memory)),
                   "arch": int(round(float(capability) * 10))}
        except ValueError:
            continue
        if best is None or (runs(gpu["arch"]), gpu["memory"]) > (runs(best["arch"]), best["memory"]):
            best = gpu
    if best is None:
        return {"useful": False, "reason": "No NVIDIA graphics card found."}
    name = best["name"]
    if not runs(best["arch"]):
        problem = "not supported by this CUDA build" if best["arch"] > max(archs) else "too old for CUDA"
        return {"useful": False, "gpu": name, "reason": f"{name} is {problem}."}
    if best["driver"] < CUDA_DRIVER_MIN:
        return {"useful": False, "gpu": name, "reason": f"{name}: NVIDIA driver too old."}
    if best["memory"] < 4096:
        return {"useful": True, "gpu": name, "reason": f"{name} · {best['memory'] / 1024:.1f} GB (low VRAM)"}
    return {"useful": True, "gpu": name, "reason": f"{name} · {best['memory'] / 1024:.0f} GB"}


def release_version(value: str) -> tuple:
    """Order our release tags using PEP 440's alpha/beta/rc/dev ordering, without dependencies."""
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[-.]?(alpha|a|beta|b|rc)[.-]?(\d*))?(?:[.-]?dev[.-]?(\d+))?", value, re.I)
    if not match:
        raise ValueError(f"Unsupported release version: {value}")
    major, minor, patch, pre, number, dev = match.groups()
    stage = {"alpha": 0, "a": 0, "beta": 1, "b": 1, "rc": 2}.get((pre or "").lower(), -1 if dev else 3)
    return (int(major), int(minor), int(patch), stage, int(number or 0), int(dev) if dev else float("inf"))


def releases() -> list[tuple[tuple, dict]]:
    """(version order, release) of the latest 100 complete public releases that have a manifest, newest first.

    Publishing as a draft keeps partially uploaded builds out of this list.
    """
    request = urllib.request.Request(RELEASES_API + "?per_page=100", headers={
        "User-Agent": "RS-Studio-Installer/4", "Accept": "application/vnd.github+json"})
    with opener().open(request, timeout=30) as response:
        raw = response.read(8 * MAX_MANIFEST + 1)
    if len(raw) > 8 * MAX_MANIFEST:
        raise InstallError("The release list is too large.")
    found = []
    for release in json.loads(raw):
        if release.get("draft"):
            continue
        asset = next((asset for asset in release.get("assets", []) if asset["name"] == "bootstrap-manifest.json"), None)
        if asset is None:
            continue
        try:
            version = release_version(release["tag_name"])
        except ValueError:
            continue
        found.append((version, {**release, "manifest_url": asset["browser_download_url"]}))
    return sorted(found, key=lambda item: item[0], reverse=True)


def preview_release() -> dict | None:
    """Highest version among the releases, including regular releases: they also reach
    testers when they supersede a preview."""
    found = releases()
    return found[0][1] if found else None


def available_versions(channel: str) -> list[dict]:
    """The versions the launcher offers, newest first: from FIRST_VERSION on, and on the
    stable channel only regular releases."""
    return [{"version": release["tag_name"].removeprefix("v"), "prerelease": bool(release.get("prerelease")),
             "published": release.get("published_at"), "manifest_url": release["manifest_url"]}
            for version, release in releases()
            if version >= release_version(FIRST_VERSION) and (channel == "preview" or not release.get("prerelease"))]


def channel_manifest_url(config: dict) -> str:
    """Where the newest manifest of the config's channel is."""
    if config.get("channel", "stable") == "preview":
        release = preview_release()
        if release:
            return release["manifest_url"]
    return config["manifest_url"]


def fetch_manifest(config: dict, *, allow_local: bool = False, url: str | None = None) -> dict:
    """The signed manifest at url, or else the newest one of the config's channel."""
    url = checked_url(url or channel_manifest_url(config), allow_local=allow_local)
    request = urllib.request.Request(url, headers={"User-Agent": "RS-Studio-Installer/2", "Accept": "application/json"})
    with opener(allow_local).open(request, timeout=30) as response:
        data = response.read(MAX_MANIFEST + 1)
    if len(data) > MAX_MANIFEST:
        raise InstallError("The release manifest is too large.")
    try:
        envelope = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise InstallError("The release manifest is not valid JSON.") from exc
    validate_manifest(envelope, config, allow_local=allow_local)
    return envelope


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise Cancelled("Installation cancelled.")


def file_hash(path: Path, cancel: threading.Event) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            check_cancel(cancel)
            digest.update(chunk)
    return digest.hexdigest()


def download(item: dict, target: Path, cancel: threading.Event, report, *, allow_local: bool = False) -> None:
    """Fetch item (url, bytes, sha256) to target. Resumes a .part file; reuses a verified target.

    report(transferred) is called with the bytes received over the network so far.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    if target.exists():
        if target.stat().st_size == item["bytes"] and file_hash(target, cancel) == item["sha256"]:
            return
        target.unlink()
    offset = partial.stat().st_size if partial.exists() else 0
    if offset > item["bytes"]:
        partial.unlink()
        offset = 0
    if offset < item["bytes"]:
        headers = {"User-Agent": "RS-Studio-Installer/2", "Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        request = urllib.request.Request(checked_url(item["url"], allow_local=allow_local), headers=headers)
        with opener(allow_local).open(request, timeout=30) as response:
            if response.status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if not match or int(match[1]) != offset or int(match[3]) != item["bytes"] or int(match[2]) != item["bytes"] - 1:
                    raise InstallError("The download server returned an invalid resume response.")
            elif response.status == 200:
                offset = 0
            else:
                raise InstallError("The download server returned an unexpected response.")
            received = 0
            with partial.open("ab" if offset else "wb") as stream:
                while chunk := response.read(256 * 1024):
                    check_cancel(cancel)
                    offset += len(chunk)
                    received += len(chunk)
                    if offset > item["bytes"]:
                        raise InstallError("Download exceeds its declared size.")
                    stream.write(chunk)
                    report(received)
                stream.flush()
                os.fsync(stream.fileno())
    if offset != item["bytes"]:
        raise InstallError("Download incomplete. Try again.")
    if file_hash(partial, cancel) != item["sha256"]:
        partial.unlink(missing_ok=True)
        raise InstallError(f"{target.name} is damaged. Try again.")
    os.replace(partial, target)


def resume_size(item: dict, target: Path) -> int:
    """Bytes already on disk for this item: a finished file or a resumable .part."""
    if target.exists():
        return item["bytes"] if target.stat().st_size == item["bytes"] else 0
    partial = target.with_name(target.name + ".part")
    return min(partial.stat().st_size, item["bytes"]) if partial.exists() else 0


def download_all(items: list[tuple[dict, Path]], cancel: threading.Event, progress, *, allow_local: bool = False) -> None:
    """Download everything under one overall progress with file name and speed (5 s window).

    Files already on disk count as done (after their checksum is verified) and
    partial files continue where they stopped.
    """
    total = sum(item["bytes"] for item, _ in items)
    done = sum(resume_size(item, target) for item, target in items)
    window = deque([(time.monotonic(), 0)])  # (time, bytes received in this session)
    for item, target in items:
        name = item.get("name") or target.name
        start = resume_size(item, target)
        base, session = done - start, window[-1][1]
        stage = "Checking downloaded files" if start == item["bytes"] else "Downloading"
        progress(stage, done, total, file=name, speed=0)
        def report(received):
            now = time.monotonic()
            window.append((now, session + received))
            while len(window) > 2 and now - window[0][0] > 5:
                window.popleft()
            elapsed = window[-1][0] - window[0][0]
            speed = (window[-1][1] - window[0][1]) / elapsed if elapsed > 0.5 else 0
            progress("Downloading", min(base + start + received, total), total, file=name, speed=speed)
        download(item, target, cancel, report, allow_local=allow_local)
        done = base + item["bytes"]


def archive_path(name: str) -> PurePosixPath:
    if not isinstance(name, str) or "\\" in name or "\x00" in name:
        raise InstallError("Unsafe file name in installation package.")
    parts = name.rstrip("/").split("/")
    if not parts or any(not part or part in {".", ".."} or ":" in part or part.endswith((".", " ")) or any(ord(c) < 32 or c in '<>\"|?*' for c in part) or part.split(".")[0].upper() in RESERVED for part in parts):
        raise InstallError("Unsafe file path in installation package.")
    return PurePosixPath(*parts)


def extract(archive: Path, destination: Path, package: dict, cancel: threading.Event, progress) -> dict:
    inventory = {}
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if len(entries) > package["files"] + 10000:
            raise InstallError("Installation archive contains too many entries.")
        seen = set()
        total = sum(info.file_size for info in entries)
        if total != package["unpacked_bytes"]:
            raise InstallError("Installation archive has an unexpected unpacked size.")
        done = 0
        for info in entries:
            check_cancel(cancel)
            relative = archive_path(info.filename)
            key = relative.as_posix().casefold()
            if key in seen or key == "installed.json":
                raise InstallError("Duplicate or reserved path in installation package.")
            seen.add(key)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))):
                raise InstallError("Installation packages may not contain links or special files.")
            target = destination.joinpath(*relative.parts)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with bundle.open(info) as source, target.open("xb") as output:
                while chunk := source.read(1024 * 1024):
                    check_cancel(cancel)
                    written += len(chunk)
                    done += len(chunk)
                    if written > info.file_size or done > package["unpacked_bytes"]:
                        raise InstallError("Installation archive expands beyond its declared size.")
                    output.write(chunk)
                    progress("Installing", done, total)
            if written != info.file_size:
                raise InstallError("An installed file is incomplete.")
            if os.name != "nt" and mode & 0o111:
                target.chmod(0o755)
            inventory[relative.as_posix()] = written
        if len(inventory) != package["files"]:
            raise InstallError("Installation archive has an unexpected file count.")
    return inventory


@contextmanager
def installation_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / "installer.lock"
    with lock_path.open("a+b") as stream:
        try:
            # Reading a byte already locked by another process is denied on
            # Windows; inspect its length without reading the locked region.
            if lock_path.stat().st_size == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise InstallError("Another RS Studio installer is already running.") from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def package_ready(directory: Path, package: dict) -> bool:
    try:
        receipt = json.loads((directory / "installed.json").read_text(encoding="utf-8"))
        inventory = receipt["inventory"]
        if receipt["sha256"] != package["sha256"] or not isinstance(inventory, dict) or len(inventory) != package["files"]:
            return False
        if any(type(size) is not int or size < 0 for size in inventory.values()) or sum(inventory.values()) != package["unpacked_bytes"]:
            return False
        for relative, size in inventory.items():
            item = directory.joinpath(*archive_path(relative).parts)
            if not item.is_file() or item.stat().st_size != size:
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError, InstallError):
        return False


def package_directory(root: Path, kind: str, package: dict) -> Path:
    # Include the content hash: publishing a changed package with the same id
    # cannot mutate a version that a currently running application uses.
    return root / "versions" / kind / (package["id"] + "-" + package["sha256"][:16])


def unpack_package(root: Path, kind: str, package: dict, archive: Path, cancel: threading.Event, progress) -> Path:
    directory = package_directory(root, kind, package)
    if package_ready(directory, package):
        return directory
    check_cancel(cancel)
    if shutil.disk_usage(root).free < package["unpacked_bytes"] + 64 * 1024**2:
        raise InstallError("Not enough free disk space to install " + kind + ".")
    directory.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".install-", dir=directory.parent) as temporary:
        staging = Path(temporary) / "package"
        staging.mkdir()
        inventory = extract(archive, staging, package, cancel, lambda stage, done, total: progress("Unpacking", done, total, file=LABELS[kind]))
        atomic_json(staging / "installed.json", {"sha256": package["sha256"], "inventory": inventory})
        check_cancel(cancel)
        # A damaged old copy is preserved rather than deleting files
        # that another process might still have open.
        if directory.exists():
            os.replace(directory, directory.with_name(directory.name + ".damaged-" + uuid.uuid4().hex))
        os.replace(staging, directory)
    return directory


def uv_executable() -> Path:
    bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / ("uv.exe" if os.name == "nt" else "uv")
    found = bundled if bundled.is_file() else shutil.which("uv")
    if not found:
        raise InstallError("The installer is incomplete. Download it again.")
    return Path(found)


def environment_directory(root: Path, runtime: str, payload: dict) -> Path:
    """One environment per runtime and library set: versions side by side never change
    each other's libraries, and versions with the same libraries share one."""
    return root / "envs" / f"{runtime}-{wheels_digest(payload, runtime)[:16]}"


def wheels_digest(payload: dict, runtime: str) -> str:
    return hashlib.sha256(canonical({"python": payload["python"], "wheels": payload["runtimes"][runtime]["wheels"]})).hexdigest()


def seed_environment(root: Path, environment: Path, payload: dict, runtime: str) -> None:
    """Start a new environment as a copy of the one here that already has the most of its
    libraries, so only the changed ones are downloaded and installed."""
    if environment.exists():
        return
    required = {distribution_key(wheel["name"]) for wheel in payload["runtimes"][runtime]["wheels"]}
    candidates = [env for env in (root / "envs").glob("*")
                  if env.is_dir() and "." not in env.name and environment_python_version(env) == payload["python"]]
    if not candidates:
        return
    closest = max(candidates, key=lambda env: len(required & installed_distributions(env)))
    staging = environment.with_name(environment.name + ".seed-" + uuid.uuid4().hex)
    try:
        # A copy, not hard links: the running version may have the old libraries' DLLs
        # loaded, and Windows refuses to remove those files through any of their links,
        # so uv could not replace a changed library in the new environment.
        shutil.copytree(closest, staging, symlinks=True)
        (staging / "rs-studio-environment.json").unlink(missing_ok=True)  # not verified for this set yet
        os.replace(staging, environment)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def environment_python(environment: Path, *, windowed: bool = False) -> Path:
    if os.name == "nt":
        return environment / "Scripts" / ("pythonw.exe" if windowed else "python.exe")
    return environment / "bin" / "python"


def environment_ready(environment: Path, payload: dict, runtime: str) -> bool:
    """The environment was completely installed and verified for exactly these wheels."""
    # ponytail: receipt + interpreter only; a deleted library file shows up in
    # the startup check, which then rebuilds the environment.
    try:
        receipt = json.loads((environment / "rs-studio-environment.json").read_text(encoding="utf-8"))
        return receipt.get("wheels") == wheels_digest(payload, runtime) and environment_python(environment).is_file()
    except (OSError, ValueError):
        return False


def environment_python_version(environment: Path) -> str | None:
    try:
        config = (environment / "pyvenv.cfg").read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r"^version_info\s*=\s*(\S+)", config, re.MULTILINE)
    return match[1] if match and environment_python(environment).is_file() else None


def distribution_key(filename: str) -> tuple[str, str]:
    """(normalized name, version) from a wheel file or .dist-info directory name."""
    name, version = filename.removesuffix(".dist-info").split("-")[:2]
    return re.sub(r"[-_.]+", "-", name).lower(), version


def installed_distributions(environment: Path) -> set[tuple[str, str]]:
    site = environment / "Lib/site-packages" if os.name == "nt" else next(environment.glob("lib/python*/site-packages"), environment)
    return {distribution_key(path.name) for path in site.glob("*.dist-info")}


def missing_wheels(environment: Path, payload: dict, runtime: str) -> list[dict]:
    """Compare the installed libraries with the release: only absent or changed ones are needed."""
    wheels = payload["runtimes"][runtime]["wheels"]
    if environment_python_version(environment) != payload["python"]:
        return wheels  # new or different Python: the environment is rebuilt
    installed = installed_distributions(environment)
    return [wheel for wheel in wheels if distribution_key(wheel["name"]) not in installed]


def run_uv(arguments: list, root: Path, cancel: threading.Event, on_line=None) -> None:
    env = {**os.environ, "UV_CACHE_DIR": str(root / "cache"), "UV_PYTHON_INSTALL_DIR": str(root / "python"),
           "UV_NO_CONFIG": "1", "NO_COLOR": "1"}
    process = subprocess.Popen([str(uv_executable()), *arguments], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, env=env, text=True, encoding="utf-8", errors="replace",
                               creationflags=NO_WINDOW)
    lines = []
    def watch():
        while process.poll() is None:
            if cancel.wait(0.5):
                process.kill()
    threading.Thread(target=watch, daemon=True).start()
    with process.stdout:
        for line in process.stdout:
            lines.append(line.rstrip())
            print(line.rstrip(), file=sys.stderr, flush=True)  # setup's details
            if on_line:
                on_line(line.strip())
    process.wait()
    check_cancel(cancel)
    if process.returncode:
        detail = next((line for line in reversed(lines) if line.strip()), "unknown error")
        raise InstallError("Installing libraries failed: " + detail[-300:])


def install_environment(root: Path, runtime: str, environment: Path, app: Path, wheels: Path, payload: dict,
                        cancel: threading.Event, progress) -> None:
    """Create the private environment from the already downloaded, verified wheels."""
    progress("Preparing Python", 0, 0, file=f"Python {payload['python']}")
    def python_line(line):
        if line.startswith(("Downloading", "Downloaded", "Using")):
            progress("Preparing Python", 0, 0, file=line)
    if environment_python_version(environment) != payload["python"]:
        run_uv(["venv", str(environment), "--python", payload["python"], "--managed-python", "--clear", "--no-project"],
               root, cancel, python_line)
    wheels.mkdir(parents=True, exist_ok=True)   # nothing to download leaves it unmade, and uv reads it
    # uv shows no live progress here; count what it has unpacked into its cache
    # and what it has linked into the environment instead.
    required = {distribution_key(wheel["name"]) for wheel in payload["runtimes"][runtime]["wheels"]}
    required |= {distribution_key(path.name) for path in (app / "wheels").glob("*.whl")}
    total = len(required)
    unpacked_before = len(list((root / "cache").glob("archive-v*/*")))
    already = len(required & installed_distributions(environment))
    stop = threading.Event()
    def watch():
        while not stop.wait(0.4):
            installed = len(required & installed_distributions(environment))
            prepared = max(installed, min(total, already + len(list((root / "cache").glob("archive-v*/*"))) - unpacked_before))
            progress("Installing libraries", prepared + installed, 2 * total,
                     file=f"{prepared} of {total} unpacked · {installed} of {total} installed")
    progress("Installing libraries", 0, 2 * total, file=f"0 of {total} unpacked · 0 of {total} installed")
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        requirements = app.joinpath(*archive_path(payload["runtimes"][runtime]["requirements"]).parts)
        run_uv(["pip", "sync", str(requirements), "--python", str(environment_python(environment)), "--require-hashes",
                "--offline", "--no-index", "--find-links", str(wheels), "--find-links", str(app / "wheels")], root, cancel)
    finally:
        stop.set()
        watcher.join()
    progress("Installing libraries", 2 * total, 2 * total, file=f"{total} of {total} installed")


# What a launcher's own Python or Tcl would point the app at instead of its own.
LEAKED_VARIABLES = ("PYTHONHOME", "PYTHONPATH", "TCL_LIBRARY", "TK_LIBRARY")


def app_variables(root: Path, app: Path, ffmpeg: Path) -> dict:
    """The variables that make the app run as this installed version. Every version shares
    the data folder: projects and models are the same whichever one starts."""
    (root / "data").mkdir(parents=True, exist_ok=True)
    return {"RS_STUDIO_APP_ROOT": str(app), "RS_STUDIO_DATA_ROOT": str(root / "data"), "RS_STUDIO_FFMPEG": str(ffmpeg),
            "RS_STUDIO_INSTALL_ROOT": str(root),  # lets the app check for updates
            # The launcher itself is a PyInstaller program; do not leak its state.
            "PYINSTALLER_RESET_ENVIRONMENT": "1"}


def application_environment(root: Path, app: Path, ffmpeg: Path) -> dict:
    env = {**os.environ, **app_variables(root, app, ffmpeg)}
    for name in LEAKED_VARIABLES:
        env.pop(name, None)
    return env


def health_check(root: Path, environment: Path, app: Path, ffmpeg: Path, cancel: threading.Event, progress=lambda *a, **k: None) -> None:
    python = environment_python(environment)
    if not python.is_file() or not (app / "src/rs_studio/__init__.py").is_file() or not (app / "web/index.html").is_file():
        raise InstallError("Required application files are missing.")
    fd, result_name = tempfile.mkstemp(suffix=".json", prefix="health-", dir=root)
    os.close(fd)
    result = Path(result_name)
    try:
        process = subprocess.Popen([str(python), str(app / "standalone.py"), "--bootstrap-check", str(result)], cwd=app,
                                   env=application_environment(root, app, ffmpeg), creationflags=NO_WINDOW,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                   text=True, encoding="utf-8", errors="replace")
        def follow():
            # The check prints "check 3/20 torch" before each step.
            with process.stdout:
                for line in process.stdout:
                    if match := re.fullmatch(r"check (\d+)/(\d+) (.+)", line.strip()):
                        progress("Checking installation", int(match[1]) - 1, int(match[2]), file=match[3])
        reader = threading.Thread(target=follow, daemon=True)
        reader.start()
        deadline = time.monotonic() + 300
        while process.poll() is None:
            if cancel.wait(0.1) or time.monotonic() > deadline:
                process.kill()
                process.wait()
                check_cancel(cancel)
                raise InstallError("Installation check failed.")
        reader.join(5)
        try:
            report = json.loads(result.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InstallError("Installation check failed.") from exc
        if process.returncode != 0 or report.get("ok") is not True:
            raise InstallError("Verification failed: " + str(report.get("error", "Unknown error")))
    finally:
        result.unlink(missing_ok=True)


def download_models(root: Path, active: dict, model_ids: list[str], cancel: threading.Event, progress) -> list[str]:
    """Fetch optional models with the installed app's own downloader; returns the labels that failed.

    Runs after the installation is active, so a failure here never undoes it:
    what did not arrive can be downloaded in Settings > Components.
    """
    app, python = Path(active["app_dir"]), environment_python(Path(active["environment"]))
    fd, result_name = tempfile.mkstemp(suffix=".json", prefix="models-", dir=root)
    os.close(fd)
    result = Path(result_name)
    try:
        process = subprocess.Popen([str(python), str(app / "standalone.py"), "--download-models", ",".join(model_ids), str(result)],
                                   cwd=app, env=application_environment(root, app, Path(active["ffmpeg_dir"])),
                                   creationflags=NO_WINDOW, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
        def follow():
            with process.stdout:
                for line in process.stdout:
                    if match := re.fullmatch(r"model (\d+) (\d+) (.+)", line.strip()):
                        progress("Downloading models", int(match[1]), int(match[2]), file=match[3])
        reader = threading.Thread(target=follow, daemon=True)
        reader.start()
        while process.poll() is None:
            if cancel.wait(0.1):
                process.kill()
                process.wait()
                check_cancel(cancel)
        reader.join(5)
        try:
            report = json.loads(result.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = {}
        return list(report["failed"]) if report.get("ok") is True else ["the selected models"]
    finally:
        result.unlink(missing_ok=True)


def active_release(root: Path, payload: dict, runtime: str) -> dict:
    """Everything starting it needs: the payload plus the chosen runtime's directories."""
    if runtime not in payload["runtimes"]:
        raise InstallError("The selected runtime is not part of this release.")
    return {**payload, "runtime": runtime, "app_dir": str(package_directory(root, "app", payload["app"])),
            "ffmpeg_dir": str(package_directory(root, "ffmpeg", payload["ffmpeg"])),
            "environment": str(environment_directory(root, runtime, payload))}


def installed_release(root: Path, config: dict, *, allow_local: bool = False) -> dict | None:
    """The default version, ready to launch, or None."""
    try:
        envelope = json.loads((root / "current.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return ready_release(root, envelope, config, allow_local=allow_local)


def ready_release(root: Path, envelope: dict, config: dict, *, allow_local: bool = False) -> dict | None:
    """What starting this installed version needs (command), or None when it is incomplete."""
    try:
        payload = validate_manifest(envelope, config, allow_local=allow_local)
        for kind in PACKAGES:
            if not package_ready(package_directory(root, kind, payload[kind]), payload[kind]):
                return None
        active = active_release(root, payload, envelope.get("runtime", "core"))
        return active if environment_ready(Path(active["environment"]), payload, active["runtime"]) else None
    except (OSError, ValueError, InstallError, TypeError, KeyError):
        return None


def install(root: Path, envelope: dict, config: dict, cancel: threading.Event, progress, *, runtime: str = "core",
            repair: bool = False, activate: bool = True, allow_local: bool = False, probe=None, prepare=None) -> dict:
    """progress(stage, done, total, **detail): detail has file and speed while downloading.

    repair re-checks the libraries against the release instead of trusting the
    receipt; files are still only downloaded when missing or changed. The version
    is kept beside the others; activate makes it the default (current.json), which
    the first version always is.
    """
    probe, prepare = probe or health_check, prepare or install_environment
    payload = validate_manifest(envelope, config, allow_local=allow_local)
    if runtime not in payload["runtimes"]:
        raise InstallError("The selected runtime is not part of this release.")
    version_file(root, payload["version"])  # it must have a name to be kept under, before anything downloads
    with installation_lock(root):
        downloads = root / "downloads"
        active = active_release(root, payload, runtime)
        environment = Path(active["environment"])
        items = []
        for kind in PACKAGES:
            if not package_ready(Path(active[kind + "_dir"]), payload[kind]):
                items.append((dict(payload[kind], name=Path(payload[kind]["url"]).name), downloads / (payload[kind]["sha256"] + ".zip")))
        seed_environment(root, environment, payload, runtime)
        ready = not repair and environment_ready(environment, payload, runtime)
        wheels = [] if ready else missing_wheels(environment, payload, runtime)
        items += [(wheel, downloads / "wheels" / wheel["name"]) for wheel in wheels]
        missing = sum(item["bytes"] - resume_size(item, target) for item, target in items)
        if shutil.disk_usage(root).free < missing * 3 + 512 * 1024**2:
            raise InstallError("Not enough free disk space.")
        download_all(items, cancel, progress, allow_local=allow_local)
        for kind in PACKAGES:
            unpack_package(root, kind, payload[kind], downloads / (payload[kind]["sha256"] + ".zip"), cancel, progress)
        if not ready:
            (environment / "rs-studio-environment.json").unlink(missing_ok=True)
            prepare(root, runtime, environment, Path(active["app_dir"]), downloads / "wheels", payload, cancel, progress)
        progress("Checking installation", 0, 0)
        try:
            probe(root, environment, Path(active["app_dir"]), Path(active["ffmpeg_dir"]), cancel, progress)
        except Cancelled:
            raise
        except InstallError:
            # Libraries this install set up are present by name but broken: rebuild them on the
            # next attempt. An environment already verified for these wheels is left alone: it
            # may be the one the running version uses, and the new app package failed, not it.
            if not ready:
                (environment / "rs-studio-environment.json").unlink(missing_ok=True)
                shutil.rmtree(environment / ("Lib" if os.name == "nt" else "lib"), ignore_errors=True)
            raise
        check_cancel(cancel)
        atomic_json(environment / "rs-studio-environment.json", {"runtime": runtime, "wheels": wheels_digest(payload, runtime)})
        atomic_json(version_file(root, payload["version"]), {**envelope, "runtime": runtime})
        if activate or default_version(root) is None:
            atomic_json(root / "current.json", {**envelope, "runtime": runtime})
        # What no version uses any more: in an installation from before 1.0, the old version.
        collect(root)
        # Public setup configuration (manifest URL + key) for the app's update check.
        atomic_json(root / "bootstrap-release.json", config)
        # Installed and verified; partial installs keep their downloads for resuming.
        shutil.rmtree(downloads, ignore_errors=True)
        return active


def version_file(root: Path, version: str) -> Path:
    """Where an installed version's signed manifest is kept, with its runtime."""
    if not isinstance(version, str) or not ID.fullmatch(version):
        raise InstallError("Invalid release version.")
    return root / "versions" / "manifests" / (version + ".json")


def version_order(version: str) -> tuple:
    try:
        return release_version(version)
    except ValueError:
        return (-1,)


def default_version(root: Path) -> str | None:
    """The version that starts unless another one is chosen (current.json)."""
    try:
        return json.loads((root / "current.json").read_text(encoding="utf-8"))["payload"]["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def kept_versions(root: Path, config: dict, *, allow_local: bool = False) -> dict[str, dict]:
    """version -> signed manifest (with its runtime) of every installed version."""
    found = {}
    for path in [root / "current.json", *(root / "versions" / "manifests").glob("*.json")]:
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            found[validate_manifest(envelope, config, allow_local=allow_local)["version"]] = envelope
        except (OSError, ValueError, InstallError):
            continue
    return found


def installed_versions(root: Path, config: dict, *, allow_local: bool = False) -> list[dict]:
    """The versions in this installation, newest first."""
    default = default_version(root)
    rows = [{"version": version, "runtime": envelope.get("runtime", "core"), "default": version == default,
             "ready": ready_release(root, envelope, config, allow_local=allow_local) is not None,
             "notes": envelope["payload"].get("notes", "")}
            for version, envelope in kept_versions(root, config, allow_local=allow_local).items()]
    return sorted(rows, key=lambda row: version_order(row["version"]), reverse=True)


def set_default(root: Path, version: str, config: dict, *, allow_local: bool = False, only: bool = False) -> list[str]:
    """Make version the default; only: and remove every other version (an update that has
    started once). Returns the folders that were in use, as remove() does."""
    with installation_lock(root):
        kept = kept_versions(root, config, allow_local=allow_local)
        if version not in kept:
            raise InstallError(f"RS Studio {version} is not installed.")
        atomic_json(root / "current.json", kept[version])
        if not only:
            return []
        for other in kept:
            if other != version:
                version_file(root, other).unlink(missing_ok=True)
        return collect(root)


def remove(root: Path, version: str, config: dict, *, allow_local: bool = False) -> list[str]:
    """Remove a version and whatever no other version uses. The default falls to the
    newest one left. Returns the folders that were in use, which go on a later removal."""
    with installation_lock(root):
        kept = kept_versions(root, config, allow_local=allow_local)
        if kept.pop(version, None) is None:
            raise InstallError(f"RS Studio {version} is not installed.")
        version_file(root, version).unlink(missing_ok=True)
        if default_version(root) == version:
            if kept:
                atomic_json(root / "current.json", kept[max(kept, key=version_order)])
            else:
                (root / "current.json").unlink()
        return collect(root)


def collect(root: Path) -> list[str]:
    """Delete the packages and environments no kept version uses (and leftovers of
    interrupted installs). Call it under the installation lock.

    Every manifest here counts, also one this launcher would not trust (another key, a
    newer schema): keeping too much is safe, deleting too much is not. A folder is first
    moved aside, which Windows refuses while a running RS Studio has a file in it open:
    then it stays, and is in use. ponytail: Linux allows the move, so the launcher must
    not remove the version that is running.
    """
    used = set()
    for path in [root / "current.json", *(root / "versions" / "manifests").glob("*.json")]:
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            active = active_release(root, envelope["payload"], envelope.get("runtime", "core"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError, InstallError):
            return []  # a manifest that cannot be read may still need its folders: delete nothing
        used |= {Path(active["app_dir"]), Path(active["ffmpeg_dir"]), Path(active["environment"])}
    trash = root / "trash"
    shutil.rmtree(trash, ignore_errors=True)
    # The pywebview launcher of a version before 1.0, copied in by its setup; the window has its own.
    # In a folder that also holds the window's program, "RS Studio.exe" is the window.
    for name in () if (root / "resources" / "app.asar").exists() else ("RS Studio.exe", "RS Studio"):
        try:
            (root / name).unlink(missing_ok=True)
        except OSError:
            pass   # still running: it goes next time
    busy = []
    # The window's running server: its Python. Its environment stays even when no version
    # names it any more (CUDA added from the app), and Windows does not itself refuse.
    running = os.environ.get("RS_STUDIO_IN_USE")
    for folder in [*(root / "versions" / "app").glob("*"), *(root / "versions" / "ffmpeg").glob("*"), *(root / "envs").glob("*")]:
        if folder in used or not folder.is_dir() or (running and Path(running).is_relative_to(folder)):
            continue
        try:
            trash.mkdir(exist_ok=True)
            os.replace(folder, trash / uuid.uuid4().hex)
        except OSError:
            busy.append(str(folder))
    shutil.rmtree(trash, ignore_errors=True)
    return busy


def saved_channel(root: Path, config: dict) -> str:
    """The update channel chosen for this installation; the trust key never comes from there."""
    try:
        channel = json.loads((root / "bootstrap-release.json").read_text(encoding="utf-8"))["channel"]
    except (OSError, ValueError, KeyError, TypeError):
        channel = config.get("channel", "stable")
    return channel if channel in {"stable", "preview"} else "stable"


def main(argv: list[str] | None = None) -> int:
    """The launcher's interface to the versions of one installation.

    Writes one JSON object per line: {"progress": stage, done, total, file, speed}
    while working, then {"result": ...} or {"error": message, "cancelled": bool}.
    Exits 0 on success. --cancel-file: cancel when that file appears (downloads resume).
    """
    import argparse
    parser = argparse.ArgumentParser(description="RS Studio versions")
    parser.add_argument("--root", type=Path, required=True, help="installation folder")
    parser.add_argument("--config", type=Path, required=True, help="the launcher's bootstrap-release.json, with the trust key")
    parser.add_argument("--cancel-file", type=Path)
    if not getattr(sys, "frozen", False):
        parser.add_argument("--allow-local", action="store_true", help="development only: loopback test releases")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("installed")
    actions.add_parser("available").add_argument("--channel", choices=["stable", "preview"])
    actions.add_parser("offer", help="the newest version of the channel, as setup shows it: sizes, CUDA, models")
    fetching = actions.add_parser("models", help="download optional models with an installed version's own downloader")
    fetching.add_argument("version")
    fetching.add_argument("ids", nargs="+")
    adding = actions.add_parser("install", help="a new version, or another runtime or a repair of an installed one")
    adding.add_argument("version")
    adding.add_argument("--from", dest="manifest_url", help="its manifest; looked up in the releases when not installed")
    adding.add_argument("--runtime", choices=RUNTIMES, default="core")
    adding.add_argument("--repair", action="store_true")
    adding.add_argument("--default", action="store_true", help="make it the default (the first version always is)")
    actions.add_parser("remove").add_argument("version")
    defaulting = actions.add_parser("default")
    defaulting.add_argument("version")
    defaulting.add_argument("--only", action="store_true", help="and remove every other version")
    starting = actions.add_parser("command", help="how the window starts a version's server: python, args, cwd, env, unset")
    starting.add_argument("version", nargs="?", help="default: the default version")
    checking = actions.add_parser("verify")
    checking.add_argument("version")
    checking.add_argument("--deep", action="store_true", help="also start its libraries, as after installing")
    args = parser.parse_args(argv)
    allow_local = getattr(args, "allow_local", False)
    root = args.root.resolve()

    def emit(**message):
        print(json.dumps(message), flush=True)

    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # the window reads it as UTF-8

    cancel = threading.Event()
    if args.cancel_file:
        def watch():
            while not cancel.wait(0.5):
                if args.cancel_file.exists():
                    cancel.set()
                    args.cancel_file.unlink(missing_ok=True)   # the window may be gone already
        threading.Thread(target=watch, daemon=True).start()

    def progress(stage, done, total, **detail):
        emit(progress=stage, done=done, total=total, file=detail.get("file", ""), speed=detail.get("speed", 0))

    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        if config.get("launcher_version") != LAUNCHER_VERSION or not isinstance(config.get("public_key"), dict):
            raise InstallError("Invalid launcher configuration.")
        config["channel"] = saved_channel(root, config)
        if args.action == "installed":
            result = installed_versions(root, config, allow_local=allow_local)
        elif args.action == "available":
            result = available_versions(args.channel or config["channel"])
        elif args.action == "offer":
            url = channel_manifest_url(config)
            payload = fetch_manifest(config, allow_local=allow_local, url=url)["payload"]
            if version_order(payload["version"]) < release_version(FIRST_VERSION):
                raise InstallError("There is no release for this RS Studio launcher yet.")
            runtimes, packages = payload["runtimes"], payload["app"]["bytes"] + payload["ffmpeg"]["bytes"]
            cuda = runtimes.get("cuda")
            kept = kept_versions(root, config, allow_local=allow_local).get(payload["version"])
            result = {"version": payload["version"], "manifest_url": url, "notes": payload.get("notes", ""),
                      # newer than the default version; ready: already installed here
                      "newer": version_order(payload["version"]) > version_order(default_version(root) or ""),
                      "ready": bool(kept and ready_release(root, kept, config, allow_local=allow_local)),
                      "core": {"download_bytes": runtimes["core"]["download_bytes"] + packages},
                      "cuda": {"download_bytes": cuda["download_bytes"] + packages, **cuda_check(cuda)} if cuda else None,
                      "models": payload.get("models", [])}
        elif args.action == "models":
            envelope = kept_versions(root, config, allow_local=allow_local).get(args.version)
            active = envelope and ready_release(root, envelope, config, allow_local=allow_local)
            if not active:
                raise InstallError(f"RS Studio {args.version} is not installed here.")
            offered = {model["id"] for model in active.get("models", [])}
            ids = [model for model in args.ids if model in offered]
            result = {"failed": download_models(root, active, ids, cancel, progress) if ids else []}
        elif args.action == "install":
            envelope = None if args.manifest_url else kept_versions(root, config, allow_local=allow_local).get(args.version)
            if envelope is None:
                url = args.manifest_url or next((row["manifest_url"] for row in available_versions("preview")
                                                 if row["version"] == args.version), None)
                if url is None:
                    raise InstallError(f"RS Studio {args.version} is not offered.")
                envelope = fetch_manifest(config, allow_local=allow_local, url=url)
            if envelope["payload"]["version"] != args.version:
                raise InstallError(f"That manifest is for RS Studio {envelope['payload']['version']}, not {args.version}.")
            install(root, envelope, config, cancel, progress, runtime=args.runtime, repair=args.repair,
                    activate=args.default, allow_local=allow_local)
            result = {"version": args.version, "runtime": args.runtime, "default": default_version(root) == args.version}
        elif args.action == "remove":
            result = {"version": args.version, "in_use": remove(root, args.version, config, allow_local=allow_local)}
        elif args.action == "default":
            busy = set_default(root, args.version, config, allow_local=allow_local, only=args.only)
            result = {"version": args.version, "in_use": busy}
        elif args.action == "command":
            version = args.version or default_version(root)
            envelope = kept_versions(root, config, allow_local=allow_local).get(version) if version else None
            if envelope is None:
                raise InstallError(f"RS Studio {version} is not installed here." if version else "RS Studio is not installed here.")
            if version_order(version) < release_version(FIRST_VERSION):
                raise InstallError(f"Update RS Studio {version} in setup.")
            active = ready_release(root, envelope, config, allow_local=allow_local)
            if active is None:
                raise InstallError(f"RS Studio {version} is not completely installed. Repair it in setup.")
            app = Path(active["app_dir"])
            # The server of the window (standalone.py --serve), from 0.5.0-rc.5 on.
            result = {"version": version, "runtime": active["runtime"], "python": str(environment_python(Path(active["environment"]))),
                      "args": [str(app / "standalone.py"), "--serve"], "cwd": str(app),
                      "env": app_variables(root, app, Path(active["ffmpeg_dir"])), "unset": list(LEAKED_VARIABLES)}
        else:
            envelope = kept_versions(root, config, allow_local=allow_local).get(args.version)
            active = envelope and ready_release(root, envelope, config, allow_local=allow_local)
            result = {"version": args.version, "ready": bool(active)}
            if active and args.deep:
                try:
                    health_check(root, Path(active["environment"]), Path(active["app_dir"]), Path(active["ffmpeg_dir"]), cancel, progress)
                except Cancelled:
                    raise
                except InstallError as exc:
                    result = {**result, "ready": False, "error": str(exc)}
        emit(result=result)
        return 0
    except Exception as exc:
        emit(error=str(exc) or type(exc).__name__, cancelled=isinstance(exc, Cancelled))
        return 1


if __name__ == "__main__":
    sys.exit(main())
