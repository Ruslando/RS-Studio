"""Compile the editor's tab spec into a Rocksmith SNG arrangement.

The editor gives notes in seconds with voiced string/fret (see tab.py's spec
docstring) — already audio-synced, so unlike the usual GP->EOF CDLC route no
manual re-sync is needed. This builds the chart as one level and, when asked,
easier levels of it (dd.py), phrases and sections (every 8 measures unless set),
the editor's hand positions as anchors, and maps the editor's effect fields onto
SNG note masks.

Conversion rules follow Rocksmith2014.NET's XmlToSng* modules.
"""
from __future__ import annotations

import bisect
import copy
import dataclasses
import itertools
import math
import os
import struct
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ..tab import bend_points
from .messages import ExportError, warning
from . import dd
from . import sng as S


def _conversion_stamp() -> str:
    """The build timestamp RS stores, in its own MM-D-YY HH:MM shape.

    Honours SOURCE_DATE_EPOCH (the reproducible-builds convention) so a package
    can be built twice and diffed byte for byte. Without it this is the only
    remaining source of non-determinism in a build — every id is derived rather
    than drawn at random (see manifest.stable_uuid).
    """
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    now = (datetime.fromtimestamp(int(epoch), timezone.utc) if epoch and epoch.isdigit()
           else datetime.now())
    return f"{now.month:02}-{now.day}-{now:%y %H:%M}"

SUSTAIN_MIN = 0.18       # tail floor for slides, so the slide has something to draw
SUSTAIN_TAIL = 0.5       # a note value this long at the song's main tempo gets a tail
CHORD_SUSTAIN_TAIL = 1.0  # chords ring on by themselves: only long ones get a tail
TECHNIQUE_SUSTAIN_MIN = 0.01  # vibrato/tremolo need a tail; DLC Builder asks for 5 ms
SECTION_MEASURES = 8     # riff-repeater section granularity
MAX_FRET = 24
ANCHOR_WIDTH = 4
ROCKSMITH_SECTION_NAMES = {
    "intro", "outro", "verse", "chorus", "bridge", "solo", "ambient",
    "breakdown", "interlude", "prechorus", "transition", "postchorus",
    "hook", "riff", "fadein", "fadeout", "buildup", "preverse",
    "modverse", "postvs", "variation", "modchorus", "head", "modbridge",
    "melody", "postbrdg", "prebrdg", "vamp", "noguitar", "silence",
    "tapping",
}

# Rocksmith has no field for an effect that starts late in a note: a slide runs
# over the whole sustain and so does vibrato. The editor's `slideStart` and
# `vibratoStart` (fractions of the note) are exported by cutting the note there
# into notes linked one to the next: each later piece is a Child, not picked
# again, carrying what starts at its cut. What belongs to the pick stays on the
# first piece.
_ATTACK_ONLY = ("grace", "slap", "stroke", "trill", "whammy", "harmonic", "ornament")
_SHAPE_FIELDS = ("shapeId", "shapeKind", "shapeName")
_ATTACK_FX = ("hammer", "accent", "staccato", "ghost", "dead")
_LINK_EPS = 0.002   # what counts as the same moment: onsets closer than this are one chord


def _onset_counter(notes: list):
    onsets = sorted(_f(n.get("start")) for n in notes)
    return lambda t: bisect.bisect_right(onsets, t + _LINK_EPS) - bisect.bisect_left(onsets, t - _LINK_EPS)


def _late_cuts(n: dict) -> tuple[float | None, float | None]:
    """(slide cut, vibrato cut) in seconds, or None for an effect from the pick."""
    start, end = _f(n.get("start")), _f(n.get("end"))
    sliding = n.get("slide") in ("shift", "legato", "outDown", "outUp")

    def cut(key: str) -> float | None:
        frac = _f(n.get(key))
        return start + frac * (end - start) if 0 < frac < 1 and end > start else None

    slide = cut("slideStart") if sliding else None
    vibrato = cut("vibratoStart") if (n.get("fx") or {}).get("vibrato") else None
    if vibrato is not None and sliding:
        # The slide's own piece can't be cut again: vibrato that starts later
        # covers the slide part, and a slide from the pick keeps it whole.
        vibrato = min(vibrato, slide) if slide is not None else None
    return slide, vibrato


def _split_late_effects(notes: list, fixes: list) -> list:
    """Late slides and late vibrato as linked pieces; see the comment above."""
    out = []
    for n in notes:
        slide_cut, vib_cut = _late_cuts(n)
        start, end = _f(n.get("start")), _f(n.get("end"))
        vib_end = None
        fraction = _f(n.get("vibratoEnd"), 1)
        if (n.get("fx") or {}).get("vibrato") and 0 < fraction < 1 and end > start:
            vib_end = start + fraction * (end - start)
            # A slide's moving part cannot be split without changing its motion.
            if n.get("slide") in ("shift", "legato", "outDown", "outUp") and (slide_cut is None or vib_end > slide_cut):
                fixes.append(("vibrato-end", start))
                vib_end = None
        cuts = sorted({c for c in (slide_cut, vib_cut, vib_end) if c is not None})
        if not cuts:
            out.append(n)
            continue
        # A bend curve spans the whole note and is not cut. A chord is cut too:
        # what follows a cut goes out as single notes (_voiced_entities).
        if n.get("bend"):
            if slide_cut is not None or vib_cut is not None:
                fixes.append(("late-fx", start))
            if vib_end is not None:
                fixes.append(("vibrato-end", start))
            out.append(n)
            continue
        bounds = [_f(n.get("start")), *cuts, _f(n.get("end"))]
        for i, (a, b) in enumerate(zip(bounds, bounds[1:])):
            piece = {k: v for k, v in n.items() if k not in ("slideStart", "vibratoStart", "vibratoEnd")}
            fx = dict(n.get("fx") or {})
            if i:
                piece = {k: v for k, v in piece.items() if k not in _ATTACK_ONLY}
                fx = {k: v for k, v in fx.items() if k not in _ATTACK_FX}
                if n.get("_pickSlide"):
                    fx["dead"] = True
            if (vib_cut is not None and a < vib_cut - 1e-9) or (vib_end is not None and a >= vib_end - 1e-9):
                fx.pop("vibrato", None)
            piece.pop("fx", None)
            if fx:
                piece["fx"] = fx
            piece["start"], piece["end"] = a, b
            if b < bounds[-1]:
                piece.pop("slide", None)
                piece["linkNext"] = True
            out.append(piece)
    return out


def _add_grace_notes(notes: list, grid: dict, fixes: list) -> list:
    """An editor grace note as Rocksmith charts one: a short note before the
    beat, a semitone or two lower, that the main note hammers on from.

    Timed as web/grace.js times it: a sixteenth at the local tempo, at most 80 ms,
    never below the open string.
    """
    segments = _tempo_segments(grid)
    out = []
    by_string: dict = {}
    for n in notes:
        by_string.setdefault(n.get("string"), []).append(_f(n.get("start")))
    for n in notes:
        interval = {"half": 1, "whole": 2}.get(n.get("grace"), 0)
        if not interval or n.get("string") is None or n.get("fret") is None:
            out.append(n)
            continue
        start, fret = _f(n.get("start")), int(n["fret"])
        bpm = next((b for t0, b, _ in reversed(segments) if t0 <= start + 1e-4), segments[0][1])
        dur = min(0.08, 15.0 / bpm, start)
        step = min(interval, fret)
        if dur <= 0 or not step or any(start - dur - _LINK_EPS < t < start - _LINK_EPS for t in by_string[n.get("string")]):
            fixes.append(("grace", start))
            out.append(n)
            continue
        grace = {k: n[k] for k in ("string", "hand") if k in n}
        grace.update(start=start - dur, end=start, fret=fret - step, pitch=_f(n.get("pitch")) - step,
                     _helper=True, noteStart=_f(n.get("noteStart"), start))
        main = {k: v for k, v in n.items() if k != "grace"}
        main["fx"] = {**(n.get("fx") or {}), "hammer": True}
        out += [grace, main]
    return out


def _add_slide_ins(notes: list, grid: dict, fixes: list, capo: int = 0) -> list:
    """A slide into a note as Rocksmith charts one, having no slide-in: a short
    note `slideFrets` away that the player picks and slides from, a legato slide
    into the note, which is not picked again.

    Timed and reached as web/bend.js slideEndOf and slideReach: by default an
    eighth note at the local tempo, at most half the note, from fret 1 to 24.
    """
    segments = _tempo_segments(grid)
    by_string: dict = {}
    for n in notes:
        by_string.setdefault(n.get("string"), []).append(n)
    out = []
    for n in notes:
        # A slide-in shares a note with a slide out or on in `slideIn` (web/bend.js
        # slideInOf); alone it is the note's `slide`.
        added = n.get("slideIn") in ("inBelow", "inAbove") and n.get("slide") not in ("inBelow", "inAbove")
        kind = n["slideIn"] if added else n.get("slide")
        if kind not in ("inBelow", "inAbove") or n.get("string") is None or n.get("fret") is None:
            out.append({k: v for k, v in n.items() if k != "slideIn"} if "slideIn" in n else n)
            continue
        start, end, fret = _f(n.get("start")), _f(n.get("end")), int(n["fret"])
        frac = _f(n.get("slideEnd"))
        if frac > 0:
            frac = min(max(frac, 0.05), 0.95)
        elif end > start:
            bpm = next((b for t0, b, _ in reversed(segments) if t0 <= start + 1e-4), segments[0][1])
            frac = min(30.0 / bpm, (end - start) / 2) / (end - start)
        cut = start + frac * (end - start)
        reach = fret - 1 if kind == "inBelow" else MAX_FRET - capo - fret
        step = min(max(1, round((not added and _f(n.get("slideFrets"))) or 4)), reach) if fret > 0 else 0
        plain = {k: v for k, v in n.items()
                 if k not in (("slideIn", "slideEnd") if added else ("slide", "slideIn", "slideEnd", "slideFrets"))}
        if step <= 0 or cut <= start + 1e-4 or any(
                m is not n and _f(m.get("start")) < cut - _LINK_EPS and _f(m.get("end")) > start + _LINK_EPS
                for m in by_string[n.get("string")]):
            fixes.append(("slide-in", start))
            out.append(plain)
            continue
        sign = -1 if kind == "inBelow" else 1
        fx = {k: v for k, v in (n.get("fx") or {}).items() if k != "vibrato"}
        lead = {k: v for k, v in plain.items()
                if k not in ("bend", "bendPoints", "slideStart", "vibratoStart", "vibratoEnd", "slideFrets", "fx", *_SHAPE_FIELDS)}
        lead.update(start=start, end=cut, fret=fret + sign * step, pitch=_f(n.get("pitch")) + sign * step, slide="legato",
                    _helper=True)
        # The editor supplies the landing's hand position. The same finger
        # starts the slide `step` frets away, so its hand must move with it.
        # These values are capo-relative; _hand_anchors adds the capo once.
        if isinstance(n.get("hand"), (int, float)):
            lead["hand"] = max(1, n["hand"] + sign * step)
        if fx:
            lead["fx"] = fx
        main = {k: v for k, v in plain.items() if k not in _ATTACK_ONLY}
        main_fx = {k: v for k, v in (n.get("fx") or {}).items() if k not in _ATTACK_FX}
        main.pop("fx", None)
        if main_fx:
            main["fx"] = main_fx
        main["start"] = cut
        # Late effects are fractions of the whole note; the main note now starts at the cut.
        for key in ("slideStart", "vibratoStart"):
            if _f(main.get(key)) > 0:
                at = start + _f(main[key]) * (end - start)
                if at > cut + 1e-4 and end > cut:
                    main[key] = (at - cut) / (end - cut)
                else:
                    main.pop(key)
        if n.get("vibratoEnd") is not None:
            stop = start + _f(n["vibratoEnd"]) * (end - start)
            if stop <= cut:
                main_fx.pop("vibrato", None)
                if not main_fx:
                    main.pop("fx", None)
                main.pop("vibratoEnd", None)
            else:
                main["vibratoEnd"] = min(1, (stop - cut) / (end - cut))
        out += [lead, main]
    return out


_WHAMMY_PRESETS = {"dip": [[0, 0], [0.5, -2], [1, 0]], "dive": [[0, 0], [1, -2]]}   # web/whammy.js


def _later_piece(n: dict, start: float, end: float, offset: int) -> dict:
    """A piece of `n` after its pick, `offset` frets away: nothing of the attack."""
    piece = {k: v for k, v in n.items() if k not in (*_ATTACK_ONLY, "slideStart", "vibratoStart", "vibratoEnd", "slideIn")}
    fx = {k: v for k, v in (n.get("fx") or {}).items() if k not in _ATTACK_FX}
    piece.pop("fx", None)
    if fx:
        piece["fx"] = fx
    piece.update(start=start, end=end, fret=int(n["fret"]) + offset, pitch=_f(n.get("pitch")) + offset)
    return piece


def _whammy_as_official(notes: list) -> list:
    """A whammy as official charts write it (CustomsForge "Guidelines for official
    looking customs" 11.3): a dive, which stays down, has no sustain; a dip, which
    comes back, is a short vibrato. Rocksmith has no whammy-bar notation.
    """
    out = []
    for n in notes:
        pts = n.get("whammyPoints") or _WHAMMY_PRESETS.get(n.get("whammy"))
        if not pts:
            out.append(n)
            continue
        n = {k: v for k, v in n.items() if k not in ("whammy", "whammyPoints")}
        if all(abs(_f(v)) < 1e-6 for _, v in pts):
            pass
        elif abs(_f(pts[-1][1])) > 1e-6:
            n["noSustain"] = True
        else:
            n["fx"] = {**(n.get("fx") or {}), "vibrato": True}
        out.append(n)
    return out


