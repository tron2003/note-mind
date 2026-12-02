"""Application logging.

Two sinks: a rotating file in the app-data directory (what users send you
when something breaks) and stderr (what the Electron main process captures
and shows in its crash dialog).

The redaction filter is the point of this module. API keys travel through
config objects, provider errors quote response bodies, and request URLs can
carry note paths. None of that should land in a file a user emails to a
stranger.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import re
import sys
from pathlib import Path

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)-22s %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3

# Order matters: the longest, most specific patterns run first.
_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]{8,}", re.I), r"\1<redacted>"),
    (
        re.compile(r"(['\"]?api[_-]?key['\"]?\s*[:=]\s*['\"]?)[^\s'\",}]{6,}", re.I),
        r"\1<redacted>",
    ),
    (re.compile(r"(sk-|or-v1-|hf_)[A-Za-z0-9\-_]{8,}"), r"\1<redacted>"),
    (
        re.compile(r"(authorization['\"]?\s*[:=]\s*['\"]?)[^\s'\",}]{8,}", re.I),
        r"\1<redacted>",
    ),
]


class RedactingFilter(logging.Filter):
    """Scrub credentials from messages and arguments before they are written."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = redact(record.msg)
            # Only strings are rewritten. Coercing everything would turn an
            # int argument into "3" and blow up the %d in its format string.
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {
                        key: redact(value) if isinstance(value, str) else value
                        for key, value in record.args.items()
                    }
                elif isinstance(record.args, tuple):
                    record.args = tuple(
                        redact(arg) if isinstance(arg, str) else arg
                        for arg in record.args
                    )
        except Exception:
            pass
        return True


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


_configured = False


def log_dir() -> Path:
    from .config import app_dir

    d = app_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_file() -> Path:
    return log_dir() / "notemind.log"


def setup(level: str | None = None) -> logging.Logger:
    """Idempotent: safe to call from both the server and the CLI entry point."""
    global _configured
    root = logging.getLogger("notemind")
    if _configured:
        return root

    resolved = (level or os.environ.get("NOTEMIND_LOG_LEVEL") or "INFO").upper()
    root.setLevel(getattr(logging, resolved, logging.INFO))
    root.propagate = False

    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    redactor = RedactingFilter()

    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(formatter)
    stream.addFilter(redactor)
    root.addHandler(stream)

    try:
        rotating = logging.handlers.RotatingFileHandler(
            log_file(),
            maxBytes=MAX_BYTES,
            backupCount=BACKUP_COUNT,
            encoding="utf-8",
        )
        rotating.setFormatter(formatter)
        rotating.addFilter(redactor)
        root.addHandler(rotating)
    except OSError as exc:  # read-only dir, locked file, exotic permissions
        root.warning("file logging unavailable: %s", exc)

    # uvicorn is noisy at INFO and duplicates our own request logging.
    for noisy in ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _configured = True
    return root


def get(name: str) -> logging.Logger:
    return logging.getLogger(f"notemind.{name}")


def tail(lines: int = 200) -> str:
    """Recent log text for the in-app diagnostics panel."""
    path = log_file()
    if not path.exists():
        return "(no log file yet)"
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return f"(could not read log: {exc})"
    return "\n".join(content[-lines:])
