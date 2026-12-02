"""Shared fixtures.

Everything here runs with no network, no API key and no model download. The
chat and embedding providers are faked; the vault, SQLite index, chunker,
retriever and HTTP layer are all real.
"""

from __future__ import annotations

import hashlib
import re
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import Config
from backend.db import Database
from backend.indexer import Indexer
from backend.search import VectorIndex
from backend.vault import Vault

FAKE_DIM = 64


class FakeEmbeddings:
    """Hashed bag-of-words: shared vocabulary produces high cosine similarity.

    Deterministic, instant, and good enough to tell "about the same thing"
    from "about something else", which is all the retrieval tests assert.
    """

    name = "fake-embeddings"
    dim = FAKE_DIM

    def __init__(self) -> None:
        self.calls = 0
        self.texts_seen: list[str] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        self.texts_seen.extend(texts)
        out = []
        for text in texts:
            vec = np.zeros(FAKE_DIM, dtype=np.float32)
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                idx = int(hashlib.md5(word.encode()).hexdigest()[:8], 16) % FAKE_DIM
                vec[idx] += 1.0
            out.append((vec / (float(np.linalg.norm(vec)) or 1.0)).tolist())
        return out

    def signature(self) -> str:
        return f"fake:{FAKE_DIM}"

    async def close(self) -> None:
        return None


class FakeChat:
    """Streams a fixed answer containing citations, and records its prompt."""

    name = "fake-chat"

    def __init__(self, chunks: Sequence[str] | None = None) -> None:
        self.chunks = list(
            chunks
            or [
                "The ingest service reads Kafka ",
                "and writes to Postgres [1]. ",
                "Backpressure pauses partitions [2].",
            ]
        )
        self.last_messages: list[dict[str, str]] = []
        self.complete_calls = 0

    async def stream(self, messages, **_kw):
        self.last_messages = messages
        for piece in self.chunks:
            yield piece

    async def complete(self, messages, **_kw) -> str:
        self.complete_calls += 1
        self.last_messages = messages
        return "expanded query terms"

    async def close(self) -> None:
        return None


class ExplodingChat(FakeChat):
    """A provider that fails mid-stream, to exercise the error path."""

    async def stream(self, messages, **_kw):
        self.last_messages = messages
        yield "partial answer "
        from backend.providers import ProviderError

        raise ProviderError("upstream returned 503")


NOTES: dict[str, str] = {
    "kafka-ingest.md": """---
title: Kafka Ingest
aliases: [ingest, kafka pipeline]
tags: [pipeline, streaming]
---

# Kafka Ingest

The ingest service consumes Kafka topics and writes rows into Postgres.
Throughput is roughly forty thousand events per second at peak.

## Backpressure

When Postgres lags the consumer pauses partitions rather than buffering.
""",
    "postgres-schema.md": """# Postgres Schema

Postgres stores the ingest rows. Partitioned by day, indexed on event time.
The Kafka consumer writes here in batches of five hundred.
""",
    "sourdough.md": """# Sourdough

Feed the starter twice a day. Bake at 240C with steam for the first fifteen
minutes. Nothing here relates to databases or streaming at all.
""",
    "roadmap.md": """# Roadmap

Q3 is about ingest reliability. See [[Kafka Ingest]] for the current design.
We should also revisit Postgres Schema before the migration.
Older context lives in [[ingest]] too.
""",
}


@pytest.fixture(autouse=True)
def _isolate_user_state(tmp_path: Path, monkeypatch):
    """No test may touch the real app-data folder or the real OS keychain."""
    from backend import config as cfgmod
    from backend import secrets_store

    monkeypatch.setenv("NOTEMIND_SECRETS", "memory")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "appdata"))
    monkeypatch.setattr(cfgmod, "_cached", None)
    secrets_store._reset_for_tests()
    yield
    secrets_store._reset_for_tests()


@pytest.fixture
def vault_dir(tmp_path: Path) -> Path:
    """A realistic vault: nested folders, a dotfolder that must be ignored."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "archive").mkdir()
    (root / ".obsidian").mkdir()
    (root / ".obsidian" / "workspace.md").write_text("ignore me", encoding="utf-8")
    for name, body in NOTES.items():
        (root / name).write_text(body, encoding="utf-8")
    (root / "archive" / "old.md").write_text(
        "# Old\n\nArchived note about nothing.\n", encoding="utf-8"
    )
    return root


@pytest.fixture
def cfg() -> Config:
    config = Config()
    config.index.max_chars = 400
    config.index.overlap = 60
    config.index.related_threshold = 0.1
    config.rag.top_k = 5
    config.rag.candidates = 20
    return config


@pytest.fixture
def vault(vault_dir: Path, cfg: Config) -> Vault:
    return Vault(str(vault_dir), cfg.index.exclude_dirs)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "index.db")
    yield database
    database.close()


@pytest.fixture
def embedder() -> FakeEmbeddings:
    return FakeEmbeddings()


@pytest.fixture
def chat() -> FakeChat:
    return FakeChat()


@pytest.fixture
async def indexed(db: Database, vault: Vault, cfg: Config, embedder: FakeEmbeddings):
    """A fully indexed vault: notes, chunks, embeddings, links, vectors."""
    indexer = Indexer(db, vault, cfg, embedder_factory=lambda _c: embedder)
    await indexer._full_scan()
    vindex = VectorIndex(db)
    vindex.refresh(force=True)
    yield indexer, vindex
    await indexer.stop()
