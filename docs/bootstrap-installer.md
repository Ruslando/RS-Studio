# Installing and updating RS Studio

The Windows download, `RS-Studio-Setup-<version>.exe`, installs RS Studio's
window (launcher/, Electron, built with electron-builder as a normal per-user
Windows install). The window is also the installer: it brings the installer's
command line (`rs-installer.spec`: bootstrap/installer.py and uv, no Python
needed), the release's trust key, the setup page and its fonts. It does not
contain PyTorch, FFmpeg or the audio stack.

The GitHub release hosts only small assets: the window's setup, the signed
manifest, the app package (code, web UI, hash-pinned requirements) and an LGPL
FFmpeg build. **The Python libraries come from their original sources**: uv
downloads Python 3.12 (python-build-standalone), the locked libraries from PyPI
and, for CUDA, GPU-enabled PyTorch from download.pytorch.org. Every library is
pinned by version and SHA-256 hash (exported from uv.lock), so every user gets
the same, tested set. Optional model weights remain managed by Settings > Components.

## Setup

On its first start the window shows setup (bootstrap/installer.html, driven by
launcher/setup.js), one step at a time: the folder (it decides what comes
next), Core or CUDA, and optional models. While installing, "Show details" lists
what is being done, with uv's output (the installer's stderr); it opens by
itself when setup stops. To see every state without installing anything, run
`npm start -- --setup-preview` in launcher/ (tools/setup-preview.js). The folder
is remembered in `%APPDATA%\RS Studio\installation.json`; later starts open RS
Studio straight away, offline. `.chart` files open with RS Studio.

**Folder.** By default `%LOCALAPPDATA%\RS Studio`; Browse… picks another one.
An empty folder or an existing installation is used as is, any other folder
gets an "RS Studio" subfolder, and a folder with foreign files is never filled.
Setup recognises what the folder holds:

- an installation: **Open**, or **Repair** (re-checks every library and
  downloads only missing or changed ones). It also shows Core and CUDA: after a
  change, Open becomes **Apply**;
- an installation from before 1.0 (made by the old pywebview setup): **Update**.
  Releases from 1.0 on are manifest schema 3, which the old setup refuses, so
  an old installation never updates itself into one it could not open.
  It installs the newest version in place; projects, models and settings stay in
  `data/`, its `envs/<runtime>` is the new environment's start, so only changed
  libraries download, and afterwards its old version, environment and
  `RS Studio.exe` are removed. The window never starts a version from before 1.0;
- an interrupted installation: **Continue**, reusing finished downloads;
- nothing: **Install**.

**Core and CUDA.** Choosing CUDA installs the +cu126 PyTorch wheels instead of
the CPU ones (requirements/cuda.txt). Before offering it, the installer asks
nvidia-smi (shipped with every NVIDIA driver) for each GPU's compute capability,
driver version and memory. CUDA is preselected only when a GPU can run the
architectures compiled into the CUDA torch (in the manifest as cuda_archs) with
a CUDA 12 driver (528.33+). Otherwise the option is greyed out with the reason,
for example no NVIDIA GPU, an outdated driver, or a GPU newer than the build
(RTX 50-series needs sm_120, which cu126 torch does not include). Setup enforces
this as well: it installs Core when asked for CUDA without a usable GPU.

**Adding CUDA later.** On Windows, Settings > Components in the app has an Install
button for NVIDIA CUDA. The window installs the running version once more with the
CUDA runtime, into an environment of its own (an update already waiting too), while
RS Studio keeps running; it is used after a restart. The window names the running
server's Python in `RS_STUDIO_IN_USE`, so the installer does not remove the
environment in use.

**Models.** A step of their own after the components, none preselected. The list (id, label,
kind, size) is part of the signed manifest, written by tools/package-bootstrap.py
from rs_studio/models.py. After the installation is verified, setup runs
`standalone.py --download-models <ids>` in the new environment, so the app's own
downloader fetches them from its pinned URLs. A model that fails does not fail
the installation; the finish page names it, and Settings > Components can fetch it.

## Installing a version

1. Download the app and FFmpeg packages into resumable .part files, check
   SHA-256, extract with path, link, file count and size guards.