def _hammered(n: dict, times: list, offsets: list) -> list:
    """`n` as notes picked once: between `times` (its start, ..., its end) each the
    fret `offsets` away from its own, hammered on or pulled off from the one before."""
    out = []
    for i, (a, b) in enumerate(zip(times, times[1:])):
        if i:
            piece = _later_piece(n, a, b, offsets[i])
            piece["fx"] = {**(piece.get("fx") or {}), "hammer": True}
        else:
            piece = {k: v for k, v in n.items() if k not in ("trill", "ornament", "slideStart", "vibratoStart", "vibratoEnd")}
            piece.update(end=b, fret=int(n["fret"]) + offsets[0], pitch=_f(n.get("pitch")) + offsets[0])
        if b < times[-1]:
            piece.pop("slide", None)
        out.append(piece)
    return out


def _bpm_at(segments: list, t: float) -> float:
    return next((b for t0, b, _ in reversed(segments) if t0 <= t + 1e-4), segments[0][1])


def _trill_as_hammers(notes: list, grid: dict, fixes: list) -> list:
    """A trill as Rocksmith charts one: the note and the one above it, a
    sixteenth each (web/bend.js trillOffsetAt), hammered on and pulled off.
    """
    segments = _tempo_segments(grid)
    out = []
    for n in notes:
        interval = {"half": 1, "whole": 2}.get(n.get("trill"), 0)
        if not interval or n.get("string") is None or n.get("fret") is None:
            out.append(n)
            continue
        start, end, fret = _f(n.get("start")), _f(n.get("end")), int(n["fret"])
        step = 15.0 / _bpm_at(segments, start)
        if end - start < 2 * step - 1e-6 or fret + interval > MAX_FRET:
            fixes.append(("trill", start))
            out.append(n)
            continue
        # A last part shorter than half a sixteenth stays with the one before.
        times = [start + i * step for i in range(math.ceil((end - start) / step - 0.5))] + [end]
        out += _hammered(n, times, [interval * (i % 2) for i in range(len(times) - 1)])
    return out


# An ornament's figure, frets from the note, a thirty-second each, the last held
# (web/bend.js ORNAMENT_FIGURES).
_ORNAMENTS = {"upperMordent": [0, 2, 0], "lowerMordent": [0, -1, 0], "turn": [2, 0, -1, 0], "invertedTurn": [-1, 0, 2, 0]}


def _ornament_as_hammers(notes: list, grid: dict, fixes: list) -> list:
    """A turn or mordent written out as Rocksmith charts a trill: hammered notes."""
    segments = _tempo_segments(grid)
    out = []
    for n in notes:
        figure = _ORNAMENTS.get(n.get("ornament"))
        if not figure or n.get("string") is None or n.get("fret") is None:
            out.append(n)
            continue
        start, end, fret = _f(n.get("start")), _f(n.get("end")), int(n["fret"])
        step = 7.5 / _bpm_at(segments, start)
        if end - start < len(figure) * step - 1e-6 or fret + min(figure) < 0 or fret + max(figure) > MAX_FRET:
            fixes.append(("ornament", start))
            out.append({k: v for k, v in n.items() if k != "ornament"})
            continue
        out += _hammered(n, [start + i * step for i in range(len(figure))] + [end], figure)
    return out


# A pick slide as Ubisoft charts one (CustomsForge "pick scrape"): a tapped,
# fret-hand-muted unpitched slide high on the neck, from fret 22 down or 17 up.
_PICK_SLIDES = {"pickDown": (22, "outDown"), "pickUp": (17, "outUp")}


def _pick_slides(notes: list, capo: int = 0) -> list:
    out = []
    for n in notes:
        kind = _PICK_SLIDES.get(n.get("slide"))
        if not kind or n.get("string") is None or n.get("fret") is None:
            out.append(n)
            continue
        fret, slide = kind
        # A fret of the neck; the note's frets count from the capo (_voiced_entities adds it).
        fret = max(1, fret - capo)
        out.append({**n, "fret": fret, "pitch": _f(n.get("pitch")) - int(n["fret"]) + fret, "slide": slide,
                    "slideFrets": 5, "slap": "tap", "_pickSlide": True, "fx": {**(n.get("fx") or {}), "dead": True}})
    return out


def _link_bend_continuations(notes: list) -> list:
    """A bend carried into the next note on its string — the same fret, starting
    at once, already bent as far as the first note ended — is one string held
    bent, so the first links to the second, which is not picked again (I07)."""
    onsets_at = _onset_counter(notes)
    out = [dict(n) for n in notes]
    by_string: dict = {}
    for n in out:
        if n.get("string") is not None:
            by_string.setdefault(n["string"], []).append(n)
    for run in by_string.values():
        run.sort(key=lambda n: _f(n.get("start")))
        for a, b in zip(run, run[1:]):
            pa, pb = bend_points(a), bend_points(b)
            if (pa and pb and a.get("fret") == b.get("fret") and pa[-1][1] > 0
                    and abs(pa[-1][1] - pb[0][1]) < 0.05 and onsets_at(_f(b.get("start"))) == 1
                    and abs(_f(b.get("start")) - _f(a.get("end"))) <= 0.005):
                a["linkNext"] = True
    return out


# A legato slide is a linked pair, as in XmlToSngNote.fs's pendingLinkNexts: the
# source is the Parent, held exactly until the target, and the target is its
# Child, which the game draws as the same note carrying on — no second pick. A
# shift slide stays two picked notes, which is what "shift" means.
# A chord a linked note runs into is written as single notes at one time, as EOF
# does, so every one of them can be a Child.


@dataclass
class _Entity:
    """One playable event: a single note or a chord."""
    time: float
    sustain: float
    notes: list                    # [(rs_string, fret, editor_note_dict)]
    chord_id: int = -1             # -1 = single note
    shape_id: str | None = None
    # filled during compilation:
    anchor_fret: int = 1
    anchor_width: int = ANCHOR_WIDTH
    finger_print: int = -1
    arpeggio_print: int = -1
    first_in_shape: bool = False


@dataclass
class Compiled:
    sng: S.SNG                     # one level, the whole chart: what is checked
    note_count: int
    arr_props: dict
    average_tempo: float
    warnings: list = field(default_factory=list)
    fixes: list = field(default_factory=list)   # (issue code, time): what the export changed, where
    # ms of an exported note that starts away from its editor note -> that note's start.
    origins: dict = field(default_factory=dict)
    dd_sng: S.SNG | None = None    # with difficulty levels, when made: what ships
    note_counts: tuple | None = None   # notes at the easy, medium and hard levels

    def editor_time(self, t: float | None) -> float | None:
        """`t` moved onto the editor note an exported note there comes from."""
        if t is None:
            return t
        ms = round(t * 1000)
        return next((self.origins[k] for k in (ms, ms - 1, ms + 1) if k in self.origins), t)

    @property
    def shipped(self) -> S.SNG:
        return self.dd_sng or self.sng

    @property
    def sngs(self) -> list:
        return [self.sng] + ([self.dd_sng] if self.dd_sng else [])


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---- beat grid -------------------------------------------------------------

def _tempo_segments(grid: dict) -> list[tuple[float, float, int]]:
    """(start, bpm, beats per measure) for each stretch of constant tempo."""
    bpm = _f(grid.get("bpm"), 120.0) or 120.0
    offset = max(0.0, _f(grid.get("offset")))
    ts = max(1, int(grid.get("tsNum") or 4))

    markers = []
    for m in grid.get("tempoMap") or []:
        t = _f(m.get("t"), -1.0)
        if t < 0:
            continue
        markers.append((t, _f(m.get("bpm"), bpm) or bpm, max(1, int(m.get("tsNum") or ts))))
    markers.sort()

    # Markers at/before the grid start just override the starting tempo/meter.
    while markers and markers[0][0] <= offset + 1e-4:
        _, bpm, ts = markers.pop(0)

    return [(offset, bpm, ts)] + markers


def _sustain_rule(grid: dict, song_length: float):
    """Whether a note of `dur` seconds starting at `t` gets a tail.

    Decided by note value, not by the raw length: the length is rounded to the
    nearest note value at the local tempo, then timed at the song's main tempo
    (the one covering most of the song). So every eighth in a song gets the same
    answer and a few ms of gap never flips it. Chords need a longer value.
    """
    segments = _tempo_segments(grid)
    span: dict[float, float] = {}
    for i, (t0, bpm, _) in enumerate(segments):
        t1 = segments[i + 1][0] if i + 1 < len(segments) else max(song_length, t0)
        span[bpm] = span.get(bpm, 0.0) + t1 - t0
    main_beat = 60.0 / max(span, key=span.get)

    def sustained(t: float, dur: float, chord: bool = False) -> bool:
        bpm = next((b for t0, b, _ in reversed(segments) if t0 <= t + 1e-4), segments[0][1])
        value = round(dur * bpm / 60.0 * 24) / 24      # whole beats, to the nearest 1/24
        return value * main_beat >= (CHORD_SUSTAIN_TAIL if chord else SUSTAIN_TAIL) - 1e-6
    return sustained


def _leave_note_gaps(entities: list, grid: dict) -> None:
    """End each tail 1/32 of a measure before the next note, as EOF does.

    Export only: the editor keeps the lengths as played. A tail is cut when it
    runs into the next note on one of its strings, or ends within the gap of the
    next note anywhere (legato played up to the next onset). A tail that clearly
    rings over notes on other strings is let ring. Short notes have no tail, so
    trills and fast runs are untouched.
    """
    segments = _tempo_segments(grid)

    def gap_at(t: float) -> float:
        _, bpm, ts = next((s for s in reversed(segments) if s[0] <= t + 1e-4), segments[0])
        return ts * 60.0 / bpm / 32

    for i, e in enumerate(entities):
        # The next onset: single notes written for one chord share a time.
        nxt = next((x.time for x in entities[i + 1:] if x.time > e.time + _LINK_EPS), None)
        if e.sustain <= 0 or nxt is None:
            continue
        end = e.time + e.sustain
        strings = {s for s, _, _ in e.notes}
        same = next((x.time for x in entities[i + 1:] if strings & {s for s, _, _ in x.notes}), None)
        limits = [same - gap_at(same)] if same is not None and end > same - gap_at(same) else []
        if abs(end - nxt) <= gap_at(nxt):
            limits.append(nxt - gap_at(nxt))
        if limits:
            e.sustain = max(0.0, min(limits) - e.time)
            if e.sustain < 1e-3:
                vibrato = any((n.get("fx") or {}).get("vibrato") or n.get("tremPick") for _, _, n in e.notes)
                e.sustain = TECHNIQUE_SUSTAIN_MIN if vibrato else 0.0


def _gen_beats(grid: dict, song_length: float) -> list[tuple[float, int, int]]:
    segments = _tempo_segments(grid)
    beats = []  # (time, measure, beat_in_measure)
    measure = -1
    for i, (t0, bpm, ts) in enumerate(segments):
        t_end = segments[i + 1][0] if i + 1 < len(segments) else song_length
        step = 60.0 / bpm
        t, beat_in = t0, 0
        # A marker a hair after a beat (placed by hand, float drift) must not leave
        # a sliver measure before it: EOF reads a 1 ms measure as 60000 BPM.
        # The last stretch runs a beat past the song, as EOF's beat map does, for
        # the trim below.
        last = i + 1 == len(segments)
        while t < (t_end + step if last else t_end - step / 4):
            if beat_in == 0:
                measure += 1
            beats.append((t, measure, beat_in))
            beat_in = (beat_in + 1) % ts
            t += step
    # DLC Builder's ExtraBeatRemover: no beat after the audio, and the last one on
    # its end, whichever of the two beats around it is closer.
    while len(beats) > 2 and beats[-2][0] > song_length:
        beats.pop()
    if len(beats) > 2 and song_length - beats[-2][0] <= beats[-1][0] - song_length:
        beats.pop()
    if len(beats) < 2 or beats[-2][0] >= song_length:
        raise ExportError("beat-grid", "The song is too short for this beat grid. Check the tempo and grid start, or extend the song.")
    beats[-1] = (song_length, *beats[-1][1:])
    return beats


# ---- effect mapping --------------------------------------------------------

