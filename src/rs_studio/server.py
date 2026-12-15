"""Local FastAPI backend for RS Studio.

The `.runs/` folder is a working CACHE: every analyze writes a `project.json`
manifest into a job folder alongside the heavy artifacts (spectrogram PNG,
playback audio), so the editor can serve them over HTTP without recomputing.

Projects are saved/loaded as a self-contained `.chart` file (a ZIP bundling the
manifest + source audio, spectrogram and playback assets). Opening a `.chart`
extracts it into a fresh cache dir; clearing the cache wipes `.runs/` but leaves
your saved `.chart` files untouched.

  POST /api/projects/new             - open an empty draft project (New Project modal)
  POST /api/projects/tutorial/rebuild - create a fresh disposable walkthrough project
  POST /api/projects/{job}/mix       - upload the full song into a draft
  POST /api/projects/{job}/stems/separate - separate one part from a draft's full song
  POST /api/projects/{job}/stems/upload   - add an already-separated stem file to a draft
  DELETE /api/projects/{job}/stems/{stem} - drop a stem from a project
  POST /api/projects/{job}/stems/order   - persist the separated-stem order
  POST /api/projects/{job}/finalize  - name a draft and make it a real project
  POST /api/projects/{job}/stems/{stem}/rename   - rename a stem in a real project
  POST /api/projects/{job}/stems/{stem}/replace  - swap a stem's audio for an uploaded file
  POST /api/projects/{job}/stems/{stem}/source   - hold a file to separate a stem from
  POST /api/projects/{job}/stems/{stem}/separate - recreate a stem from the full song or that file
  POST /api/projects/{job}/export   - persist editor state + download a .chart bundle
  POST /api/projects/import         - open a .chart bundle into a fresh cache dir
  POST /api/cache/clear             - delete every cached project under .runs/
  GET  /api/models                  - model inventory + download progress
  POST /api/models/{id}/download    - start (or resume) fetching one model's weights
  POST /api/models/{id}/pause       - stop one in flight, keeping what it has
  GET  /api/projects                - list cached projects
  GET  /api/projects/{job}          - load a cached project (editor state + URLs)
  POST /api/projects/{job}          - persist editor state into the cache
  GET  /api/spectrogram/{job}/{stem}.png - the rendered CQT image (from disk)
  GET  /api/audio/{job}/{stem}      - the analyzed audio for playback (from disk)
  GET  /                            - the web UI
"""
from __future__ import annotations

import importlib
import io
import ipaddress
import json
import logging
import math
import mimetypes
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
from threading import Lock, RLock
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, models, pipeline, processing, tab, tutorial, updates
from .local_security import LocalRequestMiddleware
from .paths import data_root, resource_root
from .audio_metadata import extract_audio_metadata
from .rocksmith import version_number

# ---------------------------------------------------------------------------
# Shared guards for routes that read or write client-supplied project data.
# Use these helpers consistently when adding routes.
#
#   Client-supplied paths       -> _safe_project_file()
#       Resolves a job-relative path and returns None if it escapes the job
#       directory. Anything out of a manifest is client-supplied: a save writes
#       it. Never join a manifest string onto a path by hand.
#
#   Job and stem ids            -> ID_RE, via _job_dir() / _find_stem()
#       Both are path components. Reach them through the helpers, not the
#       parameter.
#
#   Writing project.json        -> _write_manifest()
#       Atomic (temp file + fsync + os.replace). project.json is the whole
#       project and there is no second copy, so a plain write_text() truncates
#       it before it streams. Four routes used to inline exactly that.
#
#   Streaming an upload to disk -> _save_upload()
#       Enforces a byte ceiling and removes the partial file on failure.
#       shutil.copyfileobj will fill the disk instead.
#
#   The project's source audio  -> _project_input()
#       Reads `inputRel`, or the full-song playback in older portable projects.
#       Only projects without a recorded source may discover legacy `input.*`.
#
#   Fetching a client URL       -> _require_public_url()
#       Applied to the URL AND to every redirect hop; otherwise the server is an
#       HTTP client on the user's private network.
#
#   Extracting an archive       -> _copy_bounded() + the _*_MAX_* ceilings
#       The .chart import. Declared size is attacker-controlled; enforce against
#       bytes actually written.
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent
# When frozen (PyInstaller) bundled resources live under sys._MEIPASS and the
# writable cache sits next to the executable (portable). Bootstrap installs
# provide separate app resources and stable data directories; dev uses the checkout.
_FROZEN = getattr(sys, "frozen", False)
_RES_ROOT = resource_root()
_DATA_ROOT = data_root()
WEB_DIR = _RES_ROOT / "web"
DEFAULT_RUNS_DIR = _DATA_ROOT / ".runs"
_FOLDERS_FILE = _DATA_ROOT / "folders.json"   # where the user moved their projects (Settings)


