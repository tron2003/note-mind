# Architecture

```
┌──────────────────────────── Electron app ────────────────────────────┐
│ main process  electron/main.js                                        │
│   single-instance lock · menu · window state · auto-update            │
│   flush-before-close handshake · per-launch token                     │
│   electron/sidecar.js: spawn, health-check, restart on crash (≤3)     │
│                                                                       │
│ renderer  renderer/*   sandboxed, contextIsolation, no Node           │
│   app.js     state, API client, save/conflict flow, panels            │
│   editor     CodeMirror 6 + markdown preview (bundled by esbuild)     │
│   tree.js    folder tree, quick switcher   graph.js  link graph       │
│   ui.js      dialogs, toasts, context menu                            │
└───────────────────────────────┬───────────────────────────────────────┘
                                │ HTTP + SSE on 127.0.0.1:<random port>
                                │ X-NoteMind-Token on every request
┌───────────────────────────────▼───────────────────────────────────────┐
│ sidecar  backend/   FastAPI · frozen with PyInstaller for release      │
│                                                                        │
│  main.py ── middleware: Host check → size cap → token → error contract │
│     │                                                                  │
│     ├─ vault.py      files: scan, parse, atomic write, rename, trash,  │
│     │                link rewrite, conflict check (content hash)       │
│     ├─ indexer.py    background task: full/incremental scan, watchdog, │
│     │                worker-thread parsing, batched embedding          │
│     ├─ db.py         SQLite WAL: notes, chunks, FTS5, vectors, links   │
│     ├─ search.py     BM25 + vector, Reciprocal Rank Fusion             │
│     ├─ related.py    note centroids + MMR, unlinked mentions, graph    │
│     ├─ rag.py        LangGraph: expand → retrieve → generate (SSE)     │
│     ├─ providers/    OpenAI-compatible HTTP client · local fastembed   │
│     ├─ secrets_store OS keychain via keyring (0600-file fallback)      │
│     └─ filelock.py   one process per vault index                       │
└────────────────────────────────────────────────────────────────────────┘
```

## Data ownership

| Data | Where | Authority |
|---|---|---|
| Notes | the vault folder | **source of truth** |
| Index (notes, chunks, FTS, vectors, links) | `<appdata>/NoteMind/indexes/<hash>.db` | derived; safe to delete |
| Index lock | `<appdata>/NoteMind/indexes/<hash>.lock` | held while a vault is open |
| Config (no secrets) | `<appdata>/NoteMind/config.json` | user settings, `config_version` 2 |
| API keys | OS keychain, service `NoteMind` | secrets |
| Logs | `<appdata>/NoteMind/logs/` | diagnostics, rotating |

`<appdata>` is `%APPDATA%` on Windows, `~/Library/Application Support` on
macOS, and `$XDG_CONFIG_HOME` or `~/.config` on Linux. It is the same folder
Electron uses for `userData`, so the installer's keep-on-uninstall setting
covers both.

## HTTP API

Every response that is an error has the shape
`{"code": "<stable id>", "message": "<for a person>", "detail": {…}}`.
The renderer switches on `code`.

| Method + path | Purpose | Notable errors |
|---|---|---|
| `GET /health` | Liveness (open); vault details only with the token | |
| `GET /version` | App and schema version (open) | |
| `GET /diagnostics` | Bug-report bundle, keys removed | |
| `GET/POST /config` | Read (keys masked) / patch settings | `config_invalid` |
| `POST /providers/test` | One real round-trip to a chat or embedding endpoint | reported as `{ok:false}` |
| `POST /vault/open` | Open a folder | `vault_not_found`, `vault_locked` |
| `GET /vault/tree`, `/vault/folders` | Notes and folders | `no_vault` |
| `GET /note` | Content + content hash | `note_not_found`, `path_outside_vault` |
| `PUT /note` | Save with `base_hash` | `save_conflict` (409, includes disk content) |
| `POST /note/create`, `/folder/create` | Create | `already_exists` |
| `POST /note/rename` | Rename or move a note or folder; optional link rewrite | `already_exists`, `invalid_operation` |
| `POST /note/delete` | To trash | `invalid_operation` |
| `GET /asset` | Vault image for the preview (token may be in `?t=`) | `invalid_operation` (not an image) |
| `POST /search` | Hybrid search | |
| `GET /related`, `/unlinked`, `/backlinks`, `/titles`, `/graph` | Link intelligence | `not_indexed` |
| `GET /index/status`, `POST /index/rebuild` | Indexing | |
| `POST /ask` | SSE: `sources`, `token`*, then `done` or `error` | `provider_failed` before streaming |

