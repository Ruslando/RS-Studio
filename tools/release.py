"""Publish a release in one step: version, tag, packages, setup EXE and GitHub release.

    build/cpu-venv/Scripts/python tools/release.py 0.2.2-alpha --notes notes.txt
    build/cpu-venv/Scripts/python tools/release.py 0.2.2-alpha --dry-run   # build only
    build/cpu-venv/Scripts/python tools/release.py 0.5.0-alpha.2 --preview
    build/cpu-venv/Scripts/python tools/release.py 0.5.0-rc.1 --prerelease

Needs the GitHub CLI (winget install GitHub.cli; gh auth login), the release
signing key, staged FFmpeg (tools/fetch-ffmpeg.py) and this build environment.
Nothing is pushed or published until every build step has succeeded.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/Ruslando/RS-Studio"
SIGNING_KEY = ROOT / ".local-tools/bootstrap-signing-key.pem"
# sm_ architectures compiled into the cu126 PyTorch wheels (torch._C._cuda_getArchFlags()).
CUDA_ARCHS = "50,60,61,70,75,80,86,90"
SETUP_HINT = ("Download **RS-Studio-Setup-{version}.exe**. It installs RS Studio and keeps it up to date; "
              "the other files are downloaded by it.")
# (file, pattern, replacement template); each pattern must match exactly once.
VERSION_FILES = (
    ("pyproject.toml", r'(?m)^version = "[^"]+"$', 'version = "{}"'),
    ("src/rs_studio/__init__.py", r'(?m)^__version__ = "[^"]+"$', '__version__ = "{}"'),
    ("uv.lock", r'(name = "rs-studio"\nversion = )"[^"]+"', r'\g<1>"{}"'),
)


def run(*command, capture=False, env=None, cwd=ROOT) -> str:
    print("$", " ".join(str(part) for part in command), flush=True)
    result = subprocess.run([str(part) for part in command], cwd=cwd, check=True, text=True,
                            capture_output=capture, env=env)
    return result.stdout.strip() if capture else ""


def current_version(root: Path = ROOT) -> str:
    return re.search(r'(?m)^__version__ = "([^"]+)"$', (root / "src/rs_studio/__init__.py").read_text(encoding="utf-8"))[1]


def check_version_metadata(root: Path = ROOT, expected: str | None = None) -> str:
    patterns = {
        "pyproject.toml": r'(?m)^version = "([^"]+)"$',
        "src/rs_studio/__init__.py": r'(?m)^__version__ = "([^"]+)"$',
        "uv.lock": r'name = "rs-studio"\nversion = "([^"]+)"',
    }
    values = {}
    for name, pattern in patterns.items():
        match = re.search(pattern, (root / name).read_text(encoding="utf-8"))
        if not match:
            raise SystemExit(f"Version not found in {name}")
        values[name] = match.group(1)
    # uv writes the lockfile's version normalized (0.5.0-rc.3 -> 0.5.0rc3), so
    # compare versions, not spellings.
    from packaging.version import Version
    if len({Version(value) for value in values.values()}) != 1:
        detail = ", ".join(f"{name}={value}" for name, value in values.items())
        raise SystemExit(f"Version metadata does not match: {detail}")
    version = values["src/rs_studio/__init__.py"]
    if expected is not None and Version(version) != Version(expected):
        raise SystemExit(f"Version metadata says {version}, expected {expected}")
    return version


def set_version(version: str, root: Path = ROOT) -> None:
    for name, pattern, template in VERSION_FILES:
        path = root / name
        text, count = re.subn(pattern, template.format(version), path.read_text(encoding="utf-8"), count=1)
        if count != 1:
            raise SystemExit(f"Version not found in {name}")
        path.write_bytes(text.encode("utf-8"))


def check(args) -> str:
    from packaging.version import InvalidVersion, Version
    try:
        parsed = Version(args.version)
    except InvalidVersion:
        raise SystemExit(f"Invalid version: {args.version}")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-.]?(?:alpha|a|beta|b|rc)[.-]?\d*)?(?:[.-]?dev[.-]?\d+)?", args.version, re.I):
        raise SystemExit(f"Unsupported release version: {args.version}")
    if parsed.is_devrelease and not args.prerelease:
        raise SystemExit("Development builds must use --preview or --prerelease.")
    check_version_metadata()
    sys.path.insert(0, str(ROOT / "bootstrap"))
    from installer import FIRST_VERSION
    if parsed < Version(FIRST_VERSION):
        raise SystemExit(f"The setup installs nothing below {FIRST_VERSION} (FIRST_VERSION in bootstrap/installer.py).")
    branch = run("git", "rev-parse", "--abbrev-ref", "HEAD", capture=True)
    if branch != "main" and not (args.prerelease and branch == "release-candidate"):
        raise SystemExit("Releases are made from main; previews may also use release-candidate.")
    if run("git", "status", "--porcelain", capture=True):
        raise SystemExit("Commit or stash your changes first.")
    if not SIGNING_KEY.is_file():
        raise SystemExit(f"Signing key missing: {SIGNING_KEY}")
    if not shutil.which("npm") or not (ROOT / "launcher/node_modules/electron-builder").is_dir():
        raise SystemExit("The launcher needs Node.js and its packages: cd launcher, then npm install")
    tag = "v" + args.version
    if run("git", "ls-remote", "--tags", "origin", tag, capture=True):
        raise SystemExit(f"{tag} already exists on GitHub.")
    if not args.dry_run:
        if not shutil.which("gh"):
            raise SystemExit("GitHub CLI missing: winget install GitHub.cli, then gh auth login")
        run("gh", "auth", "status", capture=True)
    if getattr(args, "skip_tests", False):
        print("Skipping the tests (--skip-tests).", flush=True)
    else:
        print("Running the tests (about 12 min)…", flush=True)
        run(sys.executable, "-m", "unittest", "discover", "-s", "tests")
    return branch


def build(version: str, notes: Path | None, *, channel: str = "stable") -> list[Path]:
    """The signed app release, and the launcher that installs and updates it (launcher/:
    Electron, with the installer's command line and the release's trust key inside)."""
    output, launcher = ROOT / "dist/bootstrap-release", ROOT / "dist/launcher"
    for folder in (output, launcher, ROOT / "dist/rs-installer"):
        shutil.rmtree(folder, ignore_errors=True)
    package = [sys.executable, "tools/package-bootstrap.py", "--version", version, "--signing-key", SIGNING_KEY,
               "--base-url", f"{REPO_URL}/releases/download/v{version}", "--cuda-archs", CUDA_ARCHS, "--output", output,
               "--channel", channel]
    run(*package, *(["--notes", notes] if notes else []))
    run(sys.executable, "-m", "PyInstaller", "rs-installer.spec", "--noconfirm", "--distpath", ROOT / "dist",
        "--workpath", ROOT / "build/rs-installer")
    # Started from inside an editor that is an Electron app, electron-builder's Electron would run as Node.
    env = {key: value for key, value in os.environ.items() if key != "ELECTRON_RUN_AS_NODE"}
    run(shutil.which("npm"), "run", "dist", "--", f"-c.extraMetadata.version={version}", env=env, cwd=ROOT / "launcher")
    setup = launcher / f"RS-Studio-Setup-{version}.exe"
    # latest.yml and the blockmap: what the installed launcher's updater (electron-updater) reads.
    assets = [setup, setup.with_name(setup.name + ".blockmap"), launcher / "latest.yml", output / "bootstrap-manifest.json",
              output / f"RS-Studio-app-{version}.zip", output / "RS-Studio-ffmpeg-windows-x64.zip"]
    return [*assets, write_checksums(assets, output / "SHA256SUMS.txt")]


def write_checksums(files: list[Path], target: Path) -> Path:
    """`sha256sum -c` format, so a download can be checked without the app."""
    lines = []
    for file in files:
        digest = hashlib.sha256()
        with file.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        lines.append(f"{digest.hexdigest()}  {file.name}\n")
    target.write_text("".join(lines), encoding="utf-8", newline="\n")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("version", help="e.g. 0.2.2-alpha (tag v0.2.2-alpha)")
    parser.add_argument("--preview", "--prerelease", dest="prerelease", action="store_true",
                        help="Publish the specified version to the preview channel; commit its version metadata before tagging")
    parser.add_argument("--notes", type=Path, help="Optional release notes (plain text): shown in the app's update dialog and above GitHub's generated changelog")
    parser.add_argument("--dry-run", action="store_true", help="Build everything, publish nothing")
    parser.add_argument("--skip-tests", action="store_true",
                        help="Skip the test suite: only when it already passed on this commit")
    args = parser.parse_args()
    branch = check(args)
    tag = "v" + args.version
    bump = current_version() != args.version
    try:
        if bump:
            set_version(args.version)
            run("uv", "lock", "--locked")  # the lockfile edit must still match pyproject.toml
        assets = build(args.version, args.notes, channel="preview" if args.prerelease else "stable")
    except BaseException:
        if bump:
            run("git", "checkout", "--", *(name for name, _, _ in VERSION_FILES))
        raise
    if args.dry_run:
        if bump:
            run("git", "checkout", "--", *(name for name, _, _ in VERSION_FILES))
        print("\nDry run: built", *assets, sep="\n  ")
        return
    # Tags must point at source that reports the same version as the release.
    # This applies to previews too, so source checkouts of a prerelease show
    # the right version in the app.
    check_version_metadata(expected=args.version)
    if bump:
        run("git", "commit", "-m", f"chore(release): bump version to {args.version}", "--", *(name for name, _, _ in VERSION_FILES))
    run("git", "tag", tag)
    run("git", "push", "origin", branch, tag)
    notes = args.notes.read_text(encoding="utf-8").strip() if args.notes else ""
    body = SETUP_HINT.format(version=args.version) + ("\n\n" + notes if notes else "")
    # Keep incomplete uploads out of both update feeds. Publish only once all assets exist.
    with tempfile.TemporaryDirectory(prefix="rs-studio-release-") as temporary:
        notes_path = Path(temporary) / "notes.md"
        notes_path.write_text(body, encoding="utf-8")
        run("gh", "release", "create", tag, *assets, "--title", tag, "--notes-file", notes_path,
            "--generate-notes", "--draft", "--verify-tag", *(["--prerelease"] if args.prerelease else []))
    run("gh", "release", "edit", tag, "--draft=false", "--latest=false" if args.prerelease else "--latest")
    print(f"\nPublished {REPO_URL}/releases/tag/{tag}")


if __name__ == "__main__":
    main()