def _chosen_projects_dir() -> Path | None:
    try:
        return Path(json.loads(_FOLDERS_FILE.read_text(encoding="utf-8"))["projects"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _starting_projects_dir() -> Path:
    chosen = _chosen_projects_dir()
    if chosen:
        try:
            chosen.mkdir(parents=True, exist_ok=True)
            return chosen
        except OSError:
            pass   # a drive that is not there: the default serves until it is back
    return DEFAULT_RUNS_DIR


RUNS_DIR = _starting_projects_dir()
_CONFIG_ROOT = (Path(os.environ["APPDATA"]) if os.name == "nt" and os.environ.get("APPDATA")
                else Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")) / "rs-studio"
_SETUP_MARKER = _CONFIG_ROOT / "setup-complete"
# Recognize existing installations; new setup writes use the RS Studio folder.
_LEGACY_SETUP_MARKER = _CONFIG_ROOT.parent / "rs-editor" / "setup-complete"
ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")  # job + stem ids share the same shape

EDIT_COLOR = "#6ee7b7"
_AUDIO_TYPES = {".opus": "audio/ogg", ".ogg": "audio/ogg", ".flac": "audio/flac",
                ".wav": "audio/wav", ".mp3": "audio/mpeg"}
_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".bmp": "image/bmp"}
_COVER_MAX_BYTES = 20 * 1024 * 1024
# A .chart is a zip of a whole project (spectrogram PNGs + Opus per stem), so the
# ceilings are generous — but a zip's declared sizes are attacker-controlled, so
# the unpacked one is enforced against bytes actually written (_copy_bounded).
_PROJECT_MAX_BYTES = 2 * 1024 * 1024 * 1024
_PROJECT_MAX_UNPACKED_BYTES = 4 * 1024 * 1024 * 1024
_PROJECT_MAX_FILES = 4000

app = FastAPI(
    title="RS Studio",
    description="Transcription and charting tool for Rocksmith 2014",
)


# Project-route suffixes whose bodies are binary.
NO_GZIP_SUFFIXES: list[str] = ["/export", "/rocksmith"]


def _skip_gzip(path: str) -> bool:
    """Routes whose bodies must NOT be gzipped: the large binary assets (already
    compressed, so gzip wastes CPU for ~no gain) and — critically — the audio,
    where gzip would strip Accept-Ranges and break the browser's byte-range
    seeking into the FLAC. Everything else (the UI files + JSON API) is text and
    compresses well."""
    if path.startswith(("/api/audio/", "/api/spectrogram/")):
        return True
    if path == "/api/tab":
        return True
    if path.startswith("/api/projects/") and path.endswith("/cover"):
        return True
    if path.startswith("/api/projects/") and path.endswith(tuple(NO_GZIP_SUFFIXES)):
        return True
    return False


class ConditionalGZipMiddleware:
    """Gzip text/JSON responses, but pass the binary/streaming routes through
    untouched (see `_skip_gzip`)."""

    def __init__(self, app, minimum_size: int = 1024) -> None:
        self._plain = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") == "http" and not _skip_gzip(scope.get("path", "")):
            await self._gzip(scope, receive, send)
        else:
            await self._plain(scope, receive, send)


app.add_middleware(ConditionalGZipMiddleware, minimum_size=1024)
app.add_middleware(LocalRequestMiddleware)


class FrontendError(BaseModel):
    phase: Literal["startup", "runtime"]
    kind: Literal["exception", "rejection", "script-load", "console"]
    message: str = Field(min_length=1, max_length=16000)


@app.post("/api/frontend-error", status_code=204)
def api_frontend_error(error: FrontendError) -> Response:
    # Use the server's stderr logger so desktop JavaScript failures are visible
    # in the same terminal as `uv run rs-studio app`, with their original stack.
    # Drop terminal control characters, while retaining multiline stack traces.
    message = "".join(c for c in error.message if c in "\n\t" or c.isprintable())
    logging.getLogger("uvicorn.error").error(
        "[frontend:%s:%s] %s", error.phase, error.kind, message,
    )
    return Response(status_code=204)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _job_dir(job: str) -> Path:
    if not ID_RE.match(job):
        raise HTTPException(status_code=400, detail="Invalid project id")
    return RUNS_DIR / job


def _manifest_path(job: str) -> Path:
    return _job_dir(job) / "project.json"


def _read_manifest(job: str) -> dict:
    p = _manifest_path(job)
    if not p.exists():
        raise HTTPException(status_code=404, detail="Unknown project")
    return json.loads(p.read_text())


# The project file format this app writes. Bump it only when an older app would
# lose or misread something a save now contains: older apps then warn before
# saving over what they don't understand, and save only once the user agrees.
# Missing means a project from before the number existed (0).
PROJECT_FORMAT = 2   # 2: comments belong to layers; an older app would drop them
NEWER_FORMAT_DETAIL = ("A newer version saved this project. If you save it here, you can lose data.")


def _newer_format(m: dict) -> bool:
    try:
        return int(m.get("format") or 0) > PROJECT_FORMAT
    except (TypeError, ValueError):
        return True   # unreadable: assume the worst and leave the file alone


def _require_writable(m: dict) -> None:
    """409 for a newer project. A route that changes the project's files, or works
    long before it writes the manifest, asks this first: _write_manifest's own
    refusal would come after the damage or the wait."""
    if _newer_format(m):
        raise HTTPException(status_code=409, detail=NEWER_FORMAT_DETAIL)


def _write_manifest(job: str, m: dict, *, opening: bool = False, overwrite: bool = False) -> None:
    """Replace a project's manifest atomically, stamped with PROJECT_FORMAT.

    A project from a newer format is not written over (409) unless the user
    agreed to (`overwrite`), which makes it this version's format from then on.
    Unpacking one into the library (`opening`) keeps its own number.

    `project.json` is the whole project — every note, layer, marker and stem
    setting — and there is no second copy. The editor autosaves, so this runs
    constantly. Opening the real path for writing truncates it first, which means
    a crash, a force-quit or a full disk between truncate and write leaves an
    empty or half-written file and the project is gone.

    So: write a sibling temp file, flush it all the way to the platter, then
    rename over the original. `os.replace` is atomic on POSIX and on Windows, so
    a reader (or a crash) only ever sees the complete old file or the complete
    new one. `mkstemp` in the same directory keeps the rename on one filesystem
    and gives concurrent saves distinct names for free.

    Every writer goes through here. Four call sites used to inline
    `_manifest_path(job).write_text(...)` instead and each was one crash away
    from the same data loss.
    """
    if not _newer_format(m) or overwrite:
        m["format"] = PROJECT_FORMAT
    elif not opening:
        raise HTTPException(status_code=409, detail=NEWER_FORMAT_DETAIL)
    path = _manifest_path(job)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(m, indent=2))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        # Never leave a stray .tmp behind. If os.replace already succeeded this
        # cannot run, so it can only ever remove a temp file that lost its race.
        Path(tmp).unlink(missing_ok=True)
        raise


# Held while a manifest is read, changed and written back where another request
# may be doing the same: a save, and the end of a long job. Such a job reads the
# manifest again then, so what was saved while it ran stays.
_manifest_lock = RLock()


@contextmanager
def _updating_manifest(job: str):
    """The manifest as it is now, written back unless the block raises."""
    with _manifest_lock:
        current = _read_manifest(job)
        yield current
        _write_manifest(job, current)


def _find_stem(m: dict, stem: str) -> dict:
    if not ID_RE.match(stem):
        raise HTTPException(status_code=400, detail="Invalid stem id")
    st = next((s for s in m.get("stems", []) if s.get("id") == stem), None)
    if st is None:
        raise HTTPException(status_code=404, detail="Unknown stem")
    return st


def _project_assets(m: dict) -> list[str]:
    """Job-relative assets needed for playback, analysis and export."""
    rels: list[str] = []
    for st in m.get("stems", []):
        img = st.get("spectrogram", {}).get("image")
        if img:
            rels.append(img)
        intensity = st.get("spectrogram", {}).get("intensity")
        if intensity:
            rels.append(intensity)
        aud = st.get("audio_rel")
        if aud:
            rels.append(aud)
    cover = (m.get("metadata") or {}).get("coverArt")
    if cover:
        rels.append(cover)
    source = m.get("inputRel")
    if source:
        rels.append(source)
    return list(dict.fromkeys(rels))


def _clean_text(value, limit: int = 160) -> str:
    return str(value or "").strip()[:limit]


def _export_version(m: dict) -> int | float:
    """The project's package version: the saved one, else the last export's, else 1."""
    meta = m.get("metadata")
    rs = meta.get("rocksmith") if isinstance(meta, dict) else None
    saved = rs.get("version") if isinstance(rs, dict) else None
    return version_number(saved) or version_number(m.get("rocksmithExportedVersion")) or 1


def _normalize_metadata(raw: dict | None, current: dict | None = None) -> dict:
    """Project/song metadata kept portable inside project.json."""
    raw = raw if isinstance(raw, dict) else {}
    out = dict(current or {}) if isinstance(current, dict) else {}
    for key, limit in (("title", 180), ("artist", 180), ("album", 180), ("coverArtName", 180),
                       ("titleLatin", 180), ("artistLatin", 180), ("albumLatin", 180)):
        if key in raw:
            out[key] = _clean_text(raw.get(key), limit)
        else:
            out.setdefault(key, "")
    if "year" in raw:
        try:
            year = int(raw.get("year") or 0)
        except (TypeError, ValueError):
            year = 0
        out["year"] = year if 1000 <= year <= 9999 else None
    else:
        out.setdefault("year", None)
    if "coverArt" in raw:
        cover = _clean_text(raw.get("coverArt"), 260)
        out["coverArt"] = cover or None
    else:
        out.setdefault("coverArt", None)
    if "coverArtUpdatedAt" in raw:
        out["coverArtUpdatedAt"] = _clean_text(raw.get("coverArtUpdatedAt"), 40)
    else:
        out.setdefault("coverArtUpdatedAt", None)
    if "rocksmith" in raw:
        # Export settings that belong to the song: the preview clip, in seconds.
        rs = raw.get("rocksmith") if isinstance(raw.get("rocksmith"), dict) else {}
        out["rocksmith"] = {}
        if version_number(rs.get("version")):   # the package version, 1 unless the user changed it
            out["rocksmith"]["version"] = version_number(rs["version"])
        for key in ("previewStart", "previewLength"):
            try:
                value = float(rs.get(key))
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                out["rocksmith"][key] = value
        # Names shown when the game language is Japanese (DLC Builder's Japanese fields).
        for key in ("japaneseTitle", "japaneseArtist"):
            value = _clean_text(rs.get(key), 180)
            if value:
                out["rocksmith"][key] = value
        # Kinds of issue the export may go past for this song (DLC Builder's IgnoredIssues):
        # DLC Builder codes (I01 …) and stable IDs for editor/export conditions.
        ignored = rs.get("ignoredIssues")
        if isinstance(ignored, list):
            out["rocksmith"]["ignoredIssues"] = sorted({c for c in ignored if isinstance(c, str) and 0 < len(c) <= 200})[:200]
        # ignoredLaneIssues: kinds ignored in one layer only, as JSON [layer id, kind].
        for key in ("ignoredLaneIssues", "ignoredInstances", "restoredInstances"):
            instances = rs.get(key)
            if isinstance(instances, list):
                out["rocksmith"][key] = sorted({c for c in instances if isinstance(c, str) and 0 < len(c) <= 10000})[:50000]
    else:
        out.setdefault("rocksmith", {})
    return out


def _metadata_response(m: dict) -> dict:
    """Normalized song details plus a browser-safe cover URL for one manifest."""
    metadata = _normalize_metadata(m.get("metadata"))
    metadata["rocksmith"] = {**metadata["rocksmith"], "version": _export_version(m)}
    if metadata.get("coverArt"):
        job = m.get("job", "")
        v = metadata.get("coverArtUpdatedAt") or m.get("saved_at") or ""
        metadata["coverArtUrl"] = f"/api/projects/{job}/cover" + (f"?v={v}" if v else "")
    else:
        metadata["coverArtUrl"] = ""
    return metadata


def _cents(value, default: float = 0.0, limit: float = 50.0) -> float:
    """A bounded cent offset, or `default`."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return round(max(-limit, min(limit, value)), 1) if math.isfinite(value) else default


def _tuning(m: dict) -> dict:
    """The project's concert pitch, in cents from A440.

    `estimate` is what the audio measured (None before it was measured),
    `reference` how the recording is taken to sit (spectrogram, detection), and
    `shift` how far playback and export move the audio. Rocksmith is told
    reference + shift. Read through here: imported manifests are untrusted.
    """
    raw = m.get("tuning") if isinstance(m.get("tuning"), dict) else {}
    estimate = raw.get("estimate")
    return {"estimate": None if estimate is None else _cents(estimate),
            "reference": _cents(raw.get("reference")), "shift": _cents(raw.get("shift"), limit=105.0)}


def _apply_save_payload(job: str, payload: dict, overwrite: bool = False) -> dict:
    with _manifest_lock:
        return _save_payload_into_manifest(job, payload, overwrite)


def _save_payload_into_manifest(job: str, payload: dict, overwrite: bool) -> dict:
    """Merge an editor-state payload into the on-disk manifest and persist it."""
    m = _read_manifest(job)
    if m.get("tutorial"):
        raise HTTPException(status_code=403, detail="The walkthrough project cannot be saved")
    if "editLanes" in payload:
        m["editLanes"] = payload["editLanes"]
    if isinstance(payload.get("stemSettings"), list):
        # Stem audio/specification data is server-owned. The browser may save
        # only its mixer state, and only for stems that are actually in this
        # project.
        settings_by_id = {
            setting.get("id"): setting
            for setting in payload["stemSettings"]
            if isinstance(setting, dict) and isinstance(setting.get("id"), str)
        }
        for stem in m.get("stems", []):
            setting = settings_by_id.get(stem.get("id"))
            if setting is None:
                continue
            if isinstance(setting.get("muted"), bool):
                stem["muted"] = setting["muted"]
            if isinstance(setting.get("solo"), bool):
                stem["solo"] = setting["solo"]
            volume = setting.get("volume")
            if isinstance(volume, (int, float)) and not isinstance(volume, bool) and 0 <= volume <= 1:
                stem["volume"] = float(volume)
            if setting.get("channel") in ("stereo", "left", "right", "side"):
                stem["channel"] = setting["channel"]
            # Where the layer sits in the song, in seconds (web/audio-offset.js).
            offset = setting.get("offset")
            if isinstance(offset, (int, float)) and not isinstance(offset, bool) and math.isfinite(offset) and abs(offset) <= 3600:
                stem["offset"] = float(offset)
        order = {setting["id"]: index for index, setting in enumerate(payload["stemSettings"])
                 if isinstance(setting, dict) and isinstance(setting.get("id"), str)}
        m.get("stems", []).sort(key=lambda stem: (stem.get("id") != "mix", order.get(stem.get("id"), len(order))))
    if "grid" in payload:
        m["grid"] = payload["grid"]
    project_start = payload.get("projectStart")
    if isinstance(project_start, (int, float)) and not isinstance(project_start, bool) and math.isfinite(project_start) and project_start >= 0:
        m["projectStart"] = float(project_start)
    if "scoreBars" in payload and isinstance(payload.get("scoreBars"), list):
        m["scoreBars"] = payload["scoreBars"]
    if "sectionMarkers" in payload and isinstance(payload.get("sectionMarkers"), list):
        m["sectionMarkers"] = payload["sectionMarkers"]
    if payload.get("editLanes"):   # they carry the comments now; the song's old list is done with
        m.pop("comments", None)
    # Layers with their own tempo/sections (web/timing.js); the song's stay in grid & co.
    if isinstance(payload.get("timings"), dict):
        m["timings"] = payload["timings"]
    if isinstance(payload.get("mix"), dict):   # the note and audio buses (web/volume.js)
        m["mix"] = payload["mix"]
    if isinstance(payload.get("view"), dict):
        view = payload["view"]
        m["view"] = {key: view[key] for key in ("stem", "zoomX", "zoomY", "left", "top", "time", "activeLane", "speed", "intensity", "spectrogram", "sharp", "split", "paneView") if key in view}
    if "scoreDuration" in payload:
        try:
            score_duration = float(payload["scoreDuration"])
            if score_duration > 0:
                m["scoreDuration"] = score_duration
                if not m.get("stems"):
                    m["duration"] = score_duration
        except (TypeError, ValueError):
            pass
    if "metadata" in payload:
        m["metadata"] = _normalize_metadata(payload.get("metadata"), m.get("metadata"))
    if payload.get("name"):
        m["name"] = payload["name"]
    m["name"] = _project_name(m)
    m["saved_at"] = _now()
    _write_manifest(job, m, overwrite=overwrite)
    return m


def _project_name(m: dict) -> str:
    """A project is named after its song, "Artist - Title", so the name follows
    the details when they change. Without a title it keeps the name it had."""
    meta = m.get("metadata") or {}

    def part(key: str) -> str:
        """The name, with its Latin spelling in brackets when it has a separate one."""
        value, latin = (meta.get(key) or "").strip(), (meta.get(f"{key}Latin") or "").strip()
        return f"{value} ({latin})" if value and latin and latin not in value else value

    title, artist = part("title"), part("artist")
    if not title:
        return m.get("name") or "Untitled"
    return f"{artist} - {title}" if artist else title


def _attachment(filename: str) -> str:
    """Content-Disposition for any file name. Header values are Latin-1, so a
    title like トーテム goes in filename* (RFC 6266) with an ASCII fallback."""
    fallback = re.sub(r'[^ -~]+', "_", filename).replace('"', "").strip() or "download"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{urllib.parse.quote(filename, safe='')}"


def _safe_filename(name: str) -> str:
    """Sanitize a project name into a download-safe base filename."""
    base = re.sub(r"[^A-Za-z0-9._ -]+", "_", (name or "").strip()).strip(" .")
    return base or "project"


def _manifest_song_end(m: dict) -> float | None:
    ends = [section.get("t") for section in m.get("sectionMarkers") or []
            if section.get("sectionType") == "end"]
    valid = [time for time in ends if isinstance(time, (int, float)) and not isinstance(time, bool)
             and math.isfinite(time) and time >= 0]
    if valid:
        return min(valid)
    # Older projects and freshly analyzed audio supply the initial End section.
    return m.get("songEnd") or ((m.get("stems") or [{}])[0].get("spectrogram") or {}).get("songEnd") or m.get("duration")


def _stale_range(st: dict) -> bool:
    """Analyzed over an older pitch range: the stored image does not fit the grid."""
    return (st.get("spectrogram") or {}).get("midi_low", pipeline.MIDI_LOW) != pipeline.MIDI_LOW


def _spec(st: dict) -> dict:
    """A stem's spectrogram as served: on today's grid, whatever its stored image covers."""
    return {**st["spectrogram"], "midi_low": pipeline.MIDI_LOW, "midi_high": pipeline.MIDI_HIGH}


def _response_from_manifest(m: dict) -> dict:
    """Shape a manifest into the payload the frontend restores from."""
    job = m["job"]
    metadata = _metadata_response(m)
    stems = []
    tuning = _tuning(m)
    # The server picks the offset files; the query only keeps the browser from
    # reusing what it cached for a different pitch.
    spec_query = {"cents": tuning["reference"]} if tuning["reference"] else {}
    audio_query = {"shift": tuning["shift"]} if tuning["shift"] else {}
    job_dir = _job_dir(job)

    # A replaced stem keeps its URL, and the browser may answer that URL from its
    # cache without asking (the files carry no Cache-Control), which played the old
    # audio after a reload. The file's own modification time names the version.
    def versioned(path: str, query: dict, rel: str | None) -> str:
        file = _safe_project_file(job_dir, rel)
        stamp = {"v": f"{file.stat().st_mtime_ns:x}"} if file and file.exists() else {}
        params = {**query, **stamp}
        return f"{path}?{urllib.parse.urlencode(params)}" if params else path

    for st in m.get("stems", []):
        spec = _spec(st)
        # A stale image's URL also names the range, or the browser keeps the old picture.
        query = {**spec_query, "low": pipeline.MIDI_LOW} if _stale_range(st) else spec_query
        spec["url"] = versioned(f"/api/spectrogram/{job}/{st['id']}.png", query, spec.get("image"))
        stems.append({
            "id": st["id"],
            "name": st["name"],
            "spectrogram": spec,
            "audio_url": versioned(f"/api/audio/{job}/{st['id']}", audio_query, st.get("audio_rel")),
            "muted": bool(st.get("muted", False)),
            "solo": bool(st.get("solo", False)),
            "volume": st.get("volume", 1.0),
            "channel": st.get("channel", "stereo"),
            "offset": st.get("offset", 0.0),
            "separation": st.get("separation"),
        })
    return {
        "job": job,
        "viewKey": m.get("viewKey") or job,
        "name": m.get("name"),
        "filename": m.get("filename"),
        "duration": m.get("duration"),
        "projectStart": m.get("projectStart", 0.0),
        "songEnd": _manifest_song_end(m),
        "tempo": m.get("tempo"),
        "separated": m.get("separated", False),
        "separator": m.get("separator"),
        "metadata": metadata,
        "tuning": tuning,
        "stems": stems,
        "editLanes": m.get("editLanes", []),
        "guitarPro": m.get("guitarPro"),
        "sectionMarkers": m.get("sectionMarkers"),
        "comments": m.get("comments", []),
        "timings": m.get("timings", {}),
        "mix": m.get("mix", {}),
        "scoreBars": m.get("scoreBars", []),
        "scoreDuration": m.get("scoreDuration"),
        "grid": m.get("grid", {}),
        "view": m.get("view", {}),
        "warnings": m.get("warnings", []),
        "saved_at": m.get("saved_at"),
        "newerFormat": _newer_format(m),
    }


# ---- New Project: build a project incrementally (draft) ----
# The modal lets each stem be prepared and previewed independently — separated
# from an uploaded full song, or uploaded pre-separated — before the project is
# created. That needs a job to exist (with real audio on disk, servable by the
# existing spectrogram/audio routes) before the user commits to it. So creating
# a project is now several small calls into a *draft* job rather than one big
# blocking analyze: `new` opens the draft, `mix`/`stems/separate`/`stems/upload`
# add pieces to it (each servable immediately for preview), `finalize` names it
# and turns the draft into a real, listed project. Cancelling just deletes the
# job dir (see DELETE /api/projects/{job}, unchanged) — nothing is listed under
# Recents until finalize clears the draft flag (see api_projects' filter).
def _stem_entry(job_dir: Path, view: pipeline.StemView) -> dict:
    return {
        "id": view.id,
        "name": view.name,
        "audio_rel": str(view.audio_path.relative_to(job_dir)),
        "spectrogram": view.spectrogram,
    }


# Ceiling on a streamed audio upload. The `.chart` import has had bounds since X1;
# the audio routes had none and used `shutil.copyfileobj`, which will fill the
# disk without complaint. Deliberately generous — a ten-minute stereo WAV is
# ~100 MB and a lossless album side more — because this exists to stop an
# unbounded write, not to police file sizes.
_AUDIO_MAX_BYTES = 1024 * 1024 * 1024
_UPLOAD_CHUNK = 1 << 20


def _save_upload(src, dest: Path, limit: int = _AUDIO_MAX_BYTES) -> None:
    """Stream an upload to `dest`, refusing anything past `limit`.

    A partial file is removed on any failure, so a rejected or interrupted upload
    can't be picked up later as if it were real audio.
    """
    written = 0
    try:
        with dest.open("wb") as fh:
            while chunk := src.read(_UPLOAD_CHUNK):
                written += len(chunk)
                if written > limit:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Audio file is larger than {limit // (1024 * 1024)} MB",
                    )
                fh.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def _new_recording_tuning(source: Path) -> dict:
    """New audio, new recording: an earlier shift was for the old one. The pitch
    starts at A440; the estimate is only shown, for the user to apply."""
    try:
        estimate = pipeline.estimate_tuning(source)
    except Exception:
        estimate = None   # best effort, like the tempo: the song still opens at A440
    return {"estimate": estimate, "reference": 0.0, "shift": 0.0}


def _staging(job_dir: Path):
    """A folder to take new audio in: nothing of the project changes until it is published."""
    return tempfile.TemporaryDirectory(prefix=".incoming-", dir=job_dir)


def _publish_stem(view: pipeline.StemView, staging, job_dir: Path) -> pipeline.StemView:
    view, _ = processing._publish((view, None), Path(staging), job_dir)
    return view


def _ingest_full_song(job: str, m: dict, audio: UploadFile, extracted_tags: dict | None = None) -> pipeline.StemView:
    """Store an uploaded full song as the project's source audio and analyze it.

    Shared by POST /mix (into a draft) and POST /audio (attaching to a score-only
    project), which were ~20 duplicated lines apart.

    The stored path is recorded as `inputRel`. Three routes have to find this file
    again later to separate from it, and they did it with
    `sorted(job_dir.glob("input.*"))[0]` — alphabetical order, which is not "the
    audio this project uses". Re-uploading the mix is supported and writes
    `input{new suffix}`, so uploading song.mp3 and then song.wav left both on disk
    and every later separation silently ran on the .mp3 that had been discarded.
    Both halves are closed here: the choice is recorded, and the superseded file
    is deleted rather than left to be found.
    """
    job_dir = _job_dir(job)
    suffix = Path(audio.filename or "input").suffix or ".wav"
    with _staging(job_dir) as folder:
        staging = Path(folder)
        staged = staging / f"input{suffix}"
        _save_upload(audio.file, staged)
        if extracted_tags is not None:
            extracted_tags.update(extract_audio_metadata(staged))
        try:
            view = pipeline.ingest_stem(staged, staging, "mix", "Full song", with_tempo=True)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Cannot process the full song: {exc}") from exc
        view = _publish_stem(view, staging, job_dir)
    in_path = job_dir / staged.name
    for stale in job_dir.glob("input.*"):
        if stale != in_path:
            stale.unlink(missing_ok=True)
    m["tuning"] = _new_recording_tuning(in_path)
    m["inputRel"] = in_path.name
    m["filename"] = audio.filename
    _drop_separation_cache(job_dir, m)
    return view


def _project_input(job_dir: Path, m: dict, missing: str = "Original audio missing") -> Path:
    """The full song: prefer its upload, then the portable playback copy."""
    recorded = _safe_project_file(job_dir, m.get("inputRel"))
    if recorded and recorded.is_file():
        return recorded
    # Discover uploads only for projects created before inputRel existed. A
    # missing recorded source must not select an unrelated, superseded upload.
    if not m.get("inputRel"):
        candidates = sorted((p for p in job_dir.glob("input.*") if p.is_file()),
                            key=lambda p: p.stat().st_mtime, reverse=True)
        if candidates:
            return candidates[0]
    # Older .chart bundles contain playback assets, not the original uploads.
    # Select the full song explicitly: another stem may be first or soloed.
    mix = next((st for st in m.get("stems", []) if st.get("id") == "mix"), {})
    playback = _safe_project_file(job_dir, mix.get("audio_rel"))
    if playback and playback.is_file():
        return playback
    raise HTTPException(status_code=404, detail=missing)


def _drop_separation_cache(job_dir: Path, m: dict) -> None:
    """Forget the full song's earlier separations once the full song changes.

    add_stem reuses `stems/**.wav` keyed only by backend and part, so after a new
    full song it would quietly hand back stems of the old one. Files a stem still
    plays from (the no-ffmpeg fallback) are kept.
    """
    keep = {(job_dir / s["audio_rel"]).resolve() for s in m.get("stems", []) if s.get("audio_rel")}
    for wav in (job_dir / "stems").rglob("*.wav"):
        if wav.resolve() not in keep:
            wav.unlink(missing_ok=True)


def _layer_audio(job_dir: Path, st: dict) -> Path:
    """The best copy of a layer's own audio: its lossless upload, else what it plays."""
    uploads = sorted(job_dir.glob(f"upload_{st['id']}.*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if uploads:
        return uploads[0]
    played = _safe_project_file(job_dir, st.get("audio_rel"))
    if not played or not played.exists():
        raise HTTPException(status_code=404, detail="This layer's audio is missing")
    return played


def _drop_project_file(job_dir: Path, rel: str | None) -> None:
    """Delete a job-relative file if it is really inside the job directory."""
    asset = _safe_project_file(job_dir, rel)
    if asset:
        asset.unlink(missing_ok=True)


def _draft_manifest(job: str) -> dict:
    m = _read_manifest(job)
    if not m.get("draft"):
        raise HTTPException(status_code=400, detail="Project is already created")
    return m


def _safe_project_file(job_dir: Path, rel: str | None) -> Path | None:
    """Resolve a job-relative path, or None if it escapes the job directory.

    INVARIANT: every path that reaches the filesystem from a manifest MUST go
    through here. Manifest values are not all server-generated — `api_project_import`
    copies an uploaded .chart's project.json in verbatim, so `audio_rel`,
    `spectrogram.image` and `metadata.coverArt` are attacker-controlled after an
    import. Joining one directly would read, serve, or delete arbitrary files.
    """
    if not rel:
        return None
    base = job_dir.resolve()
    path = (job_dir / rel).resolve()
    if path == base or base not in path.parents:
        return None
    return path


def _project_file_or_404(job: str, rel: str | None, what: str) -> Path:
    """`_safe_project_file` for the routes that serve a manifest asset."""
    path = _safe_project_file(_job_dir(job), rel)
    if path is None or not path.exists():
        raise HTTPException(status_code=404, detail=f"{what} missing")
    return path


def _blank_manifest(job_id: str) -> dict:
    """The shape a project starts life in: one empty layer, a 120 BPM 4/4 grid.

    Factored out for the tutorial project, which is built server-side and must
    not drift into being a second, slightly different idea of "a new project".
    """
    return {
        "job": job_id, "viewKey": job_id, "name": "", "filename": None,
        # Seeds this project's Rocksmith key (rocksmith/builder.py package_key), so
        # two projects of one song never become one song in the game.
        "rocksmithKeySeed": job_id,
        "created_at": _now(), "saved_at": _now(), "draft": True,
        "duration": None, "tempo": None, "separated": False, "separator": None,
        "metadata": _normalize_metadata({}),
        "stems": [],
        "editLanes": [
            {
                "id": "edit", "name": "Layer 1", "kind": "edit",
                "color": EDIT_COLOR, "visible": True,
                "instrument": "guitar", "muted": False,
                "tablatureEnabled": True, "notes": [],
            },
        ],
        "grid": {"bpm": 120, "offset": 0.0, "subdiv": 8, "tsNum": 4, "tsDen": 4, "snap": True, "showGrid": True},
        "warnings": [],
        "sectionMarkers": [],
        "scoreBars": [],
        "scoreDuration": None,
    }


def _append_processed_stem(job, job_dir, view, separator=None, part=None, source="song"):
    # Several upload/separation requests can finish together. Merge into the
    # latest manifest instead of overwriting other newly completed audio.
    with _manifest_lock:
        current = _read_manifest(job)
        entry = _stem_entry(job_dir, view)
        if separator and part:
            entry["separation"] = {"backend": separator, "part": part, "source": source}
        current.setdefault("stems", []).append(entry)
        if separator:
            current["separated"] = True
            current["separator"] = current.get("separator") or separator
        current["saved_at"] = _now()
        _write_manifest(job, current)
        return current


@app.post("/api/projects/new")
def api_project_new() -> JSONResponse:
    """Open an empty draft job. Nothing is separated/uploaded yet."""
    job_id = uuid.uuid4().hex[:12]
    job_dir = RUNS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    manifest = _blank_manifest(job_id)
    _write_manifest(job_id, manifest)
    return JSONResponse({"job": job_id})


# Sync `def` (not async) for the three routes below: separation/transcoding is
# heavy, fully blocking CPU work (ffmpeg, librosa, Demucs — seconds to minutes).
# FastAPI runs sync handlers in a worker thread, so the event loop stays free to
# serve other requests (spectrogram/audio for stems already done) meanwhile.
@app.post("/api/projects/{job}/mix")
def api_project_mix(job: str, audio: UploadFile) -> JSONResponse:
    """Upload the full song into a draft. Always stored as stems[0] ("mix") —
    the frontend treats stems[0] as the master/audible-by-default source."""
    m = _draft_manifest(job)
    _require_writable(m)
    job_dir = _job_dir(job)
    extracted_tags = {}
    view = _ingest_full_song(job, m, audio, extracted_tags)

    # Embedded art is staged through the same image validation and centered
    # square crop as manually selected cover art. Keep a marker in its name so
    # replacing the source song can replace its automatic cover too.
    meta = _normalize_metadata(m.get("metadata"))
    embedded_cover_url = ""
    old_cover_is_embedded = str(meta.get("coverArtName") or "").startswith("Embedded artwork — ")
    if old_cover_is_embedded:
        old_cover = _safe_project_file(job_dir, meta.get("coverArt"))
        if old_cover:
            old_cover.unlink(missing_ok=True)
        meta.update(coverArt=None, coverArtName="", coverArtUpdatedAt=None)

    if extracted_tags.get("cover") and (not meta.get("coverArt") or old_cover_is_embedded):
        filename = Path(audio.filename or "audio").name
        try:
            stored = _store_cover_art(job, m, io.BytesIO(extracted_tags["cover"]),
                                      f"Embedded artwork — {filename}", draft=True)
            cover_meta = json.loads(stored.body).get("metadata", {})
            for key in ("coverArt", "coverArtName", "coverArtUpdatedAt"):
                meta[key] = cover_meta.get(key)
            # The draft URL contains the unique generated filename. Use it in
            # the upload response so the preview cannot reuse an older cover
            # from the same project when uploads happen within one second.
            embedded_cover_url = str(cover_meta.get("coverArtUrl") or "")
        except HTTPException:
            # Broken or unsupported artwork should not prevent audio upload.
            pass
    m["metadata"] = meta

    entry = _stem_entry(job_dir, view)
    m["stems"] = [s for s in m["stems"] if s["id"] != "mix"]
    m["stems"].insert(0, entry)
    m["duration"] = view.spectrogram.get("duration")
    m["songEnd"] = view.spectrogram.get("songEnd") or m["duration"]
    m["tempo"] = view.spectrogram.get("tempo")
    m["grid"]["bpm"] = m["tempo"] or 120
    m["grid"]["offset"] = view.spectrogram.get("offset") or 0.0
    try:
        grid = processing.run(None, pipeline.detect_tempo_map, _project_input(job_dir, m))
    except Exception:
        grid = None   # best effort: the single estimate above still gives a grid
    if grid:
        m["tempo"] = grid["bpm"]
        m["grid"].update(grid)
    _write_manifest(job, m)

    spec = dict(view.spectrogram)
    spec["url"] = f"/api/spectrogram/{job}/{view.id}.png"
    audio_metadata = {key: extracted_tags.get(key, "") for key in ("title", "artist", "album", "year")}
    audio_metadata.update({key: meta.get(key) for key in ("coverArt", "coverArtName", "coverArtUpdatedAt")})
    audio_metadata["coverArtUrl"] = embedded_cover_url or _metadata_response(m).get("coverArtUrl", "")
    return JSONResponse({
        "stem": {"id": view.id, "name": view.name, "spectrogram": spec, "audio_url": f"/api/audio/{job}/{view.id}"},
        "tempo": m["tempo"], "duration": m["duration"], "audioMetadata": audio_metadata,
        "tuning": m.get("tuning", {}),
    })


@app.post("/api/projects/{job}/audio")
def api_project_attach_audio(job: str, audio: UploadFile) -> JSONResponse:
    """Attach a full-song recording to an existing score-only project."""
    m = _read_manifest(job)
    if m.get("draft"):
        raise HTTPException(status_code=400, detail="Create the project first.")
    if m.get("stems"):
        raise HTTPException(status_code=400, detail="This project already has audio")
    _require_writable(m)
    job_dir = _job_dir(job)
    view = _ingest_full_song(job, m, audio)
    m["stems"] = [_stem_entry(job_dir, view)]
    m["duration"] = view.spectrogram.get("duration") or m.get("scoreDuration")
    m["songEnd"] = view.spectrogram.get("songEnd") or m["duration"]
    m["tempo"] = view.spectrogram.get("tempo") or m.get("tempo")
    with _updating_manifest(job) as current:
        for key in ("tuning", "inputRel", "filename", "stems", "duration", "songEnd", "tempo"):
            current[key] = m.get(key)
        current["saved_at"] = _now()
    return JSONResponse(_response_from_manifest(current))


@app.post("/api/projects/{job}/stems/separate")
def api_project_stem_separate(job: str, payload: dict = Body(...)) -> JSONResponse:
    """Separate one part from the draft's full song using a chosen backend.

    Body: {backend, part}. Each call mints a fresh stem id (out_id), so the same
    part can be pulled from more than one backend in one project.
    """
    backend = payload.get("backend", "demucs")
    part = payload.get("part", "")
    m = _draft_manifest(job)
    _require_writable(m)
    if not m["stems"] or m["stems"][0]["id"] != "mix":
        raise HTTPException(status_code=400, detail="Upload the full song first")
    if backend not in {s["id"] for s in pipeline.list_separators()}:
        raise HTTPException(status_code=400, detail="Unknown separator")

    job_dir = _job_dir(job)
    source = _project_input(job_dir, m)
    out_id = f"{part}_{uuid.uuid4().hex[:6]}"
    try:
        view, warn = processing.run(payload.get("progress_id"), pipeline.add_stem, job_dir, source, backend, part, out_id, output_dir=job_dir)
    except processing.OperationCancelled:
        return JSONResponse(status_code=409, content={"detail": "Operation cancelled", "cancelled": True})
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Separation failed: {exc}") from exc

    _append_processed_stem(job, job_dir, view, backend, part)

    spec = dict(view.spectrogram)
    spec["url"] = f"/api/spectrogram/{job}/{view.id}.png"
    resp = {"stem": {"id": view.id, "name": view.name, "spectrogram": spec, "audio_url": f"/api/audio/{job}/{view.id}"}}
    if warn:
        resp["warning"] = warn
    return JSONResponse(resp)


@app.post("/api/projects/{job}/stems/upload")
def api_project_stem_upload(job: str, file: UploadFile, name: str = Form("")) -> JSONResponse:
    """Add a stem the user already separated themselves — no separation step,
    just transcode + spectrogram.

    Not draft-only: a stem you bring yourself is the same operation in the New
    Project window and in the editor's Add stem menu, and gating it on the draft
    left the editor able to separate a stem but not to load one.
    """
    _require_writable(_read_manifest(job))
    job_dir = _job_dir(job)
    out_id = f"stem_{uuid.uuid4().hex[:6]}"
    suffix = Path(file.filename or "stem").suffix or ".wav"
    src_path = job_dir / f"upload_{out_id}{suffix}"
    _save_upload(file.file, src_path)
    stem_name = name.strip() or Path(file.filename or "").stem or "Stem"
    try:
        view = processing.run(None, pipeline.ingest_stem, src_path, job_dir, out_id, stem_name)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Cannot process '{file.filename}': {exc}") from exc

    _append_processed_stem(job, job_dir, view)

    spec = dict(view.spectrogram)
    spec["url"] = f"/api/spectrogram/{job}/{view.id}.png"
    return JSONResponse({"stem": {"id": view.id, "name": view.name, "spectrogram": spec, "audio_url": f"/api/audio/{job}/{view.id}"}})


@app.delete("/api/projects/{job}/stems/{stem_id}")
def api_project_stem_remove(job: str, stem_id: str) -> JSONResponse:
    """Drop a stem from a draft or an existing project."""
    m = _read_manifest(job)
    job_dir = _job_dir(job)
    st = next((s for s in m["stems"] if s["id"] == stem_id), None)
    if st is None:
        return JSONResponse({"ok": True})
    _require_writable(m)
    if stem_id == "mix" and not m.get("draft"):
        raise HTTPException(status_code=400, detail="The full song cannot be removed")
    for rel in (st.get("audio_rel"), st.get("spectrogram", {}).get("image")):
        _drop_project_file(job_dir, rel)
    # ...and the original the stem was ingested from, which nothing deleted. For
    # an app whose inputs are audio files, keeping every source for the life of
    # the project was the largest avoidable disk cost in the codebase.
    for upload in job_dir.glob(f"upload_{stem_id}.*"):
        upload.unlink(missing_ok=True)
    if stem_id == "mix":
        _drop_project_file(job_dir, m.get("inputRel"))
        for stale in job_dir.glob("input.*"):
            stale.unlink(missing_ok=True)
        m.pop("inputRel", None)
    m["stems"] = [s for s in m["stems"] if s["id"] != stem_id]
    m["saved_at"] = _now()
    _write_manifest(job, m)
    return JSONResponse({"ok": True})


@app.post("/api/projects/{job}/stems/order")
def api_project_stem_order(job: str, payload: dict = Body(...)) -> JSONResponse:
    """Persist the sidebar order of separated stems.

    The full-song stem remains first because it is the editor's playback clock.
    """
    m = _read_manifest(job)
    order = payload.get("order")
    current = [st["id"] for st in m.get("stems", [])]
    if not isinstance(order, list) or any(not isinstance(stem_id, str) for stem_id in order):
        raise HTTPException(status_code=400, detail="Invalid stem order")
    if len(order) != len(current) or set(order) != set(current):
        raise HTTPException(status_code=400, detail="Stem order must include every stem exactly once")
    if current and order[0] != current[0]:
        raise HTTPException(status_code=400, detail="The full song must remain first")

    by_id = {st["id"]: st for st in m["stems"]}
    m["stems"] = [by_id[stem_id] for stem_id in order]
    m["saved_at"] = _now()
    _write_manifest(job, m)
    return JSONResponse({"ok": True})


@app.post("/api/projects/{job}/finalize")
def api_project_finalize(job: str, payload: dict = Body(default={})) -> JSONResponse:
    """Name the draft and turn it into a real, listed project."""
    m = _draft_manifest(job)
    payload = payload or {}
    if not m["stems"]:
        raise HTTPException(status_code=400, detail="Add the full song")
    # A project from a Guitar Pro file also takes the score's length and tempo.
    try:
        score_duration = float(payload.get("scoreDuration") or 0)
        tempo = float(payload.get("tempo") or 0)
    except (TypeError, ValueError):
        score_duration = tempo = 0
    if score_duration > 0:
        m["scoreDuration"] = score_duration
    if tempo > 0 and not m.get("tempo"):
        m["tempo"] = tempo
    if payload.get("filename") and not m.get("filename"):
        m["filename"] = _clean_text(Path(str(payload["filename"])).name, 240)
    name = payload.get("name", "")
    if "metadata" in (payload or {}):
        m["metadata"] = _normalize_metadata((payload or {}).get("metadata"), m.get("metadata"))
    m["name"] = name.strip() or (Path(m["filename"]).stem if m.get("filename") else "") or "Untitled"
    m["name"] = _project_name(m)
    if m["duration"] is None:  # no full song — fall back to the longest stem
        m["duration"] = max(s["spectrogram"]["duration"] for s in m["stems"])
    m["draft"] = False
    m["saved_at"] = _now()
    _write_manifest(job, m)
    return JSONResponse(_response_from_manifest(m))


@app.post("/api/projects/{job}/tuning")
def api_project_tuning(job: str, payload: dict = Body(...)) -> JSONResponse:
    """Set the concert pitch: reference within +-50 and audio shift within +-105 cents.
    With `measure`, the audio's estimate is (re)measured first.

    Renders the shifted playback audio before answering, so the editor's reload
    of the audio finds it ready. Spectrograms render when first asked for.
    """
    m = _read_manifest(job)
    if m.get("tutorial"):
        raise HTTPException(status_code=403, detail="The walkthrough project cannot be changed")
    _require_writable(m)
    tuning = _tuning(m)
    if payload.get("measure"):   # projects from before the estimate existed
        job_dir = _job_dir(job)
        recorded = _safe_project_file(job_dir, m.get("inputRel"))
        stems = m.get("stems") or [{}]
        source = recorded if recorded and recorded.exists() else _safe_project_file(job_dir, stems[0].get("audio_rel"))
        if not source or not source.exists():
            raise HTTPException(status_code=404, detail="This project has no audio to measure")
        try:
            tuning["estimate"] = pipeline.estimate_tuning(source)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Cannot measure the tuning: {exc}") from exc
    for key in ("reference", "shift"):
        if key in payload:
            value = payload[key]
            limit = 105 if key == "shift" else 50
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not -limit <= value <= limit:
                raise HTTPException(status_code=400, detail=f"{key} must be between {-limit} and {limit} cents")
            tuning[key] = _cents(value, limit=limit)
    changed = [key for key in ("reference", "shift") if key in payload]
    if payload.get("measure"):
        changed.append("estimate")
    if tuning["shift"]:
        from .audio_channels import shifted_audio
        job_dir = _job_dir(job)
        try:
            for st in m.get("stems", []):
                source = _safe_project_file(job_dir, st.get("audio_rel"))
                if source and source.exists():
                    shifted_audio(source, tuning["shift"])
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Cannot shift the audio: {exc}") from exc
    with _updating_manifest(job) as m:   # rendering takes a while
        m["tuning"] = {**_tuning(m), **{key: tuning[key] for key in changed}}
        m["saved_at"] = _now()
    response = _response_from_manifest(m)
    return JSONResponse({"tuning": response["tuning"], "stems": response["stems"]})


@app.post("/api/projects/{job}/tempo-map")
def api_project_tempo_map(job: str, payload: dict = Body(default={})) -> JSONResponse:
    """Detect the song's grid: {bpm, offset, tsNum, tsDen, tempoMap}.

    Not saved: the editor applies it as one undoable edit and saves as usual.
    """
    transition_lambda = (payload or {}).get("transition_lambda", 300)
    if type(transition_lambda) is not int or transition_lambda not in {100, 300, 500}:
        raise HTTPException(status_code=422, detail="Tempo-change smoothness must be 100, 300, or 500")
    m = _read_manifest(job)
    job_dir = _job_dir(job)
    try:
        source = _project_input(job_dir, m)
    except HTTPException:   # an imported .chart carries the playback audio only
        stems = m.get("stems") or [{}]
        source = _project_file_or_404(job, stems[0].get("audio_rel"), "Song audio")
    try:
        grid = processing.run((payload or {}).get("progress_id"), pipeline.detect_tempo_map,
                              source, transition_lambda)
    except processing.OperationCancelled:
        return JSONResponse(status_code=409, content={"detail": "Operation cancelled", "cancelled": True})
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Tempo detection failed: {exc}") from exc
    return JSONResponse(grid)


@app.get("/api/projects/{job}/cover")
def api_project_cover_get(job: str, draft: str = "") -> FileResponse:
    m = _read_manifest(job)
    job_dir = _job_dir(job)
    if draft and not re.fullmatch(r"cover_draft_[a-f0-9]{32}\.png", draft):
        raise HTTPException(status_code=400, detail="Invalid draft cover")
    path = _safe_project_file(job_dir, draft or (m.get("metadata") or {}).get("coverArt"))
    if path is None or not path.exists():
        raise HTTPException(status_code=404, detail="Cover art missing")
    media_type = _IMAGE_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "image/png"
    return FileResponse(path, media_type=media_type)


def _store_cover_art(job: str, m: dict, source, source_name: str, draft: bool = False) -> JSONResponse:
    if not draft:
        _require_writable(m)
    job_dir = _job_dir(job)
    try:
        from PIL import Image, ImageOps

        img = Image.open(source)
        img.load()
        img = ImageOps.exif_transpose(img)
        width, height = img.size
        side = min(width, height)
        left = (width - side) // 2
        top = (height - side) // 2
        img = img.crop((left, top, left + side, top + side))
        resampling = getattr(Image, "Resampling", Image).LANCZOS
        img = img.convert("RGB").resize((512, 512), resampling)
        out_rel = f"cover_draft_{uuid.uuid4().hex}.png" if draft else "cover_art.png"
        out_path = job_dir / out_rel
        img.save(out_path, "PNG", optimize=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Cannot read the cover art: {exc}") from exc

    meta = _normalize_metadata(m.get("metadata"))
    meta["coverArt"] = out_rel
    meta["coverArtName"] = _clean_text(source_name or "cover art", 180)
    meta["coverArtUpdatedAt"] = _now()
    if draft:
        meta["coverArtUrl"] = f"/api/projects/{job}/cover?draft={out_rel}"
        return JSONResponse({"metadata": meta})
    m["metadata"] = meta
    m["saved_at"] = _now()
    _write_manifest(job, m)
    return JSONResponse({"metadata": _response_from_manifest(m)["metadata"]})


def _cover_name_from_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    name = Path(urllib.parse.unquote(parsed.path or "")).name
    return name or parsed.hostname or "cover art"


def _require_public_url(url: str) -> None:
    """Refuse a URL that does not resolve to a public address.

    This is the one endpoint that makes the server an HTTP client on behalf of
    whoever is talking to it, which means it can reach things the browser cannot:
    a router's admin page, a printer, a cloud metadata service, anything bound to
    localhost. The app is local-only today so the real-world damage is small, but
    an unrestricted server-side fetcher is the first thing a stranger will open an
    issue about, and the fix is a dozen lines.

    `is_global` is the whole test — it is false for loopback, private ranges,
    link-local, carrier-grade NAT and reserved space, in both IPv4 and IPv6, and
    every address of the host must pass so a dual-stack name can't sneak through
    on one family.

    Deliberately not handled: DNS rebinding between this check and the connect.
    Closing that means resolving once here and connecting to that exact IP with
    the Host header preserved, which is a great deal more machinery than a
    localhost tool needs against an attack requiring a hostile domain *and* a
    local target worth reaching.
    """
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Cover URL must be http or https")
    host = parsed.hostname or ""
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Cannot find {host}") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global or address.is_multicast:
            raise HTTPException(
                status_code=400,
                detail="Cover URL must point at a public address",
            )


class _PublicOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """urllib follows redirects on its own, so checking only the URL the user
    pasted would let a public host bounce the fetch to 127.0.0.1. Every hop is
    re-checked."""

    def redirect_request(self, req, fp, code, msg, headers, newurl) -> urllib.request.Request | None:
        _require_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_cover_opener = urllib.request.build_opener(_PublicOnlyRedirectHandler())


def _download_cover_url(url: str) -> bytes:
    _require_public_url(url)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "rs-studio/cover-fetch",
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
        },
    )
    try:
        with _cover_opener.open(request, timeout=20) as resp:
            length = resp.headers.get("Content-Length")
            try:
                too_large = bool(length and int(length) > _COVER_MAX_BYTES)
            except (TypeError, ValueError):
                too_large = False
            if too_large:
                raise HTTPException(status_code=413, detail="Cover art is larger than 20 MB")
            data = resp.read(_COVER_MAX_BYTES + 1)
    except HTTPException:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HTTPException(status_code=400, detail=f"Cannot get the cover art: {exc}") from exc
    if len(data) > _COVER_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Cover art is larger than 20 MB")
    return data


@app.post("/api/projects/{job}/cover")
def api_project_cover_upload(job: str, file: UploadFile, draft: bool = False) -> JSONResponse:
    m = _read_manifest(job)
    # The URL path has enforced _COVER_MAX_BYTES from the start; this one handed
    # an unbounded stream straight to PIL. Same limit, same message.
    data = file.file.read(_COVER_MAX_BYTES + 1)
    if len(data) > _COVER_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Cover art is larger than 20 MB")
    return _store_cover_art(job, m, io.BytesIO(data), file.filename or "cover art", draft=draft)


@app.post("/api/projects/{job}/cover-url")
def api_project_cover_url(job: str, payload: dict = Body(...), draft: bool = False) -> JSONResponse:
    url = _clean_text((payload or {}).get("url"), 4096)
    if not url:
        raise HTTPException(status_code=400, detail="Cover URL is required")
    _read_manifest(job)   # an unknown project fails before the download
    data = _download_cover_url(url)
    with _manifest_lock:
        return _store_cover_art(job, _read_manifest(job), io.BytesIO(data), _cover_name_from_url(url), draft=draft)


@app.delete("/api/projects/{job}/cover")
def api_project_cover_delete(job: str) -> JSONResponse:
    m = _read_manifest(job)
    _require_writable(m)
    job_dir = _job_dir(job)
    meta = _normalize_metadata(m.get("metadata"))
    path = _safe_project_file(job_dir, meta.get("coverArt"))
    if path is not None:
        path.unlink(missing_ok=True)
    meta["coverArt"] = None
    meta["coverArtName"] = ""
    meta["coverArtUpdatedAt"] = _now()
    m["metadata"] = meta
    m["saved_at"] = _now()
    _write_manifest(job, m)
    return JSONResponse({"metadata": _response_from_manifest(m)["metadata"]})


TUTORIAL_JOB = "tutorial"


_TUTORIAL_PROGRESS: dict[str, str] = {}


def _replace_text(path: Path, text: str) -> None:
    """Replace a settings file atomically (see _write_manifest): an interrupted
    write leaves the old file, not a truncated one that reads as empty."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.stem + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Your own tunings (web/tuning-editor.js). Kept here rather than in the window's
# storage: the desktop window forgets that on every start.
CUSTOM_TUNINGS = _DATA_ROOT / "tunings.json"


@app.get("/api/sound-presets")
def api_sound_presets_get() -> dict:
    from .sound_presets import read_preset_folder
    try:
        return read_preset_folder(_DATA_ROOT / "presets" / "sounds")
    except OSError as error:
        raise HTTPException(status_code=400, detail=f"Cannot read the preset folder: {error}") from error


OFFICIAL_TONES = _DATA_ROOT / "presets" / "official.db"


@app.get("/api/official-tones")
def api_official_tones(q: str = "", instrument: str = "", tag: str = "", limit: int = 50, offset: int = 0) -> dict:
    from . import official_tones
    if not OFFICIAL_TONES.exists():
        return {"available": False, "total": 0, "tags": [], "tones": []}
    try:
        return official_tones.search(OFFICIAL_TONES, q[:100], instrument, tag[:120], limit, offset)
    except (sqlite3.Error, ValueError) as error:
        raise HTTPException(status_code=500, detail=f"Cannot read the tone database: {error}") from error


@app.get("/api/official-tones/lookup")
def api_official_tones_lookup(keys: str = "") -> dict:
    from . import official_tones
    if not OFFICIAL_TONES.exists():
        return {"tones": []}
    try:
        return {"tones": official_tones.lookup(OFFICIAL_TONES, [key for key in keys.split(",") if key])}
    except (sqlite3.Error, ValueError) as error:
        raise HTTPException(status_code=500, detail=f"Cannot read the tone database: {error}") from error


@app.post("/api/official-tones/download")
def api_official_tones_download() -> dict:
    from . import official_tones
    try:
        official_tones.download(OFFICIAL_TONES)
    except (OSError, ValueError, sqlite3.Error) as error:
        raise HTTPException(status_code=502, detail=f"Cannot download the tones: {error}") from error
    return {"ok": True}


@app.get("/api/tunings")
def api_tunings_get() -> list:
    try:
        tunings = json.loads(CUSTOM_TUNINGS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return tunings if isinstance(tunings, list) else []


@app.post("/api/tunings")
def api_tunings_save(payload: list = Body(...)) -> dict:
    if not all(isinstance(t, dict) for t in payload) or len(json.dumps(payload)) > 1_000_000:
        raise HTTPException(status_code=400, detail="Bad tunings")
    _replace_text(CUSTOM_TUNINGS, json.dumps(payload, ensure_ascii=False, indent=2))
    return {"ok": True}


@app.get("/api/projects/tutorial/progress")
def api_tutorial_progress(progress_id: str) -> dict:
    if not re.fullmatch(r"[a-f0-9]{32}", progress_id):
        raise HTTPException(status_code=400, detail="Invalid progress ID")
    return {"stage": _TUTORIAL_PROGRESS.get(progress_id, "pending")}


@app.post("/api/projects/tutorial/rebuild")
def api_project_tutorial(progress_id: str = "") -> JSONResponse:
    """Build the walkthrough's demo project and return it loaded.

    Always rebuilt, never reused: the walkthrough edits it — that is the whole
    point of it existing — so the second run of a chapter would otherwise open on
    the first run's leftovers and every step that says "now there are no notes
    here" would be a lie.

    It is not in the library (`tutorial: True`, filtered out of /api/projects).
    A demo project sitting in the list beside real work is something the user has
    to learn to ignore forever to be told something once.
    """
    if progress_id and not re.fullmatch(r"[a-f0-9]{32}", progress_id):
        raise HTTPException(status_code=400, detail="Invalid progress ID")

    def progress(stage: str) -> None:
        if progress_id:
            _TUTORIAL_PROGRESS[progress_id] = stage

    if progress_id and len(_TUTORIAL_PROGRESS) >= 32:
        _TUTORIAL_PROGRESS.pop(next(iter(_TUTORIAL_PROGRESS)))
    progress("audio")
    job_dir = RUNS_DIR / TUTORIAL_JOB
    shutil.rmtree(job_dir, ignore_errors=True)
    job_dir.mkdir(parents=True, exist_ok=True)

    parts = tutorial.write_audio(job_dir)
    m = _blank_manifest(TUTORIAL_JOB)
    m.update({
        "name": "Tutorial", "filename": parts["mix"].name, "draft": False,
        "tutorial": True, "separated": True, "separator": "tutorial",
    })
    m["metadata"] = _normalize_metadata({"title": "Tutorial", "artist": "RS Studio"})
    try:
        # The mix is ingested exactly as an uploaded full song is, tempo analysis
        # and all — the tempo lesson needs the app's own guess, not ours.
        progress("mix")
        mix = pipeline.ingest_stem(parts["mix"], job_dir, "mix", "Full song", with_tempo=True)
        progress("bass")
        bass = pipeline.ingest_stem(parts["bass"], job_dir, "bass", "Bass")
    except Exception as exc:
        progress("error")
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Cannot build the tutorial project: {exc}") from exc

    progress("finalize")
    m["inputRel"] = parts["mix"].name
    # The project OPENS with the full song alone, because separating a part is
    # something the walkthrough asks the reader to do rather than something it
    # finds already done. The parts are ingested anyway and parked here, so the
    # separation the reader asks for is instant instead of a model run: a
    # walkthrough that waits two minutes on Demucs is a walkthrough nobody
    # finishes, and what is being taught is the menu, not the wait.
    m["stems"] = [_stem_entry(job_dir, mix)]
    m["tutorialStems"] = {bass.id: _stem_entry(job_dir, bass)}
    m["duration"] = mix.spectrogram.get("duration")
    m["songEnd"] = mix.spectrogram.get("songEnd") or m["duration"]
    m["tempo"] = mix.spectrogram.get("tempo")
    m["grid"]["bpm"] = m["tempo"] or 120
    m["grid"]["offset"] = mix.spectrogram.get("offset") or 0.0
    _write_manifest(TUTORIAL_JOB, m)
    progress("done")
    return JSONResponse(_response_from_manifest(m))


@app.get("/api/projects")
def api_projects() -> JSONResponse:
    out = []
    if RUNS_DIR.exists():
        for d in sorted(RUNS_DIR.iterdir()):
            mp = d / "project.json"
            if not mp.exists():
                continue
            try:
                m = json.loads(mp.read_text())
            except Exception:
                continue
            if m.get("draft"):  # not finished in the New Project modal yet
                continue
            if m.get("tutorial"):  # the walkthrough's demo song — reachable only from Help
                continue
            edit_notes = sum(len(l.get("notes", [])) for l in m.get("editLanes", []))
            stems = [
                {"id": s.get("id"), "name": s.get("name")}
                for s in m.get("stems", [])
                if s.get("id") != "mix"
            ]
            out.append({
                "job": m.get("job", d.name),
                "name": m.get("name") or m.get("filename") or m.get("job", d.name),
                "filename": m.get("filename"),
                "saved_at": m.get("saved_at"),
                "duration": m.get("duration"),
                "tempo": m.get("tempo"),
                "metadata": _metadata_response({**m, "job": m.get("job", d.name)}),
                "stems": stems,
                "separated": m.get("separated", False),
                "edit_notes": edit_notes,
                "export_version": _export_version(m),
            })
    out.sort(key=lambda x: x.get("saved_at") or "", reverse=True)
    return JSONResponse(out)


@app.get("/api/version")
def api_version() -> JSONResponse:
    import torch

    cuda_build = torch.version.cuda is not None
    available = torch.cuda.is_available() if cuda_build else False
    return JSONResponse({"version": __version__, "variant": "CUDA" if cuda_build else "CPU",
                         "cuda_available": available, "gpu": torch.cuda.get_device_name(0) if available else None})


@app.get("/api/update")
def api_update_check() -> JSONResponse:
    try:
        return JSONResponse(updates.check())
    except Exception as exc:  # offline, GitHub unreachable or a bad signature
        raise HTTPException(status_code=502, detail=f"Cannot check for updates: {exc}") from exc


@app.get("/api/update/channel")
def api_update_channel() -> JSONResponse:
    return JSONResponse(updates.channel_state())


@app.post("/api/update/channel")
def api_update_set_channel(body: dict) -> JSONResponse:
    try:
        return JSONResponse(updates.set_channel(body.get("channel")))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/projects/import")
def api_project_import(file: UploadFile) -> JSONResponse:
    """Open a `.chart` bundle: extract it into a fresh cache dir and load it.

    Declared before `/api/projects/{job}` so the fixed `import` path wins over
    the variable one. Sync `def` so the zip extraction (blocking disk I/O) runs
    in a worker thread rather than on the event loop.
    """
    raw = file.file.read(_PROJECT_MAX_BYTES + 1)
    if len(raw) > _PROJECT_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Project file is too large")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="Not a valid project file (.chart)")
    if "project.json" not in zf.namelist():
        raise HTTPException(status_code=400, detail="Not a valid project file (.chart)")
    if len(zf.namelist()) > _PROJECT_MAX_FILES:
        raise HTTPException(status_code=413, detail="Project file contains too many files")

    job_id = uuid.uuid4().hex[:12]
    job_dir = RUNS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    base = job_dir.resolve()
    budget = _PROJECT_MAX_UNPACKED_BYTES
    try:
        for entry in zf.namelist():
            if entry.endswith("/"):
                continue
            dest = (job_dir / entry).resolve()
            if base != dest and base not in dest.parents:  # reject zip-slip paths
                raise HTTPException(status_code=400, detail="Unsafe path in project file")
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Stream through _copy_bounded rather than zf.read(): a bomb entry
            # would otherwise be fully decompressed into memory before any
            # ceiling could apply.
            with zf.open(entry) as src, open(dest, "wb") as out:
                budget = _copy_bounded(src, out, budget)
        m = json.loads((job_dir / "project.json").read_text())
        if not isinstance(m, dict):
            raise ValueError("project.json is not an object")
    except HTTPException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    except (OSError, ValueError) as exc:   # ValueError covers JSONDecodeError
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"Damaged project file: {exc}") from exc

    m["viewKey"] = m.get("viewKey") or m.get("rocksmithKeySeed") or m.get("job") or job_id
    m["job"] = job_id
    m["saved_at"] = _now()
    _write_manifest(job_id, m, opening=True)
    return JSONResponse(_response_from_manifest(m))


@app.get("/api/projects/{job}")
def api_project_load(job: str) -> JSONResponse:
    return JSONResponse(_response_from_manifest(_read_manifest(job)))


@app.get("/api/projects/{job}/preview")
def api_project_preview(job: str) -> JSONResponse:
    """What the library shows beside a project: its audio, section flags and layers, no notes."""
    m = _read_manifest(job)
    mix = next((st for st in m.get("stems", []) if st.get("id") == "mix"), None) or (m.get("stems") or [{}])[0]
    return JSONResponse({
        "duration": m.get("duration"),
        "image": bool((mix.get("spectrogram") or {}).get("image")),
        "frames": (mix.get("spectrogram") or {}).get("width"),
        "view": {key: (m.get("view") or {}).get(key) for key in ("intensity", "spectrogram", "sharp")},
        "stem": mix.get("id"),
        "stems": [{"id": st.get("id"), "name": st.get("name")} for st in m.get("stems", []) if st.get("id") != "mix"],
        "sections": [{"t": sec.get("t"), "text": sec.get("text")} for sec in m.get("sectionMarkers") or []],
        "layers": [{
            "name": l.get("name"),
            "color": l.get("color"),
            "instrument": l.get("instrument"),
            "tuning": l.get("tuning"),
            "customTuning": l.get("customTuning"),
            "capo": l.get("capo") or 0,
            "rocksmithArrangement": l.get("rocksmithArrangement"),
            "tablatureEnabled": l.get("tablatureEnabled"),
            "visible": l.get("visible", True),
            "gpPart": l["gpSource"].get("part") if isinstance(l.get("gpSource"), dict) and isinstance(l["gpSource"].get("data"), str) else None,
            "notes": len(l.get("notes", [])),
        } for l in m.get("editLanes", [])],
        "export_version": _export_version(m),
    })


@app.post("/api/projects/{job}")
def api_project_save(job: str, payload: dict = Body(...), overwrite: bool = False) -> JSONResponse:
    m = _apply_save_payload(job, payload, overwrite)
    return JSONResponse({"ok": True, "saved_at": m["saved_at"]})


@app.delete("/api/projects/{job}")
def api_project_delete(job: str) -> JSONResponse:
    """Remove one cached project's job dir. Saved `.chart` files are untouched."""
    d = _job_dir(job)  # validates the id (ID_RE) — blocks path traversal
    if (d / "project.json").is_file():
        shutil.rmtree(d, ignore_errors=True)
    return JSONResponse({"ok": True})


@app.post("/api/projects/{job}/export")
def api_project_export(job: str, payload: dict = Body(default={}), overwrite: bool = False) -> Response:
    """Persist the editor state, then return a self-contained `.chart` bundle.

    The bundle includes the full-song source as well as playback/spectrogram
    assets. Its inputRel always refers to the bundled source, including when an
    older project has only its full-song playback copy left.
    """
    m = _apply_save_payload(job, payload or {}, overwrite)
    job_dir = _job_dir(job)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        portable = {k: v for k, v in m.items() if k != "job"}
        portable["viewKey"] = m.get("viewKey") or job
        try:
            source = _project_input(job_dir, m)
        except HTTPException:
            portable.pop("inputRel", None)  # score-only or genuinely missing audio
        else:
            portable["inputRel"] = source.resolve().relative_to(job_dir.resolve()).as_posix()
        from .sound_presets import portable_tone_lanes
        definitions = payload.get("tonePresets") or {}
        if not isinstance(definitions, dict):
            raise HTTPException(status_code=400, detail="Invalid tone presets")
        try:
            portable["editLanes"] = portable_tone_lanes(m.get("editLanes", []), definitions)
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid tone preset: {exc}") from exc
        zf.writestr("project.json", json.dumps(portable, indent=2))
        for rel in _project_assets(portable):
            asset = _safe_project_file(job_dir, rel)
            if asset and asset.exists():
                zf.write(asset, rel)
    name = _safe_filename(m.get("name") or m.get("filename") or "project")
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}.chart"'},
    )


