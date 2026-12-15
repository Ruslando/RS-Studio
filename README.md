# RS Studio

RS Studio is a desktop application for creating custom songs (CDLC) for
Rocksmith 2014.

![The RS Studio editor](docs/images/editor.png)

> **Alpha.** RS Studio 1.0 is in alpha. Features still change between
> releases. Keep a copy of projects that are important to you.

## Features

- **Piano-roll editing** for notes and chords
- **Spectrogram views** for accurate note placement
- **Pitch-first workflow**: write the notes, get the tab and hand positions
- **Tab editing** with tablature and fretboard preview
- **5-string bass and 7-string guitar** support
- **Comparison and consistency checks** for clean arrangements
- **Optional models** for stem separation and note detection
- **Guitar Pro** import and export
- **DLC Builder compatible**: arrangement checks and .rs2dlc files for Ignition

## Install on Windows

Download `RS-Studio-Setup-<version>.exe` from the
[Releases page](https://github.com/Ruslando/RS-Studio/releases) and follow the
installation instructions.

Rocksmith export needs [Wwise](https://www.audiokinetic.com/download/) 2019 or
newer.

## Run from source on Windows

1. Install [git](https://git-scm.com/), [uv](https://docs.astral.sh/uv/) and
   [Node.js](https://nodejs.org/) 22.12 or newer.
2. Get the source, fetch FFmpeg and install the window:

   ```text
   git clone https://github.com/Ruslando/RS-Studio
   cd RS-Studio
   uv run --no-project tools/fetch-ffmpeg.py
   cd launcher
   npm install
   cd ..
   ```

3. Start RS Studio:

   ```text
   uv run rs-studio app
   ```

The first start downloads the libraries (about 2 GB). Rocksmith export needs
[Wwise](https://www.audiokinetic.com/download/) 2019 or newer.

## Run from source on Linux

1. Install git, [uv](https://docs.astral.sh/uv/), Node.js 22.12 or newer,
   FFmpeg 4–9 and Rust. On Arch-based systems:

   ```text
   sudo pacman -S git uv nodejs npm ffmpeg rust
   ```

2. Get the source and install the window:

   ```text
   git clone https://github.com/Ruslando/RS-Studio
   cd RS-Studio
   cd launcher
   npm install
   cd ..
   ```

3. Start RS Studio:

   ```text
   uv run rs-studio app
   ```

The first start downloads the libraries (about 2 GB) and builds the
[`wwise-wem`](https://github.com/rabbit-smith/wem) encoder for Rocksmith
export. RS Studio does not ship this encoder: uv builds it from a pinned
commit.

Without Rust, run `uv sync --no-group encoder` once and start RS Studio with
`.venv/bin/rs-studio app`. Everything works except Rocksmith export.

## CUDA support

RS Studio can run its optional models on an NVIDIA graphics card with CUDA.
Install CUDA in **Settings → Models** (about 7.5 GB). There you can also switch
between CUDA and CPU at any time.

From source, `uv run rs-studio runtime cuda` or `cpu` does the same.

## Acknowledgements

Parts of RS Studio are based on these projects. Thank you to their authors.

- [DLC Builder](https://github.com/iminashi/Rocksmith2014.NET): the Rocksmith
  file formats, the arrangement checks and the tone gear catalogue. The tone
  presets come from its [tone database](https://github.com/iminashi/tones).
- [EOF (Editor on Fire)](https://github.com/raynebc/editor-on-fire): the export
  writes chords, handshapes, phrases and the beat map the way EOF does.

## License

RS Studio is licensed under the GNU General Public License, version 3 or later.
See [LICENSE](LICENSE) and [NOTICE](NOTICE) for the license and third-party
attributions.
