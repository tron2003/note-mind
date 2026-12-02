"""Schema migrations.

The index is derived state, so in principle it could be thrown away on every
upgrade. In practice re-embedding a 2,000-note vault costs real minutes, so
the schema is versioned and migrated forward instead. `PRAGMA user_version`
is the ledger.

Rules for adding a migration:
  * Append to MIGRATIONS, never edit an existing entry — a shipped version
    number is immutable.
  * Each step runs inside one transaction and must be idempotent enough to
    survive a crash between steps.
  * If a change invalidates embeddings (dimension, chunking strategy), say so
    by clearing the vector tables in the step rather than hoping for the best.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from .logging_setup import get

log = get("migrations")

BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes(
  id          INTEGER PRIMARY KEY,
  path        TEXT UNIQUE NOT NULL,
  title       TEXT NOT NULL,
  mtime       REAL NOT NULL,
  size        INTEGER NOT NULL,
  hash        TEXT NOT NULL,
  frontmatter TEXT,
  tags        TEXT,
  indexed_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_notes_title ON notes(title COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS chunks(
  id         INTEGER PRIMARY KEY,
  note_id    INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  ord        INTEGER NOT NULL,
  heading    TEXT,
  start_line INTEGER,
  end_line   INTEGER,
  text       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_note ON chunks(note_id);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts
  USING fts5(text, heading, tokenize='porter unicode61');

CREATE TABLE IF NOT EXISTS embeddings(
  chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
  vec      BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS note_vectors(
  note_id INTEGER PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE,
  vec     BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS links(
  src_note_id    INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  target_title   TEXT NOT NULL,
  target_note_id INTEGER,
  alias          TEXT
);
CREATE INDEX IF NOT EXISTS idx_links_src ON links(src_note_id);
CREATE INDEX IF NOT EXISTS idx_links_target ON links(target_note_id);
CREATE INDEX IF NOT EXISTS idx_links_title ON links(target_title COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


def _v1_base(conn: sqlite3.Connection) -> None:
    conn.executescript(BASE_SCHEMA)


def _v2_aliases(conn: sqlite3.Connection) -> None:
    """Frontmatter `aliases` participate in wikilink resolution.

    A note titled "Kafka Ingest" with alias "ingest" should be the target of
    [[ingest]]. Stored denormalised as a JSON array on the note plus a lookup
    table, because resolution runs over every link after each index pass.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(notes)")}
    if "aliases" not in cols:
        conn.execute("ALTER TABLE notes ADD COLUMN aliases TEXT")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS note_aliases("
        "  note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,"
        "  alias   TEXT NOT NULL,"
        "  PRIMARY KEY (note_id, alias)"
        ")"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_note_aliases_alias "
        "ON note_aliases(alias COLLATE NOCASE)"
    )
    # Existing rows have no alias data until their next index pass; forcing
    # a rescan is cheaper than a migration that re-reads every file.
    conn.execute("UPDATE notes SET hash = ''")


def _v3_index_stats(conn: sqlite3.Connection) -> None:
    """Per-note counters so the UI can show progress without COUNT(*) scans."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(notes)")}
    if "word_count" not in cols:
        conn.execute("ALTER TABLE notes ADD COLUMN word_count INTEGER DEFAULT 0")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_notes_indexed_at ON notes(indexed_at DESC)"
    )


MIGRATIONS: list[tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, _v1_base),
    (2, _v2_aliases),
    (3, _v3_index_stats),
]

SCHEMA_VERSION = MIGRATIONS[-1][0]


def current_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def apply(conn: sqlite3.Connection) -> int:
    """Bring a database up to SCHEMA_VERSION. Returns the version applied."""
    version = current_version(conn)
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Index was written by a newer NoteMind (schema v{version}, this "
            f"build understands v{SCHEMA_VERSION}). Delete the index file to "
            f"rebuild, or upgrade the app."
        )
    for target, step in MIGRATIONS:
        if version >= target:
            continue
        log.info("migrating index schema to v%d", target)
        try:
            conn.execute("BEGIN")
            step(conn)
            # PRAGMA cannot be parameterised; target is an int literal above.
            conn.execute(f"PRAGMA user_version = {int(target)}")
            conn.commit()
        except Exception:
            conn.rollback()
            log.exception("migration to v%d failed", target)
            raise
        version = target
    return version
