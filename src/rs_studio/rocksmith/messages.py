"""Stable IDs for export warnings, with text based on ASD-STE100.

WarningMessage remains a string for existing export headers and CLI callers.
The live check also exposes its ID and help as structured data.
"""

# Technical names (Rocksmith, tuning offset, phrase, and tone preset) retain
# their product meanings. Use short sentences and direct instructions.
MESSAGES = {
    'tuning-octave': ('Tuning offset {offset:+d} changed to {reduced:+d}',
            "The tuning moves by full octaves."),
    'bass-reference': ('Low bass tuning uses a lower tuning reference',
            'The export does this for low bass. The pitch does not change.'),
    'tone-unknown': ('Tone switch skipped: unknown preset {preset}',
            'Select another preset.'),
    'tone-outside-song': ('Tone switch skipped at {time:.3f}s',
            'Move the switch into the song.'),
    'section-unknown': ('Section type changed to riff: {name}',
            'The export uses Riff.'),
    'section-snapped': ('Section moved to a measure boundary: {name}',
            'The export moves it to the nearest bar start.'),
    'section-collision': ('Only the last section at {time:.3f}s is exported',
            'Use one section marker per bar.'),
    'phrase-snapped': ('Phrase boundary moved from {time:.3f}s',
            'The export moves it to the nearest beat.'),
    'multiple-lanes': ('Only one layer is exported: {name}',
            'Select an arrangement for each layer.'),
    'metadata-characters': ('Characters removed from {field}: {characters}',
            'Replace the characters, or add a Latin spelling.'),
    'japanese-characters': ('Characters removed from Japanese {field}: {characters}',
            'Replace these characters.'),
    'difficulty-reduced': ('{arrangement}: fewer difficulty levels in {phrases}',
            'Players can lose saved progress for these phrases.'),
}


# What the export settles with nothing lost or to decide: said as a note, so the
# export window does not stop for it.
NOTE_IDS = {'export.tuning-octave', 'export.bass-reference', 'export.section-unknown'}


class WarningMessage(str):
    def __new__(cls, id: str, title: str, help: str, time: float | None = None, target: str | None = None):
        if not title.startswith("Rocksmith: "):
            title = f"Rocksmith: {title}"
        message = super().__new__(cls, title)
        message.id = id
        message.help = help
        message.time = time
        message.target = target
        return message

    def as_issue(self, lead: float = 0) -> dict:
        tone = 'note' if self.id in NOTE_IDS else 'warning'
        return {'id': self.id, 'title': str(self), 'help': self.help, 'tone': tone,
                'time': None if self.time is None else self.time - lead,
                **({'target': self.target} if self.target else {})}


def warning(kind: str, *, at: float | None = None, target: str | None = None, **values) -> WarningMessage:
    title, help = MESSAGES[kind]
    return WarningMessage(f'export.{kind}', title.format(**values), help, at, target)


class ExportError(ValueError):
    """A compilation failure with an ID independent of its explanation."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.id = f'export.{kind}'
