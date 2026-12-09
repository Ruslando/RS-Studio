# Keyboard shortcuts

Open Settings > Keyboard shortcuts. Actions are listed in groups that fold, each
with a primary and a secondary key; either one runs the action. Click a key, then
press the new one, alone or with Ctrl, Alt or Shift (Escape stops waiting). Shift
also reaches an action bound without it, unless something is bound to the key with
Shift. The cross removes it, and the arrow beside a changed primary key brings back its
default. A key another action uses is not taken silently: choose "Move it here"
or "Keep as it is". Fixed shortcuts cannot be taken.

Search by action name or by key, or show only Assigned or Unassigned actions.
Escape empties the search or dismisses the question before it closes Settings.
Apply keeps changes; closing without Apply restores the previous bindings. Reset
to defaults, beside the title, is staged in the same way. New defaults yield to
existing custom bindings using the same key.

## Editor defaults

The modifier follows what an action does: none for the constant work of
transcribing (playback, zoom, editing notes and their techniques), Shift to mark
the selection as something, Alt for the interface (panels, views, layer
switches) and Ctrl for program and file commands. The arrow keys have their own
order: plain through the notes, Ctrl for big steps, Shift between layers, Alt for
panels.

| Key | Action |
| --- | --- |
| Space | Play / pause |
| Delete / Backspace | Delete selection |
| Alt+M / Alt+Shift+M | Mute active note layer / audio layer |
| Alt+Left / Alt+Right | Toggle layer sidebar / Artifacts sidebar |
| Alt+Up / Alt+Down | Toggle marker lanes / fretboard |
| + or = / - | Zoom in / out, like the toolbar buttons |
| 0 | Reset zoom |
| , / . | Playback slower / faster |
| C | Metronome |
| Alt+T | Open tablature view |
| Alt+V | Split view |
| Alt+D | Open / close drawing quick settings |
| R | Loop on / off |
| F | Find similar passage |
| Home / End | Go to the start / end |
| K | Split into equal parts |
| Shift+K (held) | Drag a line to slice notes |
| J | Join neighbouring notes of the same pitch |
| Q / W | Shorten / lengthen selected notes by one grid step |
| Ctrl+Shift+Left / Ctrl+Shift+Right | Move selected notes one grid step earlier / later |
| Ctrl+Shift+Up / Ctrl+Shift+Down | Move selected notes a semitone up / down |
| Ctrl+D | Duplicate the selection right after itself |
| Shift+S / Shift+P / Shift+T / Shift+C | Add a section / phrase / tone switch / comment at the playhead |
| Left / Right | Previous / next note onset or chord; navigate matches during Find similar |
| Up / Down | Choose between simultaneously sounding note groups |
| Ctrl+Left / Ctrl+Right | Previous / next marker |
| Ctrl+Up / Ctrl+Down | Move selected notes an octave up / down |
| Tab | Note effects menu |
| M / H / V / X | Palm mute / hammer-on, pull-off / vibrato / dead note |
| A / I / L | Accent / let ring / tie to next note |
| B / D / G | Bend / slide (shift, legato, off) / ghost note |
| N / E | Natural / pinch harmonic |
| T / S / P | Tapping / slap / pop |
| Shift+R | Create a reference from the selection, or detach the selected ones |
| Shift+O | Mark or unmark a motif |
| Shift+A / Shift+H | Mark or unmark an arpeggio / handshape |
| Shift+Up / Shift+Down | Previous / next note layer |
| Alt+H / Alt+L | Show, hide / lock, unlock the active note layer |
| Alt+C | Next spectrogram channel |
| Alt+W | Next spectrogram view |
| Ctrl+Z / Ctrl+Shift+Z or Ctrl+Y | Undo / redo |
| Ctrl+A | Select all notes of the active layer |
| Ctrl+C / Ctrl+X / Ctrl+V | Copy / cut / paste |
| Ctrl+Shift+V | Paste as reference |
| Ctrl+S / Ctrl+Shift+S | Save project / export .chart |
| Ctrl+E | Export Rocksmith CDLC |
| Ctrl+O / Ctrl+W | Open project from library / close project |
| Ctrl+, | Editor settings |

All of these can be changed. Fixed are Escape and the finger numbers: 0 to 4 set
the finger of the note under the pointer on the fretboard. The compare view's
actions work only there, so their keys may repeat an editor key.