2. uv creates a private virtual environment (Python version from the manifest)
   and runs `uv pip sync --require-hashes` with the chosen runtime's
   requirements. The uv cache makes a retry after a network error fast.
3. Run `standalone.py --bootstrap-check`: it loads the actual application,
   representative native/audio/ML libraries and checks the FFmpeg executables.
4. Record the version (and make it the default, current.json) only after the
   startup check succeeds.

Cancelling stops downloads (and uv); they resume. Retry is available after
network, signature, disk-space, extraction or library errors. A lock prevents
concurrent installs. A failed install does not change the default version.

Versions are kept side by side. Versions with the same libraries share an
environment; a new library set starts as a copy of the closest environment
already installed, so only changed libraries are downloaded. (A copy, not hard
links: Windows cannot remove a library the running version has loaded through
any of its links.) A failed startup check leaves an environment that was
already verified alone: it may be the running version's. Removing a version deletes the packages and
environments no other version uses; a folder a running RS Studio has open stays
and goes on a later removal.

    RS Studio/
      current.json            default version: manifest + chosen runtime (core/cuda)
      versions/manifests/     every installed version: <version>.json, same format
      versions/app/<id>-<hash>/
      versions/ffmpeg/<id>-<hash>/
      envs/<runtime>-<hash>/  virtual environment per runtime and library set
      downloads/              an unfinished install's files + resumable .part files
      cache/                  uv cache
      python/                 uv-managed Python
      bootstrap-release.json  the update channel (and the release config)
      update-failed.json      an update that did not start, not tried again
      data/                   projects, models, settings; data/.electron: the window's profile

## Updates

Nothing is downloaded or installed until the user chooses **Update now**.

**The app** is updated by the window (launcher/main.js). It asks for the newest
version of the update channel (`installer offer`) and, when that is newer,
installs it beside the running one, with the same runtime. Quitting stops the
download; the next **Update now** continues it. The next start opens
the new version; once it is up, it becomes the default and the old version is
removed. If it ends before that, the version before it starts instead, and the
failed one is not tried again (update-failed.json).

**The window** updates itself with electron-updater from the GitHub releases
(`latest.yml`) in the same **Update now**, and its installer runs at the
restart.

On the start page the app checks the signed manifest once per start and through
**Check for updates** (rs_studio/updates.py, GET /api/update); a newer version
marks that button, and its dialog lists the release notes (package with
--notes FILE). **Update now** follows the window's download in a progress toast
and then restarts RS Studio, after the usual question about unsaved work.

**Channels.** The dialog offers **Stable** (the default) and **Preview**,
saved in the installation's bootstrap-release.json (only the channel: the trust
key comes with the window). Stable follows GitHub's latest non-prerelease.
Preview chooses the highest version with a manifest among the most recent 100
public releases, including regular releases that supersede test builds; for
the window itself, pre-releases count. Drafts and releases without a manifest
are ignored. Switching to Stable from a newer preview keeps the preview until
Stable is newer.

## The installer's command line

The window drives installations through `installer.py --root <folder> --config
<bootstrap-release.json> <action>` (frozen: `rs-installer.exe`), which prints
one JSON object per line: progress, then a result or an error.

    installed                          the versions here, newest first
    available [--channel preview]      what can be installed, from FIRST_VERSION on
    offer                              the channel's newest version, as setup shows it
    install <version> [--from <manifest url>] [--runtime cuda] [--repair] [--default]
    models <version> <id>...           optional models, with that version's downloader
    default <version> [--only]         --only: and remove every other version
    remove <version>
    verify <version> [--deep]          --deep also runs the startup check
    command [<version>]                how the window starts it (default: the default)

`--cancel-file <path>` cancels when that file appears. FIRST_VERSION is the
first release for the window (1.0.0-alpha). Every offered version has the
project format guard, so none saves over a newer project without asking.

## Build and release

