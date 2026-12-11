"""Assemble a complete Rocksmith 2014 PC CDLC (.psarc) from an editor spec.

Entry point: build_cdlc(spec, audio_path). The spec is the same payload the
.gp5 export uses (tracks with seconds-based notes + string/fret, tempo grid);
audio comes from the project's original upload. One arrangement per package
used to be emitted; the export dialog can now choose several Rocksmith
arrangements from the editor lanes.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import tempfile
import unicodedata
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

from .. import __version__
from . import bnk, chart, checker, dds, font, manifest, psarc, sng, wem, version_number
from .messages import ExportError, warning
from .tones import custom_tone
from .wem import AudioConverterNotFoundError, WwiseNotFoundError  # public error types

_STANDARD_GUITAR = [40, 45, 50, 55, 59, 64]  # low->high E standard
_STANDARD_BASS = [28, 33, 38, 43]
PREVIEW_SECONDS = 28.0


def _song_end(spec: dict, duration: float) -> float:
    value = spec.get("songEnd")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
        return min(float(value), duration)
    return duration


@dataclass
class SongContext:
    dlc_key: str
    title: str
    artist: str
    album: str
    latin: dict[str, str]  # title/artist/album as the game sorts them
    year: int
    is_bass: bool
    arrangement: dict
    representative: bool
    arrangement_sort: int
    persistent_id: uuid.UUID
    master_id: int
    tone: dict
    tone_slots: list[dict]
    compiled: chart.Compiled
    cent_offset: float = 0.0
    scroll_speed: float = 1.3  # lower is faster, as DLC Builder sets it
    bass_picked: bool = False  # DLC Builder's "Bass picked"
    japanese: dict = field(default_factory=dict)   # title/artist shown in the game's Japanese
    partition: int = 1
    file_name: str = ""   # lead, lead2 …: the name its files carry (DLC Builder, Toolkit)


# "type" is the RS ArrangementType ordinal (Rocksmith2014.XML ArrangementName
# enum: Lead=0, Combo=1, Rhythm=2, Bass=3 — Combo is RS1-era and unused by
# modern CDLC tooling, so it's not offered here). "priority" mirrors RS's
# ArrangementPriority (Main/Alternative/Bonus): Main is the one Representative
# arrangement per route, Alternative and Bonus are both extra, non-representative
# arrangements on the same route — they differ only in the "bonusArr" manifest
# flag (shown separately in-game), not in any format/gameplay behavior.
ARRANGEMENTS = {
    "lead": {"name": "Lead", "full_name": "Lead", "tag": "lead", "path": "lead",
             "route": 1, "type": 0, "priority": "main", "is_bass": False},
    "alt_lead": {"name": "Lead", "full_name": "AltLead", "tag": "alt_lead", "path": "lead",
                 "route": 1, "type": 0, "priority": "alt", "is_bass": False},
    "bonus_lead": {"name": "Lead", "full_name": "BonusLead", "tag": "bonus_lead", "path": "lead",
                   "route": 1, "type": 0, "priority": "bonus", "is_bass": False},
    "rhythm": {"name": "Rhythm", "full_name": "Rhythm", "tag": "rhythm", "path": "rhythm",
               "route": 2, "type": 2, "priority": "main", "is_bass": False},
    "alt_rhythm": {"name": "Rhythm", "full_name": "AltRhythm", "tag": "alt_rhythm", "path": "rhythm",
                   "route": 2, "type": 2, "priority": "alt", "is_bass": False},
    "bonus_rhythm": {"name": "Rhythm", "full_name": "BonusRhythm", "tag": "bonus_rhythm", "path": "rhythm",
                     "route": 2, "type": 2, "priority": "bonus", "is_bass": False},
    "bass": {"name": "Bass", "full_name": "Bass", "tag": "bass", "path": "bass",
             "route": 4, "type": 3, "priority": "main", "is_bass": True},
    "alt_bass": {"name": "Bass", "full_name": "AltBass", "tag": "alt_bass", "path": "bass",
                 "route": 4, "type": 3, "priority": "alt", "is_bass": True},
    "bonus_bass": {"name": "Bass", "full_name": "BonusBass", "tag": "bonus_bass", "path": "bass",
                   "route": 4, "type": 3, "priority": "bonus", "is_bass": True},
}


def _song_meta(spec: dict) -> tuple[str, str, str, int]:
    meta = spec.get("metadata") or {}
    name = (spec.get("name") or "Untitled").strip()
    title = (meta.get("title") or "").strip()
    artist = (meta.get("artist") or "").strip()
    album = (meta.get("album") or "").strip() or "RS Studio"
    try:
        year = int(meta.get("year") or 0)
    except (TypeError, ValueError):
        year = 0
    if not (1000 <= year <= 9999):
        year = datetime.now().year
    if title:
        return artist or "Unknown Artist", title, album, year
    if " - " in name:
        artist, title = name.split(" - ", 1)
        return artist.strip() or "Unknown Artist", title.strip() or name, album, year
    return artist or "Unknown Artist", name, album, year


def _dlc_key(artist: str, title: str, seed: str | None = None) -> str:
    """The package's internal identifier, derived from the song title.

    Alphanumerics only, and that is load-bearing well beyond tidiness: this key
    is interpolated straight into XML attributes, RDF literals and psarc paths
    across manifest.py with no escaping anywhere. The regex below is what makes
    that safe, so manifest.py asserts the shape rather than trusting it from a
    distance. A user-supplied title reaches here verbatim.
    """
    stem = re.sub(r"[^A-Za-z0-9]", "", title.title())[:14] or "Song"
    if seed:
        # A project's own seed: two projects of one song never share a key.
        return f"MTT{stem}{hashlib.md5(seed.encode()).hexdigest()[:6]}"
    # Projects from before there was a seed keep the key they were exported with.
    suffix = hashlib.md5(f"{artist}-{title}".encode()).hexdigest()[:4]
    return f"MTT{stem}{suffix}"


def package_key(spec: dict) -> str:
    """The DLC key a package is built with: the one the project keeps (fixed at
    its first export, as DLC Builder keeps it in the project), else one made
    from the project's seed, else the old one from artist and title.

    Every id in the package is derived from it, so it must not change once a
    song is in the game: renaming the song keeps its key, ids and progress.
    """
    rs = spec.get("rocksmith") or {}
    stored = rs.get("dlcKey")
    if isinstance(stored, str) and re.fullmatch(r"[A-Za-z0-9]{5,64}", stored):
        return stored
    artist, title, _, _ = _song_meta(spec)
    seed = rs.get("keySeed")
    return _dlc_key(artist, title, seed if isinstance(seed, str) and seed else None)


def _latin_names(spec: dict, artist: str, title: str, album: str) -> dict[str, str]:
    """The Latin spelling the user gave for a name in another script, else the name itself."""
    meta = spec.get("metadata") or {}
    return {field: str(meta.get(f"{field}Latin") or "").strip() or name
            for field, name in (("artist", artist), ("title", title), ("album", album))}


def _package_version(spec: dict) -> int | float:
    """The version the export asked for (1 when it did not)."""
    return version_number((spec.get("rocksmith") or {}).get("version")) or 1


def _package_author(spec: dict) -> str:
    """The charter's name for toolkit.version: one line, at most 100 characters."""
    value = (spec.get("rocksmith") or {}).get("author")
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:100] if isinstance(value, str) else ""