# Editor fx -> Rocksmith NoteMask. Transcribed from Rocksmith2014.XML's Note.cs
# NoteMask enum (13 flags — the format's *entire* technique vocabulary, single
# notes and per-string chord notes alike) and XmlToSngNote.fs's create*Mask
# functions:
#   fx.palmMute -> PalmMute   fx.accent -> Accent   fx.vibrato -> Vibrato
#   fx.dead     -> Mute (single/chord-note) / FretHandMute (whole-chord, below)
#   fx.hammer   -> HammerOn or PullOff on the note it lands on, direction from
#                  the note sounding right before it on that string (`techniques()`)
#   tremPick    -> Tremolo    harmonic -> Harmonic / PinchHarmonic ("pinch")
#   slide       -> Slide / UnpitchedSlide     bend -> Bend
#   slap        -> Slap / Pluck / Tap
# fx.letRing and fx.staccato have no Rocksmith equivalent and are dropped.
# Ghost notes are shown with Ignore enabled; strum direction is not an editor effect.
# the editor warns at the note (web/note-issues.js DROPPED_TEXT). A whammy goes out
# as official charts write it, a trill as hammer-ons (_whammy_as_official, _trill_as_hammers).
def _base_note_mask(n: dict, fret: int, sustain: float) -> tuple[int, int]:
    """Mask bits + companion fields shared by single notes and chord notes."""
    mask = 0
    vibrato = 0
    fx = n.get("fx") or {}
    if fret == 0:
        mask |= S.OPEN
    if sustain > 0:
        mask |= S.SUSTAIN
    if fx.get("palmMute"):
        mask |= S.PALMMUTE
    if fx.get("dead"):
        mask |= S.MUTE
    if fx.get("accent"):
        mask |= S.ACCENT
    if fx.get("vibrato"):
        mask |= S.VIBRATO
        vibrato = 80
    if n.get("tremPick"):
        mask |= S.TREMOLO
    harmonic = n.get("harmonic")
    if harmonic in ("pinch", "artificial"):
        mask |= S.PINCHHARMONIC
    elif harmonic:
        mask |= S.HARMONIC
    return mask, vibrato


def _bend_curve(n: dict, time: float, sustain: float) -> tuple[list, float]:
    """Editor bend -> (bend values, max step).

    Both count in semitones: RS step 1.0 = a half-step bend, 2.0 = a full one
    (EOF writes its half-step bend strength as `step`, and DLC Builder's EOF
    import reads it back the same way).

    Rocksmith stores the curve as absolute-time samples with no resolution limit
    of its own, so an editor curve maps across 1:1 — unlike the .gp5 path, a
    free-dragged point keeps its exact time and pitch here. The game assumes the
    string is unbent at the onset, so a leading zero-value point is dropped (but
    a prebend's non-zero one at t=0 is exactly what tells it otherwise).
    """
    pts = bend_points(n)
    if not pts:
        return [], 0.0
    values = [S.BendValue(time + t * sustain, float(v)) for t, v in pts]
    if values and values[0].step == 0.0:
        values = values[1:]
    # BasicFixes.removeOverlappingBendValues: one value per moment, the first
    # one (I34). Same moment = same millisecond, the resolution it is read at.
    seen: set[int] = set()
    unique = []
    for b in values:
        ms = round(b.time * 1000)
        if ms not in seen:
            seen.add(ms)
            unique.append(b)
    values = unique
    return values[:32], float(max((v for _, v in pts), default=0.0))


def _chord_name(notes) -> str:
    """The name the editor gave these notes' chord, or "" when it gave none."""
    name = next((str(n["chordName"]) for n in notes if n.get("chordName")), "")
    return name.replace("♯", "#").replace("♭", "b")   # a Guitar Pro import keeps the file's spelling


def _finger(n: dict, fret: int) -> int:
    """The editor's finger on a fretted note (0 thumb, 1 index .. 4 pinky), else -1.

    The editor numbers fingers as Rocksmith does. -1 is "no finger", which an open
    string must have: a 0 there draws a T on the string (DLC Builder's I28).
    """
    finger = n.get("finger")
    return finger if fret > 0 and isinstance(finger, int) and 0 <= finger <= 4 else -1


@dataclass
class _Voicing:
    """Stage 1's output: the editor's notes as playable events."""
    entities: list[_Entity]
    chord_templates: list          # S.ChordTemplate, indexed by _Entity.chord_id
    shape_info: dict               # shapeId -> {chord_id, start, end, frets}
    first_t: float
    last_end: float
    dead_left_out: list = field(default_factory=list)   # chord times that lost a dead note (I29)


@dataclass
class _Arrangement:
    """Stage 2's output: the time grid every later stage indexes into."""
    beats: list                    # (time, measure, beat_in), from _gen_beats
    sng_beats: list                # S.Beat
    phrases: list                  # S.Phrase
    phrase_iterations: list        # S.PhraseIteration
    pi_times: list                 # phrase-iteration start times, then end_t
    sections: list                 # S.Section
    end_t: float                   # where the playable part stops
    events: list = field(default_factory=list)   # (time, code): the count-in ticks
    hand_anchors: list | None = None   # saved hand changes, shared by all difficulties


@dataclass
class _Notes:
    """Stage 5's output: the SNG note stream and the flags read off it."""
    notes: list                    # S.Note
    chord_notes: list              # S.ChordNotes
    anchor_extensions: list        # S.AnchorExtension
    arr_props: dict
    per_pi: list                   # note count per phrase iteration
    ignored_per_pi: list           # of which ignored (_ignored)
    dropped_slides: list           # (fix code, time) of slides the game cannot play


# Both lookups walk backwards from the end because callers ask in time order and
# the last match is the answer. They were closures over pi_times/sections while
# everything lived in one function.
# They compare whole milliseconds, as DLC Builder does (its XML stores ms): a note
# a fraction of a millisecond before a phrase start, from float drift, starts
# that phrase. With a sub-ms tolerance it counted toward the phrase before.
def _find_pi(pi_times: list, time: float, *, inclusive: bool) -> int:
    t = dd.ms(time)
    pid = len(pi_times) - 1
    while pid > 0 and not ((inclusive and dd.ms(pi_times[pid]) == t) or dd.ms(pi_times[pid]) < t):
        pid -= 1
    return pid


def _carry_string_masks(sections: list, levels: int) -> None:
    """DLC Builder's processStringMasks: "for whatever reason" each section also
    carries the strings of the section after it (one step, as it walks forward),
    on every difficulty level."""
    for k in range(len(sections) - 1):
        for d in range(levels):
            sections[k].string_mask[d] |= sections[k + 1].string_mask[d]


def _find_section(sections: list, time: float) -> int:
    t = dd.ms(time)
    sid = len(sections) - 1
    while sid > 0 and dd.ms(sections[sid].start_time) > t:
        sid -= 1
    return sid


def _voiced_entities(track: dict, n_str: int, tuning_low: list,
                     warnings: list, fixes: list, sustained, capo: int = 0) -> _Voicing:
    """Editor notes -> entities (chords = same onset), chord templates, Shapes.

    Takes nothing from the rest of the compile: it reads the track and produces
    what everything downstream indexes by. Notes without a string/fret position
    are dropped and frets past the neck are clamped, both with a warning.
    """
    voiced = []
    for n in track.get("notes") or []:
        if n.get("string") is None or n.get("fret") is None:
            fixes.append(("unvoiced", _f(n.get("start"))))
            continue
        rs_string = n_str - int(n["string"])  # GP string 1 = highest
        fret = int(n["fret"])
        if not (0 <= rs_string < n_str) or fret < 0:
            fixes.append(("unvoiced", _f(n.get("start"))))
            continue
        # The editor counts frets from the capo; Rocksmith counts them from the nut
        # and keeps 0 for a string open at the capo (Rocksmith2014.NET Midi.toMidiNote).
        if capo and fret > 0:
            fret += capo
        if fret > MAX_FRET:
            fret = MAX_FRET
            fixes.append(("fret", _f(n.get("start"))))
        voiced.append((_f(n.get("start")), rs_string, fret, n))
    # A grip-only note (EOF's ghost gem) is part of an arpeggio's or handshape's
    # grip but never played: it shapes the frame's chord and is not a note.
    grip_only = [v for v in voiced if v[3].get("gripOnly")]
    voiced = [v for v in voiced if not v[3].get("gripOnly")]
    if not voiced:
        raise ExportError("no-voiced-notes", "There are no playable notes to export. Add notes with valid string and fret positions and turn off Grip only where needed.")
    voiced.sort(key=lambda v: (v[0], v[1]))

    chord_templates: list[S.ChordTemplate] = []
    chord_ids: dict[tuple, int] = {}
    incomplete_fingerings: set[tuple] = set()

    def ensure_chord_template(frets: list, midi: list, fingers: list, name: str, t: float, *,
                              sounding_strings: set[int],
                              arpeggio: bool = False, fingerless: bool = False) -> int:
        """One template per grip, fingering and name: the same grip fingered or named two ways is two.

        The name is the editor's (web/chords.js, or the user's own), sent on the notes.
        A fingerless grip (EOF's Fingerless status) goes out with no fingers on purpose.
        """
        mask = S.CHORD_MASK_ARPEGGIO if arpeggio else 0
        if fingerless:
            fingers = [-1] * 6
        key = (tuple(frets), tuple(fingers), name, mask)
        # Dead notes need no fretting finger. Check each use: a template first
        # used by a muted chord can later be used by an unfingered sounding one.
        if (not fingerless and key not in incomplete_fingerings
                and any(frets[s] > 0 and fingers[s] == -1 for s in sounding_strings)):
            fixes.append(("finger", t))
            incomplete_fingerings.add(key)
        if key not in chord_ids:
            chord_ids[key] = len(chord_templates)
            chord_templates.append(S.ChordTemplate(
                frets=frets, fingers=fingers, notes=midi,
                name=name, mask=mask))
        return chord_ids[key]

    # The editor's grip shapes (web/shapes.js) become Rocksmith fingerprints: an
    # arpeggio (dashed frame, "-arp" chord) or a handshape (a grip held over single
    # notes). Every note stays an individually timed event; the frame references one
    # chord template for the whole grip shown on the note highway.
    raw_shapes: dict[str, list] = {}
    for item in voiced + grip_only:
        shape_id = item[3].get("shapeId")
        if isinstance(shape_id, str) and shape_id and item[3].get("shapeKind") in ("arpeggio", "handshape"):
            raw_shapes.setdefault(shape_id, []).append(item)
    for item in grip_only:
        if not any(not m[3].get("gripOnly") for m in raw_shapes.get(item[3].get("shapeId"), [])):
            fixes.append(("grip-only", item[0]))   # no shape whose notes are played: nothing to shape
    # A shape is a stretch of time, as EOF's markers are: every note played while
    # it is held belongs to it. A note outside it in that stretch (another shape's
    # included) breaks it. Notes the export made itself (_helper: a grace note, the
    # start of a slide-in) belong to the note they lead into.
    mixed_shape_ids = set()
    for shape_id, members in raw_shapes.items():
        first, last = min(m[0] for m in members), max(m[0] for m in members)
        if any(first - _LINK_EPS < item[0] < last + _LINK_EPS and item[3].get("shapeId") != shape_id
               and not item[3].get("_helper") for item in voiced):
            mixed_shape_ids.add(shape_id)
    shape_info: dict[str, dict] = {}
    for shape_id, members in raw_shapes.items():
        start = min(item[0] for item in members)
        if shape_id in mixed_shape_ids:
            fixes.append(("shape-mixed", start))
            continue
        by_string = {}
        finger_on = {}
        sounding_strings = set()
        conflict = False
        for _, string, fret, n in members:
            if string in by_string and by_string[string] != fret:
                conflict = True
            by_string[string] = fret
            # A repeated string can be muted first and sounded later in a shape.
            # Its sounding note supplies the grip's finger in that case.
            if not (n.get("fx") or {}).get("dead"):
                if string not in sounding_strings:
                    finger_on[string] = _finger(n, fret)
                sounding_strings.add(string)
            else:
                finger_on.setdefault(string, _finger(n, fret))
        if conflict or len(by_string) < 2:
            fixes.append(("shape-grip", start))
            continue
        frets = [-1] * 6
        midi = [-1] * 6
        fingers = [-1] * 6
        for string, fret in by_string.items():
            frets[string] = fret
            midi[string] = tuning_low[string] + (fret or capo)
            fingers[string] = finger_on[string]
        last = max(item[0] for item in members)
        end = max(max(_f(item[3].get("end"), item[0]), item[0] + 0.02) for item in members)
        # The frame ends where the next note after it starts, as a chord run's does.
        after = [item[0] for item in voiced if item[0] > last + _LINK_EPS]
        if after:
            end = max(min(end, min(after) - 0.001), last + 0.02)
        kind = members[0][3]["shapeKind"]
        name = next((str(m[3]["shapeName"]) for m in members if m[3].get("shapeName")), "") \
            or _chord_name(m[3] for m in members)
        shape_info[shape_id] = {
            "chord_id": ensure_chord_template(frets, midi, fingers, name, start, arpeggio=kind == "arpeggio",
                                              sounding_strings=sounding_strings,
                                              fingerless=any(m[3].get("fingerless") for m in members)),
            "kind": kind, "start": start, "end": end, "frets": list(by_string.values()),
        }

    entities: list[_Entity] = []
    dead_left_out = []
    # string -> (where its linked hold started, fret, legato) while its last note is carried on
    carried: dict[int, tuple | None] = {}
    i = 0
    while i < len(voiced):
        j = i
        group = {}
        while j < len(voiced) and voiced[j][0] - voiced[i][0] < 0.002:
            group.setdefault(voiced[j][1], voiced[j])  # one note per string
            j += 1
        t = voiced[i][0]
        notes = [(s, fret, n) for s, (_, _, fret, n) in sorted(group.items())]
        dead = [item for item in notes if (item[2].get("fx") or {}).get("dead")]
        if dead and len(dead) < len(notes):
            # BasicFixes.removeMutedNotesFromChords: the game needs every chord
            # note's pitch to detect the chord (I29). A fully muted chord stays.
            notes = [item for item in notes if item not in dead]
            dead_left_out.append(t)
        # A chord that a linked note runs into goes out as single notes at one time,
        # as EOF writes it: Rocksmith links a note only to a single note (I03).
        split = len(notes) > 1 and any(carried.get(s) for s, _, _ in notes)
        # The length rule judges a linked hold as one: its last piece may be short.
        held_since = {}
        for s, fret, n in notes:
            link = carried.get(s)
            held_since[s] = link[0] if link and (link[2] or link[1] == fret) else t
            legato = n.get("slide") == "legato"
            carried[s] = (held_since[s], fret, legato) if legato or n.get("linkNext") else None
        chord = len(notes) > 1   # also when it goes out split into single notes
        for notes in ([[item] for item in notes] if split else [notes]):
            dur = max(_f(n.get("end"), t) - t for _, _, n in notes)
            # A whammy dive has no tail (_whammy_as_official).
            since = min(held_since[s] for s, _, _ in notes)
            # A bend or a slide runs over the sustain: it keeps its length, however short.
            shaped = any(n.get("bend") or (fret > 0 and n.get("slide") in ("shift", "legato", "outDown", "outUp"))
                         for _, fret, n in notes)
            keeps = shaped or sustained(since, t + dur - since, chord)
            sustain = dur if keeps and not all(n.get("noSustain") for _, _, n in notes) else 0.0
            if not sustain and any((n.get("fx") or {}).get("vibrato") or n.get("tremPick") for _, _, n in notes):
                # Vibrato and tremolo are drawn on the tail; without one DLC Builder
                # reports I40. Such a note keeps the length it has in the editor.
                sustain = max(dur, TECHNIQUE_SUSTAIN_MIN)
            ent = _Entity(time=t, sustain=sustain, notes=notes)
            entity_shape_ids = {n.get("shapeId") for _, _, n in notes if n.get("shapeId") in shape_info}
            if len(entity_shape_ids) == 1 and all(n.get("shapeId") in entity_shape_ids for _, _, n in notes):
                ent.shape_id = next(iter(entity_shape_ids))
            if len(notes) >= 2:
                frets = [-1] * 6
                midi = [-1] * 6
                fingers = [-1] * 6
                for s, fret, n in notes:
                    frets[s] = fret
                    midi[s] = tuning_low[s] + (fret or capo)
                    fingers[s] = _finger(n, fret)
                ent.chord_id = ensure_chord_template(frets, midi, fingers, _chord_name(n for _, _, n in notes), t,
                                                     sounding_strings={s for s, _, n in notes if not (n.get("fx") or {}).get("dead")},
                                                     fingerless=any(n.get("fingerless") for _, _, n in notes))
            entities.append(ent)
        i = j

    return _Voicing(
        entities=entities,
        chord_templates=chord_templates,
        shape_info=shape_info,
        first_t=entities[0].time,
        last_end=max(e.time + e.sustain for e in entities),
        dead_left_out=dead_left_out,
    )


