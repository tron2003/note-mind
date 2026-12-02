"""Related notes and unlinked mentions — the auto-linking half of the app.

Two different signals:

* Semantic relatedness, from the cosine distance between note centroid
  vectors. This finds notes that are about the same thing but share no
  vocabulary.
* Unlinked mentions, from a literal scan for a note's title or aliases
  appearing as plain text elsewhere. This finds links you meant to make.

Both are suggestions. Nothing here writes to a file; insertion happens in
the editor, on an explicit click, at the cursor.
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np

from .config import Config
from .db import Database
from .search import VectorIndex
from .vault import WIKILINK_RE, Vault, strip_code


def related_notes(
    db: Database,
    vindex: VectorIndex,
    cfg: Config,
    note_id: int,
    *,
    k: int | None = None,
    threshold: float | None = None,
    diversify: bool = True,
) -> list[dict[str, Any]]:
    k = k or cfg.index.related_k
    threshold = cfg.index.related_threshold if threshold is None else threshold

    vindex.refresh()
    qvec = vindex.note_vector(note_id)
    if qvec is None:
        return []

    # Over-fetch so MMR has room to trade similarity for variety.
    raw = vindex.search_notes(qvec, k * 3 if diversify else k, exclude=note_id)
    raw = [(nid, s) for nid, s in raw if s >= threshold]
    if not raw:
        return []

    picked = _mmr(vindex, qvec, raw, k) if diversify else raw[:k]

    linked = {
        r["target_note_id"]
        for r in db.outgoing_links(note_id)
        if r["target_note_id"] is not None
    }
    backlinked = {r["id"] for r in db.backlinks(note_id)}

    out: list[dict[str, Any]] = []
    for nid, score in picked:
        note = db.get_note(nid)
        if note is None:
            continue
        out.append(
            {
                "note_id": nid,
                "path": note["path"],
                "title": note["title"],
                "similarity": round(float(score), 4),
                "already_linked": nid in linked,
                "links_back": nid in backlinked,
            }
        )
    return out


def _mmr(vindex: VectorIndex, qvec: np.ndarray, candidates, k: int, lambda_: float = 0.7):
    """Maximal Marginal Relevance.

    Without it the panel fills with five near-duplicate notes. This trades a
    little similarity to the query for dissimilarity to what is already in
    the list.
    """
    selected: list = []
    pool = list(candidates)
    vecs = {nid: vindex.note_vector(nid) for nid, _ in pool}
    while pool and len(selected) < k:
        best, best_score = None, -1e9
        for nid, sim in pool:
            v = vecs.get(nid)
            if v is None:
                continue
            penalty = 0.0
            for snid, _ in selected:
                sv = vecs.get(snid)
                if sv is not None and sv.shape == v.shape:
                    penalty = max(penalty, float(np.dot(v, sv)))
            score = lambda_ * sim - (1 - lambda_) * penalty
            if score > best_score:
                best, best_score = (nid, sim), score
        if best is None:
            break
        selected.append(best)
        pool.remove(best)
    return selected


def unlinked_mentions(
    db: Database, vault: Vault, note_id: int, *, limit: int = 20
) -> list[dict[str, Any]]:
    """Titles of other notes that appear in this note's text but unlinked."""
    note = db.get_note(note_id)
    if note is None:
        return []
    try:
        body = strip_code(vault.parse(note["path"]).body)
    except Exception:
        return []

    already: set[str] = {m.group(1).strip().lower() for m in WIKILINK_RE.finditer(body)}

    rows = db.conn.execute(
        "SELECT id, path, title FROM notes WHERE id != ? AND LENGTH(title) >= 4",
        (note_id,),
    ).fetchall()

    low = body.lower()
    out: list[dict[str, Any]] = []
    for r in rows:
        title = r["title"]
        tl = title.lower()
        if tl in already or tl not in low:
            continue
        m = re.search(
            r"(?<![\w\[])" + re.escape(title) + r"(?![\w\]])", body, re.IGNORECASE
        )
        if not m:
            continue
        line_no = body.count("\n", 0, m.start()) + 1
        start = max(0, m.start() - 60)
        out.append(
            {
                "note_id": r["id"],
                "path": r["path"],
                "title": title,
                "line": line_no,
                "context": body[start : m.end() + 60].replace("\n", " ").strip(),
            }
        )
        if len(out) >= limit:
            break
    out.sort(key=lambda d: -len(d["title"]))
    return out


def graph(db: Database, limit: int = 2000) -> dict[str, Any]:
    """Nodes and resolved edges for a graph view."""
    notes = db.conn.execute(
        "SELECT id, path, title FROM notes LIMIT ?", (limit,)
    ).fetchall()
    ids = {r["id"] for r in notes}
    edges = db.conn.execute(
        "SELECT src_note_id AS s, target_note_id AS t FROM links "
        "WHERE target_note_id IS NOT NULL"
    ).fetchall()
    return {
        "nodes": [{"id": r["id"], "path": r["path"], "title": r["title"]} for r in notes],
        "edges": [
            {"source": e["s"], "target": e["t"]}
            for e in edges
            if e["s"] in ids and e["t"] in ids and e["s"] != e["t"]
        ],
    }
