"""In-process embeddings via fastembed (ONNX, no torch).

For a 2,000+ note vault the first index means tens of thousands of
embedding calls. Going over HTTP for each batch is the slow path and, on a
paid endpoint, the expensive one. fastembed runs the model locally on CPU
and adds roughly 50MB to the install rather than torch's ~2GB.

Generation still goes to whatever chat provider is configured; only
embeddings run here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from ..config import ProviderConfig
from .base import EmbeddingProvider, ProviderError

_INSTALL_HINT = (
    "Local embeddings need the 'fastembed' package: pip install fastembed\n"
    "Or switch embeddings to an OpenAI-compatible endpoint in Settings."
)


class LocalEmbeddings(EmbeddingProvider):
    def __init__(self, cfg: ProviderConfig):
        try:
            from fastembed import TextEmbedding  # type: ignore
        except Exception as e:
            raise ProviderError(_INSTALL_HINT) from e
        self.cfg = cfg
        model = cfg.model or "BAAI/bge-small-en-v1.5"
        self.name = f"local :: {model}"
        try:
            self._model = TextEmbedding(model_name=model)
        except Exception as e:
            raise ProviderError(
                f"fastembed could not load '{model}'. The first run downloads "
                f"the model, so check connectivity, or pick a different model. "
                f"({e})"
            ) from e
        self.dim = int(cfg.dim or 0)
        self._lock = asyncio.Lock()

    def _encode(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._model.embed(texts)]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        # ONNX runtime releases the GIL; a worker thread keeps the event loop
        # responsive so the UI can still poll index progress mid-batch.
        async with self._lock:
            vecs = await asyncio.to_thread(self._encode, list(texts))
        if vecs and not self.dim:
            self.dim = len(vecs[0])
        return vecs

    def signature(self) -> str:
        return f"local:{self.cfg.model}:{self.dim}"

    async def close(self) -> None:
        return None
