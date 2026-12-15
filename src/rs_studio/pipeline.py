"""Core analysis pipeline: audio -> (optional stem) -> spectrogram + notes.

Heavy deps (librosa, demucs, basic_pitch) are imported lazily inside the
functions so that `--help` and the web server import fast and don't crash if a
single backend is missing.
"""
from __future__ import annotations

from . import processing

import contextlib
import gc
import io
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .audio_runtime import prepare_ffmpeg
from .paths import data_root, resource_root

# Source runs and frozen builds must resolve the same audio dependencies.
prepare_ffmpeg()

# beat_this's final0 weights (MIT) ship with the app, under models/.
BEAT_THIS_URL = "https://cloud.cp.jku.at/public.php/dav/files/7ik4RrBKTS273gp/final0.ckpt"
BEAT_THIS_SHA256 = "8c328b45f59d8dd3dff219253ff6a8d6482be57d0133a29140e2febbf8eb8331"


def beat_this_checkpoint() -> Path:
    """The bundled tempo-map weights. Packages carry them; a source checkout
    fetches them here once (81 MB, hash-checked), the first time they're needed."""
    path = resource_root() / "models" / "beat_this-final0.ckpt"
    if path.is_file():
        return path
    import hashlib
    import urllib.request

    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(BEAT_THIS_URL, timeout=60) as response, part.open("wb") as out:
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != BEAT_THIS_SHA256:
            raise ValueError("beat_this weights failed their checksum")
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)
    return path


# --- Display / analysis constants -------------------------------------------
# One CQT bin per semitone. The range covers most guitar/bass material so the
# spectrogram rows line up exactly with MIDI pitches for note overlay. The floor
# is A0 (27.5 Hz), the lowest string of any tuning the app ships (5-string drop A):
# a higher floor hides a low fundamental, so only its harmonics show and notes get
# traced an octave too high.
MIDI_LOW = 21   # A0
MIDI_HIGH = 96  # C7
N_BINS = MIDI_HIGH - MIDI_LOW + 1  # inclusive -> 76 semitone bins (A0..C7)
BINS_PER_OCTAVE = 12
HOP_LENGTH = 512
SAMPLE_RATE = 22050

# Demucs downloads htdemucs_6s to its standard torch cache on first use
# (~/.cache/torch/hub/checkpoints) — the recommended path, no manual placement.
DEMUCS_MODEL = "htdemucs_6s"  # 6-source bag: drums/bass/other/vocals/guitar/piano

# Stem views surfaced to the editor, in tab order. "mix" is the full song (the
# uploaded file); the rest are separator outputs. htdemucs_6s yields all six
# SEPARABLE_STEMS in one pass; the caller picks which to render (transcode + CQT)
# via analyze(stems=...). Unrendered stems' wavs stay on disk (separation already
# paid for), so they can be surfaced later without re-separating.
MIX_STEM = ("mix", "Full song")
SEPARABLE_STEMS = [
    ("vocals", "Vocals"), ("drums", "Drums"), ("bass", "Bass"),
    ("guitar", "Guitar"), ("piano", "Piano"), ("other", "Other"),
]
DEFAULT_STEMS = ["guitar", "bass"]            # surfaced when the caller doesn't pick
STEM_LABELS = dict([MIX_STEM, *SEPARABLE_STEMS])


@dataclass
class StemView:
    """One switchable view: its own playback audio + spectrogram backdrop."""
    id: str
    name: str
    audio_path: Path
    spectrogram: dict


@dataclass
class AnalysisResult:
    duration: float
    sample_rate: int
    tempo: float | None
    offset: float | None
    stems: list[StemView]
    separated: bool
    warnings: list[str] = field(default_factory=list)
    separator: str | None = None  # backend that produced the stems, when separated


def _to_playback(src: Path, out: Path) -> bool:
    """Render `src` to an Opus file for browser playback. Returns True on success.

    Playback audio doesn't need to be lossless — the spectrogram (the thing that
    must stay bit-exact) is computed from the lossless source separately, so the
    file the browser holds and the .chart bundle carries can be small. Opus at
    128 kbps is transparent for listening yet roughly 10x smaller than FLAC,
    which is what shrinks the saved project. Crucially it still seeks
    sample-accurately (Ogg granule positions carry sample offsets), unlike VBR
    MP3 whose byte-estimated seeking lands at the wrong spot and desyncs playback
    from the spectrogram. Chrome/Edge/Firefox all play Ogg/Opus in <audio>.

    `-ar 48000` is required: libopus only accepts 48/24/16/12/8 kHz, so without
    it a 44.1 kHz source (i.e. most music) errors out and we'd fall back to the
    big lossless file. 48 kHz is libopus's native rate; resampling keeps the
    duration in seconds identical, so seeking stays time-accurate.
    """
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(src), "-map", "a",
             "-c:a", "libopus", "-b:a", "128k", "-ar", "48000", str(out)],
            check=True, capture_output=True, text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return out.exists()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def _save_audio_soundfile(wav, path, samplerate, **kwargs) -> None:
    """Write a Demucs stem as 16-bit PCM WAV via soundfile.

    Replaces Demucs' default ``torchaudio.save``, which routes through
    torchcodec and can't load in a frozen (PyInstaller) build. Demucs reads
    audio via an ffmpeg subprocess, so with this swap torchcodec is never used.
    """
    import numpy as np
    import soundfile as sf

    data = wav.detach().cpu().numpy()
    if data.ndim == 2:           # (channels, samples) -> (samples, channels)
        data = data.T
    sf.write(str(path), np.clip(data, -1.0, 1.0), int(samplerate), subtype="PCM_16")


def _select_device() -> str:
    """Pick the fastest available Torch device for separation.

    Order: CUDA → DirectML → CPU. DirectML (AMD/Intel/NVIDIA GPUs on Windows) is
    used only when the optional `torch-directml` package is installed; the import
    is guarded, so a machine without it behaves exactly as before (CPU). To enable
    it: `pip install torch-directml` (note it pins a specific torch version).
    Demucs's DirectML op coverage isn't guaranteed, so treat it as best-effort.
    """
    try:
        import torch
    except Exception:
        return "cpu"
    if torch.cuda.is_available():
        return "cuda"
    try:
        import torch_directml

        if torch_directml.is_available():
            return str(torch_directml.device())  # e.g. "privateuseone:0"
    except Exception:
        pass
    return "cpu"


def _release_torch_memory(device: str) -> None:
    """Drop unreachable model objects and return unused CUDA blocks promptly."""
    gc.collect()
    torch = sys.modules.get("torch")
    if torch is not None and device.startswith("cuda"):
        try:
            torch.cuda.empty_cache()
        except Exception:
            pass


