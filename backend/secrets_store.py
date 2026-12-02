"""API-key storage.

Keys go to the OS keychain (Windows Credential Manager, macOS Keychain,
Secret Service on Linux) via `keyring`. They are never written to
config.json and never returned to the renderer.

When no keychain is reachable — a headless Linux box with no Secret Service,
a locked-down CI runner — falling back silently to plaintext would break the
promise in NFR-2 without anyone noticing. So the fallback is explicit: an
owner-only file, reported by `backend_name()` and surfaced in Diagnostics.

Set NOTEMIND_SECRETS=memory to keep keys in-process only (tests).
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .logging_setup import get

log = get("secrets")

SERVICE = "NoteMind"
_lock = threading.RLock()
_memory: dict[str, str] = {}
_backend: str | None = None


def _file_path() -> Path:
    from .config import app_dir  # local import: config imports this module

    return app_dir() / "secrets.json"


def _keyring_usable() -> bool:
    try:
        import keyring
        from keyring.backends import fail

        kr = keyring.get_keyring()
        if isinstance(kr, fail.Keyring):
            return False
        # Some "chainer" backends only fail on first real use; probe once.
        keyring.get_password(SERVICE, "__probe__")
        return True
    except Exception as exc:
        log.warning("OS keychain unavailable (%s); using owner-only file", exc)
        return False


def backend_name() -> str:
    """'keychain', 'file' or 'memory'. Decided once per process."""
    global _backend
    with _lock:
        if _backend is None:
            if os.environ.get("NOTEMIND_SECRETS") == "memory":
                _backend = "memory"
            elif _keyring_usable():
                _backend = "keychain"
            else:
                _backend = "file"
        return _backend


def _reset_for_tests() -> None:
    global _backend
    with _lock:
        _backend = None
        _memory.clear()


# ---- file fallback -----------------------------------------------------
def _read_file() -> dict[str, str]:
    p = _file_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text("utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_file(data: dict[str, str]) -> None:
    p = _file_path()
    tmp = p.with_suffix(".tmp")
    # Create with 0600 before writing so the key is never briefly world-readable.
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    tmp.replace(p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


# ---- public API --------------------------------------------------------
def get_secret(name: str) -> str:
    with _lock:
        kind = backend_name()
        if kind == "memory":
            return _memory.get(name, "")
        if kind == "keychain":
            try:
                import keyring

                return keyring.get_password(SERVICE, name) or ""
            except Exception as exc:
                log.error("keychain read failed for %s: %s", name, exc)
                return ""
        return _read_file().get(name, "")


def set_secret(name: str, value: str) -> None:
    """Store a secret; an empty value deletes it."""
    with _lock:
        kind = backend_name()
        if not value:
            delete_secret(name)
            return
        if kind == "memory":
            _memory[name] = value
        elif kind == "keychain":
            import keyring

            keyring.set_password(SERVICE, name, value)
        else:
            data = _read_file()
            data[name] = value
            _write_file(data)


def delete_secret(name: str) -> None:
    with _lock:
        kind = backend_name()
        if kind == "memory":
            _memory.pop(name, None)
        elif kind == "keychain":
            try:
                import keyring

                keyring.delete_password(SERVICE, name)
            except Exception:
                pass  # already absent
        else:
            data = _read_file()
            if data.pop(name, None) is not None:
                _write_file(data)
