# ADR 0006: Ship the sidecar as a PyInstaller one-dir bundle

**Status:** accepted (v1.0)

## Context
NFR-7 requires that users install nothing but NoteMind. The backend needs
CPython plus native wheels (numpy, onnxruntime, tokenizers) on three
operating systems.

## Decision
Freeze the backend with PyInstaller in **one-dir** mode on each OS in CI and
ship the folder as an Electron extra resource (`resources/backend/`). The
build script executes the produced binary's `--self-test`, which checks every
runtime import and SQLite FTS5, and fails the build if it does not pass. CI
then runs the full end-to-end suite against the unpacked app.

## Consequences
- No Python on users' machines; the bundle is ~250 MB unpacked and roughly
  half that compressed in an installer.
- One-dir reaches a healthy server in about 1.4 s (measured on a Linux
  container; mostly import time for LangGraph and numpy). One-file would add a
  full re-extraction to a temp folder on every launch, and is the more common
  antivirus trigger.
- UPX is disabled for the same antivirus reason.
- Missing hidden imports show up at build time, not on a user's machine.
- Each OS must be built on that OS (no cross-freezing), which CI's matrix
  already does.

## Alternatives considered
- **Embedded Python distribution plus a venv at first run**: needs network on
  first launch and fails behind proxies.
- **Nuitka**: faster code, but much slower builds and less predictable with
  onnxruntime.
- **Rewrite the backend in Node**: loses LangGraph, fastembed and the Python
  ML ecosystem the product depends on.
