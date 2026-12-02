"""Build the frozen sidecar and prove it works.

    python scripts/build_backend.py                   build + self-test
    python scripts/build_backend.py --overrides-only  just apply the overrides

1. Applies the reviewed dependency overrides (see SECURITY.md).
2. Runs PyInstaller with packaging/notemind-backend.spec.
3. Runs the resulting binary's --version and --self-test, and fails the
   build if either does not pass. A missing hidden import only shows up at
   runtime, so a build that has not been executed has not been tested.

Cross-platform on purpose: CI calls this on Windows, macOS and Linux.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "packaging" / "notemind-backend.spec"
WORK = ROOT / "build" / "pyinstaller"
DIST = ROOT / "build" / "backend"
EXE_NAME = "notemind-backend.exe" if os.name == "nt" else "notemind-backend"

# Reviewed overrides of declared upper bounds live in backend/overrides.txt
# (one source of truth, also used by `npm run lock:py`). Installing them
# here is a no-op when the hashed lock is already installed, and fixes up an
# environment built from requirements.txt alone.
OVERRIDES = [
    line.strip()
    for line in (ROOT / "backend" / "overrides.txt").read_text("utf-8").splitlines()
    if line.strip() and not line.lstrip().startswith("#")
]


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, **kw)


def apply_overrides() -> None:
    run([sys.executable, "-m", "pip", "install", "--no-deps", "--upgrade", *OVERRIDES])


def main() -> int:
    if "--overrides-only" in sys.argv:
        # CI: apply before `pip-audit` so the audit sees what actually ships.
        apply_overrides()
        return 0
    if "--skip-overrides" not in sys.argv:
        apply_overrides()

    shutil.rmtree(DIST, ignore_errors=True)
    run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            str(SPEC),
            "--noconfirm",
            "--clean",
            "--workpath",
            str(WORK),
            "--distpath",
            str(DIST),
        ],
        cwd=ROOT,
    )

    binary = DIST / "notemind-backend" / EXE_NAME
    if not binary.exists():
        print(f"build produced no binary at {binary}", file=sys.stderr)
        return 1

    # Execute what we just built. Keep the self-test away from the user's
    # real keychain and app-data folder.
    env = {**os.environ, "NOTEMIND_SECRETS": "memory"}
    run([str(binary), "--version"], env=env)
    result = subprocess.run(
        [str(binary), "--self-test"], env=env, capture_output=True, text=True
    )
    print(result.stdout)
    if result.returncode != 0:
        print(result.stderr, file=sys.stderr)
        print("frozen backend failed its self-test", file=sys.stderr)
        return result.returncode

    size = sum(f.stat().st_size for f in binary.parent.rglob("*") if f.is_file())
    print(f"backend bundle OK: {binary.parent} ({size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
