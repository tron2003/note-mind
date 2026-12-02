"""Indexer behaviour: incrementality, deletion, skips, model changes."""

from __future__ import annotations

from pathlib import Path

from backend.indexer import Indexer
from backend.related import graph, related_notes, unlinked_mentions
from backend.vault import MAX_NOTE_BYTES


class TestFullScan:
    async def test_indexes_every_eligible_note(self, indexed, db):
        assert db.note_count() == 5  # four root notes plus archive/old.md
        assert db.get_note_by_path("archive/old.md") is not None
        assert db.get_note_by_path(".obsidian/workspace.md") is None

    async def test_every_chunk_gets_an_embedding(self, indexed, db):
        assert db.chunk_count() > 0
        assert db.embedded_count() == db.chunk_count()

    async def test_note_vectors_are_built_for_related_notes(self, indexed, db):
        ids, mat = db.load_note_matrix()
        assert len(ids) == db.note_count()
        assert mat.shape[1] > 0

    async def test_chunks_are_prefixed_with_the_note_title(self, indexed, db, embedder):
        assert any("Kafka Ingest" in text for text in embedder.texts_seen)

    async def test_status_reports_a_summary(self, indexed):
        indexer, _vindex = indexed
        assert indexer.status["phase"] == "idle"
        assert "updated" in indexer.status["message"]
        assert indexer.status["last_duration"] is not None


class TestIncremental:
    async def test_unchanged_note_is_skipped(self, indexed, db):
        indexer, _vindex = indexed
        before = db.chunk_count()
        assert indexer._index_note("sourdough.md") is False
        assert db.chunk_count() == before

    async def test_changed_note_is_reindexed(self, indexed, vault_dir: Path):
        indexer, _vindex = indexed
        (vault_dir / "sourdough.md").write_text(
            "# Sourdough\n\nNow with rye flour.\n", encoding="utf-8"
        )
        assert indexer._index_note("sourdough.md") is True

    async def test_identical_rewrite_is_still_skipped(self, indexed, vault_dir: Path):
        """Hash, not mtime, decides. Touching a file must not cost embeddings."""
        indexer, _vindex = indexed
        content = (vault_dir / "sourdough.md").read_text()
        (vault_dir / "sourdough.md").write_text(content, encoding="utf-8")
        assert indexer._index_note("sourdough.md") is False

    async def test_deleted_note_leaves_no_orphans(self, indexed, db, vault_dir: Path):
        indexer, _vindex = indexed
        (vault_dir / "sourdough.md").unlink()
        indexer._index_note("sourdough.md")
        assert db.get_note_by_path("sourdough.md") is None
        orphans = db.conn.execute(
            "SELECT COUNT(*) c FROM chunks WHERE note_id NOT IN (SELECT id FROM notes)"
        ).fetchone()["c"]
        assert orphans == 0

    async def test_rescan_removes_notes_deleted_outside_the_app(
        self, indexed, db, vault_dir: Path
    ):
        indexer, _vindex = indexed
        (vault_dir / "sourdough.md").unlink()
        await indexer._full_scan()
        assert db.get_note_by_path("sourdough.md") is None

    async def test_touch_queues_a_reindex(self, indexed):
        indexer, _vindex = indexed
        indexer.touch("sourdough.md")
        assert "sourdough.md" in indexer._dirty


class TestSkips:
    async def test_oversized_file_is_skipped_not_errored(
        self, indexed, db, vault_dir: Path
    ):
        indexer, _vindex = indexed
        (vault_dir / "huge.md").write_bytes(b"x" * (MAX_NOTE_BYTES + 1))
        await indexer._full_scan()
        assert db.get_note_by_path("huge.md") is None
        assert any(s["path"] == "huge.md" for s in indexer.status["skipped"])
        assert indexer.status["errors"] == []

    async def test_binary_file_is_skipped(self, indexed, db, vault_dir: Path):
        indexer, _vindex = indexed
        (vault_dir / "blob.md").write_bytes(b"\x00\x01\x02binary")
        await indexer._full_scan()
        assert db.get_note_by_path("blob.md") is None
        assert any(s["path"] == "blob.md" for s in indexer.status["skipped"])

    async def test_a_note_that_becomes_invalid_is_removed_from_the_index(
        self, indexed, db, vault_dir: Path
    ):
        indexer, _vindex = indexed
        assert db.get_note_by_path("sourdough.md") is not None
        (vault_dir / "sourdough.md").write_bytes(b"\x00" * 64)
        await indexer._full_scan()
        assert db.get_note_by_path("sourdough.md") is None


