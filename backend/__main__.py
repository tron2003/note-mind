"""Entry point for `python -m backend` and for the PyInstaller bundle."""

from __future__ import annotations

import multiprocessing
import sys

from .main import main

if __name__ == "__main__":
    # PyInstaller one-file builds re-exec the bundle for child processes;
    # without this, anything that spawns one forks the whole app again.
    multiprocessing.freeze_support()
    sys.exit(main())
