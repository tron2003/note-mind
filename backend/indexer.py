"""Incremental background indexer.

At 2,000+ notes a blocking index pass is unusable, so everything here is
built around three rules:

1. Work is incremental. A note is re-chunked only when its content hash
   changes, so a restart over an unchanged vault costs one stat() per file.
2. Work happens off the request path, in an asyncio task, with progress
   readable at any moment from /index/status.
3. External edits count. A watchdog observer picks up changes made by
   Obsidian, git checkouts or anything else touching the folder.
"""

from __future__ import annotations

import asyncio
import threading
import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np

from .chunking import chunk_markdown
from .config import Config
from .db import Database
from .logging_setup import get
from .providers import EmbeddingProvider, ProviderError
from .vault import MD_EXTENSIONS, NoteTooLarge, NotTextFile, Vault

log = get("indexer")

DEBOUNCE_SECONDS = 1.0


class Indexer:
    def __init__(self, db: Database, vault: Vault, cfg: Config, embedder_factory):
        self.db = db
        self.vault = vault
        self.cfg = cfg
        self._embedder_factory = embedder_factory
        self._embedder: EmbeddingProvider | None = None

        self.status: dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "total": 0,
            "done": 0,
            "embedded": 0,
            "pending_embeddings": 0,
            "errors": [],
            "skipped": [],
            "message": "",
            "last_run": None,
            "last_duration": None,
            "vectors_dirty": True,
        }

        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._dirty: dict[str, float] = {}
        self._dirty_lock = threading.Lock()
        self._task: asyncio.Task | None = None
        self._observer: Any = None  # watchdog BaseObserver once started
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()
        self._rescan_requested = False

    def request_rescan(self) -> None:
        self._rescan_requested = True
        self._nudge()

    # ---- lifecycle -----------------------------------------------------
    async def start(self, full: bool = True) -> None:
        self._loop = asyncio.get_running_loop()
        self._start_watcher()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(full_scan=full))

    async def stop(self) -> None:
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=3)
            except Exception:
                pass
            self._observer = None
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    async def rebuild(self) -> None:
        """Force a full re-chunk and re-embed.

        The worker loop never finishes on its own, so `start()` alone would
        be a no-op here. Cancel it, invalidate every fingerprint, and start a
        fresh loop that begins with a full scan.
        """
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None
        self.db.wipe_vectors()
        with self.db.write_lock:
            self.db.conn.execute("UPDATE notes SET hash='', mtime=0")
            self.db.conn.commit()
        self.status.update(
            running=True, phase="scanning", done=0, total=0, message="rebuilding index"
        )
        await self.start(full=True)

    def touch_many(self, rels: list[str]) -> None:
        now = time.monotonic()
        with self._dirty_lock:
            for rel in rels:
                self._dirty[rel] = now
        self._nudge()

    def touch(self, rel: str) -> None:
        """Mark one note for reindex (used right after an in-app save)."""
        with self._dirty_lock:
            self._dirty[rel] = time.monotonic()
        self._nudge()

    def _nudge(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._wake.set)

    # ---- watcher -------------------------------------------------------
    def _start_watcher(self) -> None:
        if self._observer is not None:
            return
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except Exception:
            self.status["message"] = (
                "watchdog not installed; external edits will not be picked up "
                "until restart"
            )
            return

        indexer = self

        class Handler(FileSystemEventHandler):
            def _mark(self, path: str) -> None:
                p = Path(path)
                if p.suffix.lower() not in MD_EXTENSIONS:
                    return
                if p.name.endswith(".notemind.tmp"):
                    return
                try:
                    rel = indexer.vault.rel_path(p)
                except Exception:
                    return
                with indexer._dirty_lock:
                    indexer._dirty[rel] = time.monotonic()
                indexer._nudge()

            def _folder_changed(self) -> None:
                # A folder delete/move arrives as one directory event on
                # Windows, with no per-file events for its contents. A cheap
                # rescan (stat only for unchanged files) is the safe answer.
                indexer._rescan_requested = True
                indexer._nudge()

            def on_created(self, e):
                if not e.is_directory:
                    self._mark(e.src_path)

            def on_modified(self, e):
                if not e.is_directory:
                    self._mark(e.src_path)

            def on_deleted(self, e):
                if e.is_directory:
                    self._folder_changed()
                else:
                    self._mark(e.src_path)

            def on_moved(self, e):
                if e.is_directory:
                    self._folder_changed()
                else:
                    self._mark(e.src_path)
                    self._mark(e.dest_path)

        try:
            obs = Observer()
            obs.schedule(Handler(), str(self.vault.root), recursive=True)
            obs.daemon = True
            obs.start()
            self._observer = obs
        except Exception as e:
            self.status["message"] = f"file watcher unavailable: {e}"

    # ---- main loop -----------------------------------------------------
    async def _run(self, full_scan: bool) -> None:
        try:
            if full_scan:
                await self._full_scan()
            while True:
                if self._rescan_requested:
                    self._rescan_requested = False
                    await self._full_scan()
                await self._drain_dirty()
                await self._embed_pending()
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=5.0)
                except TimeoutError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._error(f"indexer crashed: {e}\n{traceback.format_exc(limit=3)}")
            self.status["running"] = False
            self.status["phase"] = "error"

    async def _full_scan(self) -> None:
        started = time.monotonic()
        self.status.update(running=True, phase="scanning", done=0, errors=[], skipped=[])
        known = self.db.all_note_fingerprints()
        seen: set[str] = set()
        files = list(self.vault.scan())
        self.status["total"] = len(files)
        log.info("scanning %d files in %s", len(files), self.vault.root)

        changed = removed = 0
        for i, (rel, mtime, size) in enumerate(files):
            seen.add(rel)
            self.status["done"] = i + 1
            prev = known.get(rel)
            # mtime alone is not trustworthy (sync clients and archive
            # extractors preserve it), so size has to agree as well.
            if prev and prev[1] and abs(prev[2] - mtime) < 1e-6 and prev[3] == size:
                if i % 200 == 0:
                    await asyncio.sleep(0)
                continue
            try:
                # Parsing, chunking and the SQLite writes are CPU/IO bound;
                # keep them off the event loop so HTTP stays responsive
                # (NFR-4). The DB serialises writers with its own lock.
                if await asyncio.to_thread(self._index_note, rel):
                    changed += 1
            except (NoteTooLarge, NotTextFile) as e:
                self._skip(rel, str(e))
            except Exception as e:
                self._error(f"{rel}: {e}")

        for rel, fingerprint in known.items():
            if rel not in seen:
                self.db.delete_note(fingerprint[0])
                removed += 1

        self.db.resolve_links()
        summary = f"{changed} updated, {removed} removed"
        if self.status["skipped"]:
            summary += f", {len(self.status['skipped'])} skipped"
        log.info("scan complete: %s", summary)
        self.status.update(phase="embedding", message=summary)
        self.status["vectors_dirty"] = True
        await self._embed_pending()
        self.status.update(
            running=False,
            phase="idle",
            last_run=time.time(),
            last_duration=round(time.monotonic() - started, 2),
        )

    async def _drain_dirty(self) -> None:
        now = time.monotonic()
        with self._dirty_lock:
            ready = [r for r, t in self._dirty.items() if now - t >= DEBOUNCE_SECONDS]
            for r in ready:
                self._dirty.pop(r, None)
        if not ready:
            return
        self.status.update(running=True, phase="indexing", total=len(ready), done=0)
        for i, rel in enumerate(ready):
            try:
                await asyncio.to_thread(self._index_note, rel)
            except (NoteTooLarge, NotTextFile) as e:
                self._skip(rel, str(e))
            except Exception as e:
                self._error(f"{rel}: {e}")
            self.status["done"] = i + 1
        self.db.resolve_links()
        self.status["vectors_dirty"] = True

    # ---- per-note work -------------------------------------------------
    def _index_note(self, rel: str) -> bool:
        """Returns True if the note was (re)written into the index."""
        try:
            full = self.vault.abs_path(rel)
        except ValueError:
            return False
        if not full.exists():
            row = self.db.get_note_by_path(rel)
            if row:
                self.db.delete_note(row["id"])
                return True
            return False

        parsed = self.vault.parse(rel)
        existing = self.db.get_note_by_path(rel)
        if existing and existing["hash"] == parsed.hash:
            return False

        note_id = self.db.upsert_note(
            path=parsed.path,
            title=parsed.title,
            mtime=parsed.mtime,
            size=parsed.size,
            hash_=parsed.hash,
            frontmatter=parsed.frontmatter,
            tags=parsed.tags,
            indexed_at=time.time(),
            aliases=parsed.aliases,
            word_count=parsed.word_count,
        )
        chunks = chunk_markdown(
            parsed.body,
            max_chars=self.cfg.index.max_chars,
            overlap=self.cfg.index.overlap,
            line_offset=parsed.body_offset,
        )
        # Prefix each chunk with its note title so an embedding carries the
        # document's subject, not only the paragraph's.
        for ch in chunks:
            head = f"{parsed.title}" + (f" — {ch['heading']}" if ch["heading"] else "")
            ch["text"] = f"{head}\n\n{ch['text']}"
        self.db.insert_chunks(note_id, chunks)
        self.db.replace_links(note_id, parsed.links)
        return True

    # ---- embeddings ----------------------------------------------------
    def _model_key(self) -> str:
        e = self.cfg.embeddings
        return f"{e.kind}:{e.base_url if e.kind != 'local' else 'local'}:{e.model}"

    def _check_signature(self) -> None:
        stored = self.db.get_meta("embedding_model") or ""
        current = self._model_key()
        if stored and stored != current:
            self.db.wipe_vectors()
            self.status["message"] = (
                f"Embedding model changed ({stored} -> {current}); "
                f"re-embedding the vault."
            )
        if stored != current:
            self.db.set_meta("embedding_model", current)

    async def _embedder_or_none(self) -> EmbeddingProvider | None:
        try:
            if self._embedder is None:
                self._embedder = self._embedder_factory(self.cfg)
            return self._embedder
        except ProviderError as e:
            self._error(str(e))
            return None

    async def _embed_pending(self) -> None:
        pending = self.db.chunks_missing_embeddings(limit=1)
        missing_notes = self.db.notes_missing_vectors(limit=1)
        if not pending and not missing_notes:
            self.status["pending_embeddings"] = 0
            if self.status["phase"] == "embedding":
                self.status.update(running=False, phase="idle")
            return

        self._check_signature()
        emb = await self._embedder_or_none()
        if emb is None:
            self.status.update(running=False, phase="error")
            return

        self.status.update(running=True, phase="embedding")
        batch_size = max(1, int(self.cfg.embeddings.batch_size or 32))
        total_done = 0

        while True:
            rows = self.db.chunks_missing_embeddings(limit=batch_size)
            if not rows:
                break
            texts = [r["text"] for r in rows]
            try:
                vecs = await emb.embed(texts)
            except ProviderError as e:
                self._error(str(e))
                self.status.update(running=False, phase="error")
                return
            except Exception as e:
                self._error(f"embedding failed: {e}")
                self.status.update(running=False, phase="error")
                return
            # strict: a provider returning the wrong number of vectors must fail
            # loudly, not silently pair vectors with the wrong chunks.
            self.db.store_chunk_vectors(zip([r["id"] for r in rows], vecs, strict=True))
            total_done += len(rows)
            self.status["embedded"] = self.db.embedded_count()
            self.status["pending_embeddings"] = max(
                0, self.db.chunk_count() - self.status["embedded"]
            )
            self.status["vectors_dirty"] = True
            await asyncio.sleep(0)

        if emb.dim:
            self.db.set_meta("embedding_dim", str(emb.dim))

        # Note-level vectors (the centroid of a note's chunks) power the
        # related-notes panel: one vector per note instead of per chunk.
        while True:
            note_ids = self.db.notes_missing_vectors(limit=256)
            if not note_ids:
                break
            progressed = False
            for nid in note_ids:
                chunk_vecs = self.db.chunk_vectors_for_note(nid)
                if not chunk_vecs:
                    continue
                dims = {len(v) for v in chunk_vecs}
                if len(dims) != 1:
                    continue
                centroid = np.mean(np.vstack(chunk_vecs), axis=0)
                norm = float(np.linalg.norm(centroid)) or 1.0
                self.db.store_note_vector(nid, centroid / norm)
                progressed = True
            if not progressed:
                break
            await asyncio.sleep(0)

        self.status["vectors_dirty"] = True
        self.status.update(running=False, phase="idle", last_run=time.time())

    def _error(self, msg: str) -> None:
        log.error("%s", msg)
        errs: list[str] = self.status.setdefault("errors", [])
        errs.append(msg)
        del errs[:-20]

    def _skip(self, rel: str, reason: str) -> None:
        """A skip is expected and benign; an error is not. Keep them apart."""
        log.info("skipped %s: %s", rel, reason)
        skipped: list[dict[str, str]] = self.status.setdefault("skipped", [])
        skipped.append({"path": rel, "reason": reason})
        del skipped[:-50]
        row = self.db.get_note_by_path(rel)
        if row is not None:
            self.db.delete_note(int(row["id"]))