def _cdlc_filename(artist: str, title: str, key: str, version: int | float = 1) -> str:
    """CustomsForge/Toolkit convention: Artist-Name_Song-Title_v1_p.psarc
    (underscores between fields, hyphens for spaces within a field, _p = PC).

    ASCII only, as Rocksmith2014.NET's StringValidator.fileName does it:
    diacritics folded, everything else outside [ 0-9A-Za-z_-] dropped."""
    def clean(s: str) -> str:
        s = unicodedata.normalize("NFD", s)
        s = re.sub(r"[^ 0-9A-Za-z_-]", "", s).strip()
        return re.sub(r"\s+", "-", s)
    # 1.1 is "v1_1" in the file name, as DLC Builder writes it.
    return f"{clean(artist) or 'Unknown'}_{clean(title) or key}_v{str(version).replace('.', '_')}_p.psarc"


def package_filename(spec: dict) -> str:
    """The file name build_cdlc gives the package, known before anything is built.

    Named by the sort values, as DLC Builder names a release ("Beatles_...").
    """
    artist, title, album, _ = _song_meta(spec)
    latin = _latin_names(spec, artist, title, album)
    return _cdlc_filename(manifest.sort_name(latin["artist"], "artist", ""),
                          manifest.sort_name(latin["title"], "title", ""), package_key(spec), _package_version(spec))


LOW_BASS_CENTS = -1200.0   # DLC Builder's low tuning fix: a 220 Hz reference


def _tuning_offsets(tuning_hi_lo: list[int], warnings: list[str]) -> tuple[list[int], bool, float]:
    """Editor tuning (hi->lo midi) -> (RS int16[6] offsets from standard, is bass, cent offset).

    A lane may sit whole octaves off, so offsets fold into -11..+4: tunings go
    far down (A standard is -7) and hardly ever more than a few steps up.

    Rocksmith does not detect bass notes below about -4 at the normal 440 Hz
    reference. DLC Builder's "low tuning fix" halves the reference and raises
    every string an octave, which sounds the same; it is applied here
    automatically instead of being reported as I41.
    """
    n = len(tuning_hi_lo)
    if n == 6:
        ref, is_bass = _STANDARD_GUITAR, False
    elif n == 4:
        ref, is_bass = _STANDARD_BASS, True
    else:
        raise ExportError("string-count", f"Use 4 strings for bass, 6 for guitar. This layer has {n}.")
    low_high = list(reversed([int(p) for p in tuning_hi_lo]))
    offsets = []
    for midi, std in zip(low_high, ref):
        off = midi - std
        reduced = ((off + 11) % 12) - 11
        if reduced != off:
            warnings.append(warning("tuning-octave", offset=off, reduced=reduced))
        offsets.append(reduced)
    cents = 0.0
    if is_bass and any(off < -4 for off in offsets):
        offsets = [off + 12 for off in offsets]
        cents = LOW_BASS_CENTS
        warnings.append(warning("bass-reference"))
    # A bass has no 5th and 6th string, but the game names a tuning by all six
    # offsets: they take the 4th string's, as DLC Builder sets them (Eb Standard
    # is six -1s, not -1,-1,-1,-1,0,0).
    return offsets + offsets[-1:] * (6 - len(offsets)), is_bass, cents


def _concert_pitch(spec: dict) -> tuple[float, float]:
    """(reference, shift) in cents from A440, each clamped to a quarter tone.

    The recording sits `reference` off A440 and the export moves it by `shift`,
    so Rocksmith hears it at reference + shift (its CentOffset).
    """
    raw = spec.get("tuning") if isinstance(spec.get("tuning"), dict) else {}

    def cents(key: str) -> float:
        try:
            value = float(raw.get(key) or 0.0)
        except (TypeError, ValueError):
            return 0.0
        return max(-50.0, min(50.0, value)) if math.isfinite(value) else 0.0

    return cents("reference"), cents("shift")


MAX_LEAD_IN = 30.0
MIN_LEAD_IN = 10.0
MIN_TAIL = 2.0