Run with `NOTEMIND_DEV_DOCS=1` to get interactive docs at `/docs`.

## Lifecycles

**Startup.** Main takes the single-instance lock, picks a free port, generates
a token, and spawns the sidecar: the frozen binary when packaged, otherwise
`.venv` → `$NOTEMIND_PYTHON` → `py`/`python3`. It polls `/health` until ready,
then opens the window. The sidecar reopens the last vault, taking its file
lock, and starts the indexer.

**Save.** The editor autosaves 1.2 s after typing stops:
`PUT /note {path, content, base_hash}`. The backend compares `base_hash` with
the file's current hash. If they differ it returns `409 save_conflict` with
the disk content, and the renderer shows the conflict dialog. Otherwise it
writes atomically and calls `indexer.touch(path)`. After a debounce the note
is re-chunked and embedded, and the vector index reloads.

**External change.** watchdog marks changed files dirty; a folder move or
delete triggers a cheap rescan (stat only for unchanged files). When an
indexing run finishes, and when the window regains focus, the renderer
re-fetches the open note: with no local edits it reloads silently, otherwise
the next save raises the conflict.

**Rename.** `POST /note/rename` moves the file or folder. If the stem changed
and the user agreed, `vault.rewrite_links` updates `[[old]]`, `[[old|alias]]`
and `[[old#heading]]` across the vault, skipping code blocks. Old and new
paths and every rewritten note are queued for re-indexing.

**Ask.** `POST /ask` opens an SSE stream. The LangGraph graph runs `expand`
(optional query rewrite) → `retrieve` (hybrid search, emits `sources`) →
`generate` (streams `token` events) → `done` or `error`.

**Close.** Main intercepts window close and app quit, sends `flush-request`,
and waits up to 5 s for `flush-done`. If an edit could not be saved, it asks
before discarding. Then it stops the sidecar, marking the exit as expected so
the supervisor does not restart it.

## Concurrency

- One asyncio event loop serves HTTP.
- The indexer is an asyncio task; parsing, chunking and SQLite writes run in
  `asyncio.to_thread`, and embedding is batched, so requests are never starved.
- SQLite runs in WAL mode with a connection per thread, a process-wide write
  lock, and every connection closed on vault switch (required on Windows).
- The in-memory vector matrix is guarded by an `RLock` and reloaded lazily
  after the indexer flags a change.

## Versioning and migration

- **Index schema**: `PRAGMA user_version`; numbered migrations in
  `backend/migrations.py`, applied at open; newer-than-known is refused.
- **Config**: `config_version`; `config._migrate_raw` moves it forward (v1 →
  v2 moved plaintext keys into the keychain).
- **App version**: one value in `package.json`, `backend/version.py`,
  `pyproject.toml` and CHANGELOG, checked by `scripts/check-version.js`.

## Build and distribution

```
backend/requirements.txt ─uv─► requirements.lock (hashed, universal)
                                 │ pip install --require-hashes
                                 ▼
              PyInstaller (packaging/notemind-backend.spec, one-dir)
                                 │ scripts/build_backend.py runs --self-test
                                 ▼
 renderer/editor.src.js ─esbuild─► dist/editor.bundle.js
                                 │
                                 ▼
 electron-builder ─► NSIS (Win) · dmg+zip (macOS) · AppImage+deb (Linux)
   resources/backend/notemind-backend   ◄ the frozen sidecar
                                 │ release.yml on v*.*.* tags
                                 ▼
            draft GitHub Release ─(maintainer publishes)─► electron-updater
```

See [docs/adr/](adr/) for the reasoning behind the main decisions.
