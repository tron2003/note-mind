"""Storage: migrations, cascades, FTS/vector consistency, link resolution."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pytest

from backend import migrations
from backend.db import Database, from_blob, to_blob


class TestMigrations:
    def test_fresh_database_lands_on_the_current_version(self, tmp_path: Path):
        db = Database(tmp_path / "fresh.db")
        assert db.schema_version == migrations.SCHEMA_VERSION
        assert migrations.current_version(db.conn) == migrations.SCHEMA_VERSION
        db.close()

    def test_applying_twice_is_a_noop(self, tmp_path: Path):
        db = Database(tmp_path / "twice.db")
        assert migrations.apply(db.conn) == migrations.SCHEMA_VERSION
        db.close()

    def test_upgrade_from_v1_preserves_rows(self, tmp_path: Path):
        """A v1 database must survive the alias and stats migrations."""
        path = tmp_path / "legacy.db"
        conn = sqlite3.connect(path)
        conn.executescript(migrations.BASE_SCHEMA)
        conn.execute(
            "INSERT INTO notes(path,title,mtime,size,hash,frontmatter,tags,"
            "indexed_at) VALUES('old.md','Old',1.0,10,'abc','{}','[]',1.0)"
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()

        db = Database(path)
        assert db.schema_version == migrations.SCHEMA_VERSION
        row = db.get_note_by_path("old.md")
        assert row is not None and row["title"] == "Old"
        # The alias migration deliberately clears hashes to force a rescan.
        assert row["hash"] == ""
        # sqlite3.Row iterates values, so membership must go through keys().
        assert "aliases" in row.keys() and "word_count" in row.keys()  # noqa: SIM118
        db.close()

    def test_newer_schema_is_refused_rather_than_corrupted(self, tmp_path: Path):
        path = tmp_path / "future.db"
        conn = sqlite3.connect(path)
        conn.execute(f"PRAGMA user_version = {migrations.SCHEMA_VERSION + 5}")
        conn.commit()
        conn.close()
        with pytest.raises(RuntimeError, match="newer NoteMind"):
            Database(path)


class TestNotes:
    def _insert(self, db: Database, path="a.md", title="A", **kw):
        return db.upsert_note(
            path=path,
            title=title,
            mtime=1.0,
            size=10,
            hash_="h1",
            frontmatter={},
            tags=[],
            indexed_at=1.0,
            **kw,
        )

    def test_upsert_then_update_keeps_one_row(self, db: Database):
        first = self._insert(db)
        second = self._insert(db, title="A renamed")
        assert first == second
        assert db.note_count() == 1
        assert db.get_note(first)["title"] == "A renamed"

    def test_reindex_replaces_chunks_and_fts_rows(self, db: Database):
        note = self._insert(db)
        db.insert_chunks(note, [{"text": "first body", "heading": ""}])
        self._insert(db)  # same path => chunks cleared
        db.insert_chunks(note, [{"text": "second body", "heading": ""}])
        assert db.chunk_count() == 1
        rows = db.conn.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH '\"first\"*'"
        ).fetchall()
        assert rows == [], "stale FTS row survived a reindex"

    def test_delete_cascades_to_chunks_and_vectors(self, db: Database):
        note = self._insert(db)
        ids = db.insert_chunks(note, [{"text": "body", "heading": ""}])
        db.store_chunk_vectors([(ids[0], [0.1] * 8)])
        db.store_note_vector(note, [0.1] * 8)
        db.delete_note(note)
        assert db.chunk_count() == 0
        assert db.embedded_count() == 0
        assert db.conn.execute("SELECT COUNT(*) c FROM note_vectors").fetchone()["c"] == 0

    def test_fingerprints_include_size(self, db: Database):
        note = self._insert(db)
        fingerprints = db.all_note_fingerprints()
        assert fingerprints["a.md"] == (note, "h1", 1.0, 10)


class TestLinkResolution:
    def _note(self, db: Database, path, title, aliases=None):
        return db.upsert_note(
            path=path,
            title=title,
            mtime=1.0,
            size=1,
            hash_="h",
            frontmatter={},
            tags=[],
            indexed_at=1.0,
            aliases=aliases or [],
        )

    def test_title_match_resolves(self, db: Database):
        target = self._note(db, "t.md", "Target")
        src = self._note(db, "s.md", "Source")
        db.replace_links(src, [{"target_title": "Target"}])
        db.resolve_links()
        assert [r["path"] for r in db.backlinks(target)] == ["s.md"]

    def test_alias_match_resolves(self, db: Database):
        target = self._note(db, "t.md", "Kafka Ingest", aliases=["ingest"])
        src = self._note(db, "s.md", "Source")
        db.replace_links(src, [{"target_title": "ingest"}])
        db.resolve_links()
        assert [r["path"] for r in db.backlinks(target)] == ["s.md"]

    def test_title_beats_alias(self, db: Database):
        by_title = self._note(db, "title.md", "Shared")
        self._note(db, "alias.md", "Other", aliases=["Shared"])
        src = self._note(db, "s.md", "Source")
        db.replace_links(src, [{"target_title": "Shared"}])
        db.resolve_links()
        assert db.outgoing_links(src)[0]["target_id"] == by_title

    def test_unresolvable_link_stays_null(self, db: Database):
        src = self._note(db, "s.md", "Source")
        db.replace_links(src, [{"target_title": "Nowhere"}])
        db.resolve_links()
        assert db.outgoing_links(src)[0]["target_id"] is None

    def test_resolution_is_rerun_cleanly_after_a_delete(self, db: Database):
        target = self._note(db, "t.md", "Target")
        src = self._note(db, "s.md", "Source")
        db.replace_links(src, [{"target_title": "Target"}])
        db.resolve_links()
        db.delete_note(target)
        db.resolve_links()
        assert db.outgoing_links(src)[0]["target_id"] is None

    def test_self_links_are_excluded_from_backlinks(self, db: Database):
        note = self._note(db, "s.md", "Self")
        db.replace_links(note, [{"target_title": "Self"}])
        db.resolve_links()
        assert db.backlinks(note) == []


class TestVectors:
    def test_blob_round_trip_is_lossless_in_float32(self):
        values = [0.1, -0.25, 1e-6, 3.5]
        assert np.allclose(from_blob(to_blob(values)), values, atol=1e-7)

    def test_matrix_is_l2_normalised(self, db: Database):
        note = db.upsert_note(
            path="a.md",
            title="A",
            mtime=1.0,
            size=1,
            hash_="h",
            frontmatter={},
            tags=[],
            indexed_at=1.0,
        )
        ids = db.insert_chunks(note, [{"text": "x", "heading": ""}])
        db.store_chunk_vectors([(ids[0], [3.0, 4.0])])
        _ids, mat = db.load_chunk_matrix()
        assert np.isclose(float(np.linalg.norm(mat[0])), 1.0)

    def test_rows_from_a_previous_model_are_dropped(self, db: Database):
        note = db.upsert_note(
            path="a.md",
            title="A",
            mtime=1.0,
            size=1,
            hash_="h",
            frontmatter={},
            tags=[],
            indexed_at=1.0,
        )
        ids = db.insert_chunks(
            note, [{"text": "x", "heading": ""}, {"text": "y", "heading": ""}]
        )
        db.store_chunk_vectors([(ids[0], [1.0, 0.0]), (ids[1], [1.0, 0.0, 0.0])])
        loaded_ids, mat = db.load_chunk_matrix()
        assert mat.shape[1] == 2 and len(loaded_ids) == 1

    def test_wipe_clears_both_vector_tables(self, db: Database):
        note = db.upsert_note(
            path="a.md",
            title="A",
            mtime=1.0,
            size=1,
            hash_="h",
            frontmatter={},
            tags=[],
            indexed_at=1.0,
        )
        ids = db.insert_chunks(note, [{"text": "x", "heading": ""}])
        db.store_chunk_vectors([(ids[0], [1.0])])
        db.store_note_vector(note, [1.0])
        db.wipe_vectors()
        assert db.embedded_count() == 0
        assert db.load_note_matrix()[0].size == 0


class TestMeta:
    def test_set_then_get(self, db: Database):
        db.set_meta("k", "v")
        assert db.get_meta("k") == "v"

    def test_overwrite(self, db: Database):
        db.set_meta("k", "v1")
        db.set_meta("k", "v2")
        assert db.get_meta("k") == "v2"

    def test_missing_key_is_none(self, db: Database):
        assert db.get_meta("absent") is None