def _lead_in_seconds(spec: dict) -> float:
    """The leading silence the export asked for, in seconds (0 when it did not)."""
    try:
        value = float((spec.get("rocksmith") or {}).get("leadingSilence") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return min(MAX_LEAD_IN, max(0.0, value))


def _with_lead_in(spec: dict, lead: float) -> dict:
    """A copy of the spec with everything timed moved `lead` seconds later.

    The audio gets the same amount of silence in front (_prepare_audio), so the
    chart and the song stay in step: Rocksmith starts the track the moment the
    song loads, and a first note in the first second leaves no time to see it
    coming.

    Two things do not simply move. A tone marker at the very start names the
    arrangement's base tone, not a switch, so it stays at 0. And the beat grid is
    extended BACKWARDS into the silence by the measures _lead_measures asks for
    (COUNT, then the count-in ticks), so every downbeat is still where the music
    puts it. Silence before those measures has no beats.
    """
    if lead <= 0:
        return spec
    measures = {key: _lead_measures(grid, notes, marks) for key, grid, notes, marks in _lead_groups(spec)}
    out = copy.deepcopy(spec)
    if isinstance(out.get("songEnd"), (int, float)):
        out["songEnd"] += lead

    def moved(item):
        if isinstance(item, dict):
            for name in ("t", "seconds"):
                if isinstance(item.get(name), (int, float)):
                    item[name] += lead
            return item
        return item + lead if isinstance(item, (int, float)) else item

    for index, track in enumerate(out.get("tracks") or []):
        for note in track.get("notes") or []:
            for name in ("start", "end"):
                if isinstance(note.get(name), (int, float)):
                    note[name] += lead
        for marker in track.get("toneMarkers") or []:
            at = marker.get("t", marker.get("seconds")) if isinstance(marker, dict) else None
            if isinstance(at, (int, float)) and at > 1e-6:
                moved(marker)
        for name in ("phraseBoundaries", "practiceBoundaries", "crowdEvents"):
            if track.get(name):
                track[name] = [moved(item) for item in track[name]]
        # A layer on its own timing carries its own grid and sections.
        for section in track.get("sections") or []:
            moved(section)
        _grid_lead_in(track.get("grid"), lead, moved, measures.get(index, 2))
    for section in out.get("sections") or []:
        moved(section)
    _grid_lead_in(out.get("grid"), lead, moved, measures.get(None, 2))
    return out


def _grid_lead_in(grid, lead: float, moved, measures: int) -> None:
    if not isinstance(grid, dict):
        return
    for marker in grid.get("tempoMap") or []:
        moved(marker)
    placed = _lead_grid(grid, lead, measures)
    if placed is not None:
        # Where the song's own grid starts, behind the silence: the count-in
        # measure ends there (chart._count_in).
        grid["songStart"] = max(0.0, float(grid.get("offset") or 0.0)) + lead
        grid["offset"] = placed[0]


def _grid_measure(grid: dict) -> tuple[float, float] | None:
    """(first beat, measure length) of a grid, the measure at its first tempo."""
    try:
        bpm = float(grid.get("bpm") or 120.0) or 120.0
        return max(0.0, float(grid.get("offset") or 0.0)), 60.0 / bpm * max(1, int(grid.get("tsNum") or 4))
    except (TypeError, ValueError):
        return None


def _lead_grid(grid: dict, lead: float, measures: int = 2) -> tuple[float, float] | None:
    """(first beat, measure length) of a grid behind `lead` seconds of silence:
    `measures` measures before the song's first beat, as many as fit."""
    placed = _grid_measure(grid)
    if placed is None or lead <= 0:
        return placed
    start, measure = placed
    start += lead
    return start - min(measures, int(start / measure + 1e-9)) * measure, measure


def _lead_measures(grid: dict, notes, sections) -> int:
    """Measures the silence holds before the song's first beat: two empty ones,
    COUNT and then the count-in ticks, and one more for each that a note or a
    section reaches back before them (a pickup). A section snaps to the nearest
    downbeat, so within half a measure of one it starts a phrase there."""
    placed = _grid_measure(grid)
    if placed is None:
        return 2
    start, measure = placed
    note, section = min(notes, default=math.inf), min(sections, default=math.inf)
    n = 2
    while n < 64 and (note < start - (n - 2) * measure - 1e-6
                      or section < start - (n - 2) * measure - measure / 2 - 1e-6):
        n += 1
    return n


def _lead_groups(spec: dict, track_indexes=None) -> list:
    """Per grid the exported lanes follow: (key, grid, note starts, section times).
    The key is the lane's index for a lane on its own timing, None for the song's.
    Without indexes, the lanes the export asks for (all when it names none)."""
    tracks = spec.get("tracks") or []
    if track_indexes is None:
        asked = [item.get("track") for item in (spec.get("rocksmith") or {}).get("arrangements") or []]
        track_indexes = [i for i in asked if isinstance(i, int) and 0 <= i < len(tracks)] or range(len(tracks))
    groups = {}
    for index in track_indexes:
        track = tracks[index]
        notes = [n["start"] for n in track.get("notes") or []
                 if isinstance(n.get("start"), (int, float)) and not n.get("gripOnly")]   # held, not played
        if not notes:
            continue
        sections = (track["sections"] if "sections" in track else spec.get("sections")) or []
        marks = [s["t"] for s in sections if isinstance(s, dict) and isinstance(s.get("t"), (int, float)) and s["t"] >= 0]
        key = index if isinstance(track.get("grid"), dict) else None
        _, grid, have_notes, have_marks = groups.get(key, (key, track.get("grid") or spec.get("grid") or {}, [], []))
        groups[key] = (key, grid, have_notes + notes, have_marks + marks)
    return list(groups.values())


def _package_lead_in(spec: dict, track_indexes) -> float:
    """The silence the package starts with: ten seconds, or more.

    Never shorter than ten seconds (the Ignition 2025 minimum), and never
    shorter than the measures _lead_measures puts before the song's first beat
    (two empty ones at the first tempo: COUNT, DLC Builder's I25, and the
    count-in ticks). A project that asks for more keeps it.
    """
    lead = max(MIN_LEAD_IN, _lead_in_seconds(spec))
    for _, grid, notes, marks in _lead_groups(spec, track_indexes):
        placed = _grid_measure(grid)
        if placed is not None:
            start, measure = placed
            lead = max(lead, _lead_measures(grid, notes, marks) * measure - start)
    return lead


def _section_end(sections) -> float | None:
    """The End section's time, as chart._beats_phrases_sections reads it."""
    ends = []
    for raw in sections or []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("sectionType") or raw.get("rocksmithType") or raw.get("text") or "").strip().lower()
        value = chart._f(raw.get("t"), -1.0)
        if kind != "end" or value < 0 or not math.isfinite(value):
            continue
        ends.append(value)
    return min(ends) if ends else None


def _last_note_end(track: dict) -> float:
    """The end of the last played note, for a live check with no audio length yet."""
    ends = []
    for note in track.get("notes") or []:
        if not isinstance(note, dict) or note.get("gripOnly"):
            continue
        value = note.get("end")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            value = note.get("start")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        value = float(value)
        if math.isfinite(value):
            ends.append(value)
    return max(ends, default=0.0)


def _song_end_boundary(spec: dict, tracks: list[dict], track_indexes, audio_end: float) -> float:
    """The last moment a note may start, in the audio's own time.

    An End section wins, as it does in the chart; a spec songEnd stands in when
    a lane has none. Without either, the original song end is the boundary. The
    audio is the hard limit: an End or songEnd past it cannot place notes there.
    The package's tail follows the latest of its arrangements.
    """
    raw_end = spec.get("songEnd")
    song_end = None
    if (not isinstance(raw_end, bool) and isinstance(raw_end, (int, float))
            and math.isfinite(raw_end) and raw_end > 0):
        song_end = float(raw_end)
    ends = []
    for index in track_indexes:
        if not isinstance(index, int) or not 0 <= index < len(tracks):
            continue
        track = tracks[index]
        sections = track["sections"] if "sections" in track else spec.get("sections")
        end = _section_end(sections)
        if end is None:
            end = song_end if song_end is not None else (
                audio_end if audio_end > 0 else _last_note_end(track))
        if audio_end > 0:
            end = min(end, audio_end)
        ends.append(end)
    if not ends:
        end = song_end if song_end is not None else (
            audio_end if audio_end > 0 else 0.0)
        return min(end, audio_end) if audio_end > 0 else end
    return max(ends)


def _song_length_with_tail(length: float, reference: float) -> float:
    """At least two seconds after the reference, keeping audio that runs longer."""
    return max(length, reference + MIN_TAIL)


def read_audio(audio_path: Path) -> tuple[np.ndarray, int]:
    """(frames x channels float array, sample rate)."""
    try:
        return sf.read(str(audio_path), always_2d=True)
    except Exception:
        import librosa
        y, sr = librosa.load(str(audio_path), sr=None, mono=False)
        return np.atleast_2d(y).T, sr


def _audio_length(audio_path: Path) -> float:
    """The source audio's length, before the lead-in and the tail."""
    try:
        length = float(sf.info(str(audio_path)).duration)
        if length > 0:
            return length
    except Exception:
        pass
    data, sr = read_audio(audio_path)
    return len(data) / sr


