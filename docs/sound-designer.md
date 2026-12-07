# Tone presets

Open **Settings > Tone presets**, choose a preset and edit any field.
Your first change automatically creates an editable preset of your own while
preserving the original. **New preset** starts with an amplifier and cabinet;
**Duplicate preset** copies the current preset, including its settings.
Changes to your library are staged until **Apply**;
**Apply** keeps the window open and establishes the saved baseline. Escape and
closing discard edits made since the last Apply. **Apply** appears only with pending edits.
The Preset header shows **Unsaved changes** while the library has staged edits.
**Delete preset** sits with the other preset actions and applies to your own presets.

## Finding a preset

The **Preset** field opens one searchable list: your own presets, the current
project's, then every other preset. Type a name, artist or tag, or narrow by
guitar or bass, by **Yours**, and by up to three tags; a preset has to carry all
the chosen tags. ↑/↓ move through the results, Enter chooses and Escape closes.
Each preset has a name, an optional **Artist** and one to three
**Tags**, shown as pills in the list.

Most presets are the tones of Rocksmith's own songs: about 5,900 from the
database that DLC Builder also downloads. The app downloads it (8 MB) when it starts,
into `presets/official.db` under the app's data directory; it is searched there
and is not part of the app. A tone from it is a starting point: the first edit
makes your own copy. Tone keys name the tones; where two songs share a key, the
first one is offered. Tones the gear catalogue cannot describe are left out, and
values the catalogue does not cover are fitted to it.

## Tone switches

A tone switch on a layer shows the chosen preset's name, artist and tags.
**Change…** opens the same search beside it. The choice stays a reference to the
preset; the project also keeps a copy of a database tone, so it opens and exports
without the database. New layers start on Free's "All Right Now" (guitar) or
Gold Motel's "Brand New Kind of Blue" (bass); without the database they start on
the app's Crunch or Bass.

## Preset files

Your own JSON files are ordinary files in `presets/sounds` under the app's data
directory. Add files there and reopen the editor.
**Import preset** reads individual tones or a library into the editing draft.
**Export preset** downloads the selected tone, with its artist. These actions sit below
the Preset field alongside New, Duplicate and Delete. Imports are kept only after
**Apply**, and repeated settings are skipped. Invalid files are reported
without silently changing parameters. Only JSON is supported, with no XML or
PSARC import. See [Preset files](../presets/README.md) for sources, limits and
the supported JSON shapes. Folder presets are directly selectable on project
tone markers as references to their current app-library values. The marker's
Tone Designer button opens the referenced app preset directly.

## The designer

The pane has two collapsible sections: **Preset** and **Signal chain**. A
collapsed Preset header still names the preset, and the layout is remembered. A preset that blocks saving reopens the
section holding the invalid field. In small windows the pane scrolls, so the
chain and device settings keep a usable height.

The signal chain is a list in signal order on the left, with the selected
device's settings on the right: pre-amp pedals (in front of the amp),
amplifier, effects loop (between preamp and power amp), cabinet and rack effects
(after the cabinet). Each effects bank has its own add button. The selected or
hovered device shows a replace button; effects also show a drag grip and a
remove button. Drag effects above or below others, or
onto a bank heading to append them. Pedals can move between the pre and loop
banks; rack effects stay in the rack. From the keyboard, the arrow keys move
through the devices and Delete removes the focused effect.

The replace button
opens a searchable picker with an inline device list (double-click or Enter
applies the selection). Adding an effect uses the same picker. Closing the
picker leaves the preset unchanged. Its Apply action appears only when a
different device is selected, or when adding an effect. An unchanged cabinet
model retains its microphone position. Cabinet model selection and
microphone/position selection are separate.
Switching devices resets the editor scroll position. Chain edits retain keyboard
focus, and a preset that blocks saving is revealed even from another settings pane.

