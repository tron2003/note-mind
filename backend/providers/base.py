"""Provider interfaces.

Everything the app needs from a model lives behind these two classes, so
swapping OpenRouter for a local vLLM server is a config change, not a code
change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence


class ProviderError(RuntimeError):
    """Raised for anything the caller should surface to the user verbatim."""


class ChatProvider(ABC):
    name: str = "chat"

    @abstractmethod
    def stream(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
    ) -> AsyncIterator[str]:
        """Return an async iterator of response text deltas."""

    @abstractmethod
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
    ) -> str:
        """Return the full response as a single string."""

    @abstractmethod
    async def close(self) -> None:
        """Release any network resources."""


class EmbeddingProvider(ABC):
    name: str = "embeddings"
    dim: int = 0

    @abstractmethod
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a batch of texts."""

    @abstractmethod
    def signature(self) -> str:
        """Identify model + dimension. A change forces a reindex."""

    @abstractmethod
    async def close(self) -> None:
        """Release any resources."""
