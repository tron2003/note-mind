"""Question answering over the vault, as a LangGraph state machine.

The graph is deliberately small — expand, retrieve, generate — because the
value is in retrieval quality and citations, not in orchestration depth.
Keeping it a graph rather than a function means a reranker, a multi-hop
step or a tool-calling branch drops in as a node later without rewriting
the endpoint.

Every answer cites its sources by number, and every number resolves to a
note path plus heading, so a claim can be checked against the note it came
from.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from typing_extensions import TypedDict

from .config import Config
from .db import Database
from .providers import ChatProvider, EmbeddingProvider, ProviderError
from .search import VectorIndex, hybrid_search

try:
    from langgraph.graph import END, START, StateGraph
except Exception as e:  # pragma: no cover
    raise ImportError("langgraph is required: pip install langgraph") from e


SYSTEM_PROMPT = """You are answering questions using only the user's personal \
notes, supplied below as numbered sources.

Rules:
- Ground every factual claim in the sources. Cite with bracketed numbers \
like [1] or [2][5] immediately after the claim.
- If the sources do not contain the answer, say so plainly and say what the \
notes do cover. Never fill the gap from general knowledge without labelling \
it clearly as outside the notes.
- The user wrote these notes, so past-tense plans and decisions in them may \
be out of date. Note the date or ordering when it matters.
- Be concise and concrete. No preamble, no restating the question."""

EXPANSION_PROMPT = """Rewrite the user's question as a search query for a \
personal notes database. Keep proper nouns and technical terms verbatim. Add \
obvious synonyms only. Reply with the query alone, no quotes, no explanation."""


class QAState(TypedDict, total=False):
    question: str
    search_query: str
    hits: list[dict[str, Any]]
    answer: str
    error: str


def format_sources(hits: list[dict[str, Any]]) -> str:
    out = []
    for i, h in enumerate(hits, 1):
        loc = h["path"] + (f" # {h['heading']}" if h.get("heading") else "")
        out.append(f"[{i}] {loc}\n{h['text']}")
    return "\n\n---\n\n".join(out)


class RagEngine:
    def __init__(
        self,
        db: Database,
        vindex: VectorIndex,
        chat_factory: Callable[[Config], ChatProvider],
        embed_factory: Callable[[Config], EmbeddingProvider | None],
    ):
        self.db = db
        self.vindex = vindex
        self._chat_factory = chat_factory
        self._embed_factory = embed_factory
        self.graph = self._build()

    # ---- nodes ---------------------------------------------------------
    async def _expand(self, state: QAState, config) -> dict[str, Any]:
        cfg: Config = config["configurable"]["cfg"]
        q = state["question"]
        if not cfg.rag.query_expansion:
            return {"search_query": q}
        try:
            chat = self._chat_factory(cfg)
            rewritten = await chat.complete(
                [
                    {"role": "system", "content": EXPANSION_PROMPT},
                    {"role": "user", "content": q},
                ],
                temperature=0.0,
                max_tokens=120,
            )
            rewritten = (rewritten or "").strip().strip('"')
            return {"search_query": rewritten or q}
        except Exception:
            return {"search_query": q}  # expansion is an optimisation, not a gate

    async def _retrieve(self, state: QAState, config) -> dict[str, Any]:
        cfg: Config = config["configurable"]["cfg"]
        embedder = None
        try:
            embedder = self._embed_factory(cfg)
        except ProviderError:
            embedder = None
        hits = await hybrid_search(
            self.db,
            self.vindex,
            embedder,
            state.get("search_query") or state["question"],
            top_k=cfg.rag.top_k,
            candidates=cfg.rag.candidates,
        )
        on_sources = config["configurable"].get("on_sources")
        if on_sources:
            await on_sources(hits)
        return {"hits": hits}

    async def _generate(self, state: QAState, config) -> dict[str, Any]:
        cfg: Config = config["configurable"]["cfg"]
        on_token = config["configurable"].get("on_token")
        hits = state.get("hits") or []

        if not hits:
            msg = (
                "Nothing in the indexed notes matches that. If the vault "
                "was just opened, indexing may still be running."
            )
            if on_token:
                await on_token(msg)
            return {"answer": msg}

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Sources:\n\n{format_sources(hits)}\n\n"
                f"Question: {state['question']}",
            },
        ]
        try:
            chat = self._chat_factory(cfg)
        except ProviderError as e:
            return {"error": str(e), "answer": ""}

        parts: list[str] = []
        try:
            async for delta in chat.stream(
                messages,
                temperature=cfg.rag.temperature,
                max_tokens=cfg.rag.max_tokens,
            ):
                parts.append(delta)
                if on_token:
                    await on_token(delta)
        except ProviderError as e:
            return {"error": str(e), "answer": "".join(parts)}
        return {"answer": "".join(parts)}

    # ---- graph ---------------------------------------------------------
    def _build(self):
        g = StateGraph(QAState)
        g.add_node("expand", self._expand)
        g.add_node("retrieve", self._retrieve)
        g.add_node("generate", self._generate)
        g.add_edge(START, "expand")
        g.add_edge("expand", "retrieve")
        g.add_edge("retrieve", "generate")
        g.add_edge("generate", END)
        return g.compile()

    async def ask(
        self, question: str, cfg: Config, *, on_token=None, on_sources=None
    ) -> QAState:
        return await self.graph.ainvoke(
            {"question": question},
            config={
                "configurable": {
                    "cfg": cfg,
                    "on_token": on_token,
                    "on_sources": on_sources,
                }
            },
        )


def sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