# Loudness the way DLC Builder measures it (Rocksmith2014.Audio/Volume, MIT):
# ITU BS.1770 integrated loudness, and a bank volume that brings it to -16 LUFS.
# The K-weighting biquads are given at 48 kHz and re-derived for other rates.
_K_SHELF = (1.53512485958697, -2.69169618940638, 1.19839281085285, -1.69065929318241, 0.73248077421585)
_K_HIGHPASS = (1.0, -2.0, 1.0, -1.99004745483398, 0.99007225036621)
LOUDNESS_REFERENCE = -16.0
MIN_PREVIEW, MAX_PREVIEW = 5.0, 30.0


def _biquad_at(coeffs: tuple, sr: float) -> tuple[list, list]:
    b0, b1, b2, a1, a2 = coeffs
    if sr != 48000:
        k_over_q = (2 - 2 * a2) / (a2 - a1 + 1)
        k = np.sqrt((a1 + a2 + 1) / (a2 - a1 + 1))
        q = k / k_over_q
        vb = (b0 - b2) / (1 - a2)
        vh = (b0 - b1 + b2) / (a2 - a1 + 1)
        vl = (b0 + b1 + b2) / (a1 + a2 + 1)
        k = np.tan(np.arctan(k) * 48000 / sr)
        c = 1 / (1 + k / q + k * k)
        b0, b1, b2 = (vh + vb * k / q + vl * k * k) * c, 2 * (vl * k * k - vh) * c, (vh - vb * k / q + vl * k * k) * c
        a1, a2 = 2 * (k * k - 1) * c, (1 - k / q + k * k) * c
    return [b0, b1, b2], [1.0, a1, a2]


def integrated_loudness(data: np.ndarray, sr: int) -> float:
    """BS.1770 integrated loudness in LUFS: 400 ms blocks every 100 ms, gated at
    -70 LUFS and then 10 LU below the level of what is left. -inf for silence."""
    from scipy.signal import lfilter
    x = np.asarray(data, dtype=np.float64)
    for coeffs in (_K_SHELF, _K_HIGHPASS):
        x = lfilter(*_biquad_at(coeffs, sr), x, axis=0)
    step, block = int(round(0.1 * sr)), int(round(0.4 * sr))
    if len(x) < block:
        return float("-inf")
    weights = np.array([1.41 if ch in (3, 4) else 1.0 for ch in range(x.shape[1])])
    sums = np.vstack([np.zeros(x.shape[1]), np.cumsum(x * x, axis=0)])
    starts = np.arange(0, len(x) - block + 1, step)
    power = ((sums[starts + block] - sums[starts]) / block) @ weights
    with np.errstate(divide="ignore"):
        loud = -0.691 + 10 * np.log10(power)
    kept = power[loud > -70]
    if not kept.size:
        return float("-inf")
    kept = kept[-0.691 + 10 * np.log10(kept) > -0.691 + 10 * np.log10(kept.mean()) - 10]
    return float(-0.691 + 10 * np.log10(kept.mean()))


def auto_volume(data: np.ndarray, sr: int) -> float:
    """The bank volume (dB) DLC Builder would pick: -16 LUFS minus the loudness,
    to one decimal; 0 for silence."""
    loud = integrated_loudness(data, sr)
    if not np.isfinite(loud):
        return 0.0
    v = LOUDNESS_REFERENCE - loud
    return float(np.sign(v) * np.floor(abs(v) * 10 + 0.5) / 10)


def preview_window(spec: dict, length: float, first_note: float) -> tuple[float, float]:
    """The preview clip's (start, end) in the audio's own time.

    The export dialog sends a start and a length; without them, 28 s from just
    before the first note. A clip is 5 to 30 s and stays inside the song.
    """
    raw = (spec.get("rocksmith") or {}).get("preview") or {}
    try:
        start = float(raw["start"])
        clip = float(raw.get("length", PREVIEW_SECONDS))
    except (KeyError, TypeError, ValueError):
        start, clip = first_note - 1.0, PREVIEW_SECONDS
    clip = min(MAX_PREVIEW, max(MIN_PREVIEW, clip))
    start = min(max(0.0, start), max(0.0, length - clip))
    return start, min(length, start + clip)


def preview_clip(data: np.ndarray, sr: int, start: float, end: float) -> np.ndarray:
    """The preview audio with DLC Builder's 2.5 s fade-in and 3 s fade-out."""
    seg = data[int(start * sr):int(end * sr)].astype(np.float64)
    fade_in, fade_out = int(2.5 * sr), int(3.0 * sr)
    if len(seg) < fade_in + fade_out:
        fade_in = fade_out = len(seg) // 2
    seg[:fade_in] *= np.linspace(0, 1, fade_in)[:, None]
    seg[len(seg) - fade_out:] *= np.linspace(1, 0, fade_out)[:, None]
    return seg


MAX_AUDIO_OFFSET = 3600.0   # matches server.py's per-layer cap


def _audio_offset(spec: dict) -> float:
    """Where the song's audio sits in the song, in seconds (web/audio-offset.js):
    earlier (< 0) is cut from its start, later (> 0) gets silence in front, so the
    audio's own time is the song's."""
    try:
        offset = float(spec.get("audioOffset") or 0)
    except (TypeError, ValueError):
        return 0.0
    if not np.isfinite(offset):
        return 0.0
    return max(-MAX_AUDIO_OFFSET, min(MAX_AUDIO_OFFSET, offset))


def _placed(data: np.ndarray, sr: int, offset: float) -> np.ndarray:
    """The audio moved by `offset` seconds (_audio_offset)."""
    if offset < 0:
        cut = int(round(-offset * sr))
        if cut >= len(data):
            raise ValueError("Audio offset cuts past the end of the recording")
        return data[cut:]
    if offset > 0:
        return np.concatenate([np.zeros((int(round(offset * sr)), data.shape[1]), dtype=data.dtype), data])
    return data


def _prepare_audio(audio_path: Path, first_note: float, workdir: Path,
                   warnings: list[str], lead: float = 0.0,
                   spec: dict | None = None,
                   tail_from: float | None = None) -> tuple[Path, Path, float, float, float]:
    """Returns (main wav, preview wav, song length, song volume dB, preview volume dB).

    `first_note` and `tail_from` are in the audio's own time; `lead` seconds of
    silence go in front of the main track only, and the returned length includes
    them. With `tail_from`, the main track also gets silence up to two seconds
    after that point, unless the audio already runs longer. The preview is cut
    from the original audio, without either silence.
    """
    spec = spec or {}
    _, shift = _concert_pitch(spec)
    if shift:
        from ..audio_channels import pitch_shift
        shifted = workdir / "shifted.wav"
        pitch_shift(audio_path, shifted, shift, ["-c:a", "pcm_s16le"])
        audio_path = shifted
    data, sr = read_audio(audio_path)
    data = _placed(data, sr, _audio_offset(spec))
    length = len(data) / sr
    tail = 0.0 if tail_from is None else max(0.0, tail_from + MIN_TAIL - length)

    main = workdir / "main.wav"
    pieces = []
    if lead > 0:
        pieces.append(np.zeros((int(round(lead * sr)), data.shape[1]), dtype=data.dtype))
    pieces.append(data)
    if tail > 0:
        pieces.append(np.zeros((int(round(tail * sr)), data.shape[1]), dtype=data.dtype))
    padded = np.concatenate(pieces) if len(pieces) > 1 else data
    sf.write(str(main), padded, sr, subtype="PCM_16")

    seg = preview_clip(data, sr, *preview_window(spec, length, first_note))
    preview = workdir / "preview.wav"
    sf.write(str(preview), seg, sr, subtype="PCM_16")

    # Each leveled on its own, as DLC Builder does: the clip is often louder than the song.
    return main, preview, len(padded) / sr, auto_volume(data, sr), auto_volume(seg, sr)