def phrase_name(raw) -> str:
    """A phrase name Rocksmith takes: ASCII letters and digits, at most 32, as EOF
    writes it. COUNT, END and EOF's moveR names are the export's own: ''."""
    name = "".join(ch for ch in str(raw or "") if ch.isascii() and ch.isalnum())[:32]
    low = name.lower()
    if low in ("count", "end") or (low.startswith("mover") and low[5:6].isdigit()):
        return ""
    return name


def _beats_phrases_sections(grid: dict, song_length: float, section_markers: list | None,
                            phrase_boundaries: list | None, first_t: float, last_end: float,
                            warnings: list, song_end: float | None = None,
                            obstacles: tuple = ((), ())) -> _Arrangement:
    """The beat map, and the phrase/section structure laid over it.

    Sections come from the editor's markers when there are any and from an
    eight-measure fallback when there are not (_automatic_sections). Ordinary sections land on
    measure boundaries, with a warning if snapping exceeds 20ms. The special
    End section defines the terminal phrase; it is capped at the audio end.
    """
    # End is an editor section type with terminal semantics. Rocksmith stores
    # it as its END phrase plus the final noguitar section, not a riff section.
    ends = [
        _f(raw.get("t"), -1.0) for raw in section_markers or []
        if str(raw.get("sectionType") or raw.get("rocksmithType") or raw.get("text") or "").strip().lower() == "end"
        and _f(raw.get("t"), -1.0) >= 0
    ]
    if ends:
        # The audio is the hard limit: an End marker past it cannot place notes there.
        song_end = min(ends + ([song_end] if song_end is not None else []))
    beats = _gen_beats(grid, song_length)
    measure_starts = [t for t, _, beat_in in beats if beat_in == 0]
    beat_starts = [t for t, _, _ in beats]

    p1_idx = 0
    for k, ms in enumerate(measure_starts):
        if ms <= first_t + 1e-4:
            p1_idx = k
        else:
            break
    end_t = max(beats[0][0] + 0.001, min(song_length, song_end if song_end is not None else song_length))
    # Even an arrangement whose first note is beyond END needs a valid initial
    # section; the checker will report that note rather than hiding it.
    if measure_starts[p1_idx] < end_t - 1e-4:
        # Up to the end of the notes: an outro before END stays in the last phrase.
        automatic = _automatic_sections(beats, measure_starts[p1_idx], min(end_t, last_end), *obstacles)
    else:
        automatic = [(beats[0][0], "riff")]

    # Authored section starts replace the eight-measure fallback. Rocksmith
    # sections must align with the beat/measure map and must begin at phrase
    # boundaries, so snap the editor's audio-time markers to the nearest measure.
    authored: dict[float, str] = {}
    for raw in section_markers or []:
        time = _f(raw.get("t"), -1.0)
        if time < 0:
            continue
        # `rocksmithType` is the pre-rename key; specs saved before the core
        # renamed it to `sectionType` still carry it.
        raw_name = str(raw.get("sectionType") or raw.get("rocksmithType") or raw.get("text") or "riff")
        name = "".join(ch for ch in raw_name.lower() if ch.isalnum())
        target = f"marker:{raw['id']}" if raw.get('id') else None
        if name == "end":
            continue
        if name not in ROCKSMITH_SECTION_NAMES:
            warnings.append(warning("section-unknown", name=raw_name, at=time, target=target))
            name = "riff"
        boundary = min(measure_starts, key=lambda value: abs(value - time))
        if boundary >= end_t - 1e-4:
            continue
        if abs(boundary - time) > 0.02:
            warnings.append(
                warning("section-snapped", name=raw.get('text') or raw_name, at=time, target=target))
        if boundary in authored:
            warnings.append(
                warning("section-collision", time=boundary, at=time, target=target))
        authored[boundary] = name

    if authored:
        section_entries = sorted(authored.items())
        first_playable_boundary = measure_starts[p1_idx]
        if section_entries[0][0] > first_t + 1e-4:
            section_entries.insert(0, (first_playable_boundary, "riff"))
    else:
        section_entries = automatic

    section_boundaries = [time for time, _ in section_entries]
    section_names = [name for _, name in section_entries]

    # Phrase boundaries are arrangement-specific phrase-iteration starts.
    # They refine Riff Repeater ranges without creating or renaming sections.
    # A boundary on a section's start names that section's phrase.
    authored_phrase_starts: dict[float, dict] = {}
    for raw in phrase_boundaries or []:
        time = _f(raw.get("t") if isinstance(raw, dict) else raw, -1.0)
        if time < 0:
            continue
        boundary = min(beat_starts, key=lambda value: abs(value - time))
        if boundary < section_boundaries[0] - 1e-4 or boundary >= end_t - 1e-4:
            continue
        target = f"marker:{raw['id']}" if isinstance(raw, dict) and raw.get("id") else None
        if abs(boundary - time) > 0.02:
            warnings.append(
                warning("phrase-snapped", time=time, at=time, target=target))
        prev = authored_phrase_starts.get(boundary, {})
        raw = raw if isinstance(raw, dict) else {}
        authored_phrase_starts[boundary] = {
            "name": phrase_name(raw.get("name")) or prev.get("name", ""),
            "solo": bool(raw.get("solo")) or prev.get("solo", False)}

    phrase_starts = sorted(set(section_boundaries) | set(authored_phrase_starts))

    has_count = phrase_starts[0] > beats[0][0] + 1e-4
    pi_times = ([beats[0][0]] if has_count else []) + phrase_starts + [end_t]
    # Phrases the user named alike are one phrase played several times, as in EOF
    # (names compare ignoring case). An unnamed phrase is its own, named p1, p2 ...
    phrases, pi_phrase, by_name = [], [], {}
    taken = {info["name"].lower() for info in authored_phrase_starts.values()}
    if has_count:
        pi_phrase.append(len(phrases))
        phrases.append(S.Phrase(name="COUNT"))
    for k, t in enumerate(phrase_starts):
        info = authored_phrase_starts.get(t, {})
        name, solo = info.get("name", ""), int(info.get("solo", False))
        if name and name.lower() in by_name:
            phrase = phrases[by_name[name.lower()]]
            phrase.iteration_count += 1
            phrase.solo |= solo
            pi_phrase.append(by_name[name.lower()])
            continue
        if not name:
            name = f"p{k + 1}"
            while name.lower() in taken:
                name += "x"
        else:
            by_name[name.lower()] = len(phrases)
        pi_phrase.append(len(phrases))
        phrases.append(S.Phrase(name=name, solo=solo))
    pi_phrase.append(len(phrases))
    phrases.append(S.Phrase(name="END"))

    phrase_iterations = [
        S.PhraseIteration(
            phrase_id=pi_phrase[k], start_time=t,
            end_time=pi_times[k + 1] if k + 1 < len(pi_times) else song_length)
        for k, t in enumerate(pi_times)
    ]

    first_riff_pi = 1 if has_count else 0
    phrase_pi = {
        boundary: first_riff_pi + index
        for index, boundary in enumerate(phrase_starts)
    }
    sections = []
    name_counts: dict[str, int] = {}
    for k, (t, name) in enumerate(zip(section_boundaries, section_names)):
        end = section_boundaries[k + 1] if k + 1 < len(section_boundaries) else end_t
        start_pi = phrase_pi[t]
        next_section_pi = phrase_pi.get(end, first_riff_pi + len(phrase_starts))
        name_counts[name] = name_counts.get(name, 0) + 1
        sections.append(S.Section(
            name=name, number=name_counts[name], start_time=t, end_time=end,
            start_pi=start_pi, end_pi=max(start_pi, next_section_pi - 1),
            string_mask=[0] * 36))
    sections.append(S.Section(
        name="noguitar", number=name_counts.get("noguitar", 0) + 1, start_time=end_t, end_time=song_length,
        start_pi=len(pi_times) - 1, end_pi=len(pi_times) - 1,
        string_mask=[0] * 36))

    sng_beats = []
    for t, index, beat_in in beats:
        # Measures count from 1, as EOF numbers them in the XML DLC Builder reads
        # (rs.c), so the first measure is odd and has no "even measure" bit.
        measure = index + 1
        mask = 0
        if beat_in == 0:
            mask = 1 | (2 if measure % 2 == 0 else 0)
        sng_beats.append(S.Beat(time=t, measure=measure, beat=beat_in,
                                phrase_iteration=_find_pi(pi_times, t, inclusive=False),
                                mask=mask))

    return _Arrangement(beats=beats, sng_beats=sng_beats, phrases=phrases,
                        phrase_iterations=phrase_iterations, pi_times=pi_times,
                        sections=sections, end_t=end_t,
                        events=_count_in(beats, grid.get("songStart")))


MIN_PHRASE_GAP = 2.0       # DLC Builder's PhraseGenerator: MinimumPhraseSeparation
MIN_NOGUITAR_GAP = 2.5     # ... MinimumNoGuitarPhraseLength


def _phrase_obstacles(entities: list, shape_info: dict) -> tuple[list, list]:
    """What an automatic phrase must not cut, as DLC Builder's PhraseGenerator
    avoids it, and where content starts (notes, chords and shapes).

    Spans: a single note's sustain; a linked note up to the end of the note it
    links to (a phrase on that note would break the link); a chord's hand shape,
    a run of the same chord as the export builds it or an editor shape.
    """
    spans = []
    for k, e in enumerate(entities):
        if e.chord_id == -1 and e.sustain > 0:
            spans.append((e.time, e.time + e.sustain))
        for s, _, n in e.notes:
            if n.get("linkNext") or n.get("slide") == "legato":
                target = next((f for f in entities[k + 1:] if any(x[0] == s for x in f.notes)), None)
                if target is not None:
                    spans.append((e.time, target.time + target.sustain))
    k = 0
    while k < len(entities):
        e = entities[k]
        if e.chord_id == -1 or e.shape_id:
            k += 1
            continue
        j = k + 1
        while j < len(entities) and not entities[j].shape_id and _repeats(entities[j], entities[j - 1], entities[j - 1]):
            j += 1
        spans.append((e.time, entities[j - 1].time + entities[j - 1].sustain))
        k = j
    spans += [(info["start"], info["end"]) for info in shape_info.values()]
    starts = sorted({e.time for e in entities} | {info["start"] for info in shape_info.values()})
    return spans, starts


