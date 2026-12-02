"""The LangGraph answering pipeline and the provider registry."""

from __future__ import annotations

import pytest
from conftest import ExplodingChat, FakeChat

from backend import providers as registry
from backend.config import Config
from backend.providers import ProviderError
from backend.rag import RagEngine, format_sources, sse
from backend.search import VectorIndex


@pytest.fixture
def engine(db, indexed, chat, embedder):
    _indexer, vindex = indexed
    return RagEngine(
        db, vindex, chat_factory=lambda _cfg: chat, embed_factory=lambda _cfg: embedder
    )


class TestSourceFormatting:
    def test_sources_are_numbered_from_one(self):
        text = format_sources(
            [
                {"path": "a.md", "heading": "H", "text": "body a"},
                {"path": "b.md", "heading": "", "text": "body b"},
            ]
        )
        assert text.startswith("[1] a.md # H")
        assert "[2] b.md" in text
        assert "# " not in text.split("[2] b.md")[1].split("\n")[0]

    def test_empty_sources_render_as_empty(self):
        assert format_sources([]) == ""


class TestGraph:
    async def test_answer_is_streamed_and_returned(self, engine, cfg):
        tokens = []

        async def on_token(delta):
            tokens.append(delta)

        result = await engine.ask("How does backpressure work?", cfg, on_token=on_token)
        assert "".join(tokens) == result["answer"]
        assert result["answer"]

    async def test_sources_callback_fires_before_generation(self, engine, cfg):
        order = []

        async def on_sources(hits):
            order.append(("sources", len(hits)))

        async def on_token(_delta):
            order.append(("token", 1))

        await engine.ask("backpressure", cfg, on_token=on_token, on_sources=on_sources)
        assert order[0][0] == "sources"
        assert order[0][1] > 0

    async def test_prompt_contains_the_retrieved_text(self, engine, cfg, chat):
        await engine.ask("How does backpressure work?", cfg)
        prompt = chat.last_messages[-1]["content"]
        assert "Sources:" in prompt
        assert "[1]" in prompt
        assert "partitions" in prompt.lower()

    async def test_system_prompt_demands_citations(self, engine, cfg, chat):
        await engine.ask("anything", cfg)
        system = chat.last_messages[0]["content"]
        assert "cite" in system.lower()

    async def test_no_hits_yields_an_honest_answer_not_a_guess(self, engine, cfg, chat):
        tokens = []

        async def on_token(delta):
            tokens.append(delta)

        # Wipe the index so retrieval genuinely returns nothing.
        engine.db.conn.execute("DELETE FROM chunks_fts")
        engine.db.conn.execute("DELETE FROM embeddings")
        engine.db.conn.commit()
        engine.vindex = VectorIndex(engine.db)
        engine.vindex.refresh(force=True)

        result = await engine.ask("something absent", cfg, on_token=on_token)
        assert result["hits"] == []
        assert "".join(tokens) == result["answer"]
        assert chat.last_messages == [], "the model was called with no sources"

    async def test_provider_failure_is_captured_not_raised(
        self, db, indexed, embedder, cfg
    ):
        _indexer, vindex = indexed
        broken = ExplodingChat()
        engine = RagEngine(
            db, vindex, chat_factory=lambda _c: broken, embed_factory=lambda _c: embedder
        )
        result = await engine.ask("backpressure", cfg)
        assert result["error"]
        assert result["answer"] == "partial answer ", "partial output was lost"

    async def test_query_expansion_off_by_default(self, engine, cfg, chat):
        await engine.ask("backpressure", cfg)
        assert chat.complete_calls == 0

    async def test_query_expansion_runs_when_enabled(self, engine, cfg, chat):
        cfg.rag.query_expansion = True
        await engine.ask("backpressure", cfg)
        assert chat.complete_calls == 1

    async def test_expansion_failure_falls_back_to_the_raw_question(
        self, db, indexed, embedder, cfg
    ):
        _indexer, vindex = indexed

        class FlakyExpander(FakeChat):
            async def complete(self, messages, **kw):
                raise ProviderError("rewrite endpoint down")

        chat = FlakyExpander()
        engine = RagEngine(
            db, vindex, chat_factory=lambda _c: chat, embed_factory=lambda _c: embedder
        )
        cfg.rag.query_expansion = True
        result = await engine.ask("backpressure", cfg)
        assert result["hits"], "a failed rewrite should not kill retrieval"

    async def test_top_k_is_respected(self, engine, cfg):
        cfg.rag.top_k = 2
        result = await engine.ask("kafka postgres ingest", cfg)
        assert len(result["hits"]) <= 2


class TestSse:
    def test_frames_are_well_formed(self):
        frame = sse("token", {"text": "hi"})
        assert frame.startswith("event: token\ndata: ")
        assert frame.endswith("\n\n")

    def test_payloads_with_newlines_do_not_break_framing(self):
        frame = sse("token", {"text": "line1\nline2"})
        assert frame.count("\n\n") == 1

    def test_unicode_is_preserved_not_escaped(self):
        assert "日本語" in sse("token", {"text": "日本語"})


class TestRegistry:
    def setup_method(self):
        registry.reset()

    def teardown_method(self):
        registry.reset()

    def test_providers_are_cached_between_calls(self):
        cfg = Config()
        cfg.llm.model = "m"
        assert registry.chat_provider(cfg) is registry.chat_provider(cfg)

    def test_changing_the_model_rebuilds_the_provider(self):
        cfg = Config()
        cfg.llm.model = "m1"
        first = registry.chat_provider(cfg)
        cfg.llm.model = "m2"
        assert registry.chat_provider(cfg) is not first

    def test_reset_clears_the_cache(self):
        cfg = Config()
        cfg.llm.model = "m"
        first = registry.chat_provider(cfg)
        registry.reset()
        assert registry.chat_provider(cfg) is not first

    def test_local_embeddings_without_fastembed_raise_a_clear_error(self, monkeypatch):
        cfg = Config()
        cfg.embeddings.kind = "local"
        monkeypatch.setitem(__import__("sys").modules, "fastembed", None)
        with pytest.raises(ProviderError, match="fastembed"):
            registry.embedding_provider(cfg)

    def test_openai_embeddings_are_built_for_remote_mode(self):
        cfg = Config()
        cfg.embeddings.kind = "openai"
        cfg.embeddings.model = "embed-model"
        provider = registry.embedding_provider(cfg)
        assert provider.signature().startswith("openai:")
