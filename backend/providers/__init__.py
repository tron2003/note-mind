"""Provider construction and caching."""

from __future__ import annotations

import threading
from typing import Optional

from ..config import Config, ProviderConfig
from .base import ChatProvider, EmbeddingProvider, ProviderError
from .local_embeddings import LocalEmbeddings
from .openai_compat import OpenAIChat, OpenAIEmbeddings

_lock = threading.RLock()
_chat: ChatProvider | None = None
_chat_sig: str = ""
_emb: EmbeddingProvider | None = None
_emb_sig: str = ""


def build_chat(cfg: ProviderConfig) -> ChatProvider:
    return OpenAIChat(cfg)


def build_embeddings(cfg: ProviderConfig) -> EmbeddingProvider:
    if cfg.kind == "local":
        return LocalEmbeddings(cfg)
    return OpenAIEmbeddings(cfg)


def chat_provider(cfg: Config) -> ChatProvider:
    global _chat, _chat_sig
    with _lock:
        sig = cfg.llm.signature()
        if _chat is None or sig != _chat_sig:
            _chat, _chat_sig = build_chat(cfg.llm), sig
        return _chat


def embedding_provider(cfg: Config) -> EmbeddingProvider:
    global _emb, _emb_sig
    with _lock:
        sig = cfg.embeddings.signature()
        if _emb is None or sig != _emb_sig:
            _emb, _emb_sig = build_embeddings(cfg.embeddings), sig
        return _emb


def reset() -> None:
    """Drop cached providers so the next call rebuilds from fresh config."""
    global _chat, _chat_sig, _emb, _emb_sig
    with _lock:
        _chat, _chat_sig, _emb, _emb_sig = None, "", None, ""


__all__ = [
    "ChatProvider",
    "EmbeddingProvider",
    "ProviderError",
    "build_chat",
    "build_embeddings",
    "chat_provider",
    "embedding_provider",
    "reset",
]