def _automatic_sections(beats: list, start: float, end: float, spans=(), starts=()) -> list:
    """Sections without the editor's markers: DLC Builder's PhraseGenerator.

    A riff section every eight measures from `start` until `end`, moved off the spans it
    would cut (_phrase_obstacles) to the nearer side, and left out when that
    comes within 2 s of the section before. Where no note follows for 2.5 s
    the section is noguitar, and the next one starts on the next note. The
    first section stays on `start`, the measure of the first note.
    """
    def moved(t: float, earlier: bool) -> float:
        for _ in range(100):   # a safeguard against a loop, as DLC Builder has one
            span = next(((a, b) for a, b in spans if a < t - 1e-6 and b > t + 1e-6), None)
            if span is None:
                break
            t = span[0] if earlier else span[1]
        return t

    out = [(start, "riff")]
    count, resume = 0, None
    for t, _, beat_in in beats:
        if t < start - 1e-6:
            continue
        if t >= end - 1e-6:
            break
        if beat_in == 0 and resume is None:
            count += 1
        if count < SECTION_MEASURES + 1 and not (resume is not None and t >= resume - 1e-6):
            continue
        count = 1
        prev = out[-1][0]
        if resume is None:
            early, late = moved(t, True), moved(t, False)
            at = early if t - early < late - t else late
            if at - prev <= MIN_PHRASE_GAP:
                if late - prev <= MIN_PHRASE_GAP:
                    continue
                at = late
        else:
            at, resume = resume, None
        if at >= end - 1e-4:
            continue
        following = next((x for x in starts if x >= at - 1e-6), None)
        if following is None:
            name = "noguitar"
        elif following - at >= MIN_NOGUITAR_GAP:
            name, resume = "noguitar", following
        else:
            name = "riff"
        out.append((at, name))
    return out


def _count_in(beats: list, song_start) -> list[tuple[float, str]]:
    """EOF's count-in: the measure before the song's first beat, a high tick (B0)
    on its downbeat and low ticks (B1) on the rest (EOF menu/song.c, Add silence).

    Only in the leading silence the export puts in front (builder._grid_lead_in
    sets songStart); without it there is no measure before the song to tick in.
    """
    if not isinstance(song_start, (int, float)):
        return []
    at = next((m for t, m, b in beats if b == 0 and abs(t - song_start) < 1e-3), None)
    measure = [(t, b) for t, m, b in beats if at is not None and m == at - 1]
    if not measure or measure[0][1] != 0:
        return []
    return [(t, "B0" if b == 0 else "B1") for t, b in measure]


CROWD_EVENTS = ("e0", "e1", "e2", "E3", "D3", "E13")


def _crowd_events(authored, start_beat: float, first_note: float | None, song_length: float,
                  average_tempo: float) -> list[tuple[float, str]]:
    """The user's crowd events (EOF's Place RS Event), and DLC Builder's for what
    they leave out (CrowdEventAdder.fs): a crowd speed from the average tempo on
    the first beat, unless the user set one; intro applause (E3 0.6 s after the
    first note, E13 2.5 s later), unless the user set an E3; outro applause (D3
    9 s before the end, E13 at the end), unless the user set a D3."""
    events = []
    for raw in authored or []:
        t = _f(raw.get("t") if isinstance(raw, dict) else None, -1.0)
        code = str(raw.get("code") or "") if isinstance(raw, dict) else ""
        if t >= 0 and code in CROWD_EVENTS:
            events.append((t, code))
    codes = {code for _, code in events}
    if not codes & {"e0", "e1", "e2"}:
        speed = "e0" if average_tempo < 90 else "e1" if average_tempo < 170 else "e2"
        events.append((start_beat, speed))
    if "E3" not in codes:
        start = first_note + 0.6 if first_note is not None else start_beat
        events += [(start, "E3"), (start + 2.5, "E13")]
    if "D3" not in codes:
        events += [(max(0.0, song_length - 9.0), "D3"), (song_length, "E13")]
    return events


def _average_notes(arr: _Arrangement, per_pi: list) -> list:
    """Per phrase: the notes of its iterations, averaged over them."""
    total = [0.0] * len(arr.phrases)
    for pi, count in zip(arr.phrase_iterations, per_pi):
        total[pi.phrase_id] += count
    return [n / max(1, p.iteration_count) for n, p in zip(total, arr.phrases)]


def _phrase_differences(arr: _Arrangement, notes: list, fixes: list) -> None:
    """Phrases named alike should play alike: each iteration whose notes differ
    from the phrase's first is reported at its start ("phrase-differs").
    Compared in beats, so a tempo map that drifts does not count."""
    beat_times = [b[0] for b in arr.beats]

    def beat_of(t: float) -> float:
        k = max(0, min(len(beat_times) - 2, bisect.bisect_right(beat_times, t) - 1))
        span = beat_times[k + 1] - beat_times[k] if len(beat_times) > 1 else 1.0
        return k + (t - beat_times[k]) / (span or 1.0)

    played: dict[int, list] = {}
    for n in notes:
        played.setdefault(n.phrase_iteration_id, []).append(n)
    first: dict[int, tuple] = {}
    for k, pi in enumerate(arr.phrase_iterations):
        if arr.phrases[pi.phrase_id].iteration_count < 2:
            continue
        start = beat_of(pi.start_time)
        heard = tuple(sorted((round(beat_of(n.time) - start, 2), n.string, n.fret, n.chord_id)
                             for n in played.get(k, [])))
        if pi.phrase_id not in first:
            first[pi.phrase_id] = heard
        elif heard != first[pi.phrase_id]:
            fixes.append(("phrase-differs", pi.start_time))


def _hand_anchors(entities: list, shape_info: dict, capo: int, pi_times: list, fixes: list,
                  respect_changes: bool = False) -> list:
    """Rocksmith hand positions from the editor's: (time, fret, width), stamped on each entity.

    Every note arrives with the fret the fretboard's index finger stands on
    (`hand`, counted from the capo like `fret`). A position starts wherever that
    changes, and every phrase starts with one (EOFFixes.fixPhraseStartAnchors).
    Its width is four frets, or more when a note it covers reaches further, as EOF
    writes it. Two identical positions in a row are one, except at a phrase start
    (BasicFixes.removeRedundantAnchors). Notes with nothing fretted keep the hand
    where it is.

    A note without a hand (a spec not built by the editor) keeps the current one
    when it reaches, else puts the index on its lowest fret, and is counted in a
    warning: the export does not plan hands of its own.
    Saved change sequences also govern open strings and are kept across grip shapes.
    """
    floor = capo + 1
    changes: list[tuple[float, int]] = []
    cur = None
    seen_shapes: set = set()
    for e in entities:
        hands = [int(n["hand"]) for _, f, n in e.notes
                 if (respect_changes or f > 0) and isinstance(n.get("hand"), (int, float))]
        shape = shape_info.get(e.shape_id)
        first_of_shape = shape is not None and e.shape_id not in seen_shapes
        if shape is not None:
            seen_shapes.add(e.shape_id)
        # The hand holds a grip shape: it stays where the shape begins (I21). Where the
        # editor's hand moves inside one (a hand anchor, or the fingering), say so.
        if shape is not None and not first_of_shape and cur is not None and e.time > shape["start"] + 1e-6:
            if hands and min(max(floor, min(hands) + capo), MAX_FRET - ANCHOR_WIDTH + 1) != cur:
                fixes.append(("shape-hand", e.time))
            if not respect_changes or not hands or min(max(floor, min(hands) + capo), MAX_FRET - ANCHOR_WIDTH + 1) == cur:
                continue
        held = shape_info[e.shape_id]["frets"] if e.shape_id in shape_info else [f for _, f, _ in e.notes]
        fretted = [f for f in held if f > 0]
        if hands:
            fret = max(floor, min(hands) + capo)
        elif fretted:
            lo, hi = min(fretted), max(fretted)
            fret = cur if cur is not None and cur <= lo and hi - cur < 6 else max(floor, lo)
            fixes.append(("hand", e.time))
        else:
            fret = cur if cur is not None else floor
        fret = min(fret, MAX_FRET - ANCHOR_WIDTH + 1)
        if fret != cur:
            # A shape's hand is set where the shape begins, even when its first notes
            # are not played (an easier difficulty level): a hand moving inside a
            # held shape is I21.
            changes.append((shape["start"] if first_of_shape else e.time, fret))
            cur = fret

    anchors = _phrase_start_anchors([(t, fret, ANCHOR_WIDTH) for t, fret in changes], pi_times)
    phrase_times = set(pi_times)
    out: list[tuple[float, int, int]] = []
    for k, (t, fret, _) in enumerate(anchors):
        end = dd.ms(anchors[k + 1][0]) if k + 1 < len(anchors) else math.inf
        # In ms, like _find_pi: a note just before a phrase-start anchor is under it.
        reach = [f for e in entities if dd.ms(t) <= dd.ms(e.time) < end
                 for f in (shape_info[e.shape_id]["frets"] if e.shape_id in shape_info else [f for _, f, _ in e.notes])
                 if f > 0]
        width = max(ANCHOR_WIDTH, max(reach, default=0) - fret + 1)
        if out and out[-1][1:] == (fret, width) and t not in phrase_times:
            continue
        out.append((t, fret, width))
    for e in entities:
        active = next((a for a in reversed(out) if dd.ms(a[0]) <= dd.ms(e.time)), out[0] if out else None)
        if active:
            e.anchor_fret, e.anchor_width = active[1], active[2]
    return out


def _phrase_start_anchors(anchors: list, pi_times: list) -> list:
    """Every phrase starts with an anchor: EOFFixes.fixPhraseStartAnchors.

    DLC Builder applies this to every package it builds, even with its other
    improvements turned off: riff repeater and DD levels start playing at a
    phrase and need the hand position there. The anchor in force is copied to
    the phrase start; before the first anchor, the next one moves up to it (or
    is copied, when it already starts another phrase). The first and the END
    phrase are skipped, as there.
    """
    anchors = list(anchors)
    same = lambda a, b: abs(a - b) < 1e-5  # noqa: E731
    for t in pi_times[1:-1]:
        active = next((k for k in range(len(anchors) - 1, -1, -1) if anchors[k][0] <= t + 1e-5), None)
        if active is not None:
            if not same(anchors[active][0], t):
                anchors.insert(active + 1, (t, *anchors[active][1:]))
            continue
        if anchors:
            first = anchors[0]
            if any(same(first[0], p) for p in pi_times):
                anchors.insert(0, (t, *first[1:]))
            else:
                anchors[0] = (t, *first[1:])
    return anchors


def _chord_display(e: _Entity) -> str:
    """The editor's override for how a chord is drawn: "full" (EOF's Crazy),
    "repeat" (EOF's High Density), or "" to let the export decide."""
    return next((n["chordDisplay"] for _, _, n in e.notes if n.get("chordDisplay") in ("full", "repeat")), "")


def _chord_techniques(e: _Entity) -> bool:
    """A chord playing a technique of its own is drawn in full, as EOF does
    (eof_note_has_high_chord_density): a repeat would drop it, since only a full
    chord carries chord notes. Mutes and accents ride on the chord itself."""
    def has(n: dict) -> bool:
        fx = n.get("fx") or {}
        return bool((fx.get("hammer") and fx["hammer"] != "origin") or fx.get("vibrato")
                    or n.get("slide") or n.get("bend") or n.get("harmonic") or n.get("tremPick")
                    or n.get("slap") or n.get("linkNext"))
    return any(has(n) for _, _, n in e.notes)


def _mute_state(e: _Entity) -> tuple:
    return (all((n.get("fx") or {}).get("dead") for _, _, n in e.notes),
            all((n.get("fx") or {}).get("palmMute") for _, _, n in e.notes))


def _repeats(e: _Entity, last_chord, before) -> bool:
    """Whether chord `e` is drawn as a repeat of `last_chord`, the chord before it
    in its run or frame (`before` is the entity right before it), by EOF's rules
    (eof_note_has_high_chord_density): the same grip, and no mute starting or
    ending, no technique of its own, no slide on the note before. "full" and
    "repeat" in the editor override that.

    The repeat keeps its HighDensity bit, as the Toolkit builds it. DLC Builder
    drops it (FixHighDensity), but it also drops a repeat's chord notes, so a
    forced repeat with a technique could not be told from a full chord there."""
    if last_chord is None or e.chord_id != last_chord.chord_id:
        return False
    if _chord_display(e):
        return _chord_display(e) == "repeat"
    return (_mute_state(e) == _mute_state(last_chord) and not _chord_techniques(e)
            and not any(n.get("slide") for _, _, n in before.notes))


