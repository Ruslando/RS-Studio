"""The official-DLC tone database that DLC Builder also downloads (github.com/iminashi/tones).

It is fetched once into the data folder and searched in place, so the editor only ever
receives the few tones it shows. A tone is identified by its Rocksmith tone key; where
two songs share one key, the first row wins.
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from functools import lru_cache
from pathlib import Path, PurePath
from urllib.request import Request, urlopen

from .rocksmith.tones import custom_tone, gear_catalog

URL = "https://raw.githubusercontent.com/iminashi/tones/main/official.db"
MAX_BYTES = 64 * 1024 * 1024
FIRST_PER_KEY = "Id IN (SELECT MIN(Id) FROM Tones GROUP BY Name)"
COLUMNS = "Id, Artist, Title, Name, BassTone, Description, Definition"


def _like(word: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", word) + "%"


def _database_uri(path: PurePath) -> str:
    # SQLite refuses a URI naming a server, which is what as_uri() makes of \\server\share.
    return re.sub(r"^file://(?=[^/])", "file:////", path.as_uri())


def _open(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{_database_uri(path.resolve())}?mode=ro", uri=True)


def _fit(tone: dict) -> dict:
    """The database holds the game's own values, which can name knobs or reach beyond what
    the pinned gear catalogue lists. Fit them to it so the tone also passes the CDLC export."""
    for device in tone["GearList"].values():
        knobs = (gear_catalog()[device["Key"]].get("Knobs") or [])
        values = device.get("KnobValues") or {}
        fitted = {}
        for knob in knobs:
            value = values.get(knob["Key"])
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                value = knob["DefaultValue"]
            value = min(max(value, knob["MinValue"]), knob["MaxValue"])
            fitted[knob["Key"]] = round(value) if knob.get("EnumValues") else value
        device["KnobValues"] = fitted
    if not -36 <= float(tone["Volume"]) <= 12:
        tone["Volume"] = str(min(max(float(tone["Volume"]), -36), 12))
    custom_tone(tone, "Custom")   # raises for what cannot be fitted
    return tone


def _tone(row: tuple) -> dict:
    _, _, title, _, _, description, definition = row
    tags = [tag for tag in description.split("|") if tag]
    tone = json.loads(definition)
    suffix = f" ({tags[0]})" if tags else ""
    tone["Name"] = title[:80 - len(suffix)] + suffix
    return _fit(tone)


def _row(row: tuple) -> dict:
    _, artist, title, key, bass, description, _ = row
    return {"id": f"official:{key}", "key": key, "artist": artist, "title": title, "bass": bool(bass),
            "tags": [tag for tag in description.split("|") if tag], "tone": _tone(row)}


@lru_cache(maxsize=2)
def _unusable(path: str, stamp: int) -> tuple:
    """Keys that cannot be fitted to the catalogue (a few percent): never offered."""
    bad = []
    with closing(_open(Path(path))) as db:
        for row in db.execute(f"SELECT {COLUMNS} FROM Tones WHERE {FIRST_PER_KEY}"):
            try:
                _tone(row)
            except (ValueError, KeyError, TypeError):
                bad.append(row[3])
    return tuple(bad)


def _usable(path: Path) -> tuple[str, list]:
    bad = _unusable(str(path.resolve()), path.stat().st_mtime_ns)
    return (f"Name NOT IN ({','.join('?' * len(bad))})" if bad else "1"), list(bad)


def download(path: Path, url: str | None = None) -> None:
    """Replace the database atomically; a broken download leaves the old file."""
    request = Request(url or os.environ.get("RS_STUDIO_TONES_URL") or URL, headers={"User-Agent": "RS-Studio"})
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as out, urlopen(request, timeout=60) as response:
            size = 0
            while chunk := response.read(1 << 20):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("The tone database is larger than expected")
                out.write(chunk)
        with closing(_open(Path(name))) as db:
            if not db.execute("SELECT COUNT(*) FROM Tones").fetchone()[0]:
                raise ValueError("The tone database is empty")
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def search(path: Path, query: str = "", instrument: str = "", tag: str = "", limit: int = 50, offset: int = 0) -> dict:
    """Every word of the query must appear in the artist, title, key or tags. `tag` names
    up to three tags, separated by "|", and a tone has to carry all of them."""
    usable, bad = _usable(path)
    where, args = [FIRST_PER_KEY, usable], list(bad)
    for word in query.split()[:8]:
        where.append("(" + " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for column in ("Artist", "Title", "Name", "Description")) + ")")
        args += [_like(word)] * 4
    if instrument in ("guitar", "bass"):
        where.append("BassTone = ?")
        args.append(int(instrument == "bass"))
    for name in [name for name in tag.split("|") if name][:3]:
        where.append("INSTR('|' || Description || '|', ?) > 0")
        args.append(f"|{name}|")
    clause = " AND ".join(where)
    with closing(_open(path)) as db:
        total = db.execute(f"SELECT COUNT(*) FROM Tones WHERE {clause}", args).fetchone()[0]
        rows = db.execute(f"SELECT {COLUMNS} FROM Tones WHERE {clause} ORDER BY ArtistSort COLLATE NOCASE, TitleSort COLLATE NOCASE, Name LIMIT ? OFFSET ?",
                          [*args, max(1, min(limit, 100)), max(0, offset)]).fetchall()
        tags = sorted({tag for (description,) in db.execute(f"SELECT DISTINCT Description FROM Tones WHERE {FIRST_PER_KEY}") for tag in description.split("|") if tag})
    return {"available": True, "total": total, "tags": tags, "tones": [_row(row) for row in rows]}


def lookup(path: Path, keys: list[str]) -> list[dict]:
    keys = list(dict.fromkeys(keys))[:200]
    if not keys:
        return []
    usable, bad = _usable(path)
    with closing(_open(path)) as db:
        rows = db.execute(f"SELECT {COLUMNS} FROM Tones WHERE {FIRST_PER_KEY} AND {usable} AND Name IN ({','.join('?' * len(keys))})", [*bad, *keys]).fetchall()
    return [_row(row) for row in rows]
