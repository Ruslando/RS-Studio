"""The server of RS Studio's window (launcher/main.js, Electron).

The window starts ``standalone.py --serve`` (an installed version) or the checkout's
own, reads the port this prints, and shows the app from it. The server quits with
the window, also when the window crashed.
"""
from __future__ import annotations

import os
import signal
import socket
import sys
import threading
import time

from .audio_runtime import prepare_ffmpeg


def _prep_runtime() -> None:
    # Started without a console (the window hides it), sys.stdout/stderr can be None:
    # give them a sink so logging / tqdm inside the ML libs don't crash writing to None.
    sink = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stdout is None:
        sys.stdout = sink
    if sys.stderr is None:
        sys.stderr = sink
    prepare_ffmpeg()


def _exit_now() -> None:
    """Quit at once, skipping Python's normal shutdown.

    Nothing is left to save by then: the page already asked about unsaved work
    before the window closed. Audio workers run in their own session (processing.py
    uses setsid), so they and their FFmpeg children are stopped here instead of
    being orphaned.
    """
    import multiprocessing

    for child in multiprocessing.active_children():
        try:
            if os.name == "nt":
                child.terminate()
            else:
                os.killpg(child.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            child.terminate()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa: BLE001 - a closed console must not block quitting
            pass
    os._exit(0)


def _listen(preferred: int = 8000) -> socket.socket:
    """A listening loopback socket: `preferred` if free, else any port.

    Bound here and handed to the server, so no other program can take the port
    between choosing it and serving on it.
    """
    for candidate in (preferred, 0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", candidate))
            sock.listen(128)
            return sock
        except OSError:
            sock.close()
    raise OSError("No free local port")


def _wait_for_exit(pid: int) -> None:
    """Block until process `pid` has ended, however it ended (also a crash or a kill).

    Not a pipe on stdin: on Windows a read pending on the stdin pipe blocks every
    thread that starts a subprocess with the default stdin (FFmpeg, the audio
    workers, Wwise), so uploads and exports hung.
    """
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE; none: already gone
        if handle:
            kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF)
        return
    try:
        import select

        select.select([os.pidfd_open(pid)], [], [])   # Linux 5.3+: readable once the process ends
    except ProcessLookupError:
        return
    except (AttributeError, OSError):   # no pidfd: ask every second
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                pass   # alive, another user's
            time.sleep(1)


def _exit_with(pid: int) -> None:
    _wait_for_exit(pid)
    _exit_now()


def serve_for_shell() -> None:
    """The server for the window, which started this process.

    Prints "RS_STUDIO_READY <port>" once the port is listening; requests that
    arrive before the server is up wait in the socket's queue. The window passes
    its process id (RS_STUDIO_SHELL_PID); once that process is gone, this one
    quits too and stops the audio workers on the way (_exit_now).
    """
    _prep_runtime()
    from rs_studio import server

    sock = _listen()
    shell = os.environ.get("RS_STUDIO_SHELL_PID")
    if shell:
        threading.Thread(target=_exit_with, args=(int(shell),), name="shell-watch", daemon=True).start()
    print(f"RS_STUDIO_READY {sock.getsockname()[1]}", flush=True)
    try:
        server.serve(sock=sock)
    finally:   # Ctrl+C in a terminal stops uvicorn: leave no workers behind
        _exit_now()