def _handshapes(entities: list, shape_info: dict, end_t: float, pi_times: list) -> tuple[list, list]:
    """Fingerprints (runs of the same chord) and arpeggios (editor Shapes).

    A chord in a run, handshape or arpeggio is drawn as a repeat (HighDensity)
    only when nothing about it changed since the chord before (_repeats).

    A run also stops at a phrase start, and its shape ends there: every phrase
    begins with an anchor (_phrase_start_anchors), and an anchor inside a held
    shape breaks it (DLC Builder's I21/I22). The first chord of the new phrase
    opens a fresh shape, the "crazy" chord EOF charters are told to set.
    """
    def phrase_of(t: float) -> int:
        return _find_pi(pi_times, t, inclusive=True)

    fingerprints: list[S.FingerPrint] = []
    k = 0
    while k < len(entities):
        e = entities[k]
        if e.chord_id == -1 or e.shape_id:
            k += 1
            continue
        run = [e]
        j = k + 1
        while (j < len(entities) and not entities[j].shape_id
               and phrase_of(entities[j].time) == phrase_of(e.time)
               and _repeats(entities[j], entities[j - 1], entities[j - 1])):
            run.append(entities[j])
            j += 1
        last = run[-1]
        end = last.time + max(last.sustain, 0.05) + 0.001
        if j < len(entities):
            end = min(end, entities[j].time - 0.001)
        end = min(end, end_t, next((t for t in pi_times if t > last.time + 1e-5), end_t))
        end = max(end, last.time + 0.02)
        fp_id = len(fingerprints)
        last_note_t = last.time + last.sustain
        fingerprints.append(S.FingerPrint(
            chord_id=e.chord_id, start_time=e.time, end_time=end,
            first_note_time=e.time,
            last_note_time=last_note_t if last_note_t < end else -1.0))
        for m, ent in enumerate(run):
            ent.finger_print = fp_id
            ent.first_in_shape = m == 0
        k = j

    # A user's arpeggio or handshape is one frame per phrase it spans: every phrase
    # starts with an anchor, and an anchor inside a held frame breaks it (I22). So
    # the frame is cut at each phrase start inside it, as a chord run is, and each
    # piece holds the same grip. The phrase's anchor then sits on a frame's start.
    arpeggios: list[S.FingerPrint] = []
    for shape_id, info in sorted(shape_info.items(), key=lambda item: item[1]["start"]):
        arpeggio = info["kind"] == "arpeggio"
        prints = arpeggios if arpeggio else fingerprints
        cuts = [t for t in pi_times if info["start"] + 1e-5 < t < info["end"] - 1e-5]
        bounds = [info["start"], *cuts, info["end"]]
        members = [ent for ent in entities if ent.shape_id == shape_id]
        for a, b in zip(bounds, bounds[1:]):
            inside = [ent for ent in members if a - 1e-5 <= ent.time < b - 1e-5]
            fp_id = len(prints)
            prints.append(S.FingerPrint(
                chord_id=info["chord_id"], start_time=a, end_time=b,
                first_note_time=inside[0].time if inside else a, last_note_time=-1.0))
            previous_chord = before = None
            for ent in inside:
                if arpeggio:
                    ent.arpeggio_print = fp_id
                else:
                    ent.finger_print = fp_id
                # A chord in the frame shows its panel by the same rules as a run.
                if ent.chord_id != -1:
                    ent.first_in_shape = not _repeats(ent, previous_chord, before)
                    previous_chord = ent
                before = ent
    # Handshapes were appended after the automatic runs; keep the list in time order
    # and point every entity at its fingerprint's new place.
    order = sorted(range(len(fingerprints)), key=lambda k: fingerprints[k].start_time)
    new_index = {old: new for new, old in enumerate(order)}
    for ent in entities:
        if ent.finger_print != -1:
            ent.finger_print = new_index[ent.finger_print]
    return [fingerprints[k] for k in order], arpeggios


def _shorten_handshapes(fingerprints: list, arpeggios: list, entities: list, beat_times: list) -> None:
    """DLC Builder's HandShapeAdjuster.shortenHandshapes: a shape ending closer to
    the next than a 32nd note (at the beat there) ends that far before it.

    Handshapes and arpeggios are one list there, walked in time order. A shorter
    minimum after a 32nd-note shape, a longer one after a sliding chord. A note
    the shape no longer reaches leaves it, as DLC Builder finds a note's shape by time.
    """
    def chord_slide_at(t: float) -> bool:
        return any(abs(e.time - t) < 1e-6 and e.chord_id != -1 and any(n.get("slide") == "legato" for _, _, n in e.notes)
                   for e in entities)

    shapes = sorted(fingerprints + arpeggios, key=lambda fp: fp.start_time)
    for prev, following in zip(shapes, shapes[1:]):
        if prev.end_time >= following.end_time:
            continue   # nested
        k = min(max(1, bisect.bisect_right(beat_times, prev.end_time)), len(beat_times) - 1)
        beat = beat_times[k] - beat_times[k - 1]
        n32 = beat / 8
        length = prev.end_time - prev.start_time
        if length <= n32:
            gap = beat / 12
        elif chord_slide_at(prev.start_time) and length > n32 * 4:
            gap = n32 * 2
        else:
            gap = n32
        if following.start_time - prev.end_time < gap:
            end = following.start_time - gap
            prev.end_time = end if end > prev.start_time else prev.start_time + length / 2
    for prints, attr in ((fingerprints, "finger_print"), (arpeggios, "arpeggio_print")):
        for e in entities:
            if getattr(e, attr) != -1 and e.time >= prints[getattr(e, attr)].end_time - 1e-9:
                setattr(e, attr, -1)


def _print_note_times(prints: list, notes: list) -> None:
    """A shape's first and last note time, as DLC Builder's convertHandshape finds
    them: every note inside its time, the last one's sustain included, or -1 when
    that reaches the shape's end (or nothing is inside)."""
    for fp in prints:
        inside = [n for n in notes if fp.start_time <= n.time < fp.end_time]
        if not inside:
            fp.first_note_time = fp.last_note_time = -1.0
            continue
        fp.first_note_time = inside[0].time
        end = inside[-1].time + inside[-1].sustain
        fp.last_note_time = end if end < fp.end_time else -1.0


def _ignored(e: _Entity, note: S.Note) -> bool:
    """BasicFixes.addIgnores: notes the game cannot score, left out of the score.

    Frets 23 and 24 are not detected reliably, nor is a 7th fret natural
    harmonic held on (DLC Builder's I13); and the user can leave out any note
    (EOF's Ignore status), which a ghost note gets. A chord is ignored when any of its notes is; its
    chord notes carry no flag of their own.
    """
    def unscorable(fret: int, n: dict) -> bool:
        harmonic = n.get("harmonic") and n.get("harmonic") not in ("pinch", "artificial")
        # A ghost note is played too quietly to detect: shown, not scored.
        ghost = (n.get("fx") or {}).get("ghost")
        return bool(n.get("ignore") or ghost) or fret >= 23 or (fret == 7 and harmonic and note.sustain > 0)
    return any(unscorable(fret, n) for _, fret, n in e.notes)


# Arrangement properties of a chord, as EOF writes them into the XML that DLC
# Builder reads (rs.c, the arrangementProperties pass; note.c, tuning.c). A
# fret-hand-muted string still counts as used, as there.

def _is_barre(e: _Entity) -> bool:
    """EOF's barre chord: the lowest fret again on a later string, with a higher
    fret between and no open string before that (eof_pro_guitar_note_is_barre_chord)."""
    frets = {s: (None if (n.get("fx") or {}).get("dead") else f) for s, f, n in e.notes}
    fretted = [f for s, f, _ in e.notes if f != 0]
    if len(fretted) < 2:
        return False
    lowest = min(fretted)
    strings = sorted(frets)
    k = next((i for i, s in enumerate(strings) if frets[s] == lowest), len(strings))
    while k < len(strings) and frets[strings[k]] == lowest:
        k += 1
    if k < len(strings) and frets[strings[k]] == 0:
        return False   # EOF: an open string right after the barre fret
    return any(frets[s] == lowest for s in strings[k:])


def _is_power_chord(template) -> bool:
    """Root and fifth, any octave or inversion: EOF's "5" chord, formula 1,5.

    EOF means this (rs.c: "the index of the power chord formula"), but checks
    index 27, which its chord table has long since moved to Maj7; the "5" is 36.
    """
    classes = {m % 12 for m in template.notes if m >= 0}
    if len(classes) != 2:
        return False
    a, b = sorted(classes)
    return b - a in (5, 7)