def _arrangement_specs(spec: dict, tracks: list[dict], warnings: list[str]) -> list[dict]:
    requested = ((spec.get("rocksmith") or {}).get("arrangements") or [])
    if not requested:
        idx = int(spec.get("track") or 0) % len(tracks)
        track = tracks[idx]
        try:
            # The warnings this would emit are about the *chosen* tuning, and
            # here we only want to know guitar vs bass; the real call below runs
            # on the same tuning and collects them.
            _, is_bass, _ = _tuning_offsets(track.get("tuning") or [], [])
        except ValueError:
            is_bass = False
        if len(tracks) > 1:
            warnings.append(warning("multiple-lanes", name=track.get('name') or 'layer 1'))
        return [{"track": idx, "kind": "bass" if is_bass else "lead"}]
    out = []
    used_tags = set()
    for item in requested:
        idx = int(item.get("track") or 0)
        if idx < 0 or idx >= len(tracks):
            raise ValueError("The arrangement uses a layer that does not exist.")
        kind = item.get("kind") or "lead"
        arr = ARRANGEMENTS.get(kind)
        if arr is None:
            raise ValueError(f"Unknown Rocksmith arrangement type: {kind}")
        if arr["tag"] in used_tags:
            raise ValueError("Use each arrangement type only once.")
        used_tags.add(arr["tag"])
        out.append({"track": idx, "kind": kind, "tuning": item.get("tuning"), "capo": item.get("capo"),
                    "scrollSpeed": item.get("scrollSpeed"), "bassPicked": item.get("bassPicked") is True})
    if not out:
        raise ValueError("No Rocksmith arrangements selected")
    return out



def _scroll_speed(value) -> float:
    """DLC Builder's range: 0.5 (fastest) to 5.0, in tenths; 1.3 when unset."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 1.3
    return round(min(5.0, max(0.5, v)), 1) if math.isfinite(v) else 1.3


_TONE_PRESETS = {"lead", "clean", "crunch", "bass"}


def _arrangement_tones(track: dict, is_bass: bool, key: str, tag: str,
                       song_length: float, warnings: list[str]) -> tuple[dict, list[dict], list[tuple[float, int]]]:
    """Resolve one lane's authored switches to a base tone, slots, and SNG events."""
    # What a lane plays through when nothing says otherwise. The editor writes the
    # same choice as a marker at the start of every lane (web/tone-marker-core.js),
    # so this only decides for a spec that arrives without one.
    default = "clean" if is_bass else "crunch"
    markers = []
    custom = {}
    for index, raw in enumerate(track.get("toneMarkers") or []):
        try:
            time = float(raw.get("t", raw.get("seconds")))
        except (AttributeError, TypeError, ValueError):
            continue
        tone = str(raw.get("tone", raw.get("preset", ""))).strip()
        official = re.fullmatch(r"official:([A-Za-z0-9_-]{1,80})", tone)   # an official tone is named by its key
        tone = f"official_{official[1]}" if official else tone.lower()
        if official or re.fullmatch(r"sound_[a-z0-9_-]{1,80}", tone):
            # Distinct project snapshots of one library preset stay distinct.
            definition = custom_tone(raw.get("toneData"), "Custom")
            digest = hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()[:16]
            tone = f"{tone}_{digest}"
            custom[tone] = definition
        target = f"marker:{raw['id']}" if isinstance(raw, dict) and raw.get("id") else None
        if tone not in _TONE_PRESETS and tone not in custom:
            warnings.append(warning("tone-unknown", preset=tone or '?', at=time, target=target))
            continue
        if not 0 <= time <= song_length:
            warnings.append(warning("tone-outside-song", time=time, at=time, target=target))
            continue
        markers.append((time, index, tone))
    markers.sort()
    # The UI disallows same-time markers. Keep the last one when importing a
    # hand-edited project, matching the intuitive "latest change wins" rule.
    collapsed = []
    for time, _, tone in markers:
        if collapsed and abs(time - collapsed[-1][0]) < 1e-6:
            collapsed[-1] = (time, tone)
        else:
            collapsed.append((time, tone))

    base_name = default
    remaining = []
    for time, tone in collapsed:
        if time <= 1e-6:
            base_name = tone
        else:
            remaining.append((time, tone))

    # Tone A is the base tone (id 0), as EOF writes it and the Toolkit requires
    # ("ToneA (ID 0) is expected to be same as ToneBase"); the others follow in
    # the order they first come. Without a switch there are no slots at all.
    used_slots = []
    current = base_name
    for _, tone in remaining:
        if tone != current:
            for name in (base_name, tone):
                if name not in used_slots:
                    used_slots.append(name)
        current = tone
    if len(used_slots) > 4:  # RS2014 hard limit: Tone_A..D, the base tone among them.
        raise ExportError("tone-limit", "Use 4 tones or fewer per arrangement.")

    def load(name: str) -> dict:
        if name in custom:
            return {**copy.deepcopy(custom[name]), "Key": f"{key}_{tag}_{name}_tone"}
        return manifest.load_internal_tone(name, f"{key}_{tag}_{name}_tone")

    base = load(base_name)
    slots = [load(name) for name in used_slots]
    slot_ids = {name: index for index, name in enumerate(used_slots)}
    events = []
    current = base_name
    for time, tone in remaining:
        if tone == current:
            continue
        events.append((time, slot_ids[tone]))
        current = tone
    return base, slots, events


@dataclass
class _Built:
    """One arrangement as it ships: its SNG plus what the manifest needs beside it."""
    compiled: chart.Compiled
    is_bass: bool
    cent_offset: float
    base_tone: dict
    tone_slots: list[dict]

    def issues(self) -> list[checker.Issue]:
        found = checker.check(self.compiled.sng, is_bass=self.is_bass, cent_offset=self.cent_offset)
        # Found on a grace note, a slide-in's lead or a piece of a late effect: said at the editor's note.
        found = [replace(i, time=self.compiled.editor_time(i.time)) for i in found]
        found += [checker.fixed(code, t) for code, t in self.compiled.fixes]
        return sorted(found, key=lambda issue: (issue.time is not None, issue.time or 0.0))


