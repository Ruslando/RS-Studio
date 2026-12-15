"""Source-checkout Python runtime selection (CPU vs NVIDIA CUDA).

Installed Windows copies manage their side-by-side runtimes through
``bootstrap/installer.py``. Source checkouts (Linux and Windows) keep the
default ``.venv`` untouched for ``uv run`` and place the optional NVIDIA CUDA
environment beside it in ``.venv-cuda`` so ``uv run rs-studio ...`` never
reverts a GPU setup back to CPU.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

CUDA_VENV_NAME = ".venv-cuda"
CPU_VENV_NAME = ".venv"
RUNTIME_FILE_NAME = "runtime.json"
CUDA_STAMP_NAME = ".rs-studio-cuda.json"

# PyTorch cu126 compiled SM architectures (compute capability * 10).
CUDA_ARCHS = (50, 60, 70, 75, 80, 86, 90)
# Minimum NVIDIA driver version for CUDA 12.6 (Windows / Linux).
CUDA_DRIVER_MIN_WIN = (528, 33)
CUDA_DRIVER_MIN_LINUX = (525, 60)

NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def repo_root() -> Path:
    """Return the source checkout root that contains ``pyproject.toml``."""
    return Path(__file__).resolve().parents[2]


def venv_python(venv_dir: Path) -> Path:
    """Return the Python executable inside ``venv_dir``."""
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def lock_sha256(repo: Path) -> str | None:
    """Return the SHA-256 hex digest of ``uv.lock``, or None if absent."""
    lock = repo / "uv.lock"
    if not lock.is_file():
        return None
    return hashlib.sha256(lock.read_bytes()).hexdigest()


def read_preference(repo: Path) -> str | None:
    """Return the saved runtime choice (``'cuda'``, ``'cpu'``) or None for auto."""
    path = repo / RUNTIME_FILE_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("runtime") if isinstance(data, dict) else None
    return value if value in ("cuda", "cpu") else None


def write_preference(repo: Path, mode: str | None) -> None:
    """Save ``'cuda'`` or ``'cpu'`` to ``runtime.json``, or clear it for auto."""
    path = repo / RUNTIME_FILE_NAME
    if mode is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    if mode not in ("cuda", "cpu"):
        raise ValueError(f"Unsupported runtime mode: {mode}")
    path.write_text(json.dumps({"runtime": mode}, indent=2) + "\n", encoding="utf-8")


def _read_cuda_stamp(repo: Path) -> dict | None:
    stamp = repo / CUDA_VENV_NAME / CUDA_STAMP_NAME
    try:
        data = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_cuda_stamp(repo: Path) -> None:
    """Record that ``.venv-cuda`` finished syncing against the current lock."""
    stamp = repo / CUDA_VENV_NAME / CUDA_STAMP_NAME
    stamp.parent.mkdir(parents=True, exist_ok=True)
    payload = {"lock_sha256": lock_sha256(repo)}
    stamp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def cuda_ready(repo: Path) -> bool:
    """Return True when ``.venv-cuda`` exists and completed syncing."""
    return venv_python(repo / CUDA_VENV_NAME).is_file() and _read_cuda_stamp(repo) is not None


def cuda_up_to_date(repo: Path) -> bool:
    """Return True when ``.venv-cuda`` matches the current ``uv.lock``."""
    if not cuda_ready(repo):
        return False
    stamp = _read_cuda_stamp(repo) or {}
    current = lock_sha256(repo)
    return current is None or stamp.get("lock_sha256") == current


def detect_nvidia_gpu(query=None, *, platform: str | None = None) -> dict:
    """Check via ``nvidia-smi`` whether an NVIDIA GPU can run the CUDA build.

    Returns ``{"useful": bool, "gpu": str | None, "reason": str}``.
    """
    plat = platform or sys.platform
    if plat == "darwin":
        return {"useful": False, "gpu": None, "reason": "NVIDIA CUDA is not available on macOS."}
    if query is None:
        def query():
            tool = shutil.which("nvidia-smi")
            if not tool and plat == "win32":
                candidate = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/nvidia-smi.exe"
                if candidate.is_file():
                    tool = str(candidate)
            if not tool:
                raise FileNotFoundError("nvidia-smi")
            return subprocess.run(
                [tool, "--query-gpu=name,driver_version,memory.total,compute_cap",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=15, check=True, creationflags=NO_WINDOW,
            ).stdout
    try:
        output = query()
    except (OSError, subprocess.SubprocessError):
        return {"useful": False, "gpu": None, "reason": "No NVIDIA graphics card found."}

    def runs(arch: int) -> bool:
        return any(built // 10 == arch // 10 and built <= arch for built in CUDA_ARCHS)

    best = None
    for line in output.strip().splitlines():
        try:
            name, driver, memory, capability = (field.strip() for field in line.split(","))
            gpu = {
                "name": name,
                "driver": tuple(int(x) for x in driver.split(".")[:2]),
                "memory": int(float(memory)),
                "arch": int(round(float(capability) * 10)),
            }
        except ValueError:
            continue
        if best is None or (runs(gpu["arch"]), gpu["memory"]) > (runs(best["arch"]), best["memory"]):
            best = gpu
    if best is None:
        return {"useful": False, "gpu": None, "reason": "No NVIDIA graphics card found."}

    name = best["name"]
    if not runs(best["arch"]):
        problem = "not supported by this CUDA build" if best["arch"] > max(CUDA_ARCHS) else "too old for CUDA"
        return {"useful": False, "gpu": name, "reason": f"{name} is {problem}."}
    min_driver = CUDA_DRIVER_MIN_WIN if plat == "win32" else CUDA_DRIVER_MIN_LINUX
    if best["driver"] < min_driver:
        return {"useful": False, "gpu": name, "reason": f"{name}: NVIDIA driver too old."}
    if best["memory"] < 4096:
        return {"useful": True, "gpu": name, "reason": f"{name} · {best['memory'] / 1024:.1f} GB (low VRAM)"}
    return {"useful": True, "gpu": name, "reason": f"{name} · {best['memory'] / 1024:.0f} GB"}


def _venv_of_executable(executable: Path) -> Path:
    """Return the venv directory containing ``executable`` without dereferencing the binary symlink."""
    # Avoid Path.resolve() on the executable itself: on Linux/macOS .venv/bin/python
    # is a symlink into uv's standalone Python install outside the repo.
    abs_exe = Path(os.path.abspath(executable))
    return abs_exe.parent.parent.resolve()


def is_repo_managed_python(executable: Path, repo: Path) -> bool:
    """Return True if ``executable`` belongs to the repo's ``.venv`` or ``.venv-cuda``."""
    try:
        env_root = _venv_of_executable(executable)
    except OSError:
        return False
    return env_root in ((repo / CPU_VENV_NAME).resolve(), (repo / CUDA_VENV_NAME).resolve())