def _emit_notes(entities: list, chord_templates: list, arr: _Arrangement, is_bass: bool = False,
                keep: set | None = None, chord_notes: tuple | None = None, difficulty: int = 0) -> _Notes:
    """Entities -> SNG notes: masks, techniques, chord notes, arrangement flags.

    The longest stage, and the one that reads the most: anchors and fingerprints
    reach it stamped on the entities themselves rather than as parameters.

    A difficulty level holds only some phrase iterations (`keep`): the others
    are still read, so a slide or link finds the note the player sees after it,
    but make no notes. `chord_notes` is the (list, ids) the levels share.
    """
    chord_notes_list, chord_notes_ids = chord_notes if chord_notes is not None else ([], {})
    note_at: dict[int, int] = {}   # entity index -> its note's index
    anchor_exts: list[S.AnchorExtension] = []
    notes: list[S.Note] = []
    notes_per_pi = [0] * len(arr.pi_times)
    ignored_per_pi = [0] * len(arr.pi_times)
    arr_props = dict.fromkeys((
        "powerChords", "openChords", "doubleStops", "palmMutes", "harmonics",
        "pinchHarmonics", "hopo", "tremolo", "slides", "unpitchedSlides",
        "bends", "tapping", "vibrato", "fretHandMutes", "slapPop", "sustain",
        "nonStandardChords", "barreChords", "fifthsAndOctaves"), False)
    octaves = False   # bass: a chord of one pitch class (EOF's fifths and octaves)
    prev_note: S.Note | None = None
    dropped_slides_fx = []

    # string -> entity index of a legato Parent still waiting for its Child
    # (note_at turns it into the Parent's note index).
    link_parents: dict[int, int] = {}

    def next_on_string(idx: int, string: int) -> tuple[int, float, bool] | None:
        """(fret, time, whether it is part of a chord) of the next note on the string."""
        for e2 in entities[idx + 1:]:
            for s, f, _ in e2.notes:
                if s == string:
                    return f, e2.time, len(e2.notes) > 1
        return None

    def prev_on_string(idx: int, string: int) -> tuple[int, float] | None:
        """(fret, editor end time) of the previous note on the string."""
        for e2 in reversed(entities[:idx]):
            for s, f, n2 in e2.notes:
                if s == string:
                    return f, _f(n2.get("end"), e2.time)
        return None

    def techniques(n: dict, string: int, fret: int, sustain: float, time: float, idx: int) -> tuple:
        """HammerOn/PullOff/Slide/Bend/Slap/Pluck/Tap — shared by single notes and
        per-string chord notes (XmlToSngNote.fs applies this same set to both;
        Open/Sustain/PalmMute/Vibrato/etc are handled by _base_note_mask instead).
        """
        mask = 0
        slide_to = -1
        unpitch_to = -1
        bends: list[S.BendValue] = []
        max_bend = 0.0
        tap = slap = pluck = -1
        fx = n.get("fx") or {}

        # The note a hammer-on or pull-off lands on carries the flag; the one it
        # starts from is picked (a Guitar Pro "origin", web/guitar-pro-core.js).
        # A pull-off comes from a higher fret sounding right up to it on this
        # string, as the editor reads it (web/articulations.js hammerLink);
        # anything else is a hammer-on, from nowhere if nothing precedes it.
        if fx.get("hammer") and fx["hammer"] != "origin":
            prev = prev_on_string(idx, string)
            # Resolve once against the full chart. DD must not reinterpret a
            # retained technique after its original predecessor is removed.
            pull_off = n.setdefault("_ddPullOff", prev is not None and prev[0] > fret
                                    and abs(time - prev[1]) < 0.03)
            mask |= S.PULLOFF if pull_off else S.HAMMERON
            arr_props["hopo"] = True
        linked = False
        slide = n.get("slide")
        if n.get("linkNext"):
            # A note carried on by the next one on its string (a late slide or
            # vibrato, a held bend, or the editor's "Tie / link to next note"): it
            # runs exactly to it. An out-slide cannot be linked (I09), and a legato
            # slide makes its own link below.
            target = next_on_string(idx, string)
            if (target is not None and target[0] == fret and not target[2]
                    and slide not in ("outDown", "outUp")):
                sustain = target[1] - time
                mask |= S.PARENT | S.SUSTAIN
                link_parents[string] = idx
                linked = True
            elif slide != "legato":
                dropped_slides_fx.append(("link", time))
        if slide in ("shift", "legato", "outDown", "outUp") and fret == 0:
            # A slide needs a finger on the string: from an open string it goes nowhere.
            dropped_slides_fx.append(("slide-open", time))
        elif slide in ("shift", "legato"):
            # The target is the next onset, as the editor draws it (web/bend.js
            # slideTargets). A later note on this string after notes on others
            # used to be taken instead, sliding somewhere the editor never showed.
            onset = next((e2.time for e2 in entities[idx + 1:] if e2.time > time + 1e-4), None)
            target = next_on_string(idx, string)
            if target is not None and onset is not None and target[1] > onset + 1e-4:
                target = None
            original_target = n.setdefault("_ddSlideTarget", target)
            # Shift slides retain their authored destination even if that
            # note is absent. A legato slide also needs its actual child.
            target = (None if slide == "legato" and target != original_target
                      else original_target)
            if target is not None and target[0] != fret and target[0] > 0:
                sustain = max(sustain, SUSTAIN_MIN)
                mask |= S.SLIDE | S.SUSTAIN
                slide_to = target[0]
                arr_props["slides"] = True
                if slide == "legato":
                    # Held right up to the target, gap or overlap in the editor
                    # notwithstanding: the game only links a Child that starts
                    # where its Parent's sustain ends.
                    sustain = target[1] - time
                    mask |= S.PARENT
                    link_parents[string] = idx
            else:
                dropped_slides_fx.append(("slide", time))
        elif slide in ("outDown", "outUp"):
            sustain = max(sustain, SUSTAIN_MIN)
            mask |= S.UNPITCHEDSLIDE | S.SUSTAIN
            # Rocksmith can't resolve an unpitched slide that lands exactly on the
            # open fret (0) — it's a documented CDLC charting gotcha (EOF warns on
            # it) and renders wrong in-game, so floor at fret 1 instead. The high
            # end has the mirror issue (exceeding the neck's fret limit), so it
            # stays clamped at MAX_FRET.
            span = max(1, round(_f(n.get("slideFrets")) or 5))   # web/bend.js SLIDE_FRETS
            unpitch_to = max(1, fret - span) if slide == "outDown" else min(MAX_FRET, fret + span)
            arr_props["unpitchedSlides"] = True
            # An anchor where the slide ends may not show in the game (I23), and
            # anchors sit on note onsets and phrase starts. End a little before.
            later = itertools.takewhile(lambda t: t < time + sustain + 0.004,
                                        (e2.time for e2 in entities[idx + 1:]))
            for boundary in [*later, *(t for t in arr.pi_times if t > time)]:
                if abs(time + sustain - boundary) < 0.004 and boundary - time > 0.02:
                    sustain = boundary - time - 0.01
        if n.get("bend"):
            if not linked:   # a linked tail must end where its Child starts
                sustain = max(sustain, 0.2)
            mask |= S.BEND | S.SUSTAIN
            bends, max_bend = _bend_curve(n, time, sustain)
            arr_props["bends"] = True
        slap_kind = n.get("slap")
        if slap_kind == "slap":
            mask |= S.SLAP
            slap = 1
            arr_props["slapPop"] = True
        elif slap_kind == "pop":
            mask |= S.PLUCK
            pluck = 1
            arr_props["slapPop"] = True
        elif slap_kind == "tap":
            mask |= S.TAP
            tap = 1
            arr_props["tapping"] = True

        return mask, sustain, slide_to, unpitch_to, bends, max_bend, tap, slap, pluck

    for idx, e in enumerate(entities):
        pi_id = _find_pi(arr.pi_times, e.time, inclusive=True)
        if keep is not None and pi_id not in keep:
            # Not in this level: a kept note carried on into it carries on into nothing.
            for s, _, _ in e.notes:
                lost = link_parents.pop(s, None)
                if lost in note_at:
                    notes[note_at[lost]].mask &= ~S.PARENT
            continue
        sec = arr.sections[_find_section(arr.sections, e.time)]
        anchor_fret = e.anchor_fret
        anchor_width = e.anchor_width

        if e.chord_id == -1:
            string, fret, n = e.notes[0]
            sustain = e.sustain
            parent = note_at.get(link_parents.pop(string, -1), -1)
            mask, vibrato = _base_note_mask(n, fret, sustain)
            mask |= S.SINGLE
            if parent != -1:
                mask |= S.CHILD
            extra, sustain, slide_to, unpitch_to, bends, max_bend, tap, slap, pluck = techniques(
                n, string, fret, sustain, e.time, idx)
            mask |= extra
            if mask & S.SLIDE:
                anchor_exts.append(S.AnchorExtension(beat_time=e.time + sustain, fret=slide_to))

            if e.arpeggio_print != -1:
                mask |= S.ARPEGGIO
            note = S.Note(
                mask=mask, time=e.time, string=string, fret=fret,
                anchor_fret=anchor_fret, anchor_width=anchor_width,
                phrase_id=arr.phrase_iterations[pi_id].phrase_id, phrase_iteration_id=pi_id,
                parent_prev_note=parent,
                slide_to=slide_to, slide_unpitch_to=unpitch_to,
                tap=tap, slap=slap, pluck=pluck, vibrato=vibrato,
                sustain=sustain, max_bend=max_bend, bend_values=bends,
                finger_print_id=(e.finger_print, e.arpeggio_print),
            )
            sec.string_mask[difficulty] |= 1 << string
        else:
            # chord: template-level mask + optional per-string chord notes
            sustain = e.sustain
            for s, _, _ in e.notes:
                link_parents.pop(s, None)      # a chord is never a Child
            template = chord_templates[e.chord_id]
            cn_id = -1
            include_chord_notes = (e.first_in_shape or e.arpeggio_print != -1 or _chord_techniques(e)
                                   or any(n.get("slide") == "legato" for _, _, n in e.notes))
            if include_chord_notes:
                # 6, not n_str: the SNG ChordNotes struct is a fixed uint32[6]
                # regardless of instrument (see sng.py), so a bass chord leaves
                # the last two slots at their unused defaults.
                cn_mask = [0] * 6
                cn_vib = [0] * 6
                cn_slide = [-1] * 6
                cn_unpitch = [-1] * 6
                cn_bend = [[] for _ in range(6)]
                # Limitation: sustain floor accumulates across strings in one pass —
                # an earlier string's bend curve can end up timed against a sustain
                # that a later string still extends. Same simultaneous onset either
                # way, so the skew is sub-frame and inaudible.
                for s, fret, n in e.notes:
                    m, vib = _base_note_mask(n, fret, sustain)
                    extra, sustain, slide_to, unpitch_to, bends, _, _, _, _ = techniques(
                        n, s, fret, sustain, e.time, idx)
                    cn_mask[s] = m | extra
                    cn_vib[s] = vib
                    cn_slide[s] = slide_to
                    cn_unpitch[s] = unpitch_to
                    cn_bend[s] = bends
                if any(cn_mask):
                    cn = S.ChordNotes(mask=cn_mask, slide_to=cn_slide,
                                      slide_unpitch_to=cn_unpitch, vibrato=cn_vib,
                                      bend_data=cn_bend)
                    cn_id = chord_notes_ids.setdefault(cn.key(), len(chord_notes_list))
                    if cn_id == len(chord_notes_list):
                        chord_notes_list.append(cn)

            mask = S.CHORD
            if sum(1 for f in template.frets if f != -1) == 2:
                mask |= S.DOUBLESTOP
            # EOF's chord properties (see _is_barre). Its double stop is two
            # neighbouring strings; DLC Builder's mask above takes any two.
            strings = sorted(s for s, _, _ in e.notes)
            if len(strings) == 2 and strings[1] - strings[0] == 1:
                arr_props["doubleStops"] = True
            if not template.name:
                arr_props["nonStandardChords"] = True
            arr_props["barreChords"] |= _is_barre(e)
            arr_props["powerChords"] |= _is_power_chord(template)
            sounding = {template.notes[s] % 12 for s, _, n in e.notes
                        if template.notes[s] >= 0 and not (n.get("fx") or {}).get("dead")}
            octaves |= is_bass and len(sounding) == 1
            if sustain > 0:
                mask |= S.SUSTAIN
            if cn_id != -1:
                mask |= S.CHORDNOTES
                if any(m & S.PARENT for m in chord_notes_list[cn_id].mask):
                    mask |= S.PARENT
            if e.arpeggio_print != -1:
                mask |= S.ARPEGGIO
            if e.first_in_shape and _chord_display(e) != "repeat":
                mask |= S.CHORDPANEL
            else:
                mask |= S.HIGHDENSITY
            if all((n.get("fx") or {}).get("palmMute") for _, _, n in e.notes):
                mask |= S.PALMMUTE
            if all((n.get("fx") or {}).get("dead") for _, _, n in e.notes):
                mask |= S.FRETHANDMUTE
            if any((n.get("fx") or {}).get("accent") for _, _, n in e.notes):
                mask |= S.ACCENT
            if any(f == 0 and not (n.get("fx") or {}).get("dead") for _, f, n in e.notes):
                arr_props["openChords"] = True

            note = S.Note(
                mask=mask, time=e.time, string=-1, fret=-1,
                anchor_fret=anchor_fret, anchor_width=anchor_width,
                chord_id=e.chord_id, chord_notes_id=cn_id,
                phrase_id=arr.phrase_iterations[pi_id].phrase_id, phrase_iteration_id=pi_id,
                finger_print_id=(e.finger_print, e.arpeggio_print),
                pick_direction=-1, sustain=sustain,
            )
            for s, fret, _ in e.notes:
                sec.string_mask[difficulty] |= 1 << s

        if _ignored(e, note):
            note.mask |= S.IGNORE
            ignored_per_pi[pi_id] += 1
        m = note.mask
        if note.chord_id != -1:
            # A chord plays its strings' techniques too, as EOF counts them.
            for s, fret, n in e.notes:
                m |= _base_note_mask(n, fret, 0.0)[0] & ~(S.OPEN | S.MUTE)
        arr_props["palmMutes"] |= bool(m & S.PALMMUTE)
        arr_props["fretHandMutes"] |= bool(m & (S.MUTE | S.FRETHANDMUTE))
        arr_props["harmonics"] |= bool(m & S.HARMONIC)
        arr_props["pinchHarmonics"] |= bool(m & S.PINCHHARMONIC)
        arr_props["tremolo"] |= bool(m & S.TREMOLO)
        arr_props["vibrato"] |= bool(m & S.VIBRATO)
        # EOF: a sustained single note; a chord's sustain does not count.
        arr_props["sustain"] |= bool(note.chord_id == -1 and m & S.SUSTAIN)

        # numbered-fret flag: on first note and on anchor changes (never on opens)
        if note.fret != 0 and (prev_note is None or prev_note.anchor_fret != note.anchor_fret):
            note.flags = 1
        note.hash = zlib.crc32(struct.pack(
            "<IiiiiI", note.mask, int(note.time * 1000), note.string, note.fret,
            note.chord_id, int(note.sustain * 1000))) & 0xFFFFFFFF
        notes_per_pi[pi_id] += 1
        prev_note = note
        note_at[idx] = len(notes)
        notes.append(note)

    # The ceiling is int16: the note-link fields below (next_iter_note,
    # prev_iter_note, parent_prev_note) are signed 16-bit indices INTO this
    # array, so beyond 32,767 a link silently wraps negative and the game reads
    # the wrong note. 32,000 leaves headroom. See the note record in sng.py.
    if len(notes) > 32000:
        raise ExportError("note-limit", f"The export contains {len(notes)} notes. The export limit is 32,000 notes per arrangement. Remove notes or reduce the use of trills and ornaments.")

    # intra-phrase-iteration note linkage (int16 indices into the notes array)
    for k, note in enumerate(notes):
        if k > 0 and notes[k - 1].phrase_iteration_id == note.phrase_iteration_id:
            note.prev_iter_note = k - 1
        if k + 1 < len(notes) and notes[k + 1].phrase_iteration_id == note.phrase_iteration_id:
            note.next_iter_note = k + 1

    if is_bass:
        # EOF: on bass, double stops and octaves are reported as one property.
        arr_props["fifthsAndOctaves"] = arr_props["doubleStops"] or octaves
        arr_props["doubleStops"] = False

    return _Notes(notes=notes, chord_notes=chord_notes_list, anchor_extensions=anchor_exts,
                  arr_props=arr_props, per_pi=notes_per_pi, ignored_per_pi=ignored_per_pi,
                  dropped_slides=dropped_slides_fx)


def _level(entities: list, shape_info: dict, templates: list, arr: _Arrangement, capo: int,
           is_bass: bool, fixes: list, chord_notes: tuple, keep: set | None = None,
           difficulty: int = 0) -> tuple[S.Level, _Notes]:
    """Hand positions, grip shapes and notes of one difficulty level.

    `keep`: the phrase iterations this level holds (all when None). The others
    are part of `entities` all the same, as the player sees them at this level,
    so what is kept is placed against them; their own shapes, anchors and notes
    are left out.
    """
    anchors_raw = (arr.hand_anchors if arr.hand_anchors is not None
                   else _hand_anchors(entities, shape_info, capo, arr.pi_times, fixes))
    if arr.hand_anchors is not None:
        for entity in entities:
            active = next((a for a in reversed(anchors_raw) if dd.ms(a[0]) <= dd.ms(entity.time)),
                          anchors_raw[0] if anchors_raw else None)
            if active:
                entity.anchor_fret, entity.anchor_width = active[1], active[2]
    fingerprints, arpeggios = _handshapes(entities, shape_info, arr.end_t, arr.pi_times)
    _shorten_handshapes(fingerprints, arpeggios, entities, [b[0] for b in arr.beats])
    if keep is not None:
        in_level = lambda t: _find_pi(arr.pi_times, t, inclusive=True) in keep  # noqa: E731
        anchors_raw = [a for a in anchors_raw if in_level(a[0])]
        fingerprints = _kept_prints(fingerprints, entities, "finger_print", in_level)
        arpeggios = _kept_prints(arpeggios, entities, "arpeggio_print", in_level)
    emitted = _emit_notes(entities, templates, arr, is_bass=is_bass, keep=keep, chord_notes=chord_notes,
                          difficulty=difficulty)
    notes = emitted.notes
    _print_note_times(fingerprints, notes)
    _print_note_times(arpeggios, notes)

    sng_anchors = []
    for k, (t, fret, width) in enumerate(anchors_raw):
        end = anchors_raw[k + 1][0] if k + 1 < len(anchors_raw) else arr.pi_times[-1]
        in_range = [i for i, n in enumerate(notes) if dd.ms(t) <= dd.ms(n.time) < dd.ms(end)]
        if in_range:
            first_nt = notes[in_range[0]].time
            # DLC Builder's convertAnchor: after a slide that ends by the anchor's start
            # (its target note's place), the anchor's first note time is its start.
            # Its test is one-sided, so any earlier slide not reaching past the start counts.
            prev = notes[in_range[0] - 1] if in_range[0] else None
            if prev is not None and prev.mask & S.SLIDE and prev.time + prev.sustain - t < 0.001:
                first_nt = t
            last = notes[in_range[-1]]
            last_nt = last.time if (last.mask & (S.SLIDE | S.PARENT)) else last.time + last.sustain
        else:
            first_nt, last_nt = S.UNINIT_FIRST_NOTE, S.UNINIT_LAST_NOTE
        sng_anchors.append(S.Anchor(
            start_time=t, end_time=end, first_note_time=first_nt, last_note_time=last_nt,
            fret=fret, width=width,
            phrase_iteration_id=_find_pi(arr.pi_times, t, inclusive=True)))

    level = S.Level(
        difficulty=difficulty,
        anchors=sng_anchors,
        anchor_extensions=emitted.anchor_extensions,
        handshapes=fingerprints,
        arpeggios=arpeggios,
        notes=notes,
        average_notes_per_iteration=_average_notes(arr, emitted.per_pi),
        notes_in_pi_excl_ignored=[a - b for a, b in zip(emitted.per_pi, emitted.ignored_per_pi)],
        notes_in_pi_all=list(emitted.per_pi),
    )
    return level, emitted