def _template_midi(templates: list, offsets: list[int], capo: int, is_bass: bool) -> None:
    """Chord template pitches from the RS tuning, as Rocksmith2014.NET's Midi.toMidiNote.

    Not the editor's pitches: after an octave fold or the low bass fix the
    template has to agree with the tuning the manifest reports.
    """
    for template in templates:
        template.notes = [
            -1 if fret == -1 else
            _STANDARD_GUITAR[s] + offsets[s] + (capo if capo > 0 and fret == 0 else fret) - (12 if is_bass else 0)
            for s, fret in enumerate(template.frets)]


_PRIORITY_ORDER = {"main": 0, "alt": 1, "bonus": 2}


def _partition(kinds: list[str], kind: str) -> int:
    """Which arrangement of its name this one is: 1 for the first Lead, 2 for the
    second … (DLC Builder's Partitioner, over arrangements sorted Main, Alt, Bonus)."""
    arr = ARRANGEMENTS[kind]
    return 1 + sum(1 for other in kinds
                   if ARRANGEMENTS[other]["name"] == arr["name"]
                   and _PRIORITY_ORDER[ARRANGEMENTS[other]["priority"]] < _PRIORITY_ORDER[arr["priority"]])


def _fewer_levels(arr: dict, song, phrase_levels: dict) -> list[str]:
    """Phrases with fewer difficulty levels than at the last export.

    DLC Builder (PhraseLevelComparer) offers new ids then, which resets the
    arrangement's progress in the game; it stores the levels by phrase name. Here
    the ids stay and the export says which phrases lost levels.
    """
    levels = {p.name: p.max_difficulty for p in song.phrases}
    before = phrase_levels.get(arr["tag"]) or {}
    fewer = [f"{name} ({levels[name] + 1}, was {before[name] + 1})" for name in levels
             if isinstance(before.get(name), int) and before[name] > levels[name]]
    phrase_levels[arr["tag"]] = levels
    if not fewer:
        return []
    return [warning("difficulty-reduced", arrangement=arr['full_name'], phrases=', '.join(fewer))]


def to_mac(package: bytes) -> bytes:
    """The Mac package of a finished PC one, as DLC Builder builds for Mac
    (Platform.fs, GraphItem.fs): SNGs under the Mac key in bin/macos, audio in
    audio/mac, macos instead of dx9 in the graph and an extra macos tag on each
    SNG. Soundbanks and audio are the same files."""
    entries = []
    for path, data in psarc.read_psarc(package).items():
        if path.startswith("songs/bin/generic/"):
            path, data = path.replace("/generic/", "/macos/", 1), sng.pack(sng.unpack(data), mac=True)
        elif path.startswith("audio/windows/"):
            path = path.replace("audio/windows/", "audio/mac/", 1)
        elif path.endswith("_aggregategraph.nt"):
            text = data.decode("utf-8")
            text = re.sub(r'^(<urn:uuid:[^>]+> <http://emergent\.net/aweb/1\.0/tag>) "musicgame-song"\.$',
                          r'\g<0>\n\1 "macos".', text, flags=re.M)
            data = (text.replace("/songs/bin/generic", "/songs/bin/macos")
                    .replace("/audio/windows", "/audio/mac").replace('"dx9"', '"macos"').encode("utf-8"))
        entries.append((path, data))
    return psarc.build_psarc(entries)


def mac_filename(name: str) -> str:
    """…_p.psarc becomes …_m.psarc, as DLC Builder names a Mac release."""
    return name[:-len("_p.psarc")] + "_m.psarc"


def _blocking(spec: dict, issues: list, track: int | None = None, lead: float = 0) -> list:
    """The issues that stop the export, as DLC Builder's release build stops: every
    checker issue (I01 …) whose code the project has not ignored, unless the check
    is turned off. The export's own notes about what it changed do not stop it."""
    rs = spec.get("rocksmith") or {}
    if rs.get("validate") is False:
        return []
    ignored = set(rs.get("ignoredIssues") or [])
    # Kinds ignored in this arrangement only (the export window ignores per layer).
    ignored |= {entry.get("id") for entry in rs.get("ignoredTrackIssues") or []
                if isinstance(entry, dict) and entry.get("track") == track and isinstance(entry.get("id"), str)}
    occurrences = Counter((entry.get("id"), entry.get("time"))
                          for entry in rs.get("ignoredOccurrences", [])
                          if isinstance(entry, dict) and entry.get("track") == track
                          and isinstance(entry.get("id"), str)
                          and (entry.get("time") is None or isinstance(entry.get("time"), (int, float))))
    remaining = []
    for issue in issues:
        if issue.id not in checker.ISSUES or issue.id in ignored:
            continue
        key = (issue.id, issue.in_editor(lead).time)
        if occurrences[key]:
            occurrences[key] -= 1
        else:
            remaining.append(issue)
    return remaining


def _compile_arrangement(spec: dict, base_track: dict, req: dict, song_length: float,
                         key: str, warnings: list[str]) -> _Built:
    """One requested arrangement as the SNG it ships as, with difficulty levels.

    The levels are always generated; an old request cannot turn them off any
    more.
    """
    track = dict(base_track)
    if req.get("tuning"):
        track["tuning"] = req["tuning"]
    if req.get("capo") is not None:
        track["capo"] = int(req["capo"])
    offsets, is_bass, cents = _tuning_offsets(track.get("tuning") or [], warnings)
    cents += sum(_concert_pitch(spec))
    arr = ARRANGEMENTS[req["kind"]]
    if arr["is_bass"] != is_bass:
        need = "4-string bass" if arr["is_bass"] else "6-string guitar"
        raise ExportError("arrangement-tuning", f"{arr['full_name']} needs a {need} tuning. Change the arrangement type or the layer tuning.")

    compiled = chart.compile_track(
        track, track.get("grid") or spec.get("grid") or {}, song_length,
        section_markers=(track["sections"] if "sections" in track else spec.get("sections")) or [],
        phrase_boundaries=(
            track.get("phraseBoundaries")
            or track.get("practiceBoundaries")
            or []),
        song_end=_song_end(spec, song_length),
        dynamic_difficulty=True)   # every package ships levels; there is no switch
    warnings.extend(compiled.warnings)
    for song in compiled.sngs:
        song.metadata.tuning = tuple(offsets)
    # EOF: a power chord with the low string dropped to D and the rest standard.
    compiled.arr_props["dropDPower"] = compiled.arr_props["powerChords"] and offsets == [-2, 0, 0, 0, 0, 0]
    _template_midi(compiled.sng.chords, offsets, max(0, int(track.get("capo") or 0)), is_bass)
    base_tone, tone_slots, tone_events = _arrangement_tones(
        track, is_bass, key, arr["tag"], song_length, warnings)
    tone_events = _tones_off_notes(tone_events, compiled.sngs)
    for song in compiled.sngs:
        song.tones = tone_events
    return _Built(compiled, is_bass, cents, base_tone, tone_slots)


TONE_LEAD = 0.010   # s: how far a switch on a note moves ahead of it


