from __future__ import annotations

import argparse
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rs-studio",
        description="Transcription and charting tool for Rocksmith 2014",
    )
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="Start the web UI and the analysis server.")
    p_serve.add_argument("--host", choices=["127.0.0.1", "localhost", "::1"], default="127.0.0.1",
                         help="Loopback address for the local desktop server.")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.add_argument(
        "--reload", action="store_true",
        help="Restart the server when the source code changes.",
    )

    # Same server, in RS Studio's window (launcher/, Electron) instead of a browser tab:
    # a window can ask its own question before it closes, and a browser tab can only
    # ever show the browser's "leave site?" prompt.
    sub.add_parser("app", help="Open this source folder in the RS Studio window. Needs Node.js: run npm install in launcher/.")

    p_an = sub.add_parser("analyze", help="Analyze one file and write notes JSON.")
    p_an.add_argument("audio", help="Path to a song or already-separated stem.")
    p_an.add_argument("--output", default="outputs", help="Directory for generated files.")
    p_an.add_argument(
        "--no-separate", action="store_true",
        help="Do not separate the audio. Analyze the file as it is.",
    )
    p_an.add_argument(
        "--separator", choices=["demucs", "roformer"], default="demucs",
        help="Stem separation backend (default: demucs).",
    )

    p_rt = sub.add_parser("runtime", help="Show or switch the Python runtime (auto, cuda, cpu).")
    p_rt.add_argument(
        "mode", nargs="?", choices=["auto", "cuda", "cpu"],
        help="Choose 'auto' (match hardware), 'cuda' (NVIDIA GPU), or 'cpu'. Omit to inspect.",
    )
    return parser


def _run_analyze(args: argparse.Namespace) -> None:
    from . import pipeline

    in_path = Path(args.audio)
    if not in_path.exists():
        raise SystemExit(f"No such file: {in_path}")

    job_dir = Path(args.output)
    result = pipeline.analyze(
        in_path, job_dir, separate=not args.no_separate, separator=args.separator,
    )

    print(f"Separated: {result.separated} ({result.separator})   "
          f"Duration: {result.duration:.1f}s   Tempo: {result.tempo}   Offset: {result.offset}")
    print(f"Stems ({len(result.stems)}):")
    for v in result.stems:
        print(f"  · {v.id:<7} {v.spectrogram['image']}  ({v.audio_path.name})")
    for w in result.warnings:
        print(f"  ! {w}")


def _run_window() -> None:
    import os
    import shutil
    import subprocess
    import sys

    from . import runtime

    repo = Path(__file__).resolve().parents[2]
    launcher = repo / "launcher"
    npm = shutil.which("npm")
    if not npm or not (launcher / "node_modules" / "electron").is_dir():
        raise SystemExit(f"The window needs Node.js and its packages: cd {launcher}, then npm install")
    # Started from inside an editor that is an Electron app, Electron would run as plain Node.
    env = {key: value for key, value in os.environ.items() if key != "ELECTRON_RUN_AS_NODE"}
    # Let launcher/main.js pick .venv-cuda or .venv dynamically unless the user ran a custom Python.
    if not os.environ.get("RS_STUDIO_PYTHON") and not runtime.is_repo_managed_python(Path(sys.executable), repo):
        env["RS_STUDIO_PYTHON"] = sys.executable
    raise SystemExit(subprocess.call([npm, "start"], cwd=launcher, env=env))


def _run_runtime(mode: str | None) -> None:
    from . import runtime

    repo = runtime.repo_root()
    if mode is None:
        gpu = runtime.detect_nvidia_gpu()
        pref = runtime.read_preference(repo) or "auto"
        target, active = runtime.preferred_source_python(repo)
        print(f"Active runtime: {active.upper()} ({target})")
        print(f"Preference:     {pref}")
        print(f"CUDA env:       {'ready' if runtime.cuda_ready(repo) else 'not installed'}"
              + ("" if not runtime.cuda_ready(repo) or runtime.cuda_up_to_date(repo) else " (update needed)"))
        print(f"GPU check:      {gpu['reason']}")
        return

    try:
        result = runtime.ensure_runtime(repo, mode)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(str(exc)) from exc
    print(f"Runtime set to {result['runtime'].upper()} ({result['python']}).")
    if result["runtime"] == "cuda" and result["gpu"].get("reason"):
        print(f"Detected GPU: {result['gpu']['reason']}")


def main() -> None:
    import sys

    from . import runtime

    parser = build_parser()
    args = parser.parse_args()

    if args.command in ("serve", "analyze"):
        runtime.maybe_handoff_to_cuda(sys.argv[1:])

    if args.command == "serve":
        from . import server

        print(f"Serving on http://{args.host}:{args.port}")
        server.serve(host=args.host, port=args.port, reload=args.reload)
    elif args.command == "app":
        _run_window()
    elif args.command == "analyze":
        _run_analyze(args)
    elif args.command == "runtime":
        _run_runtime(args.mode)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