def _kept_prints(prints: list, entities: list, attr: str, in_level) -> list:
    """The shapes a level keeps, and its entities pointed at their new places."""
    index = {}
    kept = []
    for k, fp in enumerate(prints):
        if in_level(fp.start_time):
            index[k] = len(kept)
            kept.append(fp)
    for e in entities:
        if getattr(e, attr) != -1:
            setattr(e, attr, index.get(getattr(e, attr), -1))
    return kept


def compile_track(track: dict, grid: dict, song_length: float,
                  section_markers: list | None = None,
                  phrase_boundaries: list | None = None,
                  song_end: float | None = None,
                  dynamic_difficulty: bool = False) -> Compiled:
    """Run the five stages, then assemble the SNG.

    The stages are a straight pipeline, each named for what it produces. The
    assembly below was the sixth section of the original 617-line function and
    stayed here rather than becoming a seventh helper: it is not a stage, it is
    the thing that reads every stage's output at once, which is exactly what a
    function body is for.
    """
    warnings: list[str] = []
    fixes: list = []   # (code, time): what the export changed on a note (checker.FIXED)
    tuning_hi_lo = [int(p) for p in track.get("tuning") or []]
    n_str = len(tuning_hi_lo)
    if n_str < 4 or n_str > 6:
        raise ExportError("string-count", f"Rocksmith needs a layer with 4 to 6 strings. This layer has {n_str} strings.")
    tuning_low = list(reversed(tuning_hi_lo))  # index 0 = lowest string

    capo = max(0, int(track.get("capo") or 0))
    # Grip-only notes are never played, so no grace note, slide-in or link is made from them.
    grip_only = [n for n in track.get("notes") or [] if n.get("gripOnly")]
    # noteStart: the editor note each exported note comes from. Grace notes, slide-ins
    # and late effects add notes and pieces that start elsewhere; a problem found on
    # one is reported at the editor's note (editor_time), where the editor finds it.
    played = [{**n, "noteStart": _f(n.get("start")),
               "ignore": bool(n.get("ignore") or (n.get("fx") or {}).get("ghost"))} for n in track.get("notes") or [] if not n.get("gripOnly")]
    notes = _add_grace_notes(played, grid, fixes)
    notes = _add_slide_ins(notes, grid, fixes, capo)
    notes = _trill_as_hammers(_whammy_as_official(notes), grid, fixes)
    notes = _pick_slides(_ornament_as_hammers(notes, grid, fixes), capo)
    notes = _link_bend_continuations(_split_late_effects(notes, fixes))
    onsets = {round(_f(n.get("start")) * 1000) for n in notes if abs(_f(n.get("start")) - n["noteStart"]) < 1e-6}
    # A time an editor note also starts at stays that note's.
    origins = {ms: n["noteStart"] for n in notes
               if (ms := round(_f(n.get("start")) * 1000)) not in onsets}
    track = {**track, "notes": notes + grip_only}
    voicing = _voiced_entities(track, n_str, tuning_low, warnings, fixes,
                               _sustain_rule(grid, song_length), capo)
    entities = voicing.entities
    _leave_note_gaps(entities, grid)
    audio_end = song_length
    # The song ends with the audio, never after it: EOF writes the shorter of
    # audio and chart, or the chart does not reach an end in the game. Notes past
    # the audio are reported (I39), not covered. Only without a known audio length
    # (the live check before any audio) does the chart set it.
    if audio_end <= voicing.first_t:
        song_length = voicing.last_end + 0.5

    arr = _beats_phrases_sections(grid, song_length, section_markers, phrase_boundaries,
                                  voicing.first_t, voicing.last_end, warnings,
                                  song_end=audio_end if song_end is None else song_end,
                                  obstacles=_phrase_obstacles(entities, voicing.shape_info))
    if track.get("handAnchorVersion") == 1:
        arr.hand_anchors = _hand_anchors(entities, voicing.shape_info, capo, arr.pi_times, fixes,
                                        respect_changes=True)

    chord_notes = ([], {})
    level, emitted = _level(entities, voicing.shape_info, voicing.chord_templates, arr, capo,
                            n_str == 4, fixes, chord_notes)
    notes = level.notes
    _phrase_differences(arr, notes, fixes)
    _carry_string_masks(arr.sections, 1)

    metadata = S.MetaData(
        max_notes_and_chords=float(len(notes)),
        max_notes_and_chords_real=float(len(notes) - sum(emitted.ignored_per_pi)),
        points_per_note=100_000.0 / max(1, len(notes)),
        first_beat_length=arr.beats[1][0] - arr.beats[0][0],
        start_time=arr.beats[0][0],
        last_conversion_date_time=_conversion_stamp(),
        song_length=song_length,
        first_note_time=voicing.first_t,
        capo_fret_id=capo if capo > 0 else -1,
    )

    # EOF's averageTempo, which DLC Builder copies to the manifest: 60 s over the
    # span divided by the number of beats (not of the gaps between them).
    duration = arr.beats[-1][0] - arr.beats[0][0]
    average_tempo = len(arr.beats) / duration * 60.0 if duration > 0 else 120.0
    sng_obj = S.SNG(
        beats=arr.sng_beats,
        phrases=arr.phrases,
        chords=voicing.chord_templates,
        chord_notes=chord_notes[0],
        phrase_iterations=arr.phrase_iterations,
        events=sorted(arr.events + _crowd_events(
            track.get("crowdEvents"), arr.beats[0][0], voicing.first_t if entities else None,
            song_length, average_tempo), key=lambda e: e[0]),
        # No DNA (riff/chord/solo regions): official songs carry it as dna_* events,
        # which EOF never writes, so DLC Builder and the Toolkit leave it empty and
        # nobody has found what the game does with it. A blanket "riff" was a guess.
        dnas=[],
        sections=arr.sections,
        levels=[level],
        metadata=metadata,
    )

    compiled = Compiled(sng=sng_obj, note_count=len(notes), arr_props=emitted.arr_props,
                        average_tempo=average_tempo, warnings=warnings, origins=origins)
    compiled.fixes = sorted(dict.fromkeys((code, compiled.editor_time(t)) for code, t in
                                          fixes + [("I29", t) for t in voicing.dead_left_out]
                                          + emitted.dropped_slides), key=lambda f: f[1])
    if dynamic_difficulty:
        compiled.dd_sng, compiled.note_counts = _difficulty_levels(
            sng_obj, voicing, arr, capo, n_str == 4, chord_notes)
    return compiled


def _hopo_lands(entities: list, i: int) -> bool:
    """Whether hammer-on or pull-off `entities[i]` comes right after a note on its
    own fret, nothing else picked between: the check's I31, rule for rule."""
    e = entities[i]
    string, fret, n = e.notes[0]
    if e.chord_id != -1 or not ((n.get("fx") or {}).get("hammer") and n["fx"]["hammer"] != "origin"):
        return False
    prev = chord_before = None
    for x in reversed(entities[:i]):
        if abs(x.time - e.time) < 1e-6:
            continue
        if x.chord_id != -1:
            if chord_before is None and any(s == string for s, _, _ in x.notes):
                chord_before = x
            continue
        if x.notes[0][0] != string:
            return False   # another string picked between
        prev = x
        break
    if chord_before is not None and (prev is None or chord_before.time > prev.time):
        return next(f for s, f, _ in chord_before.notes if s == string) == fret
    if prev is None:
        return False
    # A pitched slide ends on the next note on its string, this one
    # (_emit_notes drops a slide to an open string).
    return prev.notes[0][1] == fret or (prev.notes[0][2].get("slide") in ("shift", "legato") and fret > 0)


def _drop_same_fret_hopos(view: list, authored: set) -> None:
    """A level cannot be fixed by hand, so it must not carry what the check
    reports. With notes left out, a hammer-on or pull-off can come right after
    a note on its own fret (I31); it is played as a picked note on that level.
    One the chart itself has (`authored`) stays: the user sees that warning."""
    for i, e in enumerate(view):
        if (round(e.time, 4), e.notes[0][0]) not in authored and _hopo_lands(view, i):
            string, fret, n = e.notes[0]
            view[i] = copy.copy(e)
            view[i].notes = [(string, fret, {**n, "fx": {k: v for k, v in n["fx"].items() if k != "hammer"}})]


def _difficulty_levels(full: S.SNG, voicing: _Voicing, arr: _Arrangement, capo: int,
                       is_bass: bool, chord_notes: tuple) -> tuple[S.SNG, tuple]:
    """The chart with easier levels (dd.py), and its notes at the hero levels.

    Each phrase iteration is levelled on its own; iterations of one phrase all
    get the most levels any of them needs, as a phrase has one maxDifficulty.
    Level d holds every iteration with more than d levels, and is built against
    the others at their own top level, which is what the player sees beside it.
    """
    entities = voicing.entities
    templates = dd.Templates(voicing.chord_templates)
    # Own sections: each level marks its strings in its own mask slot, and the
    # full chart already filled slot 0 of the shared ones.
    arr = dataclasses.replace(arr, sections=[dataclasses.replace(s, string_mask=[0] * 36)
                                             for s in arr.sections])
    pis = arr.phrase_iterations
    by_pi: list[list] = [[] for _ in pis]
    for e in entities:
        by_pi[_find_pi(arr.pi_times, e.time, inclusive=True)].append(e)

    def beats_in(k: int) -> list:
        return [(t, beat_in == 0) for t, _, beat_in in arr.beats if pis[k].start_time <= t < pis[k].end_time]

    own = [dd.level_count(by_pi[k], templates.list, [(dd.ms(t), m) for t, m in beats_in(k)],
                          dd.ms(pis[k].start_time), dd.ms(pis[k].end_time)) for k in range(len(pis))]
    per_phrase: dict[int, int] = {}
    for k, pi in enumerate(pis):
        per_phrase[pi.phrase_id] = max(per_phrase.get(pi.phrase_id, 1), own[k])
    counts = [per_phrase[pi.phrase_id] for pi in pis]
    levels_of = [dd.generate(by_pi[k], counts[k], templates, beats_in(k), pis[k].start_time, pis[k].end_time)
                 for k in range(len(pis))]
    max_chord = [dd.max_chord_strings(by_pi[k], templates.list) for k in range(len(pis))]

    shape_cache: dict[tuple, dict | None] = {}
    authored_hopos = {(round(e.time, 4), e.notes[0][0]) for i, e in enumerate(entities) if _hopo_lands(entities, i)}

    def shape_view(view: list, d: int) -> dict:
        out = {}
        for sid, info in voicing.shape_info.items():
            home = _find_pi(arr.pi_times, info["start"], inclusive=True)
            level = min(d, counts[home] - 1)
            if level == counts[home] - 1:
                out[sid] = info
                continue
            if (sid, level) not in shape_cache:
                shape_cache[(sid, level)] = dd.shape_at_level(
                    info, [e for e in entities if e.shape_id == sid], [e for e in view if e.shape_id == sid],
                    (level + 1) / counts[home], max_chord[home], templates)
            if shape_cache[(sid, level)] is not None:
                out[sid] = shape_cache[(sid, level)]
        return out

    levels, per_pi = [], []
    for d in range(max(counts)):
        view = []
        for k in range(len(pis)):
            for e in levels_of[k][min(d, counts[k] - 1)]:
                v = copy.copy(e)
                v.finger_print = v.arpeggio_print = -1
                v.first_in_shape = False
                view.append(v)
        shapes = shape_view(view, d)
        for v in view:
            if v.shape_id is not None and v.shape_id not in shapes:
                v.shape_id = None
        _drop_same_fret_hopos(view, authored_hopos)
        keep = {k for k in range(len(pis)) if counts[k] > d}
        level, emitted = _level(view, shapes, templates.list, arr, capo, is_bass, [], chord_notes, keep, d)
        levels.append(level)
        per_pi.append(emitted.per_pi)

    _carry_string_masks(arr.sections, len(levels))
    heroes = [dd.hero_levels(c - 1) for c in counts]
    phrases = [dataclasses.replace(p, max_difficulty=per_phrase.get(k, 1) - 1) for k, p in enumerate(full.phrases)]
    iterations = [dataclasses.replace(pi, difficulty=heroes[k]) for k, pi in enumerate(pis)]
    note_counts = tuple(sum(per_pi[heroes[k][h]][k] for k in range(len(pis))) for h in range(3))
    shipped = dataclasses.replace(
        full, phrases=phrases, phrase_iterations=iterations, levels=levels, chord_notes=chord_notes[0],
        sections=arr.sections,
        metadata=dataclasses.replace(full.metadata, max_difficulty=len(levels) - 1))
    return shipped, note_counts