The Mouse tab sets the key held for each gesture; none held turns it off.
Gestures that happen in the same place cannot share a key.

| Held by default | Gesture |
| --- | --- |
| Ctrl | Drag to draw notes along the spectrogram; click to add to the selection |
| Shift | Drag a rectangle to select; click to select up to there |
| Alt | Drag a loop / detection range; click to loop up to there |
| Alt | Drag a note edge to resize without snapping |
| Shift | Wheel scrolls the pitch |
| Ctrl | Wheel zooms both axes |
| Ctrl+Shift | Wheel zooms the pitch |

Legato slide starts and landings are separate navigation stops and are selected
individually. Notes starting together still form one chord.

A plain click in empty space still seeks, and Ctrl/Cmd+click still toggles a
note in the selection. Drawing and panning start only after a small drag threshold.
Panning preserves the playhead, notes, selection and undo history. Existing note
move/resize gestures, double-click insertion, Shift-selection and Alt-ranges stay
available.

A moving release carries the viewport forward with smoothly decreasing speed,
based on the last 90 ms of panning. Pausing before release stops immediately.
Clicking, pressing a key, using the wheel or switching projects stops the coast.
The view stays within its bounds; reduced-motion preferences disable inertia.

The transport buttons on either side of Play perform the same marker jumps.
Navigation uses the active layer's tempo/meter, sections, phrase boundaries,
tone switches and comments. Coincident markers form one stop. It does not
wrap at the ends or navigate markers belonging only to inactive layers. Marker
jumps also work with the overview focused or the pointer over the fretboard.
Ctrl/Cmd with plus or minus remains available to the browser. The new action
bindings and marker jumps do not run while typing or while a modal dialog is open.

Controls on the editor page never keep keyboard focus, and Tab does not walk
through them, so Space and the arrows always reach the editor after a click.
Text fields, open menus, the note menu, marker popovers and dialogs keep focus
for their own keys.

## Drawing quick settings

The overview playhead always shows its position as `mm:ss.sss`, adding hours as
`h:mm:ss.sss` once needed. Double-click its time label to enter a position. Use `mm:ss` or `h:mm:ss`, optionally followed by `.sss`
milliseconds. Enter seeks, Escape cancels, and a valid edit also applies when
focus leaves the field. Times beyond the song duration are rejected.

The time grid automatically adapts to horizontal zoom, from coarse beat/bar
steps to 1/32 notes. The readout beside Zoom shows the active step. Hold Alt on
a note edge, or press it during a resize, to move that edge without snapping.
Release Alt to snap again. Alt-drag on empty space still creates a time range.
Free edge positions persist after release and through unrelated edits; the
opposite edge of a resized note stays fixed.

The Drawing button beside Zoom shows the snap state. Its popover provides
Snap to pitch and a search range of ±1, ±2 or ±3 semitones. Changes persist
immediately and stay synchronized with Editor settings. Turning snap off
disables Range. A former saved ±5 range is migrated to ±3.

Alt+D opens the popover. Escape or an outside click closes it. Opening it and
toggling snap (no default key) are editable commands, with the same conflict
checking, removal, staged Apply/cancel and persistence as other bindings. The
button hints follow the current bindings.

## Actions available without a default key

These actions show a dash until one is chosen (the Unassigned filter lists
them): add note layer, toggle drawing snap to pitch, artificial harmonic,
staccato, tremolo pick, whammy bar, trill, grace note, ornament, and the compare
view's previous / next group and previous / next instance. The note menu shows
each action's key beside it.

Ctrl+W closes the project in the app's window; in a browser tab the browser takes
it first.

Navigating between notes or chords with the arrow keys also auditions the newly
selected note or chord using its lane voice and mute settings.

The spectrogram's floating controls select Stereo / Left / Right for the
viewed audio layer and set the displayed Intensity range (Min / Max). Values
outside the range are hidden; 0–100% restores the original appearance. This
display filter is independent of drawing snap and note analysis.
Channel selection is saved per audio layer and applies to playback and analysis.
Audio layer speaker controls retain click to mute and sideways volume dragging.

The spectrogram controls collapse to a compact channel/range summary. Use its
chevron to expand, or drag its grip to dock along any spectrogram edge. Dock position and collapsed state
are remembered on this device. Channel choices use the app's menu controls.
