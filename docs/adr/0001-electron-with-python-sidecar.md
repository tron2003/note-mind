# ADR 0001 — Electron shell with a Python sidecar

**Status:** accepted

## Context
The editor must feel like Obsidian (CodeMirror-class editing), and the AI stack
(LangGraph, fastembed, numpy) lives in Python.

## Decision
Electron for the UI; a FastAPI process for everything else, spoken to over
loopback HTTP. The sidecar is frozen with PyInstaller for distribution.

## Consequences
- Best-in-class editor, mature packaging (electron-builder), auto-update path.
- Two runtimes in the installer (~150–250MB). Accepted.
- The HTTP boundary is a security surface; mitigated by loopback binding and a
  per-launch token (see THREAT_MODEL.md).
- The backend is independently testable without a UI.

## Alternatives considered
pywebview (smaller, but weaker editor integration and packaging), Tauri (small,
but adds Rust to the toolchain), Qt (editor quality).
