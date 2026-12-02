"""PyInstaller entry point for the NoteMind sidecar.

PyInstaller runs its entry file as a top-level script, so the package's own
`backend/__main__.py` (which uses a relative import) cannot be the entry.
"""

import multiprocessing
import sys

from backend.main import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