def separate_stems(input_path: Path, out_dir: Path) -> tuple[dict[str, Path], str | None]:
    """Run Demucs htdemucs_6s ONCE and return every stem it produced.

    Demucs downloads the model to its standard torch cache on first use, so no
    manual checkpoint placement is needed. Returns ({stem_name: wav_path},
    warning); empty dict + warning on failure. The 6-source bag yields drums/
    bass/other/vocals/guitar/piano in a single pass, so callers keep what they need.
    """
    device = _select_device()

    # Run Demucs in-process (not as a `python -m demucs` subprocess): when the
    # app is frozen into a standalone build, sys.executable is the app itself,
    # not a Python interpreter, so the subprocess form would never work.
    args = [
        "-n", DEMUCS_MODEL,
        "--device", device,
        "-o", str(out_dir),
        str(input_path),
    ]
    sink = processing.SeparationOutput(device)
    processing.report("Loading separation model", device=device)
    try:
        import demucs.separate as _demucs_separate
        from demucs.separate import main as demucs_main
        _demucs_separate.save_audio = _save_audio_soundfile  # avoid torchaudio/torchcodec on save
        # Demucs prints input paths and model progress. A Windows windowed
        # app or legacy console must not fail on a Unicode song filename.
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            demucs_main(args)
    except ImportError:
        return {}, "Demucs is not installed."
    except SystemExit as exc:  # argparse/CLI error path raises SystemExit
        if exc.code:
            output = sink.getvalue().strip()
            detail = f":\n{output}" if output else ""
            return {}, f"Demucs failed (code {exc.code}){detail}."
    except Exception as exc:
        return {}, f"Demucs failed: {exc}"
    finally:
        # The remaining encoding and spectrogram work does not need the model.
        _release_torch_memory(device)

    stem_dir = out_dir / DEMUCS_MODEL / input_path.stem
    stems = {p.stem: p for p in stem_dir.glob("*.wav")}
    if not stems:
        return {}, "Demucs ran but produced no stems."
    return stems, None


def _magma(values) -> "np.ndarray":
    """Map an array of floats in [0,1] to an RGB uint8 image (magma-ish)."""
    import numpy as np

    # A handful of control points approximating the magma colormap.
    stops = np.array([
        [0.00, 0, 0, 4],
        [0.15, 28, 16, 68],
        [0.30, 79, 18, 123],
        [0.45, 129, 37, 129],
        [0.60, 181, 54, 122],
        [0.75, 229, 80, 100],
        [0.88, 251, 135, 97],
        [1.00, 252, 253, 191],
    ])
    xs = stops[:, 0]
    r = np.interp(values, xs, stops[:, 1])
    g = np.interp(values, xs, stops[:, 2])
    b = np.interp(values, xs, stops[:, 3])
    return np.stack([r, g, b], axis=-1).astype("uint8")


def estimate_tuning(audio_path: Path) -> float:
    """Cents the recording sits off A440, in [-50, 50).

    Only the part below a semitone: a song tuned a half step down at A440 and one
    in standard at A415 sound the same, and the half steps belong to the tuning.
    """
    import librosa

    y, sr = librosa.load(str(audio_path), sr=SAMPLE_RATE, mono=True)
    return round(float(librosa.estimate_tuning(y=y, sr=sr)) * 100, 1)


SPECTROGRAM_VIEWS = ("energy", "fine", "fundamental", "contrast", "fine-sharp", "fundamental-sharp")


def _reassigned_power(y, sr: int, n_frames: int, semitones: int = N_BINS, chunk_s: float = 30.0,
                      cents: float = 0.0):
    """Time-frequency reassigned STFT magnitude, binned onto the fine CQT grid.

    Each STFT cell is moved to the time/frequency its energy actually comes from
    (Auger & Flandrin 1995), so partials collapse into thin lines. Processed in
    chunks so a long song doesn't need one huge set of STFTs in memory.
    """
    import librosa
    import numpy as np

    rows, n_fft = semitones * 3, 4096
    low = MIDI_LOW - 1 / 3 + cents / 100
    grid = np.zeros((rows, n_frames), np.float32)
    step = int(chunk_s * sr)
    for start in range(0, len(y), step):
        first = max(0, start - n_fft)
        # librosa divides before masking bins below ref_power; near-silent bins
        # can overflow during reassignment and are discarded by that mask.
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            freqs, times, mags = librosa.reassigned_spectrogram(
                y[first:start + step + n_fft], sr=sr, n_fft=n_fft, hop_length=HOP_LENGTH,
                ref_power=1e-10, fill_nan=False)
        times = times + first / sr
        ok = (np.isfinite(freqs) & np.isfinite(times) & (freqs > 20)
              & (times >= start / sr) & (times < (start + step) / sr))
        r = np.rint((librosa.hz_to_midi(freqs[ok]) - low) * 3).astype(int)
        c = np.rint(times[ok] * sr / HOP_LENGTH).astype(int)
        keep = (r >= 0) & (r < rows) & (c >= 0) & (c < n_frames)
        np.add.at(grid, (r[keep], c[keep]), mags[ok][keep] ** 2)
    return np.sqrt(grid)


