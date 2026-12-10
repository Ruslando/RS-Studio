"""Rocksmith 2014 CDLC (.psarc) export.

Compiles the editor's tab spec straight into a playable PC CDLC — arrangement
SNG, manifests, aggregate graph, xblock, album art, soundbanks — with the
external WAV -> .wem step handled by Wwise on Windows or wwise-wem on
Linux. The Linux route is experimental until checked in Rocksmith 2014.

Binary formats transcribed from the MIT-licensed Rocksmith2014.NET sources
(iminashi/Rocksmith2014.NET); res/ carries its flat-model files, Wwise project
templates and default tones. See docs/rocksmith-format-reference.md.
"""


# Here, not in builder.py: the server needs it without loading cryptography/PIL.
def version_number(value) -> int | float | None:
    """A package version: from 1, at most one decimal place. A whole one is an int, never "2.0"."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    if not (1 <= value < float("inf") and value == round(value, 1)):
        return None
    return int(value) if value == int(value) else value
