"""NoteMind sidecar: a local HTTP API over one markdown vault.

Bound to 127.0.0.1 only and guarded by a token the Electron main process
generates at launch, so another local process cannot read the vault just by
knowing the port.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import config as cfgmod
from . import logging_setup, secrets_store
from .config import Config
from .db import Database
from .errors import (
    AlreadyExists,
    ConfigInvalid,
    InvalidOperation,
    NoteMindError,
    NoteNotFound,
    NotIndexed,
    NoVaultOpen,
    PathOutsideVault,
    ProviderFailed,
    SaveConflict,
    VaultLocked,
    VaultNotFound,
)
from .filelock import FileLock, LockHeld
from .indexer import Indexer
from .providers import (
    ChatProvider,
    EmbeddingProvider,
    ProviderError,
    build_chat,
    build_embeddings,
    chat_provider,
    embedding_provider,
)
from .providers import reset as reset_providers
from .rag import RagEngine, sse
from .related import graph as build_graph
from .related import related_notes, unlinked_mentions
from .search import VectorIndex, hybrid_search
from .vault import TargetExists, Vault, WriteConflict
from .version import SCHEMA_VERSION, __version__

log = logging_setup.get("api")

AUTH_TOKEN = os.environ.get("NOTEMIND_TOKEN", "")
OPEN_PATHS = {"/health", "/version", "/docs", "/openapi.json", "/redoc"}  # docs: dev only
START_TIME = time.time()


class State:
    def __init__(self) -> None:
        self.cfg: Config = cfgmod.load()
        self.db: Database | None = None
        self.vault: Vault | None = None
        self.indexer: Indexer | None = None
        self.vindex: VectorIndex | None = None
        self.rag: RagEngine | None = None
        self.lock: FileLock | None = None

    @property
    def opened(self) -> bool:
        return self.db is not None and self.vault is not None

    def require(self) -> tuple[Database, Vault]:
        if self.db is None or self.vault is None:
            raise NoVaultOpen()
        return self.db, self.vault

    def require_index(self) -> VectorIndex:
        if self.vindex is None:
            raise NoVaultOpen()
        return self.vindex

    def require_rag(self) -> RagEngine:
        if self.rag is None:
            raise NoVaultOpen()
        return self.rag

    async def open_vault(self, path: str) -> dict[str, Any]:
        p = Path(path).expanduser()
        if not p.exists() or not p.is_dir():
            raise VaultNotFound(f"Not a folder: {p}", detail={"path": str(p)})
        if not os.access(p, os.R_OK):
            raise VaultNotFound(f"No read permission for {p}", detail={"path": str(p)})
        await self.close_vault()
        log.info("opening vault %s", p)

        index_file = cfgmod.index_path(str(p.resolve()))
        lock = FileLock(index_file.with_suffix(".lock"))
        try:
            lock.acquire()
        except LockHeld:
            raise VaultLocked(
                "This vault is already open in another NoteMind window or "
                "process. Close it there first.",
                detail={"path": str(p)},
            ) from None
        try:
            self.db = Database(index_file)
        except Exception:
            lock.release()
            raise
        self.lock = lock
        self.cfg = cfgmod.update({"vault_path": str(p.resolve())})
        self.vault = Vault(str(p.resolve()), self.cfg.index.exclude_dirs)
        self.vindex = VectorIndex(self.db)
        self.indexer = Indexer(
            self.db,
            self.vault,
            self.cfg,
            embedder_factory=lambda c: embedding_provider(c),
        )
        self.rag = RagEngine(
            self.db,
            self.vindex,
            chat_factory=lambda c: chat_provider(c),
            embed_factory=lambda c: embedding_provider(c),
        )
        await self.indexer.start(full=True)
        return {"vault": str(p.resolve()), "notes": self.db.note_count()}

    async def close_vault(self) -> None:
        if self.indexer is not None:
            await self.indexer.stop()
        if self.db is not None:
            self.db.close()
        if self.lock is not None:
            self.lock.release()
        self.db = self.vault = self.indexer = self.vindex = self.rag = None
        self.lock = None

    def embedder_or_none(self):
        try:
            return embedding_provider(self.cfg)
        except ProviderError:
            return None

    def note_id_for(self, path: str) -> int:
        db, _ = self.require()
        row = db.get_note_by_path(path)
        if row is None:
            raise NotIndexed(path)
        return int(row["id"])


state = State()
# No interactive docs in the shipped app: they are an unauthenticated page
# describing every route. Set NOTEMIND_DEV_DOCS=1 to get them back.
_DOCS = os.environ.get("NOTEMIND_DEV_DOCS") == "1"
app = FastAPI(
    title="NoteMind",
    version=__version__,
    docs_url="/docs" if _DOCS else None,
    redoc_url="/redoc" if _DOCS else None,
    openapi_url="/openapi.json" if _DOCS else None,
)

# Request limits (THREAT_MODEL T10). A note above MAX_NOTE_CHARS is refused on
# save; the indexer separately skips files over vault.MAX_NOTE_BYTES.
MAX_BODY_BYTES = 10 * 1024 * 1024
MAX_NOTE_CHARS = 5 * 1024 * 1024
MAX_QUESTION_CHARS = 4000
MAX_QUERY_CHARS = 1000

# Browsers send Host: <what was typed>. Anything other than loopback means
# either a misconfiguration or DNS rebinding (a web page re-pointing its own
# hostname at 127.0.0.1 to reach us same-origin), so refuse it outright.
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1", "testserver"}


def _error_response(exc: NoteMindError) -> JSONResponse:
    """The error contract: `code` to switch on, `message` to show, `detail`
    for structured extras. `detail` is always an object, never a bare string,
    so a client can index into it without type-checking first."""
    return JSONResponse(exc.payload(), status_code=exc.status)


@app.exception_handler(NoteMindError)
async def _handle_app_error(_request: Request, exc: NoteMindError) -> JSONResponse:
    if exc.status >= 500:
        log.error("%s: %s", exc.code, exc.message)
    else:
        log.info("%s: %s", exc.code, exc.message)
    return _error_response(exc)


@app.middleware("http")
async def auth_and_errors(request: Request, call_next):
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].lower()
    if host.startswith("[") and "]" in host:
        host = host[: host.index("]") + 1]
    if host not in _LOOPBACK_HOSTS:
        log.warning("rejected request with Host %r", request.headers.get("host"))
        return JSONResponse(
            {"code": "bad_host", "message": "Host not allowed", "detail": {}},
            status_code=421,
        )
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
        return JSONResponse(
            {"code": "too_large", "message": "Request body is too large.", "detail": {}},
            status_code=413,
        )
    needs_auth = (
        AUTH_TOKEN and request.method != "OPTIONS" and request.url.path not in OPEN_PATHS
    )
    supplied = request.headers.get("x-notemind-token", "")
    if not supplied and request.url.path == "/asset" and request.method == "GET":
        # <img src> cannot send headers. Only this read-only, image-only
        # route accepts the token as a query parameter.
        supplied = request.query_params.get("t", "")
    if needs_auth and not secrets.compare_digest(supplied, AUTH_TOKEN):
        log.warning("rejected unauthenticated %s %s", request.method, request.url.path)
        return JSONResponse(
            {"code": "unauthorized", "message": "bad or missing token", "detail": {}},
            status_code=401,
        )
    started = time.monotonic()
    try:
        response = await call_next(request)
    except NoteMindError as exc:
        # Middleware sits outside the exception-handler stack, so typed
        # errors raised inside a streaming response land here instead.
        return _error_response(exc)
    except Exception as exc:
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            {
                "code": "internal_error",
                "message": f"{type(exc).__name__}: {exc}",
                "detail": {},
            },
            status_code=500,
        )
    elapsed = (time.monotonic() - started) * 1000
    if elapsed > 1000:
        log.info("%s %s took %.0fms", request.method, request.url.path, elapsed)
    return response


# The renderer is loaded from file://, which Chromium reports as Origin
# "null". No web origin may read responses, including the open /health.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["null"],
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["Content-Type", "X-NoteMind-Token"],
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logging_setup.setup()
    log.info(
        "notemind %s starting (schema v%d, python %s)",
        __version__,
        SCHEMA_VERSION,
        sys.version.split()[0],
    )
    problems = state.cfg.validate()
    for problem in problems:
        log.warning("config: %s", problem)
    if state.cfg.vault_path and Path(state.cfg.vault_path).is_dir():
        try:
            await state.open_vault(state.cfg.vault_path)
        except Exception as e:
            log.warning("could not reopen vault %s: %s", state.cfg.vault_path, e)
    try:
        yield
    finally:
        log.info("shutting down")
        await state.close_vault()


app.router.lifespan_context = lifespan


# ---- health & config ----------------------------------------------------
@app.get("/health")
async def health(request: Request) -> dict[str, Any]:
    """Liveness for the supervisor (no token). Details only with the token:
    the vault path says a lot about a person and is nobody else's business."""
    body: dict[str, Any] = {"ok": True, "version": __version__}
    token = request.headers.get("x-notemind-token", "")
    if not AUTH_TOKEN or secrets.compare_digest(token, AUTH_TOKEN):
        body.update(
            vault=state.cfg.vault_path,
            opened=state.opened,
            notes=state.db.note_count() if state.db else 0,
        )
    return body