def compute_spectrogram(audio_path: Path, png_out: Path, with_tempo: bool = False, view: str = "energy",
                        cents: float = 0.0) -> dict:
    """Compute a semitone-aligned CQT, render it to a PNG, return metadata.

    `with_tempo` runs beat tracking (only worth doing once per song, on the mix).
    `view` picks an alternative rendering:
      energy:      plain CQT, 1 row per semitone (stored with the project).
      fine:        CQT with 3 rows per semitone; the default display.
      fundamental: Harmonic Product Spectrum (1st-3rd harmonic), so a note lights
                   up at its fundamental even when an overtone is louder.
      contrast:    spectral whitening; each row minus the median of +-6 semitones,
                   so single notes stand out from broadband smear.
    A "-sharp" suffix (fine, fundamental) starts from a time-frequency
    reassigned spectrogram instead of the CQT: same view, thinner lines.
    `cents` is the recording's offset from A440: every row moves by it, so a
    song at A432 (-32) still has its notes centred on the grid's rows.
    """
    import librosa
    import numpy as np
    from PIL import Image
    from scipy.ndimage import maximum_filter1d, median_filter

    if view not in SPECTROGRAM_VIEWS:
        raise ValueError("Unknown spectrogram view")
    base, sharp = view.removesuffix("-sharp"), view.endswith("-sharp")
    y, sr = librosa.load(str(audio_path), sr=SAMPLE_RATE, mono=True)
    duration = float(len(y) / sr)

    from .audio_bounds import audible_end
    song_end = audible_end(y, sr)

    # 3 rows per semitone except for energy (stored), contrast and unsharpened
    # fundamental; fmin shifts down a third so each semitone's middle row sits
    # on the note (rows stay aligned with the grid).
    per = 1 if base in ("energy", "contrast") or (base == "fundamental" and not sharp) else 3
    # Fundamental needs 19 extra semitones above C7 for the 3rd harmonic.
    semitones = N_BINS + (19 if base == "fundamental" else 0)
    if sharp:
        mag = _reassigned_power(y, sr, 1 + len(y) // HOP_LENGTH, semitones, cents=cents)
    else:
        mag = np.abs(librosa.cqt(
            y, sr=sr, fmin=librosa.midi_to_hz(MIDI_LOW - (1 / 3 if per == 3 else 0) + cents / 100),
            n_bins=semitones * per, bins_per_octave=BINS_PER_OCTAVE * per, hop_length=HOP_LENGTH,
        ))
    if base == "fundamental":
        # ponytail: 3-harmonic HPS (3rd harmonic rounded to +19 semitones); misses
        # notes whose 2nd/3rd harmonic is absent. Thin sharpened lines get +-1 row
        # of slack, since real strings' overtones sit slightly off 2x and 3x.
        n = N_BINS * per
        harm = maximum_filter1d(mag, size=3, axis=0) if per == 3 else mag
        mag = np.cbrt(mag[:n] * harm[12 * per:n + 12 * per] * harm[19 * per:n + 19 * per])
    db = librosa.amplitude_to_db(mag, ref=np.max)  # (n_bins, n_frames)
    if base == "contrast":
        db = db - median_filter(db, size=(12 * per + 1, 1), mode="nearest")
        lo, hi = 0.0, float(np.percentile(db, 99.7))
    elif base == "energy":
        lo, hi = db.min(), db.max()
    else:
        # Percentile stretch: median -> black, top 0.3% -> white. These views have
        # a compressed range, so plain min-max leaves them washed out. Reassigned
        # cells are sparse and speckled, so sharpened views use a higher black point.
        lo, hi = (float(v) for v in np.percentile(db, [85 if sharp else 50, 99.7]))
    norm = np.clip((db - lo) / (hi - lo + 1e-9), 0, 1)

    # Image: row 0 = top = highest pitch, so flip vertically.
    rgb = _magma(norm)                 # (n_bins, n_frames, 3)
    rgb = np.flipud(rgb)
    Image.fromarray(rgb, "RGB").save(png_out)
    from .spectrogram_intensity import write_intensity
    write_intensity(Path(str(png_out) + ".intensity"), np.flipud(norm))

    # Tempo + first-beat estimate, so the UI can lay down a beat grid.
    # Best-effort: a bad estimate shouldn't break analysis, and the user can
    # override both values anyway.
    tempo = None
    offset = None
    if with_tempo:
        try:
            bpm, beats = librosa.beat.beat_track(y=y, sr=sr, hop_length=HOP_LENGTH)
            tempo = round(float(np.atleast_1d(bpm)[0]), 2)
            if len(beats):
                beat_times = librosa.frames_to_time(beats, sr=sr, hop_length=HOP_LENGTH)
                offset = round(float(beat_times[0]), 3)
        except Exception:
            pass

    n_frames = db.shape[1]
    return {
        "image": png_out.name,
        "intensity": png_out.name + ".intensity",
        "width": int(n_frames),
        "height": int(norm.shape[0]),
        "midi_low": MIDI_LOW,
        "midi_high": MIDI_HIGH,
        "hop_length": HOP_LENGTH,
        "sample_rate": int(sr),
        "duration": duration,
        "songEnd": song_end,
        "tempo": tempo,
        "offset": offset,
    }


def detect_tempo_map(audio_path: Path, transition_lambda: int = 300) -> dict:
    """The song's grid as {bpm, offset, tsNum, tsDen, tempoMap} (see tempo_map.py).

    beat_this finds beats and downbeats, so meter and tempo changes come out.
    Its DBN postprocessor constrains the beat sequence for greater continuity.
    `transition_lambda` controls the DBN's preference for a steady tempo.
    When its weights can't be had (a source checkout offline), librosa's beats
    are used and the meter stays 4/4.
    """
    from .tempo_map import tempo_map

    try:
        checkpoint = beat_this_checkpoint()
    except Exception:
        checkpoint = None
    if checkpoint:
        from beat_this.inference import File2Beats
        from madmom.features.downbeats import DBNDownBeatTrackingProcessor

        processing.report("Finding beats and bars")
        detector = File2Beats(checkpoint_path=str(checkpoint), device=_select_device(), dbn=True)
        detector.frames2beats.dbn = DBNDownBeatTrackingProcessor(
            beats_per_bar=[3, 4], min_bpm=55.0, max_bpm=215.0,
            fps=detector.frames2beats.fps, transition_lambda=transition_lambda,
        )
        beats, downbeats = detector(str(audio_path))
        return tempo_map(beats, downbeats)
    import librosa

    processing.report("Finding beats")
    y, sr = librosa.load(str(audio_path), sr=SAMPLE_RATE, mono=True)
    _, frames = librosa.beat.beat_track(y=y, sr=sr, hop_length=HOP_LENGTH)
    return tempo_map(librosa.frames_to_time(frames, sr=sr, hop_length=HOP_LENGTH))


BASIC_PITCH_MIN_NOTE_LENGTH_MS = 50.0
BASIC_PITCH_DEFAULT_FREQ_BOUNDS: tuple[float, float] = (27.5, 2093.0)  # A0..C7
BASIC_PITCH_STEM_FREQ_BOUNDS: dict[str, tuple[float, float]] = {
    "bass": (27.5, 530.0),      # A0 (5-string Drop A) .. C5 (6-string 24th fret)
    "guitar": (55.0, 1400.0),   # A1 (8-string / baritone) .. ~F6 (24th fret + bend)
    "vocals": (65.0, 1100.0),   # C2 .. ~C#6
    "piano": BASIC_PITCH_DEFAULT_FREQ_BOUNDS,
    "mix": BASIC_PITCH_DEFAULT_FREQ_BOUNDS,
    "other": BASIC_PITCH_DEFAULT_FREQ_BOUNDS,
}


def basic_pitch_frequency_bounds(stem: str | None) -> tuple[float, float]:
    """Choose (minimum_frequency, maximum_frequency) in Hz for a Basic Pitch run."""
    key = (stem or "").strip().lower()
    if not key:
        return BASIC_PITCH_DEFAULT_FREQ_BOUNDS
    if key in BASIC_PITCH_STEM_FREQ_BOUNDS:
        return BASIC_PITCH_STEM_FREQ_BOUNDS[key]
    if "bass" in key:
        return BASIC_PITCH_STEM_FREQ_BOUNDS["bass"]
    if "guitar" in key:
        return BASIC_PITCH_STEM_FREQ_BOUNDS["guitar"]
    if "vocal" in key or "voice" in key:
        return BASIC_PITCH_STEM_FREQ_BOUNDS["vocals"]
    return BASIC_PITCH_DEFAULT_FREQ_BOUNDS


def detect_notes(audio_path: Path, stem: str | None = None) -> tuple[list[dict], str | None]:
    """Run Basic Pitch and return a list of note dicts (+ optional warning)."""
    try:
        import librosa
        from basic_pitch import FilenameSuffix, build_icassp_2022_model_path
        from basic_pitch.inference import predict
    except Exception as exc:  # pragma: no cover - import guard
        return [], f"Basic Pitch unavailable: {exc}"

    # Run the ONNX copy of the ICASSP-2022 model explicitly. basic-pitch ships
    # weights for several backends; pinning ONNX lets us run on onnxruntime
    # (~15 MB) instead of TensorFlow (~1 GB), which is otherwise dead weight
    # since the rest of the stack (demucs, RoFormer) is PyTorch.
    onnx_model = build_icassp_2022_model_path(FilenameSuffix.onnx)
    min_freq, max_freq = basic_pitch_frequency_bounds(stem)
    try:
        # Lower minimum_note_length from the 127.7 ms default so fast 16th-note
        # riffs aren't dropped; constrain frequency to the stem range and disable
        # melodia_trick so lingering overtone energy doesn't spawn octave ghosts.
        _model_out, _midi, note_events = predict(
            str(audio_path),
            onnx_model,
            minimum_note_length=BASIC_PITCH_MIN_NOTE_LENGTH_MS,
            minimum_frequency=min_freq,
            maximum_frequency=max_freq,
            melodia_trick=False,
        )
    except Exception as exc:
        return [], f"Basic Pitch failed: {exc}"

    notes: list[dict] = []
    for ev in note_events:
        start, end, pitch, amplitude = ev[0], ev[1], int(ev[2]), float(ev[3])
        if pitch < MIDI_LOW or pitch > MIDI_HIGH:
            continue
        notes.append({
            "start": float(start),
            "end": float(end),
            "pitch": pitch,
            "name": librosa.midi_to_note(pitch, unicode=False),
            "confidence": round(amplitude, 3),
        })
    notes.sort(key=lambda n: (n["start"], n["pitch"]))
    return notes, None


# MuScriptor (Kyutai & Mirelo, MIT code; gated CC BY-NC 4.0 weights).
# Users download the weights directly from Hugging Face after accepting the
# license and drop `model.safetensors` (and optionally `config.json`) into
# `models/muscriptor-{small,medium,large}/`. Keeping those folder names also
# lets muscriptor infer each variant's architecture even if `config.json` is omitted.
MUSCRIPTOR_VARIANTS: dict[str, dict] = {
    "muscriptor_small": {
        "variant": "small",
        "label": "MuScriptor Small (multi-instrument model)",
        "folder": "muscriptor-small",
        "manual_url": "https://huggingface.co/MuScriptor/muscriptor-small",
        "size": 412_000_000,
        "needs": "Runs on a GPU or the CPU.",
    },
    "muscriptor_medium": {
        "variant": "medium",
        "label": "MuScriptor Medium (multi-instrument model)",
        "folder": "muscriptor-medium",
        "manual_url": "https://huggingface.co/MuScriptor/muscriptor-medium",
        "size": 1_230_000_000,
        "vram": 4,
        "needs": "Best on a GPU with 4 GB or more.",
    },
    "muscriptor": {
        "variant": "large",
        "label": "MuScriptor Large (multi-instrument model)",
        "folder": "muscriptor-large",
        "manual_url": "https://huggingface.co/MuScriptor/muscriptor-large",
        "size": 5_470_000_000,
        "vram": 8,
        "needs": "Best on a GPU with 8 GB or more.",
    },
}
MUSCRIPTOR_HF_URL = MUSCRIPTOR_VARIANTS["muscriptor"]["manual_url"]
MUSCRIPTOR_SR = 16000

# Instrument presets surfaced in the Detect popover when MuScriptor is chosen.
# Each entry maps to exact MT3_FULL_PLUS group names passed as a hard decoding
# constraint (`instruments=...`), keeping other instruments out of the lane.
MUSCRIPTOR_INSTRUMENT_OPTIONS: list[dict] = [
    {"id": "all", "label": "All melodic instruments", "groups": None},
    {"id": "guitar", "label": "Guitar (all)",
     "groups": ["acoustic_guitar", "clean_electric_guitar", "distorted_electric_guitar"]},
    {"id": "distorted_electric_guitar", "label": "Distorted electric guitar",
     "groups": ["distorted_electric_guitar"]},
    {"id": "clean_electric_guitar", "label": "Clean electric guitar",
     "groups": ["clean_electric_guitar"]},
    {"id": "acoustic_guitar", "label": "Acoustic guitar",
     "groups": ["acoustic_guitar"]},
    {"id": "bass", "label": "Bass (all)",
     "groups": ["electric_bass", "acoustic_bass"]},
    {"id": "electric_bass", "label": "Electric bass",
     "groups": ["electric_bass"]},
    {"id": "acoustic_bass", "label": "Acoustic bass",
     "groups": ["acoustic_bass"]},
    {"id": "piano", "label": "Piano / Keys",
     "groups": ["acoustic_piano", "electric_piano", "organ"]},
    {"id": "voice", "label": "Vocals",
     "groups": ["voice"]},
    {"id": "synth", "label": "Synth",
     "groups": ["synth_lead", "synth_pad"]},
    {"id": "strings", "label": "Strings",
     "groups": ["string_ensemble", "synth_strings", "violin", "viola", "cello", "contrabass"]},
]
_MUSCRIPTOR_PRESET_MAP: dict[str, list[str] | None] = {
    entry["id"]: entry["groups"] for entry in MUSCRIPTOR_INSTRUMENT_OPTIONS
}
_MUSCRIPTOR_VALID_GROUPS: frozenset[str] = frozenset({
    "acoustic_piano", "electric_piano", "chromatic_percussion", "organ",
    "acoustic_guitar", "clean_electric_guitar", "distorted_electric_guitar",
    "acoustic_bass", "electric_bass",
    "violin", "viola", "cello", "contrabass", "orchestral_harp", "timpani",
    "string_ensemble", "synth_strings", "voice", "orchestra_hit",
    "trumpet", "trombone", "tuba", "french_horn", "brass_section",
    "soprano_and_alto_sax", "tenor_sax", "baritone_sax",
    "oboe", "english_horn", "bassoon", "clarinet", "flutes",
    "synth_lead", "synth_pad",
})


def resolve_muscriptor_instruments(instruments: str | list[str] | None) -> list[str] | None:
    """Resolve a preset id or group-name list to canonical MuScriptor group names.

    Returns None when unconstrained ("all" / empty / None). Raises ValueError on
    unknown names so the API can reject bad input before spawning a worker.
    """
    if instruments is None or instruments == "" or instruments == "all":
        return None
    raw = [instruments] if isinstance(instruments, str) else list(instruments)
    resolved: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("Invalid MuScriptor instrument selection")
        key = item.strip().lower()
        if not key or key == "all":
            return None
        if key in _MUSCRIPTOR_PRESET_MAP:
            groups = _MUSCRIPTOR_PRESET_MAP[key]
            if groups is None:
                return None
        elif key in _MUSCRIPTOR_VALID_GROUPS:
            groups = [key]
        else:
            raise ValueError(f"Unknown MuScriptor instrument: {item}")
        for group in groups:
            if group not in seen:
                seen.add(group)
                resolved.append(group)
    return resolved or None


def _deduplicate_muscriptor_notes(notes: list[dict], onset_tolerance: float = 0.03) -> list[dict]:
    """Merge cross-program duplicates and trim same-pitch overlaps for a single lane.

    MuScriptor's own `trim_overlapping_notes` groups by `(program, pitch)`, so when
    multiple instrument groups are enabled (e.g. clean + distorted guitar, or all
    melodic instruments), two programs can emit the same pitch at the same attack.
    """
    by_pitch: dict[int, list[dict]] = {}
    for note in notes:
        by_pitch.setdefault(note["pitch"], []).append(note)

    merged: list[dict] = []
    for pitch_notes in by_pitch.values():
        pitch_notes.sort(key=lambda n: (n["start"], -n["end"]))
        kept: list[dict] = []
        for note in pitch_notes:
            if kept and note["start"] - kept[-1]["start"] <= onset_tolerance:
                if note["end"] > kept[-1]["end"]:
                    kept[-1]["end"] = note["end"]
                continue
            if kept and kept[-1]["end"] > note["start"]:
                kept[-1]["end"] = note["start"]
            if note["end"] > note["start"]:
                kept.append(dict(note))
        merged.extend(n for n in kept if n["end"] > n["start"])
    merged.sort(key=lambda n: (n["start"], n["pitch"]))
    return merged


_MUSCRIPTOR_ONSET_MIN_COUNT = 6
_MUSCRIPTOR_ONSET_CHORD_TOLERANCE = 0.015
_MUSCRIPTOR_ONSET_MIN_LAG = 0.003
_MUSCRIPTOR_ONSET_MAX_LAG = 0.040
_MUSCRIPTOR_ONSET_MIN_PEAK_RATIO = 1.35
_MUSCRIPTOR_ONSET_MIN_GAIN_RATIO = 1.05


def _estimate_audio_onset_lag(notes: list[dict], audio, sr: int) -> float:
    """Measure MuScriptor's uniform onset lag directly against audio transients.

    MuScriptor's raw `transcribe()` stream can sit uniformly ~15-25 ms late due
    to model bias. Rather than snapping or fitting to a beat grid, this compares
    the predicted note attacks against zero-bias centered power spectral flux
    (`|STFT|^2` forward-backward difference) and returns one constant lag in
    [3 ms, 40 ms] only when a clear transient peak exists. Returns 0.0 otherwise.
    """
    import librosa
    import numpy as np

    if len(notes) < _MUSCRIPTOR_ONSET_MIN_COUNT or audio.size < 1024:
        return 0.0
    if not np.any(audio):
        return 0.0

    # Group simultaneous chord notes into single attack times so chords don't
    # outweigh single-note passages.
    starts = sorted(float(n["start"]) for n in notes)
    attacks: list[float] = []
    for t in starts:
        if not attacks or t - attacks[-1] > _MUSCRIPTOR_ONSET_CHORD_TOLERANCE:
            attacks.append(t)
    if len(attacks) < _MUSCRIPTOR_ONSET_MIN_COUNT:
        return 0.0

    hop = 64  # 4 ms at 16 kHz
    pwr = np.abs(librosa.stft(audio, n_fft=512, hop_length=hop, center=True)) ** 2
    if pwr.shape[1] < 3:
        return 0.0
    flux = np.maximum(0.0, pwr[:, 2:] - pwr[:, :-2]).sum(axis=0)
    env = np.pad(flux, (1, 1))
    times = np.arange(len(env), dtype=np.float64) * (hop / sr)

    deltas = np.arange(-0.015, _MUSCRIPTOR_ONSET_MAX_LAG + 0.0005, 0.001)
    obs = np.asarray(attacks, dtype=np.float64)
    vals = np.interp(obs[:, None] - deltas[None, :], times, env, left=0.0, right=0.0)
    peaks = vals.max(axis=1, keepdims=True)
    valid = peaks[:, 0] > 0
    if int(np.count_nonzero(valid)) < _MUSCRIPTOR_ONSET_MIN_COUNT:
        return 0.0

    scores = (vals[valid] / peaks[valid]).mean(axis=0)
    best_idx = int(np.argmax(scores))
    best_delta = float(deltas[best_idx])
    if best_delta < _MUSCRIPTOR_ONSET_MIN_LAG or best_delta > _MUSCRIPTOR_ONSET_MAX_LAG:
        return 0.0

    best_score = float(scores[best_idx])
    median_score = float(np.median(scores))
    zero_idx = int(np.argmin(np.abs(deltas)))
    zero_score = float(scores[zero_idx])
    if median_score <= 0 or best_score < median_score * _MUSCRIPTOR_ONSET_MIN_PEAK_RATIO:
        return 0.0
    if zero_score > 0 and best_score < zero_score * _MUSCRIPTOR_ONSET_MIN_GAIN_RATIO:
        return 0.0
    return round(best_delta, 4)


def _align_muscriptor_onsets(notes: list[dict], audio, sr: int) -> list[dict]:
    """Shift all notes earlier by one uniform transient-measured lag if present."""
    lag = _estimate_audio_onset_lag(notes, audio, sr)
    if lag <= 0.0:
        return notes
    shifted: list[dict] = []
    for n in notes:
        start = max(0.0, float(n["start"]) - lag)
        end = max(start + 0.01, float(n["end"]) - lag)
        shifted.append({**n, "start": start, "end": end})
    return shifted


@contextlib.contextmanager
def _mask_muscriptor_drums(model):
    """Forbid drum tokens during unconstrained ("All melodic instruments") runs.

    Passing all 34 melodic names via `instruments=` would prepend 34 instrument
    conditioning tokens to the transformer. Keeping `instruments=None` preserves
    the exact unconditional prompt while still hard-masking drum tokens out of
    the LM logits so no per-chunk token budget is wasted on drums we discard.
    """
    tokenizer = getattr(model, "_tokenizer", None)
    lm = getattr(model, "_model", None)
    vocab = getattr(tokenizer, "_vocab", None)
    orig_generate = getattr(lm, "generate", None)
    if not vocab or not callable(orig_generate):
        yield
        return
    drum_ids = [i for i, ev in enumerate(vocab) if getattr(ev, "type", None) == "drum"]
    if not drum_ids:
        yield
        return

    import torch

    device = getattr(model, "_device", None)
    drum_tensor = torch.tensor(drum_ids, device=device, dtype=torch.long)

    def _generate_no_drums(*args, **kwargs):
        if kwargs.get("forbidden_tokens") is None:
            kwargs["forbidden_tokens"] = drum_tensor
        return orig_generate(*args, **kwargs)

    had_instance_attr = "generate" in getattr(lm, "__dict__", {})
    lm.generate = _generate_no_drums
    try:
        yield
    finally:
        if had_instance_attr:
            lm.generate = orig_generate
        else:
            delattr(lm, "generate")


def muscriptor_dir(variant: str = "large") -> Path:
    """Folder where the user places a MuScriptor variant's Hugging Face files."""
    if variant not in ("small", "medium", "large"):
        raise ValueError(f"Unknown MuScriptor variant: {variant}")
    return data_root() / "models" / f"muscriptor-{variant}"


def muscriptor_checkpoint_path(variant: str = "large") -> Path:
    """The weights file a MuScriptor variant needs. Absent means unavailable."""
    return muscriptor_dir(variant) / "model.safetensors"


def detect_notes_muscriptor(
    audio_path: Path,
    instruments: str | list[str] | None = None,
    variant: str = "large",
) -> tuple[list[dict], str | None]:
    """Run a MuScriptor variant locally and return note dicts (+ optional warning)."""
    ckpt = muscriptor_checkpoint_path(variant) if variant != "large" else muscriptor_checkpoint_path()
    if not ckpt.is_file():
        return [], f"Place model.safetensors in models/muscriptor-{variant}/ (see Settings > Models)."

    resolved_instruments = resolve_muscriptor_instruments(instruments)

    try:
        import contextlib
        import io

        import librosa
        import torch
        from muscriptor import NoteStartEvent, TranscriptionModel
        from muscriptor.events import ProgressEvent
        from muscriptor.tokenizer.notes import DRUM_PROGRAM, Note, trim_overlapping_notes, validate_notes
    except Exception as exc:  # pragma: no cover - import guard
        return [], f"MuScriptor unavailable: {exc}"

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = None
    try:
        audio, _ = librosa.load(str(audio_path), sr=MUSCRIPTOR_SR, mono=True)
        if audio.size == 0:
            return [], None
        wav = torch.from_numpy(audio)
        processing.report(f"Loading MuScriptor {variant.title()} model", device=device)
        # muscriptor prints timing lines with Unicode arrows to stderr; funnel
        # stdout/stderr into a buffer so cp1252 Windows consoles never crash.
        sink = io.StringIO()
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            model = TranscriptionModel.load_model(ckpt, device=device)
            raw_notes: list[Note] = []
            open_notes: dict[int, Note] = {}
            mask_ctx = (
                _mask_muscriptor_drums(model)
                if resolved_instruments is None
                else contextlib.nullcontext()
            )
            with mask_ctx:
                for ev in model.transcribe((wav, MUSCRIPTOR_SR), instruments=resolved_instruments):
                    if isinstance(ev, ProgressEvent):
                        processing.report("Transcribing notes", ev.completed, ev.total, device)
                        continue
                    if isinstance(ev, NoteStartEvent):
                        is_drum = ev.instrument == "drums"
                        program = DRUM_PROGRAM if is_drum else model._program_for_instrument(ev.instrument)
                        open_notes[ev.index] = Note(
                            is_drum=is_drum,
                            program=program,
                            onset=ev.start_time,
                            offset=ev.start_time,
                            pitch=ev.pitch,
                        )
                    else:
                        note = open_notes.pop(ev.start_event_index, None)
                        if note is not None:
                            note.offset = ev.end_time
                            raw_notes.append(note)
            cleaned = trim_overlapping_notes(validate_notes(raw_notes, fix=True), sort=True)
    except Exception as exc:
        return [], f"MuScriptor failed: {exc}"
    finally:
        model = None
        _release_torch_memory(device)

    notes: list[dict] = []
    for n in cleaned:
        if n.is_drum:
            continue
        pitch = int(n.pitch)
        if pitch < MIDI_LOW or pitch > MIDI_HIGH:
            continue
        onset = max(0.0, float(n.onset))
        offset = max(onset + 0.01, float(n.offset))
        notes.append({
            "start": onset,
            "end": offset,
            "pitch": pitch,
            "name": librosa.midi_to_note(pitch, unicode=False),
            # MuScriptor does not predict per-note velocity/confidence.
            "confidence": 1.0,
        })
    return _align_muscriptor_onsets(_deduplicate_muscriptor_notes(notes), audio, MUSCRIPTOR_SR), None


def detect_notes_muscriptor_small(
    audio_path: Path,
    instruments: str | list[str] | None = None,
) -> tuple[list[dict], str | None]:
    """Run MuScriptor Small locally and return note dicts (+ optional warning)."""
    return detect_notes_muscriptor(audio_path, instruments=instruments, variant="small")


def detect_notes_muscriptor_medium(
    audio_path: Path,
    instruments: str | list[str] | None = None,
) -> tuple[list[dict], str | None]:
    """Run MuScriptor Medium locally and return note dicts (+ optional warning)."""
    return detect_notes_muscriptor(audio_path, instruments=instruments, variant="medium")


# --- Detector registry -------------------------------------------------------
# On-demand note detectors, selectable per stem in the editor. Each takes an
# audio path and returns (notes, warning). All return the same note shape, so a
# result drops straight into the selected edit lane. Add more here (pYIN, CREPE, ...).
# `ready` prevents a selectable entry from triggering a surprise download. A
# detector with missing weights remains visible but disabled. Omit it when the
# model ships inside its own package, so there is nothing to be ready for.
_MUSCRIPTOR_INSTRUMENT_CHOICES = [
    {"id": entry["id"], "label": entry["label"]}
    for entry in MUSCRIPTOR_INSTRUMENT_OPTIONS
]

DETECTORS: dict[str, dict] = {
    "basic_pitch": {
        "label": "Basic Pitch (polyphonic model)",
        "fn": detect_notes,
        "accepts_stem": True,
    },
    "muscriptor_small": {
        "label": MUSCRIPTOR_VARIANTS["muscriptor_small"]["label"],
        "fn": detect_notes_muscriptor_small,
        "ready": lambda: muscriptor_checkpoint_path("small").is_file(),
        "instruments": _MUSCRIPTOR_INSTRUMENT_CHOICES,
    },
    "muscriptor_medium": {
        "label": MUSCRIPTOR_VARIANTS["muscriptor_medium"]["label"],
        "fn": detect_notes_muscriptor_medium,
        "ready": lambda: muscriptor_checkpoint_path("medium").is_file(),
        "instruments": _MUSCRIPTOR_INSTRUMENT_CHOICES,
    },
    "muscriptor": {
        "label": MUSCRIPTOR_VARIANTS["muscriptor"]["label"],
        "fn": detect_notes_muscriptor,
        "ready": lambda: muscriptor_checkpoint_path().is_file(),
        "instruments": _MUSCRIPTOR_INSTRUMENT_CHOICES,
    },
}


def list_detectors() -> list[dict]:
    """Every detector for the editor's per-stem model dropdown.

    Missing weights make a detector unavailable instead of hiding it, matching
    the separator picker. Detection never downloads weights implicitly; users
    install them explicitly from Settings > Components.
    """
    from .models import availability_reason

    rows = []
    for detector_id, entry in DETECTORS.items():
        available = bool(entry.get("ready", _always_ready)())
        row = {
            "id": detector_id,
            "label": entry["label"],
            "available": available,
        }
        if entry.get("instruments"):
            row["instruments"] = entry["instruments"]
        if not available:
            row["reason"] = availability_reason(detector_id) or "Missing model files"
        rows.append(row)
    return rows


def _always_ready() -> bool:
    return True


def detect(
    audio_path: Path,
    model: str,
    start: float | None = None,
    end: float | None = None,
    cents: float = 0.0,
    instruments: str | list[str] | None = None,
    stem: str | None = None,
) -> tuple[list[dict], str | None]:
    """Run one registered detector by id on an audio file.

    With `start`/`end` (seconds) the detector runs on just that time slice and
    the returned note times are offset back to absolute song time — so the
    editor can detect within a selected frame instead of the whole stem.

    With `cents` (the recording's offset from A440) the detector hears the audio
    moved back to A440, so a note sitting near a quarter tone rounds to the right
    pitch. The samples are relabelled at a different rate (exact, no artifacts),
    which changes speed too; the note times are scaled back.
    """
    entry = DETECTORS.get(model)
    if entry is None:
        return [], f"Unknown detector: {model}"

    def _run(path: Path) -> tuple[list[dict], str | None]:
        kwargs: dict = {}
        if entry.get("instruments") and instruments is not None:
            kwargs["instruments"] = instruments
        if entry.get("accepts_stem") and stem is not None:
            kwargs["stem"] = stem
        return entry["fn"](path, **kwargs)

    if start is None and end is None and not cents:
        return _run(audio_path)

    # Region-scoped: extract the slice to a temp WAV, detect on it, then shift
    # every note back into absolute time. librosa.load reads only [offset, +dur)
    # and copes with whatever the stem audio is (wav/opus/mp3), unlike a raw
    # soundfile read.
    import os
    import tempfile

    import librosa
    import soundfile as sf

    start = max(0.0, float(start or 0.0))
    dur = None if end is None else max(0.0, float(end) - start)
    if dur is not None and dur <= 0:
        return [], None
    y, sr = librosa.load(str(audio_path), sr=None, mono=True, offset=start, duration=dur)
    if y.size == 0:
        return [], None
    fd, tmp_name = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    tmp = Path(tmp_name)
    rate = int(round(sr * 2 ** (-cents / 1200)))
    speed = rate / sr   # played this much faster; detected times shrink by it
    try:
        sf.write(str(tmp), y, rate)
        notes, warn = _run(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    for n in notes:
        n["start"] = float(n["start"]) * speed + start
        n["end"] = float(n["end"]) * speed + start
    return notes, warn


def list_separators() -> list[dict]:
    """[{id, label, available, stems}] for the analyze-time separator dropdown.

    `stems` is the set of separable layers a backend can produce (excluding the
    always-present full mix), shaped as [{id, label}] for the new-project picker.
    """
    from . import roformer
    from .models import availability_reason

    demucs_stems = [{"id": sid, "label": label} for sid, label in SEPARABLE_STEMS]
    rofo_stems = [
        {"id": sid, "label": STEM_LABELS.get(sid, sid.title())}
        for sid in roformer.instruments()
    ]
    demucs_reason = availability_reason("demucs")
    return [
        {"id": "demucs", "label": "Demucs (6-stem model)",
         "available": not demucs_reason, "reason": demucs_reason,
         "stems": demucs_stems},
        {"id": "roformer", "label": "BS-RoFormer (6-stem model)", "available": roformer.available(),
         "reason": availability_reason("roformer"),
         "stems": rofo_stems},
    ]


def _run_separator(
    separator: str, input_path: Path, out_dir: Path, wanted: list[str]
) -> tuple[dict[str, Path], str | None]:
    if separator == "roformer":
        from . import roformer

        return roformer.separate(input_path, out_dir, wanted=tuple(wanted))
    return separate_stems(input_path, out_dir)


def _separated_wav(job_dir: Path, separator: str, input_path: Path, stem_id: str) -> Path | None:
    """Path to an already-separated stem wav left on disk by a prior run, or None."""
    if separator == "roformer":
        p = job_dir / "stems" / "roformer" / f"{stem_id}.wav"
    else:
        p = job_dir / "stems" / DEMUCS_MODEL / input_path.stem / f"{stem_id}.wav"
    return p if p.exists() else None


def add_stem(
    job_dir: Path, input_path: Path, separator: str, stem_id: str, out_id: str | None = None,
    work_dir: Path | None = None,
) -> tuple[StemView, str | None]:
    """Render one extra separable stem on demand (transcode + CQT → a StemView).

    Reuses the separated wav already on disk when present — Demucs' 6-source pass
    yields every stem in one go, so adding "drums" later costs only a transcode +
    spectrogram. Falls back to re-running the separator for just this stem.

    `stem_id` is the separable part to extract (e.g. "guitar"); `out_id` is the id
    it's stored/served under, defaulting to `stem_id`. They differ when a project
    mixes backends and needs two different "guitar" extractions to coexist (the
    New Project modal's per-stem backend picker) — each call mints its own out_id
    so the results don't collide.
    """
    job_dir = Path(job_dir)
    destination = Path(work_dir) if work_dir is not None else job_dir
    out_id = out_id or stem_id
    warn: str | None = None
    src = _separated_wav(job_dir, separator, input_path, stem_id)
    if src is None:
        produced, warn = _run_separator(separator, input_path, destination / "stems", [stem_id])
        src = produced.get(stem_id)
        if src is None:
            raise ValueError(warn or f"Cannot create the audio layer '{stem_id}'.")
    processing.report("Encoding separated audio")
    playback = destination / f"playback_{out_id}.opus"
    audio_path = playback if _to_playback(src, playback) else src
    # Spectrogram is computed from the lossless separated wav, not the lossy
    # playback, so the CQT stays accurate even though playback is compressed.
    processing.report("Building spectrogram")
    spec = compute_spectrogram(src, destination / f"spectrogram_{out_id}.png")
    name = STEM_LABELS.get(stem_id, stem_id.title())
    return StemView(id=out_id, name=name, audio_path=audio_path, spectrogram=spec), warn


def separate_into_stem(
    job_dir: Path, input_path: Path, separator: str, part: str, stem_id: str, name: str,
    work_dir: Path | None = None,
) -> tuple[StemView, str | None]:
    """Separate `part` out of any file (a layer's own audio, an upload) into `stem_id`.

    Unlike add_stem this never touches the full song's separation cache in
    `stems/`: the input is not the full song, so its results must not be found
    there later. The separated wav is kept as `upload_{stem_id}.wav`, the layer's
    lossless audio for the next "from this layer" pass. Everything is written to
    `work_dir` when given (processing.run publishes it only on success); the
    layer's older uploads are the caller's to drop afterwards.
    """
    import shutil
    import tempfile

    destination = Path(work_dir) if work_dir is not None else Path(job_dir)
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        produced, warn = _run_separator(separator, input_path, Path(tmp), [part])
        src = produced.get(part)
        if src is None:
            raise ValueError(warn or f"Cannot create the audio layer '{part}'.")
        kept = destination / f"upload_{stem_id}{src.suffix or '.wav'}"
        shutil.move(src, kept)
    processing.report("Encoding separated audio")
    return ingest_stem(kept, destination, stem_id, name), warn


def ingest_stem(
    src_path: Path, job_dir: Path, stem_id: str, name: str, with_tempo: bool = False
) -> StemView:
    """Register an audio file as a stem view with no separation step — either the
    full song (with_tempo=True) or a stem the user already separated themselves
    and is uploading directly (the New Project modal's "Upload my own" path).
    """
    job_dir = Path(job_dir)
    playback = job_dir / f"playback_{stem_id}.opus"
    audio_path = playback if _to_playback(src_path, playback) else src_path
    spec = compute_spectrogram(src_path, job_dir / f"spectrogram_{stem_id}.png", with_tempo=with_tempo)
    return StemView(id=stem_id, name=name, audio_path=audio_path, spectrogram=spec)


def analyze(
    input_path: Path,
    job_dir: Path,
    separate: bool = True,
    separator: str = "demucs",
    stems: list[str] | None = None,
) -> AnalysisResult:
    """Separate into stems and render playback audio + spectrogram per stem.

    `separator` selects the backend ("demucs" or "roformer"). `stems` is the list
    of separable stem ids to surface (e.g. ["guitar", "bass", "vocals"]); the full
    mix is always surfaced. Note detection is NOT run here — it's an on-demand,
    per-stem action (see the detector registry / detect endpoint).
    """
    job_dir.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    # Which separable stems to surface, in the canonical SEPARABLE_STEMS order.
    requested = stems if stems is not None else list(DEFAULT_STEMS)
    wanted = [sid for sid, _ in SEPARABLE_STEMS if sid in requested]

    # Source audio per stem id (lossless), before transcoding to lossy playback.
    sources: dict[str, Path] = {MIX_STEM[0]: input_path}
    names: dict[str, str] = {MIX_STEM[0]: MIX_STEM[1]}
    separated = False
    if separate and wanted:
        produced, warn = _run_separator(separator, input_path, job_dir / "stems", wanted)
        if produced:
            separated = True
            for sid in wanted:
                if sid in produced:
                    sources[sid] = produced[sid]
                    names[sid] = STEM_LABELS.get(sid, sid.title())
            if warn:  # produced stems but with a note (e.g. RoFormer GPU->CPU fallback)
                warnings.append(warn)
        elif warn:
            warnings.append(warn + " Only the full song is available.")

    views: list[StemView] = []
    tempo: float | None = None
    offset: float | None = None
    order = [MIX_STEM[0]] + wanted
    for sid in order:
        src = sources.get(sid)
        if src is None:
            continue
        # Render lossy Opus playback (small, seeks sample-accurately). The
        # spectrogram below is computed from the lossless `src`, so compression
        # never touches the CQT.
        playback = job_dir / f"playback_{sid}.opus"
        audio_path = src
        if _to_playback(src, playback):
            audio_path = playback
        elif sid == MIX_STEM[0]:
            warnings.append("Cannot create playback audio. Seeking can be inaccurate.")

        want_tempo = sid == MIX_STEM[0]  # beat-track once, on the full song
        spec = compute_spectrogram(src, job_dir / f"spectrogram_{sid}.png", with_tempo=want_tempo)
        if want_tempo:
            tempo = spec.get("tempo")
            offset = spec.get("offset")
        views.append(StemView(id=sid, name=names[sid], audio_path=audio_path, spectrogram=spec))

    return AnalysisResult(
        duration=views[0].spectrogram["duration"],
        sample_rate=views[0].spectrogram["sample_rate"],
        tempo=tempo,
        offset=offset,
        stems=views,
        separated=separated,
        warnings=warnings,
        separator=separator if separated else None,
    )
