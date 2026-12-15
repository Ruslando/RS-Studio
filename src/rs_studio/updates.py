"""Update check and channel for installations made by RS Studio's setup.

The window (launcher/main.js) passes the installation folder (RS_STUDIO_INSTALL_ROOT)
and installs updates itself; the app only checks, reusing the installer's verifier
(bootstrap/installer.py, shipped in the app package) on the signed manifest of the
latest release. Source runs can point RS_STUDIO_UPDATE_CONFIG at a test release's
bootstrap-release.json to try the UI.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

from . import __version__
from .paths import data_root, resource_root


def _installer():
    path = resource_root() / "bootstrap" / "installer.py"
    spec = importlib.util.spec_from_file_location("rs_studio_bootstrap_installer", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _config_path() -> Path | None:
    path = os.environ.get("RS_STUDIO_UPDATE_CONFIG")
    if not path and os.environ.get("RS_STUDIO_INSTALL_ROOT"):
        path = str(Path(os.environ["RS_STUDIO_INSTALL_ROOT"]) / "bootstrap-release.json")
    return Path(path) if path else None


def _config() -> dict | None:
    path = _config_path()
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path else None
    except (OSError, ValueError):
        return None


def channel_state() -> dict:
    config = _config()
    if config is None:
        try:
            channel = json.loads((data_root() / "update-channel.json").read_text(encoding="utf-8"))["channel"]
        except (OSError, ValueError, KeyError):
            channel = "stable"
    else:
        channel = config.get("channel", "stable")
    return {"channel": channel if channel in ("stable", "preview") else "stable"}


def set_channel(channel: str) -> dict:
    if channel not in ("stable", "preview"):
        raise ValueError("Choose stable or preview.")
    config = _config()
    if config is None:
        path, value = data_root() / "update-channel.json", {"channel": channel}
    else:
        # Only the channel changes: the trust key comes with the window, not from here.
        path, value = _config_path(), {**config, "channel": channel}
    _installer().atomic_json(path, value)
    return channel_state()


def _newer(candidate: str, current: str) -> bool:
    try:
        from packaging.version import Version
        return Version(candidate) > Version(current)
    except Exception:  # unparsable version strings: any different release counts
        return candidate != current


RELEASES = "https://api.github.com/repos/Ruslando/RS-Studio/releases/latest"


def _latest_release() -> dict:
    """The newest published release, for copies that run from source and update themselves."""
    import urllib.request
    if channel_state()["channel"] == "preview":
        release = _installer().preview_release()
        if release:
            return {"latest": str(release["tag_name"]).removeprefix("v"), "notes": str(release.get("body") or "")[:20000]}
    request = urllib.request.Request(RELEASES, headers={"User-Agent": "RS-Studio", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        release = json.loads(response.read(1024 * 1024))
    return {"latest": str(release["tag_name"]).removeprefix("v"), "notes": str(release.get("body") or "")[:20000]}


def check() -> dict:
    """{supported, current, latest, available, notes, can_install}; raises on network/signature errors.

    supported is whether this copy is an installation, which its window updates. A copy
    that runs from source cannot, but is still told that a newer release exists.
    """
    config = _config()
    if config is None:
        release = _latest_release()
        return {"supported": False, "current": __version__, "can_install": False, **channel_state(), **release,
                "available": _newer(release["latest"], __version__)}
    allow_local = os.environ.get("RS_STUDIO_ALLOW_LOCAL") == "1"
    payload = _installer().fetch_manifest(config, allow_local=allow_local)["payload"]
    return {"supported": True, "current": __version__, "latest": payload["version"], **channel_state(),
            "available": _newer(payload["version"], __version__), "notes": payload.get("notes", ""),
            "can_install": True}