@app.get("/version")
async def version() -> dict[str, Any]:
    return {
        "version": __version__,
        "schema_version": SCHEMA_VERSION,
        "python": sys.version.split()[0],
        "platform": sys.platform,
    }


@app.get("/diagnostics")
async def diagnostics(log_lines: int = Query(200, ge=0, le=2000)) -> dict[str, Any]:
    """Everything a bug report needs, with credentials already stripped.

    Surfaced in the UI behind a copy button so users send this instead of a
    screenshot of a toast.
    """
    cfg = state.cfg
    return {
        "version": __version__,
        "schema_version": SCHEMA_VERSION,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "uptime_seconds": round(time.time() - START_TIME, 1),
        "vault_open": state.opened,
        "vault_name": Path(cfg.vault_path).name if cfg.vault_path else None,
        "counts": {
            "notes": state.db.note_count() if state.db else 0,
            "chunks": state.db.chunk_count() if state.db else 0,
            "embedded": state.db.embedded_count() if state.db else 0,
        },
        "index_status": dict(state.indexer.status) if state.indexer else None,
        "config_problems": cfg.validate(),
        "providers": {
            "chat": {
                "kind": cfg.llm.kind,
                "base_url": cfg.llm.base_url,
                "model": cfg.llm.model,
                "key_set": bool(cfg.llm.api_key),
            },
            "embeddings": {
                "kind": cfg.embeddings.kind,
                "base_url": cfg.embeddings.base_url,
                "model": cfg.embeddings.model,
                "key_set": bool(cfg.embeddings.api_key),
            },
        },
        "secrets_backend": secrets_store.backend_name(),
        "log_path": str(logging_setup.log_file()),
        "log_tail": logging_setup.tail(log_lines) if log_lines else "",
    }