def is_cuda_venv_python(executable: Path, repo: Path) -> bool:
    """Return True if ``executable`` is inside the repo's ``.venv-cuda``."""
    try:
        return _venv_of_executable(executable) == (repo / CUDA_VENV_NAME).resolve()
    except OSError:
        return False


def preferred_source_python(repo: Path, env: Mapping[str, str] | None = None) -> tuple[Path, str]:
    """Return ``(python_path, variant)`` for a source checkout launch."""
    environ = os.environ if env is None else env
    explicit = environ.get("RS_STUDIO_PYTHON")
    if explicit:
        explicit_path = Path(explicit)
        variant = "cuda" if is_cuda_venv_python(explicit_path, repo) else "cpu"
        return explicit_path, variant
    pref = read_preference(repo)
    if pref != "cpu" and cuda_ready(repo):
        return venv_python(repo / CUDA_VENV_NAME), "cuda"
    return venv_python(repo / CPU_VENV_NAME), "cpu"


def sync_cuda(repo: Path, *, uv_bin: str | None = None) -> Path:
    """Create or update ``.venv-cuda`` with the locked CUDA dependency group."""
    uv = uv_bin or shutil.which("uv")
    if not uv:
        raise RuntimeError("uv is required to install the NVIDIA CUDA environment.")
    cmd = [uv, "sync", "--no-group", "cpu", "--group", "cuda"]
    if (repo / "uv.lock").is_file():
        cmd.insert(2, "--frozen")
    env = dict(os.environ)
    env.pop("VIRTUAL_ENV", None)
    env["UV_PROJECT_ENVIRONMENT"] = str(repo / CUDA_VENV_NAME)
    result = subprocess.run(cmd, cwd=repo, env=env)
    if result.returncode != 0:
        raise RuntimeError(f"uv sync for NVIDIA CUDA failed (exit code {result.returncode}).")
    write_cuda_stamp(repo)
    return venv_python(repo / CUDA_VENV_NAME)


def ensure_runtime(repo: Path, mode: str = "auto") -> dict:
    """Select and prepare the requested runtime (``'auto'``, ``'cuda'``, ``'cpu'``)."""
    if mode not in ("auto", "cuda", "cpu"):
        raise ValueError(f"Unsupported runtime mode: {mode}")
    gpu = detect_nvidia_gpu()
    if mode == "cpu":
        write_preference(repo, "cpu")
        return {"runtime": "cpu", "gpu": gpu, "python": str(venv_python(repo / CPU_VENV_NAME))}
    if mode == "auto" and not gpu["useful"]:
        write_preference(repo, "cpu")
        return {"runtime": "cpu", "gpu": gpu, "python": str(venv_python(repo / CPU_VENV_NAME))}
    if not cuda_up_to_date(repo):
        sync_cuda(repo)
    write_preference(repo, "cuda")
    return {"runtime": "cuda", "gpu": gpu, "python": str(venv_python(repo / CUDA_VENV_NAME))}


def maybe_handoff_to_cuda(argv: list[str], repo: Path | None = None) -> None:
    """Re-exec into ``.venv-cuda`` when CUDA is active for this source checkout.

    Returns normally when already running on CUDA, when CPU is selected, when
    ``RS_STUDIO_PYTHON`` is pinned, or when running outside a source checkout.
    """
    if os.environ.get("RS_STUDIO_NO_REEXEC") == "1" or os.environ.get("RS_STUDIO_PYTHON"):
        return
    root = repo or repo_root()
    if not (root / "pyproject.toml").is_file():
        return
    exe = Path(sys.executable)
    if is_cuda_venv_python(exe, root) or not is_repo_managed_python(exe, root):
        return
    pref = read_preference(root)
    if pref == "cpu":
        return
    if pref != "cuda" and not cuda_ready(root):
        return
    if not cuda_up_to_date(root):
        print("Updating NVIDIA CUDA environment...", file=sys.stderr, flush=True)
        try:
            sync_cuda(root)
        except Exception as exc:  # noqa: BLE001 - fall back cleanly if offline
            print(f"Warning: could not update NVIDIA CUDA environment: {exc}", file=sys.stderr, flush=True)
            if not cuda_ready(root):
                return
    target = venv_python(root / CUDA_VENV_NAME)
    if not target.is_file():
        return
    env = dict(os.environ)
    env["RS_STUDIO_NO_REEXEC"] = "1"
    cmd = [str(target), "-m", "rs_studio.cli", *argv]
    if os.name == "nt":
        raise SystemExit(subprocess.call(cmd, env=env))
    os.execve(str(target), cmd, env)

