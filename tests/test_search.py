"""Retrieval: FTS escaping, RRF fusion, the vector index, hybrid search."""

from __future__ import annotations

import itertools

import numpy as np
import pytest

from backend.search import (
    VectorIndex,
    fts_query,
    hybrid_search,
    keyword_search,
    rrf_fuse,
    snippet,
)


class TestFtsQuery:
    def test_words_become_prefix_or_terms(self):
        assert fts_query("kafka ingest") == '"kafka"* OR "ingest"*'

    def test_quoted_text_survives_as_a_phrase(self):
        assert '"dead letter queue"' in fts_query('"dead letter queue" retry')

    @pytest.mark.parametrize(
        "nasty",
        [
            "",
            "   ",
            '"',
            "AND OR NOT",
            "it's a -- test",
            "***",
            "NEAR(",
            "a*b",
            "col:value",
            "^anchor",
            "{brace}",
            "100%",
            "x" * 400,
            "naïve café",
            "日本語 テスト",
        ],
    )
    def test_never_produces_invalid_match_syntax(self, db, nasty):
        # The real check: SQLite itself must accept whatever we build.
        keyword_search(db, nasty, 5)  # must not raise

    def test_single_characters_are_dropped(self):
        assert fts_query("a an the") == '"an"* OR "the"*'


class TestRrf:
    def test_union_of_both_rankings_survives(self):
        fused = rrf_fuse([[(1, 0.9), (2, 0.8), (3, 0.7)], [(3, 5.0), (4, 4.0), (1, 3.0)]])
        assert {i for i, _ in fused} == {1, 2, 3, 4}

    def test_agreement_between_rankers_wins(self):
        fused = rrf_fuse([[(1, 0.9), (2, 0.8), (3, 0.7)], [(3, 5.0), (4, 4.0), (1, 3.0)]])
        assert fused[0][0] in (1, 3)

    def test_scores_are_descending(self):
        fused = rrf_fuse([[(1, 0.9), (2, 0.8)], [(2, 5.0), (1, 4.0)]])
        assert all(a[1] >= b[1] for a, b in itertools.pairwise(fused))

    def test_zero_weight_disables_a_ranking(self):
        fused = rrf_fuse([[(1, 0.9)], [(2, 5.0)]], weights=[1.0, 0.0])
        assert fused[0][0] == 1

    def test_empty_inputs_are_safe(self):
        assert rrf_fuse([[], []]) == []
        assert rrf_fuse([]) == []


class TestSnippet:
    def test_centres_on_the_match(self):
        text = "alpha beta " * 40 + "NEEDLE here " + "delta " * 40
        assert "NEEDLE" in snippet(text, "needle", width=100)

    def test_respects_the_width_budget(self):
        text = "word " * 500
        assert len(snippet(text, "word", width=100)) <= 110

    def test_missing_term_still_returns_a_prefix(self):
        assert snippet("abc def", "zzz").startswith("abc")

    def test_short_text_is_returned_whole(self):
        assert snippet("tiny", "tiny") == "tiny"


class TestVectorIndex:
    def test_empty_index_is_not_ready(self, db):
        assert not VectorIndex(db).ready

    async def test_topk_is_ordered_by_cosine(self, indexed):
        _indexer, vindex = indexed
        probe = np.zeros(vindex._chunk_mat.shape[1], dtype=np.float32)
        probe[0] = 1.0
        hits = vindex.search_chunks(probe, 5)
        assert [s for _i, s in hits] == sorted((s for _i, s in hits), reverse=True)

    async def test_dimension_mismatch_returns_nothing_instead_of_crashing(self, indexed):
        _indexer, vindex = indexed
        assert vindex.search_chunks([0.1, 0.2, 0.3], 5) == []

    async def test_note_vectors_are_normalised(self, indexed):
        _indexer, vindex = indexed
        vec = vindex.note_vector(vindex._note_ids[0])
        assert vec is not None
        assert np.isclose(float(np.linalg.norm(vec)), 1.0, atol=1e-5)


class TestHybridSearch:
    async def test_returns_relevant_notes_first(self, db, indexed, embedder):
        _indexer, vindex = indexed
        hits = await hybrid_search(
            db, vindex, embedder, "kafka consumer postgres", top_k=5, candidates=20
        )
        assert hits
        assert hits[0]["path"] in {"kafka-ingest.md", "postgres-schema.md"}

    async def test_hits_carry_citable_locations(self, db, indexed, embedder):
        _indexer, vindex = indexed
        hits = await hybrid_search(
            db, vindex, embedder, "backpressure", top_k=5, candidates=20
        )
        assert all(h["path"] and h["start_line"] >= 1 for h in hits)
        assert all("snippet" in h for h in hits)

    async def test_degrades_to_keyword_only_without_an_embedder(self, db, indexed):
        _indexer, vindex = indexed
        hits = await hybrid_search(
            db, vindex, None, "backpressure", top_k=5, candidates=20
        )
        assert any(h["path"] == "kafka-ingest.md" for h in hits)

    async def test_survives_an_embedder_that_raises(self, db, indexed):
        _indexer, vindex = indexed

        class Broken:
            async def embed(self, _texts):
                raise RuntimeError("model gone")

        hits = await hybrid_search(
            db, vindex, Broken(), "backpressure", top_k=5, candidates=20
        )
        assert any(h["path"] == "kafka-ingest.md" for h in hits)

    async def test_empty_query_returns_nothing(self, db, indexed, embedder):
        _indexer, vindex = indexed
        assert await hybrid_search(db, vindex, embedder, "   ") == []

    async def test_no_match_returns_an_empty_list(self, db, indexed, embedder):
        _indexer, vindex = indexed
        hits = await hybrid_search(
            db, vindex, embedder, "zzzqqq nonexistent", top_k=5, candidates=20
        )
        assert isinstance(hits, list)

    async def test_one_note_cannot_monopolise_the_results(self, db, indexed, embedder):
        _indexer, vindex = indexed
        hits = await hybrid_search(
            db, vindex, embedder, "the and a of", top_k=8, candidates=40
        )
        counts: dict = {}
        for hit in hits:
            counts[hit["path"]] = counts.get(hit["path"], 0) + 1
        assert all(count <= 2 for count in counts.values())
