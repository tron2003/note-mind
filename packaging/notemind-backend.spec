# PyInstaller spec for the NoteMind sidecar.
#
# Build with:  python scripts/build_backend.py
# Output:      build/backend/notemind-backend/ (a one-dir bundle)
#
# One-dir rather than one-file: a one-file bundle unpacks itself to a temp
# folder on every launch, which costs seconds on startup and is the most
# common trigger for antivirus false positives on Windows.

import sys
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

ROOT = Path(SPECPATH).parent  # noqa: F821 - injected by PyInstaller

hiddenimports = [
    # uvicorn picks its loop/protocol implementations by string at runtime.
    *collect_submodules("uvicorn"),
    # keyring discovers OS backends via entry points; name them explicitly.
    *collect_submodules("keyring.backends"),
    "keyring.backends.Windows",
    "keyring.backends.macOS",
    "keyring.backends.SecretService",
    "keyring.backends.fail",
    # langgraph and langchain-core load serializers lazily.
    *collect_submodules("langgraph"),
    *collect_submodules("langchain_core"),
    "send2trash",
    "watchdog.observers",
]
if sys.platform == "win32":
    hiddenimports += ["win32timezone", "send2trash.win"]
elif sys.platform == "darwin":
    hiddenimports += ["send2trash.mac", "watchdog.observers.fsevents"]
else:
    hiddenimports += ["send2trash.plat_freedesktop", "watchdog.observers.inotify"]

datas = [
    *collect_data_files("fastembed"),
    *collect_data_files("tokenizers"),
    *collect_data_files("langgraph"),
]
binaries = [
    *collect_dynamic_libs("onnxruntime"),
    *collect_dynamic_libs("tokenizers"),
]

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "backend_entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=[
        # Never used by the sidecar; keeps the bundle small.
        "tkinter",
        "matplotlib",
        "IPython",
        "pytest",
        "torch",
        "tensorflow",
        # Optional imports reached through langchain_core / huggingface_hub
        # that the sidecar never executes. ~90 MB together. --self-test and
        # the packaged e2e run would catch a real dependency on any of them.
        "scipy",
        "pandas",
        "lxml",
        "sklearn",
        "sympy",
        # PyGObject is present on some Linux build hosts; never used.
        "gi",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="notemind-backend",
    console=True,  # stdout is how the shell reads the startup handshake
    disable_windowed_traceback=False,
    upx=False,  # UPX-packed binaries are flagged by antivirus far more often
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="notemind-backend",
)