def _tones_off_notes(events: list[tuple[float, int]], sngs: list) -> list[tuple[float, int]]:
    """A tone switch on a note's onset (I15) moved just ahead of it.

    The editor snaps a switch to the grid, which is where the notes are, so the
    switch the player put at the start of a passage lands on its first note.
    Rocksmith wants the tone active before the note starts; 10 ms is too little
    to hear and keeps clear of any other onset, in every difficulty level.
    """
    onsets = {checker._ms(n.time) for song in sngs for level in song.levels for n in level.notes}
    out = []
    for time, tone in events:
        t = time
        if checker._ms(t) in onsets:
            t = time - TONE_LEAD
            while t > 0 and checker._ms(t) in onsets:
                t -= 0.001
        out.append((max(0.0, t), tone))
    return out


def check_spec(spec: dict) -> list[dict]:
    """What the export would warn about, per requested arrangement, without building it.

    For the editor's live check: the same compile and the same checker as
    build_cdlc, with every time moved back to the editor's own (before the lead-in).
    One arrangement failing to compile is reported against that arrangement and
    does not stop the others. `spec["duration"]` stands in for the audio length.
    """
    try:
        length = max(0.0, float(spec.get("duration") or 0.0))
    except (TypeError, ValueError):
        length = 0.0
    count = len(spec.get("tracks") or [])
    track_indexes = sorted({
        item.get("track") for item in (spec.get("rocksmith") or {}).get("arrangements") or []
        if isinstance(item.get("track"), int) and 0 <= item["track"] < count})
    lead = _package_lead_in(spec, track_indexes)
    boundary = _song_end_boundary(spec, spec.get("tracks") or [], track_indexes, length)
    length = _song_length_with_tail(length, boundary)
    # The tail may lengthen the audio, but not the range notes may start in.
    spec = {**spec, "songEnd": boundary}
    spec = _with_lead_in(spec, lead)
    tracks = spec.get("tracks") or []
    key = package_key(spec)
    out = []
    for item in (spec.get("rocksmith") or {}).get("arrangements") or []:
        index = item.get("track")
        arr = ARRANGEMENTS.get(item.get("kind") or "lead")
        if not isinstance(index, int) or not 0 <= index < len(tracks) or arr is None:
            continue
        # leadIn: the silence the package will start with, which the editor can show.
        found = {"track": index, "arrangement": arr["full_name"], "issues": [], "warnings": [], "error": None,
                 "leadIn": lead}
        out.append(found)
        warnings: list[str] = []
        try:
            built = _compile_arrangement(
                spec, tracks[index], {**item, "kind": item.get("kind") or "lead"},
                length + lead, key, warnings)
        except ValueError as exc:
            found["error"] = str(exc)
            found["errorId"] = getattr(exc, "id", "export.compile-failed")
            continue
        found["warnings"] = list(dict.fromkeys(warnings))
        # Equal display text can describe different markers; keep each occurrence.
        seen_warnings = set()
        found["warningIssues"] = []
        for message in warnings:
            identity = (message.id, str(message), message.time, message.target)
            if identity not in seen_warnings:
                seen_warnings.add(identity)
                found["warningIssues"].append(message.as_issue(lead))
        # The COUNT phrase and the events, in editor time, for the editor to show.
        song = built.compiled.sng
        # [time, string (0 = lowest), sustain] as exported, 0 = no tail: the editor's debug view.
        found["tails"] = [[round(n.time - lead, 4), s, round(n.sustain, 4)]
                          for n in song.levels[0].notes
                          for s in ([n.string] if n.chord_id == -1 else
                                    [s for s, fret in enumerate(song.chords[n.chord_id].frets) if fret != -1])]
        found["count"] = next((pi.start_time - lead for pi in song.phrase_iterations
                               if song.phrases[pi.phrase_id].name == "COUNT"), None)
        # auto: a crowd event the export added (chart._crowd_events), not one of the layer's own.
        own = [(e["t"], e.get("code")) for e in tracks[index].get("crowdEvents") or []
               if isinstance(e, dict) and isinstance(e.get("t"), (int, float))]
        found["events"] = [{"t": t - lead, "code": code,
                            **({"auto": True} if code in chart.CROWD_EVENTS and not any(
                                c == code and abs(t - o) < 1e-3 for o, c in own) else {})}
                           for t, code in song.events]
        issues = [issue.in_editor(lead) for issue in built.issues()]
        found["issues"] = [{"id": i.id, "code": i.code, "time": i.time, "title": i.title, "help": i.help,
                            "important": i.important, "tone": i.tone} for i in issues]
    return out


