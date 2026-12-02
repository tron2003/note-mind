"""Hybrid retrieval: BM25 over FTS5 fused with dense vector search.

Neither half is sufficient on its own. Vector search misses exact tokens —
a filename, an error code, a person's name — while BM25 misses anything
phrased differently from the note. Reciprocal Rank Fusion combines the two
rankings without needing the two score scales to be comparable, which they
are not.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Sequence
from typing import Any

import numpy as np

from .db import Database, Vector

RRF_K = 60  # standard damping constant; larger = flatter rank weighting
_WORD_RE = re.compile(r"[\w'’\-]+", re.UNICODE)  # noqa: RUF001 - curly apostrophe is intended
_PHRASE_RE = re.compile(r'"([^"]+)"')


class VectorIndex:
    """In-memory normalised matrix over the stored embeddings.

    Brute-force cosine is the right call at this scale: 20k chunks of 768
    floats is ~60MB and a full scan takes single-digit milliseconds. An ANN
    index would add a dependency and an approximation for no felt gain.
    Swap in sqlite-vec or LanceDB behind this class if a vault ever gets
    large enough to need it.
    """

    def __init__(self, db: Database):
        self.db = db
        self._lock = threading.RLock()
        self._chunk_ids = np.zeros((0,), dtype=np.int64)
        self._chunk_mat = np.zeros((0, 0), dtype=np.float32)
        self._note_ids = np.zeros((0,), dtype=np.int64)
        self._note_mat = np.zeros((0, 0), dtype=np.float32)
        self._loaded = False

    def refresh(self, force: bool = False) -> None:
        with self._lock:
            if self._loaded and not force:
                return
            self._chunk_ids, self._chunk_mat = self.db.load_chunk_matrix()
            self._note_ids, self._note_mat = self.db.load_note_matrix()
            self._loaded = True

    def invalidate(self) -> None:
        with self._lock:
            self._loaded = False

    @property
    def ready(self) -> bool:
        return self._chunk_mat.size > 0

    def search_chunks(self, qvec: Vector, k: int) -> list[tuple[int, float]]:
        return self._topk(self._chunk_ids, self._chunk_mat, qvec, k)

    def search_notes(
        self, qvec: Vector, k: int, exclude: int | None = None
    ) -> list[tuple[int, float]]:
        hits = self._topk(self._note_ids, self._note_mat, qvec, k + 1)
        return [(i, s) for i, s in hits if i != exclude][:k]

    def note_vector(self, note_id: int) -> np.ndarray | None:
        with self._lock:
            idx = np.where(self._note_ids == note_id)[0]
            if idx.size == 0:
                return None
            return self._note_mat[idx[0]]

    def _topk(
        self, ids: np.ndarray, mat: np.ndarray, qvec: Vector, k: int
    ) -> list[tuple[int, float]]:
        with self._lock:
            if mat.size == 0 or k <= 0:
                return []
            q = np.asarray(qvec, dtype=np.float32)
            if q.shape[0] != mat.shape[1]:
                # Dimension drift means the index predates a model change.
                return []
            n = float(np.linalg.norm(q)) or 1.0
            sims = mat @ (q / n)
            k = min(k, sims.shape[0])
            part = np.argpartition(-sims, k - 1)[:k]
            order = part[np.argsort(-sims[part])]
            return [(int(ids[i]), float(sims[i])) for i in order]


def fts_query(raw: str) -> str:
    """Build an FTS5 MATCH expression that cannot be a syntax error.

    User input goes straight into MATCH, where a stray quote or hyphen is a
    hard failure, so everything is rebuilt from extracted tokens. Quoted
    phrases survive as phrases; the rest become an OR of prefix terms.
    """
    phrases = [p.strip() for p in _PHRASE_RE.findall(raw) if p.strip()]
    rest = _PHRASE_RE.sub(" ", raw)
    words = [w for w in _WORD_RE.findall(rest) if len(w) > 1]
    parts = [f'"{p}"' for p in phrases]
    parts += [f'"{w}"*' for w in words[:24]]
    return " OR ".join(parts)


def keyword_search(db: Database, query: str, limit: int) -> list[tuple[int, float]]:
    expr = fts_query(query)
    if not expr:
        return []
    try:
        rows = db.conn.execute(
            "SELECT rowid AS id, bm25(chunks_fts, 1.0, 0.6) AS score "
            "FROM chunks_fts WHERE chunks_fts MATCH ? "
            "ORDER BY score LIMIT ?",
            (expr, limit),
        ).fetchall()
    except Exception:
        return []
    # bm25() is negative, lower is better; invert so higher is better.
    return [(int(r["id"]), -float(r["score"])) for r in rows]


def rrf_fuse(
    rankings: Sequence[Sequence[tuple[int, float]]],
    weights: Sequence[float] | None = None,
) -> list[tuple[int, float]]:
    weights = list(weights or [1.0] * len(rankings))
    scores: dict[int, float] = {}
    for w, ranking in zip(weights, rankings, strict=True):
        for rank, (item_id, _score) in enumerate(ranking):
            scores[item_id] = scores.get(item_id, 0.0) + w / (RRF_K + rank + 1)
    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)


def snippet(text: str, query: str, width: int = 280) -> str:
    """A context window around the first query term, for the results list."""
    terms = [w.lower() for w in _WORD_RE.findall(query) if len(w) > 2]
    low = text.lower()
    pos = -1
    for t in terms:
        pos = low.find(t)
        if pos != -1:
            break
    if pos == -1:
        return text[:width].strip() + ("…" if len(text) > width else "")
    start = max(0, pos - width // 3)
    end = min(len(text), start + width)
    out = text[start:end].strip()
    return ("…" if start > 0 else "") + out + ("…" if end < len(text) else "")


async def hybrid_search(
    db: Database,
    vindex: VectorIndex,
    embedder,
    query: str,
    *,
    top_k: int = 8,
    candidates: int = 30,
) -> list[dict[str, Any]]:
    """Returns hydrated chunk hits ordered by fused relevance."""
    query = (query or "").strip()
    if not query:
        return []

    kw = keyword_search(db, query, candidates)

    dense: list[tuple[int, float]] = []
    if embedder is not None:
        vindex.refresh()
        if vindex.ready:
            try:
                qvec = (await embedder.embed([query]))[0]
                dense = vindex.search_chunks(qvec, candidates)
            except Exception:
                dense = []  # degrade to keyword-only rather than fail the query

    if not kw and not dense:
        return []

    # Dense is weighted slightly higher: it carries the semantic intent,
    # while BM25 is the precision backstop for literal tokens.
    fused = rrf_fuse([dense, kw], weights=[1.0, 0.8])[: top_k * 2]
    ids = [cid for cid, _ in fused]
    rows = db.hydrate_chunks(ids)

    dense_scores = dict(dense)
    out: list[dict[str, Any]] = []
    seen_notes: dict[int, int] = {}
    for cid, score in fused:
        row = rows.get(cid)
        if row is None:
            continue
        # Cap chunks per note so one long note cannot crowd out the rest.
        nid = row["note_id"]
        if seen_notes.get(nid, 0) >= 2:
            continue
        seen_notes[nid] = seen_notes.get(nid, 0) + 1
        out.append(
            {
                "chunk_id": cid,
                "note_id": nid,
                "path": row["path"],
                "title": row["title"],
                "heading": row["heading"],
                "start_line": row["start_line"],
                "end_line": row["end_line"],
                "score": round(score, 6),
                "similarity": round(dense_scores.get(cid, 0.0), 4),
                "text": row["text"],
                "snippet": snippet(row["text"], query),
            }
        )
        if len(out) >= top_k:
            break
    return out