@app.post("/api/cache/clear")
def api_cache_clear() -> JSONResponse:
    """Wipe every cached project in the projects folder. Saved `.chart` files are untouched."""
    projects = _project_dirs(RUNS_DIR)   # the folder is the user's to choose: nothing else in it goes
    for project in projects:
        shutil.rmtree(project, ignore_errors=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    return JSONResponse({"ok": True, "removed": len(projects)})


def _project_dirs(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return [d for d in folder.iterdir() if ID_RE.match(d.name) and (d / "project.json").is_file()]


def _folders_state() -> dict:
    chosen = _chosen_projects_dir()
    return {"projects": str(RUNS_DIR), "default": str(DEFAULT_RUNS_DIR), "isDefault": RUNS_DIR == DEFAULT_RUNS_DIR,
            "missing": str(chosen) if chosen and chosen != RUNS_DIR else None}


@app.get("/api/folders")
def api_folders() -> dict:
    return _folders_state()


@app.post("/api/folders")
def api_folders_set(payload: dict = Body(...)) -> dict:
    """Use another projects folder (`projects`: its path, or null for the default), moving
    the projects there when `move`, or leaving them where they are.

    The app deletes inside its projects folder, so it only takes one that is empty or
    holds nothing but projects; otherwise it makes its own inside the chosen one.
    """
    global RUNS_DIR
    value = payload.get("projects")
    chosen = DEFAULT_RUNS_DIR if value is None else Path(str(value))
    if not chosen.is_absolute():
        raise HTTPException(status_code=400, detail="Choose a folder")
    old, target = RUNS_DIR, chosen.resolve()
    try:
        if value is not None and target.is_dir() and any(not (d / "project.json").is_file() for d in target.iterdir()):
            target = target / "RS Studio Projects"
        if target != old.resolve():
            if target.is_relative_to(old.resolve()):
                raise HTTPException(status_code=400, detail="Choose a folder outside the current projects folder")
            install = os.environ.get("RS_STUDIO_INSTALL_ROOT")
            if install and target.is_relative_to(Path(install).resolve()) and not target.is_relative_to(_DATA_ROOT.resolve()):
                raise HTTPException(status_code=400, detail="Updates delete files in that folder. Choose another one")
            target.mkdir(parents=True, exist_ok=True)
            moving = _project_dirs(old) if payload.get("move") else []
            if any((target / d.name).exists() for d in moving):
                raise HTTPException(status_code=409, detail="That folder already holds some of these projects")
            # Copy all, then switch, then delete: a failure on the way leaves everything where it was.
            copies = []
            try:
                for project in moving:
                    copies.append(target / project.name)
                    shutil.copytree(project, copies[-1])
                if value is None:
                    _FOLDERS_FILE.unlink(missing_ok=True)
                else:
                    temporary = _FOLDERS_FILE.with_suffix(".tmp")
                    temporary.write_text(json.dumps({"projects": str(target)}), encoding="utf-8")
                    os.replace(temporary, _FOLDERS_FILE)
            except OSError:
                for copy in copies:
                    shutil.rmtree(copy, ignore_errors=True)
                raise
            RUNS_DIR = DEFAULT_RUNS_DIR if value is None else target
            for project in moving:
                shutil.rmtree(project, ignore_errors=True)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Cannot use that folder: {exc}") from exc
    return _folders_state()


@app.get("/api/models")
def api_models() -> JSONResponse:
    """Every model the app can use, with its state and any download in flight."""
    return JSONResponse(models.status())


@app.post("/api/models/{model_id}/download")
def api_model_download(model_id: str) -> JSONResponse:
    """Start fetching one model's weights. The URL is ours, never the caller's."""
    try:
        models.start_download(model_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="No download for this model") from None
    return JSONResponse(models.status())


@app.post("/api/models/{model_id}/pause")
def api_model_pause(model_id: str) -> JSONResponse:
    """Stop a download in flight. Its partial file stays and resumes on demand."""
    models.pause_download(model_id)
    return JSONResponse(models.status())


@app.post("/api/models/{model_id}/open-folder")
def api_model_open_folder(model_id: str) -> JSONResponse:
    """Create (if needed) and open the folder where one model's files belong."""
    try:
        folder = models.open_folder(model_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="No folder for this model") from None
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Cannot open model folder: {exc}") from exc
    return JSONResponse({"dir": str(folder)})


@app.delete("/api/models/{model_id}")
def api_model_remove(model_id: str) -> JSONResponse:
    """Delete one downloaded model's files. It can be downloaded again."""
    try:
        models.remove(model_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="This model cannot be removed") from None
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return JSONResponse(models.status())


@app.get("/api/separators")
def api_separators() -> JSONResponse:
    """Stem-separation backends for the analyze form (with availability)."""
    return JSONResponse(pipeline.list_separators())


@app.get("/api/operations/{operation_id}")
async def api_operation_progress(operation_id: str) -> dict:
    if not re.fullmatch(r"[a-f0-9]{32}", operation_id):
        raise HTTPException(status_code=400, detail="Invalid progress ID")
    return processing.status(operation_id)


@app.post("/api/operations/{operation_id}/cancel")
async def api_operation_cancel(operation_id: str) -> dict:
    try:
        return processing.cancel(operation_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/detectors")
def api_detectors() -> JSONResponse:
    """Models available for the editor's per-stem detection dropdown."""
    return JSONResponse(pipeline.list_detectors())


def _stem_detection_audio(job: str, m: dict, st: dict) -> Path:
    """Prefer a stem's lossless source audio over its compressed Opus playback copy.

    Spectrograms are computed from the lossless upload or separated WAV, whereas
    `audio_rel` points to the 128 kbps Opus playback file. Using the lossless
    file when it is still on disk avoids unnecessary codec degradation during
    note detection, while falling back cleanly to `audio_rel` for portable
    `.chart` bundles and older projects.
    """
    try:
        job_dir = _job_dir(job)
    except HTTPException:
        job_dir = None
    if job_dir is not None and job_dir.is_dir():
        stem_id = st.get("id", "")
        is_master = stem_id == "mix" or (m.get("stems") and m["stems"][0].get("id") == stem_id)
        if is_master:
            recorded = _safe_project_file(job_dir, m.get("inputRel"))
            if recorded and recorded.is_file():
                return recorded
            if not m.get("inputRel"):
                candidates = sorted(
                    (p for p in job_dir.glob("input.*") if p.is_file()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if candidates:
                    return candidates[0]
        else:
            uploads = sorted(
                (p for p in job_dir.glob(f"upload_{stem_id}.*") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if uploads:
                return uploads[0]
            sep = st.get("separation") if isinstance(st.get("separation"), dict) else None
            if (sep and sep.get("source", "song") == "song") or (
                sep is None and m.get("separated") and stem_id in pipeline.STEM_LABELS
            ):
                backend = (sep or {}).get("backend") or m.get("separator") or "demucs"
                part = (sep or {}).get("part") or stem_id
                master = _safe_project_file(job_dir, m.get("inputRel"))
                if not (master and master.is_file()) and not m.get("inputRel"):
                    inputs = sorted(
                        (p for p in job_dir.glob("input.*") if p.is_file()),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
                    master = inputs[0] if inputs else None
                if backend == "roformer" or master is not None:
                    wav = pipeline._separated_wav(job_dir, backend, master or Path("input.wav"), part)
                    if wav is not None and wav.is_file():
                        return wav
    return _project_file_or_404(job, st.get("audio_rel"), "Stem audio")


@app.post("/api/detect")
def api_detect(payload: dict = Body(...)) -> JSONResponse:
    """Run a detector on one stem's audio and return the detected notes.

    Body: {job, stem, model, start?, end?, channel?, instruments?}. With
    start/end (seconds) detection is scoped to that time frame. Returns
    {stem, source, notes[, warning]}; the editor drops the notes straight into
    the active edit lane as editable notes, so nothing is persisted here — the
    notes are saved with the project's edit lanes.
    """
    job = payload.get("job", "")
    stem_id = payload.get("stem", "")
    model = payload.get("model", "")
    start = payload.get("start")
    end = payload.get("end")
    instruments = payload.get("instruments")
    m = _read_manifest(job)            # validates job id
    st = _find_stem(m, stem_id)        # validates stem id
    detector = next((d for d in pipeline.list_detectors() if d["id"] == model), None)
    if detector is None:
        raise HTTPException(status_code=400, detail=f"Unknown detector: {model}")
    if not detector.get("available", True):
        raise HTTPException(
            status_code=400,
            detail=f"{detector.get('reason', 'Missing model files')}. Download it in Settings.",
        )
    if detector.get("instruments") and instruments is not None:
        try:
            pipeline.resolve_muscriptor_instruments(instruments)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    label = detector["label"]

    if m.get("tutorial") and stem_id == "bass" and model == "basic_pitch":
        return JSONResponse({"stem": stem_id, "source": label,
                             "notes": tutorial.cached_bass_detection(start, end)})

    audio = _stem_detection_audio(job, m, st)
    try:
        from .audio_channels import channel_assets
        audio, _ = channel_assets(audio, payload.get("channel", "stereo"))
        detect_kwargs = {"start": start, "end": end, "cents": _tuning(m)["reference"]}
        if detector.get("instruments") and instruments is not None:
            detect_kwargs["instruments"] = instruments
        if model == "basic_pitch":
            sep = st.get("separation") if isinstance(st.get("separation"), dict) else None
            stem_hint = "mix" if stem_id == "mix" else ((sep or {}).get("part") or st.get("name") or stem_id)
            detect_kwargs["stem"] = stem_hint
        notes, warn = processing.run(
            payload.get("progress_id"),
            pipeline.detect,
            audio,
            model,
            **detect_kwargs,
        )
    except processing.OperationCancelled:
        return JSONResponse(status_code=409, content={"detail": "Operation cancelled", "cancelled": True})
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Detection failed: {exc}") from exc

    resp = {"stem": stem_id, "source": label, "notes": notes}
    if warn:
        resp["warning"] = warn
    return JSONResponse(resp)


@app.get("/api/stems/{job}/addable")
def api_stems_addable(job: str) -> JSONResponse:
    """Separable stems the project's backend can still surface (not yet added)."""
    m = _read_manifest(job)
    have = {s["id"] for s in m.get("stems", [])}
    separator = m.get("separator")
    if not m.get("separated") or not separator:
        return JSONResponse([])
    sep = next((s for s in pipeline.list_separators() if s["id"] == separator), None)
    stems = (sep or {}).get("stems", [])
    return JSONResponse([s for s in stems if s["id"] not in have])


@app.post("/api/projects/{job}/stems/source")
def api_project_stem_source(job: str, file: UploadFile) -> JSONResponse:
    """Hold an uploaded file to separate a new audio layer from."""
    m = _read_manifest(job)
    _require_writable(m)
    job_dir = _job_dir(job)
    source_id = uuid.uuid4().hex[:12]
    suffix = Path(file.filename or "stem").suffix or ".wav"
    _save_upload(file.file, job_dir / f"add_source_{source_id}{suffix}")
    return JSONResponse({"source_id": source_id})


@app.post("/api/stems/add")
def api_stem_add(payload: dict = Body(...)) -> JSONResponse:
    """Render one extra separated stem and append it to the project.

    Body: {job, stem, backend, source_stem?, source_file?, name?}.
    Separates from the full song (reusing a matching separation already on disk
    when possible), from another existing audio layer (`source_stem`), or from
    an uploaded file staged via `/api/projects/{job}/stems/source` (`source_file`).
    Persists the new stem and returns it shaped like the analyze/load payload's
    stem entries.
    """
    job = payload.get("job", "")
    stem_id = payload.get("stem", "")
    backend = payload.get("backend", "")
    source_stem = (payload.get("source_stem") or "").strip()
    source_file = (payload.get("source_file") or "").strip()
    label = (payload.get("name") or "").strip()
    if not ID_RE.match(stem_id):
        raise HTTPException(status_code=400, detail="Invalid stem id")
    if source_stem and source_file:
        raise HTTPException(status_code=400, detail="Choose either an existing layer or an uploaded file.")
    if source_stem and not ID_RE.match(source_stem):
        raise HTTPException(status_code=400, detail="Invalid source stem id")
    if source_file and not ID_RE.match(source_file):
        raise HTTPException(status_code=400, detail="Invalid source file id")
    m = _read_manifest(job)
    _require_writable(m)

    # The tutorial bass was synthesised, so it is already exact and on disk:
    # "separating" it hands it over. It is checked before the
    # backend is, because which model the reader picked in the menu is part of
    # what the walkthrough is showing them and none of them would be running.
    if m.get("tutorial"):
        ready = (m.get("tutorialStems") or {}).get(stem_id)
        if not ready:
            raise HTTPException(status_code=400, detail="The tutorial has only the bass audio layer.")
        if not any(s["id"] == stem_id for s in m.get("stems", [])):
            m.setdefault("stems", []).append(ready)
            m["saved_at"] = _now()
            _write_manifest(job, m)
        spec = _spec(ready)
        spec["url"] = f"/api/spectrogram/{job}/{stem_id}.png"
        return JSONResponse({"stem": {
            "id": stem_id, "name": ready["name"], "spectrogram": spec,
            "audio_url": f"/api/audio/{job}/{stem_id}",
        }})

    separator = backend or m.get("separator") or "demucs"
    sep = next((item for item in pipeline.list_separators() if item["id"] == separator), None)
    if not sep or not sep.get("available"):
        reason = sep.get("reason", "Missing model files") if sep else "Unknown separation model"
        raise HTTPException(status_code=400, detail=f"{reason}. Download it in Settings.")

    job_dir = _job_dir(job)
    master_id = m["stems"][0]["id"] if m.get("stems") else None
    out_id = stem_id if not any(s["id"] == stem_id for s in m.get("stems", [])) else f"{stem_id}_{uuid.uuid4().hex[:6]}"
    stem_name = label or next((item.get("label") for item in sep.get("stems", []) if item.get("id") == stem_id), None) or stem_id.capitalize()

    held = None
    sep_source = "song"
    if source_file:
        held = next(job_dir.glob(f"add_source_{source_file}.*"), None)
        if not held:
            raise HTTPException(status_code=404, detail="The file to separate from is missing")
        sep_source = "layer"
    elif source_stem and source_stem != master_id:
        src_st = _find_stem(m, source_stem)
        src_path = _layer_audio(job_dir, src_st)
        sep_source = "layer"
    else:
        try:
            src_path = _project_input(job_dir, m)
        except HTTPException:
            if source_stem:
                src_st = _find_stem(m, source_stem)
                src_path = _layer_audio(job_dir, src_st)
                sep_source = "layer"
            else:
                raise

    try:
        if sep_source == "layer":
            view, warn = processing.run(
                payload.get("progress_id"),
                pipeline.separate_into_stem,
                job_dir,
                held or src_path,
                separator,
                stem_id,
                out_id,
                stem_name,
                output_dir=job_dir,
            )
        else:
            view, warn = processing.run(payload.get("progress_id"), pipeline.add_stem, job_dir, src_path, separator, stem_id, out_id, output_dir=job_dir)
    except processing.OperationCancelled:
        return JSONResponse(status_code=409, content={"detail": "Operation cancelled", "cancelled": True})
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Cannot add the audio layer: {exc}") from exc
    finally:
        if held:
            held.unlink(missing_ok=True)

    _append_processed_stem(job, job_dir, view, separator, stem_id, source=sep_source)

    spec = dict(view.spectrogram)
    spec["url"] = f"/api/spectrogram/{job}/{view.id}.png"
    resp = {
        "stem": {
            "id": view.id,
            "name": view.name,
            "spectrogram": spec,
            "audio_url": f"/api/audio/{job}/{view.id}",
            "separation": {"backend": separator, "part": stem_id, "source": sep_source},
        },
    }
    if warn:
        resp["warning"] = warn
    return JSONResponse(resp)


# ---- post-creation stem editing (main editor's per-stem edit panel) ----
# Rename/replace/recreate all act on a stem already in a real project, in place
# (same id, same on-disk filenames) — so URLs never change and the mixer/editor
# only need to reload the audio, not rewire anything. A fresh ?v= query string
# on the returned URLs busts the browser cache for the file it just overwrote.
def _cache_busted(job: str, stem_id: str) -> tuple[dict, str]:
    v = uuid.uuid4().hex[:8]
    m = _read_manifest(job)
    st = _find_stem(m, stem_id)
    spec = _spec(st)
    spec["url"] = f"/api/spectrogram/{job}/{stem_id}.png?v={v}"
    return spec, f"/api/audio/{job}/{stem_id}?v={v}"


@app.post("/api/projects/{job}/stems/{stem_id}/rename")
def api_stem_rename(job: str, stem_id: str, payload: dict = Body(...)) -> JSONResponse:
    """Rename a stem in place (main editor's stem edit panel)."""
    m = _read_manifest(job)
    st = _find_stem(m, stem_id)
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Enter a name.")
    st["name"] = name
    _write_manifest(job, m)
    return JSONResponse({"ok": True, "name": name})


@app.post("/api/projects/{job}/stems/{stem_id}/replace")
def api_stem_replace(job: str, stem_id: str, file: UploadFile) -> JSONResponse:
    """Swap a stem's audio for a file the user already has, keeping its id/name
    (main editor's stem edit panel) — no separation step, just re-ingest."""
    m = _read_manifest(job)
    _require_writable(m)
    st = _find_stem(m, stem_id)
    job_dir = _job_dir(job)
    suffix = Path(file.filename or "stem").suffix or ".wav"
    is_master = m["stems"] and m["stems"][0]["id"] == stem_id
    with _staging(job_dir) as folder:
        staging = Path(folder)
        staged = staging / f"upload_{stem_id}{suffix}"
        _save_upload(file.file, staged)
        try:
            view = pipeline.ingest_stem(staged, staging, stem_id, st["name"])
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Cannot process '{file.filename}': {exc}") from exc
        tuning = _new_recording_tuning(staged) if is_master else None

        with _updating_manifest(job) as m:
            _require_writable(m)
            st = _find_stem(m, stem_id)
            view = _publish_stem(view, staging, job_dir)
            src_path = job_dir / staged.name
            # A replace with a different extension used to leave the old upload behind,
            # one per replace, for the life of the project.
            for stale in job_dir.glob(f"upload_{stem_id}.*"):
                if stale != src_path:
                    stale.unlink(missing_ok=True)
            st["spectrogram"] = view.spectrogram
            st["audio_rel"] = str(view.audio_path.relative_to(job_dir))
            st.pop("separation", None)   # a file the user brought, not a separation
            if is_master:
                m["duration"] = view.spectrogram.get("duration")
                m["songEnd"] = view.spectrogram.get("songEnd") or m["duration"]
                # The new full song is what "separate from full song" means from now on.
                # It used to keep pointing at the first upload.
                old = _safe_project_file(job_dir, m.get("inputRel"))
                # Older portable projects may use playback_mix.opus as their source.
                # Publishing has just replaced that same path with the replacement.
                if old and old not in (src_path.resolve(), view.audio_path.resolve()):
                    old.unlink(missing_ok=True)
                m["inputRel"] = src_path.name
                m["filename"] = file.filename or m.get("filename")
                _drop_separation_cache(job_dir, m)
                m["tuning"] = tuning

    spec, audio_url = _cache_busted(job, stem_id)
    resp = {"stem": {"id": stem_id, "name": st["name"], "spectrogram": spec, "audio_url": audio_url}}
    if is_master:
        resp["duration"] = m["duration"]
    return JSONResponse(resp)


@app.post("/api/projects/{job}/stems/{stem_id}/source")
def api_stem_source(job: str, stem_id: str, file: UploadFile) -> JSONResponse:
    """Hold a file to separate a layer from. The layer stays as it is until
    `/separate` with source "file" succeeds."""
    m = _read_manifest(job)
    _require_writable(m)
    _find_stem(m, stem_id)
    job_dir = _job_dir(job)
    for stale in job_dir.glob(f"source_{stem_id}.*"):
        stale.unlink(missing_ok=True)
    _save_upload(file.file, job_dir / f"source_{stem_id}{Path(file.filename or 'stem').suffix or '.wav'}")
    return JSONResponse({"ok": True})


@app.post("/api/projects/{job}/stems/{stem_id}/separate")
def api_stem_recreate(job: str, stem_id: str, payload: dict = Body(...)) -> JSONResponse:
    """Recreate a stem from the full song with a (possibly different) backend/part,
    overwriting its audio in place (main editor's stem edit panel)."""
    backend = payload.get("backend", "demucs")
    part = payload.get("part", "")
    from_file = payload.get("source") == "file"     # the one held by /source
    from_layer = payload.get("source") == "layer"   # else the full song
    m = _read_manifest(job)
    _require_writable(m)
    st = _find_stem(m, stem_id)
    if m["stems"] and m["stems"][0]["id"] == stem_id:
        raise HTTPException(status_code=400, detail="Replace the full song with a file.")
    if backend not in {s["id"] for s in pipeline.list_separators()}:
        raise HTTPException(status_code=400, detail="Unknown separator")

    job_dir = _job_dir(job)
    held = next(job_dir.glob(f"source_{st['id']}.*"), None) if from_file else None
    if from_file and not held:
        raise HTTPException(status_code=404, detail="The file to separate from is missing")
    try:
        if from_file or from_layer:
            view, warn = processing.run(payload.get("progress_id"), pipeline.separate_into_stem, job_dir,
                                        held or _layer_audio(job_dir, st), backend, part, stem_id, st["name"],
                                        output_dir=job_dir)
        else:
            source = _project_input(job_dir, m, "No full song audio to separate.")
            view, warn = processing.run(payload.get("progress_id"), pipeline.add_stem, job_dir, source, backend, part, stem_id, output_dir=job_dir)
            # Its own audio is the full song's separation now, not an old upload.
            for old in job_dir.glob(f"upload_{stem_id}.*"):
                old.unlink(missing_ok=True)
    except processing.OperationCancelled:
        return JSONResponse(status_code=409, content={"detail": "Operation cancelled", "cancelled": True})
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Separation failed: {exc}") from exc
    finally:
        if held:
            held.unlink(missing_ok=True)

    if from_file or from_layer:
        # The separated wav just published is the layer's audio now; older uploads go.
        for old in sorted(job_dir.glob(f"upload_{stem_id}.*"), key=lambda p: p.stat().st_mtime_ns)[:-1]:
            old.unlink(missing_ok=True)
    with _updating_manifest(job) as m:   # the editor stayed usable: it may have saved since
        st = _find_stem(m, stem_id)
        st["spectrogram"] = view.spectrogram
        st["audio_rel"] = str(view.audio_path.relative_to(job_dir))
        st["separation"] = {"backend": backend, "part": part, "source": "layer" if from_layer or from_file else "song"}
        m["separated"] = True
        m["separator"] = m.get("separator") or backend

    spec, audio_url = _cache_busted(job, stem_id)
    resp = {"stem": {"id": stem_id, "name": st["name"], "spectrogram": spec, "audio_url": audio_url,
                     "separation": st["separation"]}}
    if warn:
        resp["warning"] = warn
    return JSONResponse(resp)


@app.post("/api/tab")
def api_tab(payload: dict = Body(...)) -> Response:
    """Build a Guitar Pro (.gp5) from the current edit lanes + grid.

    Takes a client-supplied spec (so it works on unsaved edits) and returns the
    .gp5 bytes — the same bytes the editor renders for preview and offers for
    download. Quantization/tuning warnings ride along in an X-Tab-Warnings
    header so the UI can surface them without corrupting the binary body.
    """
    try:
        data, warnings = tab.build_gp5(payload or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Tab build failed: {exc}") from exc
    name = _safe_filename(payload.get("name") or "tab")
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.gp5"',
            "X-Tab-Warnings": json.dumps(warnings),
        },
    )


@app.get("/api/rocksmith/audio-converter")
def api_rocksmith_audio_converter() -> dict:
    """Whether the platform's WAV-to-WEM tools are available.

    The export already fails with a 424 when it doesn't, but by then the user has
    filled in a form and waited on a voicing pass. Same scan, asked when the
    window opens instead of when the work is done.
    """
    from .rocksmith.wem import audio_converter_status
    return audio_converter_status()


@app.post("/api/rocksmith/check")
def api_rocksmith_check(payload: dict = Body(...)) -> list:
    """What the Rocksmith export would report, without building anything.

    The editor's live check: the same compile and DLC Builder checker as the
    export, per arrangement, timed in the editor's own time. Takes the spec the
    export sends, plus `duration` in place of the audio's length.
    """
    from .rocksmith import builder as rs_builder  # lazy: pulls in cryptography/PIL
    try:
        return rs_builder.check_spec(payload or {})
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Rocksmith check failed: {exc}") from exc


@app.get("/api/setup")
def api_setup_status() -> dict:
    """A durable first-run marker, independent of the desktop server's port."""
    # RS Studio Setup already offered the models; the first-run dialog then skips that step.
    return {"complete": _SETUP_MARKER.is_file() or _LEGACY_SETUP_MARKER.is_file(),
            "models_step": not os.environ.get("RS_STUDIO_INSTALL_ROOT")}


@app.post("/api/setup/complete")
def api_setup_complete() -> dict:
    _CONFIG_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=_CONFIG_ROOT,
                                     prefix="setup-", delete=False) as tmp:
        tmp.write("1\n")
        pending = Path(tmp.name)
    os.replace(pending, _SETUP_MARKER)
    return {"complete": True}


# The editor's preferences (its localStorage), kept beside the setup marker. The
# desktop server takes port 8000 only when it is free, and browser storage is
# scoped to the port, so on any other run the preferences were simply not there.
_PREFS = _CONFIG_ROOT / "prefs.json"
_PREFS_MAX = 4 * 1024 * 1024


@app.get("/api/prefs")
def api_prefs() -> dict:
    """The saved preferences; none before the first save. A file that cannot be read now
    (locked) is an error, so that nothing is saved over it: the page sends its changes again."""
    try:
        content = _PREFS.read_bytes()
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(content)
    except ValueError:
        data = None
    if isinstance(data, dict):
        return data
    os.replace(_PREFS, _PREFS.with_name(_PREFS.name + ".bad"))   # damaged: set aside, or nothing could be saved again
    return {}


_prefs_lock = Lock()


@app.patch("/api/prefs")
def api_prefs_change(payload: dict = Body(...)) -> dict:
    """Apply the keys the editor changed: `set` them, `remove` them. A page that is
    closing can only send about 64 KB, which all the preferences together outgrow."""
    changed = payload.get("set") if isinstance(payload.get("set"), dict) else {}
    removed = payload.get("remove") if isinstance(payload.get("remove"), list) else []
    with _prefs_lock:
        prefs = api_prefs()
        prefs.update(changed)
        for key in removed:
            if isinstance(key, str):
                prefs.pop(key, None)
        return _store_prefs(prefs)


@app.post("/api/prefs")
def api_prefs_save(payload: dict = Body(...)) -> dict:
    """Replace all preferences."""
    with _prefs_lock:
        return _store_prefs(payload)


def _store_prefs(values: dict) -> dict:
    prefs = {k: v for k, v in values.items() if isinstance(k, str) and isinstance(v, str)}
    text = json.dumps(prefs)
    if len(text) > _PREFS_MAX:
        raise HTTPException(status_code=413, detail="Preferences too large")
    _replace_text(_PREFS, text)
    return {"saved": len(prefs)}


def _zipped(rs: dict) -> bool:
    """An export of more than one file is one zip: the project files, or the Mac package, beside the PC one."""
    return rs.get("projectZip") is True or rs.get("mac") is True


def _rocksmith_spec(m: dict, payload: dict) -> tuple[dict, dict]:
    """The export's spec with the project's own tuning and DLC key, and its rocksmith part."""
    from .rocksmith import builder as rs_builder

    spec = {**(payload or {}), "tuning": _tuning(m)}
    # The key is the project's, never the browser's: kept from the first export,
    # else made from the project's seed (old projects: from artist and title).
    rs = {k: v for k, v in (spec.get("rocksmith") or {}).items() if k not in ("dlcKey", "keySeed")}
    rs.update(dlcKey=m.get("rocksmithKey"), keySeed=m.get("rocksmithKeySeed"))
    spec["rocksmith"] = rs
    rs["dlcKey"] = rs_builder.package_key(spec)
    return spec, rs


@app.post("/api/projects/{job}/rocksmith/name")
def api_rocksmith_name(job: str, payload: dict = Body(...)) -> JSONResponse:
    """The file name the export will have, so its destination can be asked before the build.

    `payload` is the export's spec as far as the name goes: metadata and the rocksmith
    options (version, projectZip, mac).
    """
    from .rocksmith import builder as rs_builder

    m = _read_manifest(job)
    _require_writable(m)
    spec, rs = _rocksmith_spec(m, payload)
    name = rs_builder.package_filename(spec)
    return JSONResponse({"name": name.removesuffix("_p.psarc") + ".zip" if _zipped(rs) else name})


@app.post("/api/projects/{job}/rocksmith")
def api_rocksmith(job: str, payload: dict = Body(...)) -> Response:
    """Build a Rocksmith 2014 CDLC (.psarc) from the tab spec + project audio.

    Needs Wwise on Windows or wwise-wem on Linux for WAV-to-WEM.
    Missing tools come back as 424 with instructions.
    """
    job_dir = _job_dir(job)
    m = _read_manifest(job)
    _require_writable(m)
    source_audio = _project_input(
        job_dir, m, "Add the full song audio, then export again.")
    from .rocksmith import builder as rs_builder  # lazy: pulls in cryptography/PIL

    cover_path = _safe_project_file(job_dir, (m.get("metadata") or {}).get("coverArt"))
    if cover_path is not None and not cover_path.exists():
        cover_path = None

    spec, rs = _rocksmith_spec(m, payload)
    phrase_levels = dict(m.get("rocksmithPhraseLevels") or {})
    project_files = {} if rs.get("projectZip") is True else None
    try:
        data, warnings, filename = rs_builder.build_cdlc(
            spec, source_audio, cover_art_path=cover_path, phrase_levels=phrase_levels,
            project_files=project_files)
    except rs_builder.AudioConverterNotFoundError as exc:
        raise HTTPException(status_code=424, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"CDLC build failed: {exc}") from exc
    with _updating_manifest(job) as current:
        # Fixed from now on: renaming the song keeps its key, ids and progress.
        if not current.get("rocksmithKey"):
            current["rocksmithKey"] = rs["dlcKey"]
        current["rocksmithPhraseLevels"] = phrase_levels   # for the next export's comparison
        meta = _normalize_metadata(None, current.get("metadata"))
        meta["rocksmith"] = {**(meta.get("rocksmith") or {}), "version": rs_builder._package_version(spec)}
        current["metadata"] = meta
    if _zipped(rs):
        # One zip: the package(s), the Mac one too when asked, and DLC Builder's project folder for them.
        packages = {filename: data}
        if rs.get("mac") is True:
            packages[rs_builder.mac_filename(filename)] = rs_builder.to_mac(data)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, blob in {**packages, **(project_files or {})}.items():
                archive.writestr(name, blob)
        zip_name = filename.removesuffix("_p.psarc") + ".zip"
        return Response(content=buffer.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": _attachment(zip_name), "X-Tab-Warnings": json.dumps(warnings)})
    return Response(content=data, media_type="application/octet-stream",
                    headers={"Content-Disposition": _attachment(filename), "X-Tab-Warnings": json.dumps(warnings)})


@app.get("/api/spectrogram/{job}/{stem}.png")
def api_spectrogram(job: str, stem: str, channel: str = "stereo", view: str = "energy") -> FileResponse:
    m = _read_manifest(job)
    st = _find_stem(m, stem)
    png = _project_file_or_404(job, st.get("spectrogram", {}).get("image"), "Spectrogram")
    cents = _tuning(m)["reference"]
    stale = _stale_range(st)
    if channel != "stereo" or view != "energy" or cents or stale:
        from .audio_channels import channel_assets
        source = _project_file_or_404(job, st.get("audio_rel"), "Audio")
        try:
            _, selected = channel_assets(source, channel, spectrogram=True, view=view, cents=cents, stale=stale)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        png = selected or png
    return FileResponse(png, media_type="image/png")


@app.get("/api/intensity/{job}/{stem}")
def api_intensity(job: str, stem: str, channel: str = "stereo", view: str = "energy",
                  start: int = 0, count: int = 1024, stride: int = 1) -> Response:
    if start < 0 or count < 1 or count > 1024 or stride < 1 or stride > 65536 or stride & (stride - 1):
        raise HTTPException(status_code=400, detail="Invalid intensity tile")
    st = _find_stem(_read_manifest(job), stem)
    audio = _project_file_or_404(job, st.get("audio_rel"), "Audio")
    image = Path(api_spectrogram(job, stem, channel, view).path)
    from .audio_channels import channel_assets
    from .spectrogram_intensity import intensity_tile
    try:
        audio, _ = channel_assets(audio, channel)
        data = intensity_tile(image, audio, start, count, stride, view)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(data, media_type="application/octet-stream")


@app.get("/api/audio/{job}/{stem}")
def api_audio(job: str, stem: str) -> FileResponse:
    m = _read_manifest(job)
    st = _find_stem(m, stem)
    path = _project_file_or_404(job, st.get("audio_rel"), "Audio")
    shift = _tuning(m)["shift"]
    if shift:
        from .audio_channels import shifted_audio
        try:
            path = shifted_audio(path, shift)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Cannot shift the audio: {exc}") from exc
    # mimetypes doesn't know .flac on every OS; map the formats we emit explicitly
    # so the browser gets a real audio content-type (some refuse octet-stream).
    media_type = (
        _AUDIO_TYPES.get(path.suffix.lower())
        or mimetypes.guess_type(path.name)[0]
        or "application/octet-stream"
    )
    return FileResponse(path, media_type=media_type)


# The UI self-hosts its two font families, and mimetypes doesn't know .woff2 on
# every OS — it was going out as application/octet-stream. Browsers load a font
# regardless of content-type, so this is not a bug you can see; it is one a strict
# CSP or a caching proxy in front of the app would find for us later.
mimetypes.add_type("font/woff2", ".woff2")


# Serve the web UI at the root. Mount last so /api/* keeps priority. The UI is
# served live from disk and edited often, so force revalidation — otherwise a
# browser can heuristically cache a stale app.js / style.css across edits.
class NoCacheStaticFiles(StaticFiles):
    def file_response(self, *args, **kwargs) -> Response:
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


def _copy_bounded(src, dst, remaining: int) -> int:
    """Copy src->dst, aborting past `remaining` bytes. Returns what's left.

    A zip's declared sizes are attacker-controlled, so the ceiling is enforced
    against bytes actually written, not against the header.
    """
    while True:
        chunk = src.read(64 * 1024)
        if not chunk:
            return remaining
        remaining -= len(chunk)
        if remaining < 0:
            raise HTTPException(status_code=413, detail="The project file is too large.")
        dst.write(chunk)


# Mount the web UI last: it is a catch-all at "/", so anything registered after
# it would never be reached.
if WEB_DIR.exists():
    app.mount("/", NoCacheStaticFiles(directory=str(WEB_DIR), html=True), name="web")


def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False, sock=None) -> None:
    """Serve on host:port, or on `sock`, a loopback socket the caller already bound."""
    if host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Use localhost, 127.0.0.1 or ::1.")
    import uvicorn

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    if sock is not None:
        uvicorn.Server(uvicorn.Config(app)).run(sockets=[sock])
    elif reload:
        # Reload needs an import string so uvicorn can re-import on change; watch
        # the package source (web/ is served from disk live, so it needs no reload).
        uvicorn.run(
            "rs_studio.server:app",
            host=host, port=port, reload=True, reload_dirs=[str(ROOT)],
        )
    else:
        uvicorn.run(app, host=host, port=port)