@app.get("/config")
async def get_config() -> dict[str, Any]:
    d = state.cfg.to_dict()
    # Never hand the key back to the UI; only whether one is set.
    for section in ("llm", "embeddings"):
        d[section]["api_key"] = "********" if d[section].get("api_key") else ""
    return d


@app.post("/config")
async def set_config(patch: dict[str, Any] = Body(...)) -> dict[str, Any]:
    for section in ("llm", "embeddings"):
        sub = patch.get(section)
        if isinstance(sub, dict) and sub.get("api_key") == "********":
            sub.pop("api_key")  # unchanged sentinel from the UI

    candidate = Config.from_dict({**state.cfg.to_dict(), **_merged(patch)})
    problems = candidate.validate()
    fatal = [p for p in problems if "usually ends in /v1" not in p]
    if fatal:
        raise ConfigInvalid("Those settings are not valid.", detail={"problems": fatal})

    state.cfg = cfgmod.update(patch)
    reset_providers()
    log.info("config updated: %s", sorted(patch.keys()))
    if state.indexer is not None:
        state.indexer.cfg = state.cfg
        state.indexer._embedder = None
        state.indexer._nudge()
    if state.vault is not None:
        state.vault.exclude = set(state.cfg.index.exclude_dirs)
    return await get_config()


def _merged(patch: dict[str, Any]) -> dict[str, Any]:
    """Shallow section merge, mirroring config.update, for pre-validation."""
    current = state.cfg.to_dict()
    out: dict[str, Any] = {}
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(current.get(key), dict):
            out[key] = {**current[key], **value}
        else:
            out[key] = value
    return out


class VaultOpen(BaseModel):
    path: str