**In one step:** `tools/release.py` sets the version, tags, packages, builds
the installer's command line and the window's setup, and publishes the GitHub
release: `RS-Studio-Setup-<version>.exe` with its `.blockmap` and `latest.yml`
(for the window's updater), bootstrap-manifest.json, the app and FFmpeg ZIPs,
and SHA256SUMS.txt. It requires a clean main checkout (or release-candidate
for previews), Node.js with `npm install` in launcher/, and publishes nothing
until all builds succeeded. Requires the GitHub CLI (winget install
GitHub.cli, then gh auth login).

    build/cpu-venv/Scripts/python tools/release.py 1.0.0 --notes notes.txt
    build/cpu-venv/Scripts/python tools/release.py 1.0.0-alpha --preview --notes notes.txt
    build/cpu-venv/Scripts/python tools/release.py 1.0.0 --dry-run

The version name is kept exactly. `--preview` (alias `--prerelease`) publishes
a GitHub **pre-release** without changing the Stable channel. If the version
differs from the checkout, the command updates all three version fields and
commits that before tagging, so source checkouts of the tag report the same
version. It pushes the branch and the new tag. `--dry-run` builds locally and
restores the original version without publishing. Versions use the Python
version syntax (alpha, beta, rc or dev suffixes); dev builds sort before alpha,
beta and rc of the same target. Each build has its own tag and assets, so an
offered download never changes underneath an installation; publication uploads
a draft first and exposes it only once every asset is there.

The steps, one by one:

Generate a release signing identity **once** and keep it private, backed up and
outside version control. Later releases must keep the same public key.

    uv run python tools/package-bootstrap.py --generate-key --signing-key .local-tools/bootstrap-signing-key.pem

Stage the LGPL FFmpeg build (once per FFmpeg update):

    uv run python tools/fetch-ffmpeg.py

Package and sign the release with its GitHub Release asset URL, with a Python of
the version the release should install (build/cpu-venv is 3.12.13). It exports
requirements/core.txt from uv.lock, derives requirements/cuda.txt by swapping
in the +cu126 torch wheels from download.pytorch.org, and reads the compiled GPU
architectures from --cuda-venv (default .venv, which must hold the same torch
+cu126). It writes the app and FFmpeg ZIPs, bootstrap-manifest.json (signed) and
bootstrap-release.json (manifest URL + pinned public key; no secrets):

    build/cpu-venv/Scripts/python tools/package-bootstrap.py --version 1.0.0 --signing-key .local-tools/bootstrap-signing-key.pem --base-url https://github.com/Ruslando/RS-Studio/releases/download/v1.0.0 --output dist/bootstrap-release

Then the installer's command line (bundling the uv found on PATH, or
RS_BOOTSTRAP_UV) and the window's setup, which takes dist/rs-installer and
dist/bootstrap-release/bootstrap-release.json:

    build/cpu-venv/Scripts/python -m PyInstaller rs-installer.spec --noconfirm --distpath dist --workpath build/rs-installer
    cd launcher; npm run dist -- -c.extraMetadata.version=1.0.0

The setup is not code-signed, so Windows SmartScreen asks users to confirm its
first start. The installer verifies RSA PKCS#1 v1.5 / SHA-256 signatures with a
3072-bit or larger pinned public key. Production transport is HTTPS, including
redirects. Library integrity comes from the hashes inside the signed app package.

## Local verification

A development run of the window accepts a test release on loopback HTTP
(RS_STUDIO_ALLOW_LOCAL=1); the packaged window never does. A localhost
manifest or configuration must never be released.

    uv run python -m unittest discover -s tests

For a complete local preview, package with `--base-url http://127.0.0.1:8099
--allow-local --output dist/bootstrap-test-release`, serve that folder and point
the window at a test folder:

    uv run python -m http.server 8099 --bind 127.0.0.1 -d dist/bootstrap-test-release
    $env:RS_STUDIO_ALLOW_LOCAL = "1"
    cd launcher; npm start -- --install-root ..\build\preview-install --config ..\dist\bootstrap-test-release\bootstrap-release.json

Libraries are still downloaded from PyPI / download.pytorch.org. To try the
app's update dialog from a source run, point it at such a test release whose
manifest names a newer version:

    $env:RS_STUDIO_UPDATE_CONFIG = "dist\bootstrap-test-release\bootstrap-release.json"
    $env:RS_STUDIO_ALLOW_LOCAL = "1"
    uv run rs-studio serve