class TestEmbeddingModelChanges:
    async def test_changing_the_model_wipes_stale_vectors(
        self, indexed, db, cfg, vault, embedder
    ):
        assert db.get_meta("embedding_model")

        cfg.embeddings.model = "a-different-model"
        fresh = Indexer(db, vault, cfg, embedder_factory=lambda _c: embedder)
        fresh._check_signature()
        assert db.embedded_count() == 0
        assert "a-different-model" in (db.get_meta("embedding_model") or "")
        await fresh.stop()

    async def test_vectors_are_rebuilt_after_a_model_change(
        self, indexed, db, cfg, vault, embedder
    ):
        cfg.embeddings.model = "another-model"
        fresh = Indexer(db, vault, cfg, embedder_factory=lambda _c: embedder)
        await fresh._embed_pending()
        assert db.embedded_count() == db.chunk_count()
        await fresh.stop()


class TestRelated:
    async def test_finds_topically_close_notes(self, indexed, db, cfg):
        _indexer, vindex = indexed
        kafka = db.get_note_by_path("kafka-ingest.md")["id"]
        paths = [r["path"] for r in related_notes(db, vindex, cfg, kafka, k=3)]
        assert "kafka-ingest.md" not in paths
        assert "postgres-schema.md" in paths

    async def test_already_linked_notes_are_flagged(self, indexed, db, cfg):
        _indexer, vindex = indexed
        kafka = db.get_note_by_path("kafka-ingest.md")["id"]
        results = related_notes(db, vindex, cfg, kafka, k=5)
        assert all("already_linked" in r and "links_back" in r for r in results)

    async def test_unknown_note_returns_empty(self, indexed, db, cfg):
        _indexer, vindex = indexed
        assert related_notes(db, vindex, cfg, 999999, k=3) == []

    async def test_threshold_filters_weak_matches(self, indexed, db, cfg):
        _indexer, vindex = indexed
        kafka = db.get_note_by_path("kafka-ingest.md")["id"]
        assert related_notes(db, vindex, cfg, kafka, k=5, threshold=0.999) == []


class TestLinksAndMentions:
    async def test_wikilink_becomes_a_backlink(self, indexed, db):
        kafka = db.get_note_by_path("kafka-ingest.md")["id"]
        assert "roadmap.md" in {r["path"] for r in db.backlinks(kafka)}

    async def test_alias_link_resolves_to_the_same_note(self, indexed, db):
        """roadmap.md links both [[Kafka Ingest]] and [[ingest]]."""
        kafka = db.get_note_by_path("kafka-ingest.md")["id"]
        roadmap = db.get_note_by_path("roadmap.md")["id"]
        targets = [r["target_id"] for r in db.outgoing_links(roadmap)]
        assert targets.count(kafka) == 2

    async def test_unlinked_mention_is_detected(self, indexed, db, vault):
        roadmap = db.get_note_by_path("roadmap.md")["id"]
        titles = [m["title"] for m in unlinked_mentions(db, vault, roadmap)]
        assert "Postgres Schema" in titles

    async def test_already_linked_title_is_not_suggested(self, indexed, db, vault):
        roadmap = db.get_note_by_path("roadmap.md")["id"]
        titles = [m["title"] for m in unlinked_mentions(db, vault, roadmap)]
        assert "Kafka Ingest" not in titles

    async def test_mentions_carry_a_line_number(self, indexed, db, vault):
        roadmap = db.get_note_by_path("roadmap.md")["id"]
        for mention in unlinked_mentions(db, vault, roadmap):
            assert mention["line"] >= 1

    async def test_graph_has_nodes_and_resolved_edges(self, indexed, db):
        data = graph(db)
        assert len(data["nodes"]) == db.note_count()
        assert len(data["edges"]) >= 1
        ids = {n["id"] for n in data["nodes"]}
        assert all(e["source"] in ids and e["target"] in ids for e in data["edges"])
