# Sound presets

Most presets come from a database that is downloaded on first use (see
[Tone presets](../docs/sound-designer.md)); this folder is for your own tone files.
Add JSON tone files to `presets/sounds` in the RS Studio data directory, then
open **Settings → Tone presets**.
The folder is read when the editor opens; there is no manual reload action.
Bootstrap installs use their persistent data directory; portable builds use the
folder beside the executable. Nothing is copied there for you; files an earlier
version placed there are yours now.

Supported JSON: a single DLC Builder-style tone, an array of tones, or the
versioned RS Studio library from earlier versions. A file can contain
1–100 tones and must be no larger than 1 MiB. Up to 256 JSON files are read.
A tone may carry an `Artist` string, which the preset list shows and searches.
Invalid files are reported individually and are not silently corrected.
The folder is read without executing files. XML and PSARC import are not supported.

**Import preset** adds files to the current editing draft. **Apply** keeps
them in your preset library; closing with **×** discards that import. Importing identical
settings again skips duplicates. Existing presets are never overwritten by import.
Editing a folder preset creates a private copy. To change a folder file, export
the edited preset as JSON and replace that file yourself. **Export preset** exports
the selected preset. Both actions sit below the Preset field with the other
preset actions. Apply saves without closing the window.
Assigned tones reference their app preset. The Tone Designer action on a switch
edits that app preset's values; it does not overwrite the source JSON file.
Only unavailable tones from imported projects keep project-local definitions.

## The tone database

The settings come from the [official-DLC tone database](https://github.com/iminashi/tones)
that DLC Builder downloads for its tone collection, fetched at runtime and not shipped with RS Studio.
Each tone is listed by song, artist and tags and named "Song (first tag)"; gear and parameters are the game's own, fitted to
the gear catalogue where the data goes beyond it. The legacy Clean, Crunch, Lead and Bass
definitions remain available to every project.