@app.post("/vault/open")
async def open_vault(body: VaultOpen) -> dict[str, Any]:
    return await state.open_vault(body.path)


@app.get("/vault/tree")
async def tree() -> dict[str, Any]:
    _db, vault = state.require()
    return {"files": vault.tree(), "root": str(vault.root)}


# ---- notes --------------------------------------------------------------
@app.get("/note")
async def get_note(path: str = Query(...)) -> dict[str, Any]:
    db, vault = state.require()
    try:
        content, digest = vault.read_with_hash(path)
    except FileNotFoundError:
        raise NoteNotFound(path) from None
    except ValueError:
        raise PathOutsideVault(path) from None
    row = db.get_note_by_path(path)
    return {
        "path": path,
        "content": content,
        "hash": digest,
        "note_id": row["id"] if row else None,
        "title": row["title"] if row else Path(path).stem,
        "indexed": row is not None,
    }


class NoteSave(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    content: str = Field(max_length=MAX_NOTE_CHARS)
    # Hash of the content the editor loaded. When it no longer matches the
    # file on disk the save is refused with 409 save_conflict (FR-6). Omit
    # it, or pass the disk hash from the conflict, to overwrite deliberately.
    base_hash: str | None = None


@app.put("/note")
async def save_note(body: NoteSave) -> dict[str, Any]:
    _db, vault = state.require()
    try:
        info = vault.write_text(body.path, body.content, base_hash=body.base_hash)
    except ValueError:
        raise PathOutsideVault(body.path) from None
    except WriteConflict as conflict:
        raise SaveConflict(
            conflict.path, conflict.disk_content, conflict.disk_hash
        ) from None
    if state.indexer:
        state.indexer.touch(body.path)
    return info


class NoteCreate(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    content: str = Field("", max_length=MAX_NOTE_CHARS)


@app.post("/note/create")
async def create_note(body: NoteCreate) -> dict[str, Any]:
    _db, vault = state.require()
    try:
        rel = vault.create(body.path, body.content)
    except ValueError:
        raise PathOutsideVault(body.path) from None
    if state.indexer:
        state.indexer.touch(rel)
    log.info("created note %s", rel)
    return {"path": rel}


class RenameBody(BaseModel):
    src: str
    dst: str
    update_links: bool = True


@app.post("/note/rename")
async def rename_note(body: RenameBody) -> dict[str, Any]:
    """Rename or move a note or folder (FR-2), optionally rewriting links (FR-5)."""
    _db, vault = state.require()
    try:
        is_file = vault.abs_path(body.src).is_file()
        old_paths = vault.notes_under(body.src)
        new_rel = vault.rename(body.src, body.dst)
    except FileNotFoundError:
        raise NoteNotFound(body.src) from None
    except TargetExists as exc:
        raise AlreadyExists(exc.path) from None
    except ValueError as exc:
        if "escapes vault" in str(exc):
            raise PathOutsideVault(body.dst) from None
        raise InvalidOperation(str(exc)) from None

    updated: list[str] = []
    old_stem, new_stem = Path(body.src).stem, Path(new_rel).stem
    # Includes case-only renames: those links still resolve, but should match
    # the new casing.
    if is_file and body.update_links and old_stem != new_stem:
        updated = await asyncio.to_thread(vault.rewrite_links, [old_stem], new_stem)

    new_paths = vault.notes_under(new_rel)
    if state.indexer:
        state.indexer.touch_many(old_paths + new_paths + updated)
    log.info("renamed %s -> %s (%d links updated)", body.src, new_rel, len(updated))
    return {"path": new_rel, "links_updated": updated}


class PathBody(BaseModel):
    path: str


@app.post("/note/delete")
async def delete_note(body: PathBody) -> dict[str, Any]:
    """Send a note or folder to the trash (NFR-3); never unlink."""
    _db, vault = state.require()
    try:
        affected = vault.notes_under(body.path)
        result = vault.delete(body.path)
    except FileNotFoundError:
        raise NoteNotFound(body.path) from None
    except ValueError as exc:
        if "escapes vault" in str(exc):
            raise PathOutsideVault(body.path) from None
        raise InvalidOperation(str(exc)) from None
    if state.indexer:
        state.indexer.touch_many(affected)
    log.info(
        "deleted %s to %s trash (%d notes)", body.path, result["trash"], len(affected)
    )
    return {**result, "notes": affected}


@app.post("/folder/create")
async def create_folder(body: PathBody) -> dict[str, Any]:
    _db, vault = state.require()
    try:
        rel = vault.create_folder(body.path)
    except TargetExists as exc:
        raise AlreadyExists(exc.path) from None
    except ValueError:
        raise PathOutsideVault(body.path) from None
    return {"path": rel}


@app.get("/vault/folders")
async def folders() -> dict[str, Any]:
    """Every folder in the vault, including empty ones, for the tree and move dialog."""
    _db, vault = state.require()
    out: list[str] = []
    for dirpath, dirnames, _files in os.walk(vault.root):
        dirnames[:] = sorted(d for d in dirnames if not vault._skip_dir(d))
        rel = Path(dirpath).resolve().relative_to(vault.root).as_posix()
        if rel != ".":
            out.append(rel)
    return {"folders": out}


# ---- index --------------------------------------------------------------
@app.get("/index/status")
async def index_status() -> dict[str, Any]:
    if not state.opened or state.indexer is None or state.db is None:
        return {
            "opened": False,
            "phase": "no-vault",
            "running": False,
            "total": 0,
            "done": 0,
            "errors": [],
        }
    s = dict(state.indexer.status)
    s.update(
        {
            "opened": True,
            "notes": state.db.note_count(),
            "chunks": state.db.chunk_count(),
            "embedded": state.db.embedded_count(),
        }
    )
    if state.vindex is not None and s.get("vectors_dirty"):
        state.vindex.invalidate()
        state.indexer.status["vectors_dirty"] = False
    return s


@app.post("/index/rebuild")
async def index_rebuild() -> dict[str, Any]:
    if state.indexer is None:
        raise NoVaultOpen()
    log.info("full index rebuild requested")
    if state.vindex:
        state.vindex.invalidate()
    await state.indexer.rebuild()
    return {"ok": True}


# ---- search & links -----------------------------------------------------
class SearchBody(BaseModel):
    query: str = Field(max_length=MAX_QUERY_CHARS)
    top_k: int = Field(10, ge=1, le=50)


@app.post("/search")
async def search(body: SearchBody) -> dict[str, Any]:
    db, _vault = state.require()
    hits = await hybrid_search(
        db,
        state.require_index(),
        state.embedder_or_none(),
        body.query,
        top_k=body.top_k,
        candidates=max(30, body.top_k * 3),
    )
    return {
        "query": body.query,
        "hits": hits,
        "semantic": state.embedder_or_none() is not None,
    }


@app.get("/related")
async def related(path: str = Query(...), k: int = Query(8)) -> dict[str, Any]:
    db, _vault = state.require()
    nid = state.note_id_for(path)
    return {"related": related_notes(db, state.require_index(), state.cfg, nid, k=k)}


@app.get("/unlinked")
async def unlinked(path: str = Query(...)) -> dict[str, Any]:
    db, vault = state.require()
    nid = state.note_id_for(path)
    return {"mentions": unlinked_mentions(db, vault, nid)}


@app.get("/backlinks")
async def backlinks(path: str = Query(...)) -> dict[str, Any]:
    db, _vault = state.require()
    nid = state.note_id_for(path)
    return {
        "backlinks": [
            {"note_id": r["id"], "path": r["path"], "title": r["title"]}
            for r in db.backlinks(nid)
        ],
        "outgoing": [
            {
                "title": r["target_title"],
                "alias": r["alias"],
                "path": r["path"],
                "resolved": r["target_id"] is not None,
            }
            for r in db.outgoing_links(nid)
        ],
    }


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@app.get("/titles")
async def titles(q: str = Query("", alias="q"), limit: int = 20) -> dict[str, Any]:
    """Autocomplete source for `[[` in the editor."""
    db, _vault = state.require()
    if q:
        rows = db.conn.execute(
            "SELECT title, path FROM notes WHERE title LIKE ? ESCAPE '\\' "
            "COLLATE NOCASE ORDER BY LENGTH(title) LIMIT ?",
            (f"%{_like_escape(q)}%", min(limit, 200)),
        ).fetchall()
    else:
        rows = db.conn.execute(
            "SELECT title, path FROM notes ORDER BY indexed_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return {"titles": [{"title": r["title"], "path": r["path"]} for r in rows]}


@app.get("/graph")
async def graph_view() -> dict[str, Any]:
    db, _vault = state.require()
    return build_graph(db)


IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
}
MAX_ASSET_BYTES = 25 * 1024 * 1024


@app.get("/asset")
async def asset(src: str = Query(...), note: str = Query("")):
    """Serve an image referenced from a note, for the preview pane.

    Resolution follows Obsidian: relative to the note's folder, then the
    vault root, then the first file anywhere in the vault with that name.
    """
    _db, vault = state.require()
    from urllib.parse import unquote

    src = unquote(src).split("#")[0].split("?")[0].strip()
    suffix = Path(src).suffix.lower()
    if suffix not in IMAGE_TYPES:
        raise InvalidOperation("Only images can be served.", detail={"src": src})
    note_dir = Path(note).parent.as_posix() if note else ""
    candidates = [f"{note_dir}/{src}" if note_dir else src, src]
    found: Path | None = None
    for rel in candidates:
        try:
            p = vault.abs_path(rel)
        except ValueError:
            raise PathOutsideVault(src) from None
        if p.is_file():
            found = p
            break
    if found is None:
        name = Path(src).name.lower()
        found = await asyncio.to_thread(_find_by_name, vault, name)
    if found is None:
        raise NoteNotFound(src)
    if found.stat().st_size > MAX_ASSET_BYTES:
        raise InvalidOperation("Image is too large to preview.", detail={"src": src})
    return FileResponse(
        found,
        media_type=IMAGE_TYPES[suffix],
        headers={
            "Cache-Control": "private, max-age=60",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _find_by_name(vault: Vault, name: str) -> Path | None:
    for dirpath, dirnames, filenames in os.walk(vault.root):
        dirnames[:] = [d for d in dirnames if not vault._skip_dir(d)]
        for fn in filenames:
            if fn.lower() == name:
                return Path(dirpath) / fn
    return None


class ProviderTest(BaseModel):
    section: str  # "llm" | "embeddings"
    # Unsaved values from the settings form. "********" for api_key means
    # "use the stored key", so a user can test without retyping it.
    overrides: dict[str, Any] = {}


@app.post("/providers/test")
async def test_provider(body: ProviderTest) -> dict[str, Any]:
    """FR-16: one real round-trip to the configured endpoint."""
    if body.section not in ("llm", "embeddings"):
        raise InvalidOperation("section must be 'llm' or 'embeddings'")
    current = getattr(state.cfg, body.section)
    merged = {
        **current.__dict__,
        **{k: v for k, v in body.overrides.items() if k in current.__dict__},
    }
    if merged.get("api_key") == "********":
        merged["api_key"] = current.api_key
    candidate = type(current)(**merged)

    started = time.monotonic()
    provider: ChatProvider | EmbeddingProvider | None = None
    result: dict[str, Any]
    try:
        if body.section == "llm":
            chat = build_chat(candidate)
            provider = chat
            reply = await asyncio.wait_for(
                chat.complete(
                    [{"role": "user", "content": "Reply with the single word OK."}],
                    temperature=0.0,
                    max_tokens=8,
                ),
                timeout=candidate.timeout,
            )
            result = {"reply": (reply or "").strip()[:80]}
        else:
            embedder = build_embeddings(candidate)
            provider = embedder
            vecs = await asyncio.wait_for(
                embedder.embed(["connection test"]), timeout=max(candidate.timeout, 300)
            )
            result = {"dim": len(vecs[0]) if vecs else 0}
    except ProviderError as exc:
        return {
            "ok": False,
            "message": str(exc),
            "latency_ms": round((time.monotonic() - started) * 1000),
        }
    except TimeoutError:
        return {
            "ok": False,
            "message": f"No response within {candidate.timeout:.0f}s.",
            "latency_ms": round((time.monotonic() - started) * 1000),
        }
    finally:
        if provider is not None:
            try:
                await provider.close()
            except Exception:
                pass
    return {
        "ok": True,
        "latency_ms": round((time.monotonic() - started) * 1000),
        **result,
    }


# ---- ask ----------------------------------------------------------------
class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)


@app.post("/ask")
async def ask(body: AskBody):
    state.require()
    rag = state.require_rag()
    if not state.cfg.llm.model:
        raise ProviderFailed(
            "No chat model is configured. Open Settings and set a base URL and model."
        )

    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def on_token(delta: str) -> None:
        await queue.put(sse("token", {"text": delta}))

    async def on_sources(hits: list[dict[str, Any]]) -> None:
        await queue.put(
            sse(
                "sources",
                {
                    "sources": [
                        {
                            "n": i + 1,
                            "path": h["path"],
                            "title": h["title"],
                            "heading": h["heading"],
                            "line": h["start_line"],
                            "snippet": h["snippet"],
                            "similarity": h["similarity"],
                        }
                        for i, h in enumerate(hits)
                    ]
                },
            )
        )

    async def run() -> None:
        started = time.time()
        try:
            result = await rag.ask(
                body.question, state.cfg, on_token=on_token, on_sources=on_sources
            )
            if result.get("error"):
                await queue.put(sse("error", {"message": result["error"]}))
            await queue.put(
                sse(
                    "done",
                    {
                        "elapsed": round(time.time() - started, 2),
                        "sources": len(result.get("hits") or []),
                    },
                )
            )
        except ProviderError as e:
            log.warning("ask failed: %s", e)
            await queue.put(sse("error", {"message": str(e)}))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("ask crashed")
            await queue.put(sse("error", {"message": f"{type(e).__name__}: {e}"}))
        finally:
            await queue.put(None)

    async def stream():
        task = asyncio.create_task(run())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def self_test() -> int:
    """Smoke-check a build: every import the app needs at runtime, and the
    SQLite features it depends on. Run by CI against each frozen binary,
    where a missing hidden import only shows up at runtime."""
    import sqlite3
    import tempfile

    checks: list[tuple[str, str]] = []

    def check(name: str, fn) -> None:
        try:
            detail = fn() or "ok"
            checks.append((name, f"ok   {detail}"))
        except Exception as exc:
            checks.append((name, f"FAIL {type(exc).__name__}: {exc}"))

    def fts5() -> str:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        con.close()
        return f"sqlite {sqlite3.sqlite_version}"

    def schema() -> str:
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "t.db")
            version = db.schema_version
            db.close()
        return f"schema v{version}"

    def graph() -> str:
        from .rag import RagEngine as _Rag  # compiles the LangGraph graph

        return _Rag.__name__

    def fastembed() -> str:
        from fastembed import TextEmbedding

        return TextEmbedding.__name__

    def keychain() -> str:
        return secrets_store.backend_name()

    def watcher() -> str:
        from watchdog.observers import Observer

        return getattr(Observer, "__name__", str(Observer))

    def trash() -> str:
        from send2trash import send2trash as _s

        return _s.__name__

    def http() -> str:
        import httpx
        import uvicorn

        return f"httpx {httpx.__version__}, uvicorn {uvicorn.__version__}"

    for name, fn in [
        ("sqlite fts5", fts5),
        ("index schema", schema),
        ("langgraph", graph),
        ("fastembed", fastembed),
        ("keychain", keychain),
        ("file watcher", watcher),
        ("trash", trash),
        ("http stack", http),
    ]:
        check(name, fn)

    print(f"notemind-backend {__version__} self-test")
    for name, result in checks:
        print(f"  {name:<14} {result}")
    failed = [n for n, r in checks if r.startswith("FAIL")]
    print("PASS" if not failed else f"FAILED: {', '.join(failed)}")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(prog="notemind-backend")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="loopback only; do not expose this to a network",
    )
    parser.add_argument(
        "--log-level", default=None, choices=["DEBUG", "INFO", "WARNING", "ERROR"]
    )
    parser.add_argument("--version", action="store_true")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="check that every runtime dependency loads, then exit",
    )
    args = parser.parse_args(argv)

    if args.version:
        print(f"notemind-backend {__version__} (schema v{SCHEMA_VERSION})")
        return 0
    if args.self_test:
        return self_test()

    logging_setup.setup(args.log_level)

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("binding to %s exposes your notes beyond this machine", args.host)

    global AUTH_TOKEN
    if not AUTH_TOKEN:
        AUTH_TOKEN = secrets.token_urlsafe(24)
        print(f"NOTEMIND_TOKEN={AUTH_TOKEN}", flush=True)
    # The supervising process polls /health to decide when we are up; this
    # line only reports where to poll.
    print(f"NOTEMIND_LISTEN http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
