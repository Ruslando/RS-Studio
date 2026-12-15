# The installer's command line for the Electron launcher (launcher/main.js runs it):
# bootstrap/installer.py, standard library only, with uv beside it. A folder, not one
# file: the launcher runs it many times, and a one-file build unpacks itself every time.
#   build/cpu-venv/Scripts/python -m PyInstaller rs-installer.spec --noconfirm --distpath dist --workpath build/rs-installer
import os
import shutil

uv = os.environ.get("RS_BOOTSTRAP_UV") or shutil.which("uv")
if not uv:
    raise RuntimeError("uv is required: install uv or set RS_BOOTSTRAP_UV")

a = Analysis(
    ["bootstrap/installer.py"], pathex=["bootstrap"], binaries=[(uv, ".")],
    datas=[("licenses/uv", "licenses/uv")],
    excludes=["rs_studio", "torch", "numpy", "scipy", "llvmlite", "numba", "onnxruntime", "tkinter",
              "cryptography", "PIL", "webview", "clr_loader", "pythonnet"],
)
pyz = PYZ(a.pure)
# A console program: the launcher reads its JSON lines and starts it without a window.
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="rs-installer", icon="assets/icon.ico", console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="rs-installer", upx=False)
