"""SQLite storage: notes, chunks, FTS5 keyword index, vectors, links.

The database is entirely derived state. Delete it and the next index pass
rebuilds it from the markdown files. The vault is the source of truth.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, TypeAlias

import numpy as np

from . import migrations
from .logging_setup import get

log = get("db")


_HYDRATE_SQL = (
    "SELECT c.id, c.text, c.heading, c.start_line, c.end_line, "
    "n.path, n.title, n.id AS note_id FROM chunks c "
    "JOIN notes n ON n.id = c.note_id WHERE c.id IN ({marks})"
)


# A vector as it moves through the app: a provider's list of floats, or a
# numpy array once loaded or averaged.
Vector: TypeAlias = Sequence[float] | np.ndarray


def _rowid(cur: sqlite3.Cursor) -> int:
    """The id of the row just inserted. Always set after an INSERT."""
    if cur.lastrowid is None:  # pragma: no cover - sqlite guarantees it
        raise RuntimeError("INSERT did not report a rowid")
    return int(cur.lastrowid)


def to_blob(vec: Vector) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)


class Database:
    """Thread-local connections over one WAL database file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._all_conns: list[sqlite3.Connection] = []
        self.write_lock = threading.RLock()
        try:
            with self.write_lock:
                self.schema_version = migrations.apply(self.conn)
        except Exception:
            # A failed migration must not leave the file handle open; on
            # Windows that would block the caller from deleting the index.
            self.close()
            raise
        log.info("opened index %s (schema v%d)", self.path.name, self.schema_version)

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(str(self.path), timeout=30.0, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=30000")
            self._local.conn = c
            with self.write_lock:
                self._all_conns.append(c)
        return c

    def close(self) -> None:
        """Close every thread's connection, not just the caller's.

        Switching vaults happens on the request thread while the indexer
        thread still holds its own handle. Closing one and walking away
        leaves the old index file locked on Windows.
        """
        with self.write_lock:
            for c in self._all_conns:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._all_conns.clear()
        self._local = threading.local()

    # ---- meta ----------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.write_lock:
            self.conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self.conn.commit()

    # ---- notes ---------------------------------------------------------
    def all_note_fingerprints(self) -> dict[str, tuple[int, str, float, int]]:
        """path -> (note_id, content_hash, mtime, size).

        Size is part of the fingerprint because mtime alone is unreliable:
        some sync clients and archive extractors preserve it across a content
        change.
        """
        rows = self.conn.execute(
            "SELECT id, path, hash, mtime, size FROM notes"
        ).fetchall()
        return {r["path"]: (r["id"], r["hash"], r["mtime"], r["size"]) for r in rows}

    def get_note_by_path(self, path: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM notes WHERE path=?", (path,)).fetchone()

    def get_note(self, note_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()

    def find_notes_by_title(self, title: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM notes WHERE title=? COLLATE NOCASE", (title,)
        ).fetchall()

    def note_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS n FROM notes").fetchone()["n"]

    def chunk_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]

    def embedded_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS n FROM embeddings").fetchone()["n"]

    def delete_note(self, note_id: int) -> None:
        with self.write_lock:
            c = self.conn
            ids = [
                r["id"]
                for r in c.execute("SELECT id FROM chunks WHERE note_id=?", (note_id,))
            ]
            c.executemany("DELETE FROM chunks_fts WHERE rowid=?", [(i,) for i in ids])
            c.execute("DELETE FROM notes WHERE id=?", (note_id,))
            c.commit()

    def upsert_note(
        self,
        *,
        path: str,
        title: str,
        mtime: float,
        size: int,
        hash_: str,
        frontmatter: dict[str, Any],
        tags: list[str],
        indexed_at: float,
        aliases: list[str] | None = None,
        word_count: int = 0,
    ) -> int:
        """Replace a note and all of its chunks. Returns the note id."""
        aliases = sorted({a for a in (aliases or []) if a.strip()})
        with self.write_lock:
            c = self.conn
            row = c.execute("SELECT id FROM notes WHERE path=?", (path,)).fetchone()
            fm = json.dumps(frontmatter, ensure_ascii=False, default=str)
            tg = json.dumps(sorted(set(tags)), ensure_ascii=False)
            al = json.dumps(aliases, ensure_ascii=False)
            if row:
                note_id = int(row["id"])
                old = [
                    r["id"]
                    for r in c.execute(
                        "SELECT id FROM chunks WHERE note_id=?", (note_id,)
                    )
                ]
                c.executemany("DELETE FROM chunks_fts WHERE rowid=?", [(i,) for i in old])
                c.execute("DELETE FROM chunks WHERE note_id=?", (note_id,))
                c.execute("DELETE FROM links WHERE src_note_id=?", (note_id,))
                c.execute("DELETE FROM note_aliases WHERE note_id=?", (note_id,))
                c.execute(
                    "UPDATE notes SET title=?,mtime=?,size=?,hash=?,frontmatter=?,"
                    "tags=?,indexed_at=?,aliases=?,word_count=? WHERE id=?",
                    (
                        title,
                        mtime,
                        size,
                        hash_,
                        fm,
                        tg,
                        indexed_at,
                        al,
                        word_count,
                        note_id,
                    ),
                )
            else:
                cur = c.execute(
                    "INSERT INTO notes(path,title,mtime,size,hash,frontmatter,tags,"
                    "indexed_at,aliases,word_count) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (path, title, mtime, size, hash_, fm, tg, indexed_at, al, word_count),
                )
                note_id = _rowid(cur)
            if aliases:
                c.executemany(
                    "INSERT OR IGNORE INTO note_aliases(note_id,alias) VALUES(?,?)",
                    [(note_id, a) for a in aliases],
                )
            c.commit()
            return note_id

    def insert_chunks(self, note_id: int, chunks: list[dict[str, Any]]) -> list[int]:
        """Insert chunk rows and mirror them into FTS. Returns new chunk ids."""
        ids: list[int] = []
        with self.write_lock:
            c = self.conn
            for i, ch in enumerate(chunks):
                cur = c.execute(
                    "INSERT INTO chunks(note_id,ord,heading,start_line,end_line,text) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        note_id,
                        i,
                        ch.get("heading") or "",
                        ch.get("start_line", 0),
                        ch.get("end_line", 0),
                        ch["text"],
                    ),
                )
                cid = _rowid(cur)
                ids.append(cid)
                c.execute(
                    "INSERT INTO chunks_fts(rowid,text,heading) VALUES(?,?,?)",
                    (cid, ch["text"], ch.get("heading") or ""),
                )
            c.commit()
        return ids

    def replace_links(self, note_id: int, links: list[dict[str, Any]]) -> None:
        with self.write_lock:
            c = self.conn
            c.execute("DELETE FROM links WHERE src_note_id=?", (note_id,))
            c.executemany(
                "INSERT INTO links(src_note_id,target_title,target_note_id,alias) "
                "VALUES(?,?,?,?)",
                [
                    (note_id, link["target_title"], None, link.get("alias"))
                    for link in links
                ],
            )
            c.commit()

    def resolve_links(self) -> None:
        """Point links at real notes, by title, then alias, then filename.

        Three passes rather than one query with ORs, so precedence is explicit:
        an exact title always beats an alias, and an alias always beats a
        filename stem.
        """
        with self.write_lock:
            c = self.conn
            c.execute("UPDATE links SET target_note_id = NULL")
            c.execute(
                "UPDATE links SET target_note_id = ("
                "  SELECT n.id FROM notes n"
                "  WHERE n.title = links.target_title COLLATE NOCASE LIMIT 1)"
            )
            c.execute(
                "UPDATE links SET target_note_id = ("
                "  SELECT a.note_id FROM note_aliases a"
                "  WHERE a.alias = links.target_title COLLATE NOCASE LIMIT 1)"
                " WHERE target_note_id IS NULL"
            )
            c.commit()
            # The filename stem is registered as an implicit alias at index
            # time, so [[some-file]] resolves without a third SQL pass here.

    def backlinks(self, note_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT DISTINCT n.id, n.path, n.title FROM links l "
            "JOIN notes n ON n.id = l.src_note_id "
            "WHERE l.target_note_id = ? AND l.src_note_id != ? "
            "ORDER BY n.title COLLATE NOCASE",
            (note_id, note_id),
        ).fetchall()

    def outgoing_links(self, note_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT l.target_title, l.alias, n.id AS target_id, n.path "
            "FROM links l LEFT JOIN notes n ON n.id = l.target_note_id "
            "WHERE l.src_note_id = ?",
            (note_id,),
        ).fetchall()

    # ---- vectors -------------------------------------------------------
    def store_chunk_vectors(self, pairs: Iterable[tuple[int, Vector]]) -> None:
        with self.write_lock:
            self.conn.executemany(
                "INSERT INTO embeddings(chunk_id,vec) VALUES(?,?) "
                "ON CONFLICT(chunk_id) DO UPDATE SET vec=excluded.vec",
                [(cid, to_blob(v)) for cid, v in pairs],
            )
            self.conn.commit()

    def store_note_vector(self, note_id: int, vec: Vector) -> None:
        with self.write_lock:
            self.conn.execute(
                "INSERT INTO note_vectors(note_id,vec) VALUES(?,?) "
                "ON CONFLICT(note_id) DO UPDATE SET vec=excluded.vec",
                (note_id, to_blob(vec)),
            )
            self.conn.commit()

    def chunks_missing_embeddings(self, limit: int = 512) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT c.id, c.text, c.heading, c.note_id FROM chunks c "
            "LEFT JOIN embeddings e ON e.chunk_id = c.id "
            "WHERE e.chunk_id IS NULL LIMIT ?",
            (limit,),
        ).fetchall()

    def notes_missing_vectors(self, limit: int = 512) -> list[int]:
        rows = self.conn.execute(
            "SELECT n.id FROM notes n LEFT JOIN note_vectors v ON v.note_id = n.id "
            "WHERE v.note_id IS NULL LIMIT ?",
            (limit,),
        ).fetchall()
        return [r["id"] for r in rows]

    def chunk_vectors_for_note(self, note_id: int) -> list[np.ndarray]:
        rows = self.conn.execute(
            "SELECT e.vec FROM embeddings e JOIN chunks c ON c.id = e.chunk_id "
            "WHERE c.note_id = ?",
            (note_id,),
        ).fetchall()
        return [from_blob(r["vec"]) for r in rows]

    def load_chunk_matrix(self) -> tuple[np.ndarray, np.ndarray]:
        rows = self.conn.execute(
            "SELECT chunk_id, vec FROM embeddings ORDER BY chunk_id"
        ).fetchall()
        return _stack(rows, "chunk_id")

    def load_note_matrix(self) -> tuple[np.ndarray, np.ndarray]:
        rows = self.conn.execute(
            "SELECT note_id, vec FROM note_vectors ORDER BY note_id"
        ).fetchall()
        return _stack(rows, "note_id")

    def wipe_vectors(self) -> None:
        """Called when the embedding model or dimension changes."""
        with self.write_lock:
            self.conn.execute("DELETE FROM embeddings")
            self.conn.execute("DELETE FROM note_vectors")
            self.conn.commit()

    def hydrate_chunks(self, chunk_ids: Sequence[int]) -> dict[int, sqlite3.Row]:
        if not chunk_ids:
            return {}
        # Only the placeholder run is interpolated; every value is bound.
        marks = ",".join("?" * len(chunk_ids))
        sql = _HYDRATE_SQL.format(marks=marks)
        rows = self.conn.execute(sql, tuple(chunk_ids)).fetchall()
        return {r["id"]: r for r in rows}


def _stack(rows, id_col: str) -> tuple[np.ndarray, np.ndarray]:
    if not rows:
        return np.zeros((0,), dtype=np.int64), np.zeros((0, 0), dtype=np.float32)
    ids = np.array([r[id_col] for r in rows], dtype=np.int64)
    vecs = [from_blob(r["vec"]) for r in rows]
    dim = len(vecs[0])
    keep = [i for i, v in enumerate(vecs) if len(v) == dim]
    if len(keep) != len(vecs):  # stale rows from a previous model
        ids = ids[keep]
        vecs = [vecs[i] for i in keep]
    mat = np.vstack(vecs).astype(np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return ids, mat / norms