def build_cdlc(spec: dict, audio_path: Path | None, *, wwise_console: str | None = None,
               _wems: tuple[bytes, bytes] | None = None,
               _song_length: float | None = None,
               cover_art_path: Path | None = None,
               phrase_levels: dict | None = None,
               project_files: dict | None = None) -> tuple[bytes, list[str], str]:
    """Build the psarc. Returns (bytes, warnings, download filename).

    _wems/_song_length bypass the WEM conversion + audio steps for the self-check.
    phrase_levels: the levels each phrase had at the last export, per arrangement;
    compared (_fewer_levels) and updated in place.
    project_files: filled with DLC Builder's project folder for the package
    (arrangement XML, .rs2dlc …, see project_files.py), by file name.
    """
    warnings: list[str] = []
    version = _package_version(spec)
    source_tracks = spec.get("tracks") or []      # still in the audio's own time
    if not source_tracks:
        raise ValueError("No layers with notes to export")
    arr_requests = _arrangement_specs(spec, source_tracks, warnings)
    track_indexes = [req["track"] for req in arr_requests]
    lead = _package_lead_in(spec, track_indexes)
    source_length = (_song_length or 60.0) if _wems is not None else max(0.0, _audio_length(Path(audio_path)) + _audio_offset(spec))
    tail_from = _song_end_boundary(spec, source_tracks, track_indexes, source_length)
    # The tail may lengthen the audio, but not the range notes may start in.
    spec = {**spec, "songEnd": tail_from}
    spec = _with_lead_in(spec, lead)
    tracks = spec.get("tracks") or []
    artist, title, album, year = _song_meta(spec)
    key = package_key(spec)
    latin = _latin_names(spec, artist, title, album)
    # What the game shows: a name whose characters its fonts lack goes out as its
    # Latin spelling (the key stays made from the name itself).
    shown = {field: font.shown(name, latin[field])
             for field, name in (("artist", artist), ("title", title), ("album", album))}
    for field, name in (("title", title), ("artist", artist), ("album", album)):
        gaps = font.missing(name)
        if gaps and shown[field] != latin[field]:
            warnings.append(warning("metadata-characters", characters=' '.join(gaps), field=field))
    low = key.lower()
    rs_meta = (spec.get("metadata") or {}).get("rocksmith") or {}
    japanese = {}
    for field_, name in (("title", rs_meta.get("japaneseTitle")), ("artist", rs_meta.get("japaneseArtist"))):
        name = str(name or "").strip()
        if name and font.missing(name):
            warnings.append(warning("japanese-characters", characters=' '.join(font.missing(name)), field=field_))
        if font.shown(name, ""):
            japanese[field_] = font.shown(name, "")

    with tempfile.TemporaryDirectory(prefix="cw-rs-") as tmp:
        workdir = Path(tmp)
        starts = [
            float(n["start"])
            for req in arr_requests
            for n in source_tracks[req["track"]].get("notes") or []
            if n.get("start") is not None and not n.get("gripOnly")
        ]
        first_note = min(starts) if starts else 0.0

        if _wems is not None:
            main_wem, preview_wem = _wems
            song_length = _song_length_with_tail(source_length, tail_from) + lead
            volume = preview_volume = -8.0
        else:
            main_wav, preview_wav, song_length, volume, preview_volume = _prepare_audio(
                Path(audio_path), first_note, workdir, warnings, lead, spec, tail_from)
            main_wem = wem.convert_to_wem(main_wav, wwise_console)
            preview_wem = wem.convert_to_wem(preview_wav, wwise_console)

        contexts: list[SongContext] = []
        blocking: list[checker.Issue] = []
        arrangement_entries: list[tuple[str, bytes]] = []
        project_arrangements: list[tuple[str, object, dict]] = []
        for sort_idx, req in enumerate(arr_requests):
            arr = ARRANGEMENTS[req["kind"]]
            built = _compile_arrangement(spec, tracks[req["track"]], req, song_length, key, warnings)
            partition = _partition([r["kind"] for r in arr_requests], req["kind"])
            for song in built.compiled.sngs:
                song.metadata.part = partition   # SNG and manifest agree, as in DLC Builder
            # Timed as in the editor, before the silence, like the live check.
            issues = built.issues()
            warnings.extend(f"{arr['full_name']}: {issue.in_editor(lead).text()}" for issue in issues if issue.tone != "note")
            blocking += _blocking(spec, issues, req["track"], lead)
            sng_packed = sng.pack(sng.serialize(built.compiled.shipped))
            if phrase_levels is not None:
                warnings.extend(_fewer_levels(arr, built.compiled.shipped, phrase_levels))
            representative = arr["priority"] == "main"

            # Files are named as DLC Builder and the Toolkit name them (lead, lead2 …).
            # The ids stay derived from the internal tag, so a song exported before
            # keeps its ids and the game keeps its progress.
            file_name = arr["name"].lower() + (str(partition) if partition > 1 else "")
            ctx = SongContext(
                dlc_key=key, title=shown["title"], artist=shown["artist"], album=shown["album"],
                latin=latin, year=year, japanese=japanese,
                is_bass=built.is_bass, arrangement=arr, representative=representative,
                arrangement_sort=0,   # always 0, in DLC Builder and the Toolkit
                partition=partition, file_name=file_name,
                persistent_id=manifest.stable_uuid(key, arr["tag"]),
                master_id=manifest.stable_id32(key, arr["tag"]),
                tone=built.base_tone,
                tone_slots=built.tone_slots,
                compiled=built.compiled,
                cent_offset=built.cent_offset,
                scroll_speed=_scroll_speed(req.get("scrollSpeed")),
                bass_picked=built.is_bass and req.get("bassPicked") is True,
            )
            contexts.append(ctx)
            attrs = manifest.build_attributes(ctx, header=False)
            project_arrangements.append((file_name, built.compiled.shipped, attrs))
            arrangement_entries.extend([
                (f"songs/bin/generic/{low}_{file_name}.sng", sng_packed),
                (f"manifests/songs_dlc_{low}/{low}_{file_name}.json", manifest.manifest_json(attrs)),
            ])

        main_bnk, main_file_id = bnk.generate(key, main_wem, volume, is_preview=False)
        prev_bnk, prev_file_id = bnk.generate(f"{key}_Preview", preview_wem, preview_volume,
                                              is_preview=True)

        art = dds.album_art(title, artist, cover_art_path)
        from importlib import resources
        res = resources.files(__package__).joinpath("res")

        showlights = manifest.showlights(contexts)
        entries = arrangement_entries + [
            (f"songs/arr/{low}_showlights.xml", showlights),
            (f"manifests/songs_dlc_{low}/songs_dlc_{low}.hsan",
             manifest.hsan_json([manifest.build_attributes(ctx, header=True) for ctx in contexts])),
            (f"gfxassets/album_art/album_{low}_64.dds", art[64]),
            (f"gfxassets/album_art/album_{low}_128.dds", art[128]),
            (f"gfxassets/album_art/album_{low}_256.dds", art[256]),
            (f"gamexblocks/nsongs/{low}.xblock", manifest.xblock(contexts)),
            ("flatmodels/rs/rsenumerable_song.flat",
             res.joinpath("rsenumerable_song.flat").read_bytes()),
            ("flatmodels/rs/rsenumerable_root.flat",
             res.joinpath("rsenumerable_root.flat").read_bytes()),
            (f"{low}_aggregategraph.nt", manifest.aggregate_graph(contexts)),
            (f"audio/windows/song_{low}.bnk", main_bnk),
            (f"audio/windows/{main_file_id}.wem", main_wem),
            (f"audio/windows/song_{low}_preview.bnk", prev_bnk),
            (f"audio/windows/{prev_file_id}.wem", preview_wem),
            ("toolkit.version",
             f"Toolkit version: RS Studio v{__version__}\n".encode()
             + f"Package Author: {_package_author(spec)}\n".encode()
             + f"Package Version: {version}\n".encode()
             # "Remastered", as DLC Builder and the Toolkit write it: CustomsForge
             # Song Manager reads this line, and without it lists the package as
             # not repaired and rebuilds it (new ids) when asked to repair all.
             + b"Package Comment: Remastered"),
            ("appid.appid", b"248750"),
        ]
        if blocking:
            codes = Counter(i.code for i in blocking)
            listed = ", ".join(c + (f" ×{n}" if n > 1 else "") for c, n in sorted(codes.items()))
            raise ValueError(f"Export stopped. Fix or ignore {len(blocking)} issue(s) in the export window: {listed}")
        if project_files is not None:
            from .project_files import project_files as build_project
            project_files.update(build_project(
                project_arrangements, dlc_key=key, showlights=showlights, cover_dds=art[256],
                main_wem=main_wem, preview_wem=preview_wem, main_volume=volume,
                preview_volume=preview_volume, version=version, author=_package_author(spec),
                audio_length=song_length,
                # In the main audio's time: the clip is cut from the audio before the lead-in,
                # so the tail padding does not move it.
                preview_start=lead + preview_window(spec, source_length, first_note)[0],
                ignored_issues=[c for c in (spec.get("rocksmith") or {}).get("ignoredIssues") or []
                                if c in checker.ISSUES]))
        return psarc.build_psarc(entries), warnings, package_filename(spec)