- 63 amplifiers, including guitar, bass and direct models.
- 58 cabinet models, represented by 450 native microphone/position variants.
- 83 pedals and 17 rack effects.
- All catalogue parameter names, ranges, slider steps, units, defaults and
  discrete choices. A compressor ratio, for example, stores its native switch
  index while displaying `1.5:1`, `2:1`, `4:1`, `8:1` or `20:1`.
- Up to four effects in total, matching Rocksmith's in-game Tone Designer.
  DLC Builder can technically write more, but warns that loading such a tone
  into the game's Tone Designer may crash it. This editor enforces four.
- Move effects within their bank and pedals between pre and loop banks.
  Rack effects remain in the rack. Parameter values travel with the device.
- A control that differs from the value the preset had when opened shows a
  small ↺ to return to it. Changing a device's model loads the new model's defaults.
- One to three native tone tags and the DLC Builder volume scale
  (stored with its native inverted sign). Legacy prototype volume settings are
  retained, including negative display values.

Number fields allow exact manual values, including values between slider ticks,
as DLC Builder does. Discrete controls require a listed option. Invalid input is
retained and highlighted; saving and export refuse it instead of clamping it or
substituting a different tone. Older finite out-of-range prototype parameters
remain available for explicit correction.
Controls follow the hardware they model:

- Amps, pedals and rack effects use dials, with their switches in a column
  beside them. Drag up/down (Shift for fine steps) or use the arrow keys; the
  value field below accepts exact input. The default is marked on the ring and
  labelled; click the label or double-click the dial to reset.
- Fixed-band graphic EQs (5- and 8-band pedals) use one vertical fader per band.
- Parametric rack EQs show a frequency-response curve above the four bands.
  Choose a band, or drag its numbered point to set frequency and gain; the exact
  fields and Q below belong to the chosen band. The curve uses standard
  shelf/peak filter shapes as an illustration; Rocksmith's own DSP is not
  documented.
- Short discrete choices (on/off, filter type, ratio, waveform) are segmented
  switches; the catalogue default carries a dot. Cabinets choose microphone and
  position as two switches.

Only when the device controls need an internal scrollbar does the expand button
appear. Its modal fills the Settings content area while keeping the navigation
and outer window bounds in place. Edits remain in the same draft; Close or Escape returns the
controls to Settings. Apply commits those edits as usual.
Numeric readouts show catalogue units, with semitones for pitch, bits for bit
depth and dB for preset volume. Normalized controls retain their unitless
catalogue scale.

Every default comes from the game's catalogue. Volume uses the
same scale component with a zero default. Manual input keeps its exact value,
including values between the slider's native steps.

Saving preserves entries that this app cannot load, rather than silently
removing them. Malformed library JSON is protected against replacement. If
another window changes the library during editing, saving is refused and the
draft stays open. Reopen Settings to load the newer library before editing it.
An unchanged library is never rewritten when applying other settings.

Projects reference existing app presets, so library edits update their tones.
Portable `.chart` files carry tone definitions. On import, an available preset
remains a reference; only unavailable imported tones become editable Project
presets. Missing references without a usable definition show a warning. CDLC
export resolves references to the current app preset values.

## Source and verification

The catalogue comes from MIT-licensed
[Rocksmith2014.NET / DLC Builder](https://github.com/iminashi/Rocksmith2014.NET/tree/4cf3325174e13f1dc5ce997e7663b2851c6afcce),
pinned to commit `4cf3325174e13f1dc5ce997e7663b2851c6afcce`:

- `samples/DLCBuilder.Domain/Tones/tone_gear_data.json`
- `src/Rocksmith2014.Common/Manifest/ToneDescriptors.fs`

`tools/sync-tone-gear.py SOURCE_DIR REVISION` generates the frontend module and
the packaged backend catalogue from the same source. The source checksum and
revision are embedded in both. The app needs no download at runtime.

Tests cover every device's defaults and numeric endpoints, frontend/backend
catalogue equality, native switch indices, parameter preservation during chain
edits, library staging, project portability and packaged manifest output. These
checks establish file/data compatibility; they are not an in-game listening test.

The designer authors native tone settings. Audition tones in Rocksmith; the
designer does not provide an audio preview.
