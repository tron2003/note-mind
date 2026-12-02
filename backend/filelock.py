"""Cross-platform exclusive lock on a file, held for a process's lifetime.

Two backends indexing the same vault would race on the same SQLite file and
double every embedding call. Electron's single-instance lock prevents that
for the packaged app; this covers everything else (a dev backend left
running, a second checkout pointed at the same app-data folder).

The OS releases the lock automatically if the process dies, so a crash can
never leave a vault permanently "in use".
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import BinaryIO


class LockHeld(RuntimeError):
    pass


class FileLock:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._fh: BinaryIO | None = None

    def acquire(self) -> FileLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")  # noqa: SIM115 - held open on purpose
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            raise LockHeld(str(self.path)) from exc
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()).encode())
        fh.flush()
        self._fh = fh
        return self

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            fh.close()

    @property
    def held(self) -> bool:
        return self._fh is not None
