"""One client for every OpenAI-compatible endpoint.

OpenRouter, vLLM (local or hosted), OpenAI, LM Studio, llama.cpp's server
and Ollama's /v1 shim all implement /chat/completions and most implement
/embeddings. Treating them as one provider means the only thing that
changes between them is base_url, api_key and model.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from ..config import ProviderConfig
from .base import ChatProvider, EmbeddingProvider, ProviderError

_RETRYABLE = {408, 409, 425, 429, 500, 502, 503, 504}


def _client(cfg: ProviderConfig) -> httpx.AsyncClient:
    headers = {"Content-Type": "application/json"}
    headers.update(cfg.headers or {})
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    return httpx.AsyncClient(
        base_url=cfg.base_url.rstrip("/"),
        headers=headers,
        timeout=httpx.Timeout(cfg.timeout, connect=15.0),
    )


def _explain(exc: Exception, cfg: ProviderConfig) -> str:
    if isinstance(exc, httpx.ConnectError):
        return (
            f"Cannot reach {cfg.base_url}. If this is a local vLLM or Ollama "
            f"server, check that it is running and serving an OpenAI-compatible "
            f"API on that address."
        )
    if isinstance(exc, httpx.HTTPStatusError):
        body = (exc.response.text or "")[:400]
        if exc.response.status_code == 401:
            return f"401 from {cfg.base_url}: the API key was rejected. {body}"
        if exc.response.status_code == 404:
            return (
                f"404 from {cfg.base_url}: check the base URL ends in /v1 and "
                f"that model '{cfg.model}' exists. {body}"
            )
        return f"HTTP {exc.response.status_code} from {cfg.base_url}: {body}"
    if isinstance(exc, httpx.ReadTimeout):
        return f"Timed out after {cfg.timeout}s waiting on {cfg.base_url}."
    return f"{type(exc).__name__}: {exc}"


async def _post(
    client: httpx.AsyncClient, cfg: ProviderConfig, path: str, payload: dict[str, Any]
) -> dict[str, Any]:
    last: Exception | None = None
    for attempt in range(cfg.max_retries):
        try:
            r = await client.post(path, json=payload)
            if r.status_code in _RETRYABLE:
                r.raise_for_status()
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPStatusError, httpx.TransportError) as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status is not None and status not in _RETRYABLE:
                raise ProviderError(_explain(e, cfg)) from e
            last = e
            if attempt < cfg.max_retries - 1:
                await asyncio.sleep(min(2**attempt, 8) + random.random())  # noqa: S311  # nosec B311 - jitter
    raise ProviderError(_explain(last, cfg) if last else "request failed")


class OpenAIChat(ChatProvider):
    def __init__(self, cfg: ProviderConfig):
        if not cfg.model:
            raise ProviderError("No chat model configured. Set one in Settings.")
        self.cfg = cfg
        self.name = f"{cfg.base_url} :: {cfg.model}"
        self._client = _client(cfg)

    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
    ) -> AsyncIterator[str]:
        payload = {
            "model": self.cfg.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        try:
            async with self._client.stream(
                "POST", "/chat/completions", json=payload
            ) as r:
                if r.status_code >= 400:
                    body = (await r.aread()).decode("utf-8", "replace")[:400]
                    raise ProviderError(
                        f"HTTP {r.status_code} from {self.cfg.base_url}: {body}"
                    )
                async for line in r.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    for choice in obj.get("choices") or []:
                        piece = (choice.get("delta") or {}).get("content")
                        if piece:
                            yield piece
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(_explain(e, self.cfg)) from e

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
    ) -> str:
        data = await _post(
            self._client,
            self.cfg,
            "/chat/completions",
            {
                "model": self.cfg.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            },
        )
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(f"Empty response from {self.cfg.base_url}")
        return (choices[0].get("message") or {}).get("content") or ""

    async def close(self) -> None:
        await self._client.aclose()


class OpenAIEmbeddings(EmbeddingProvider):
    def __init__(self, cfg: ProviderConfig):
        if not cfg.model:
            raise ProviderError("No embedding model configured. Set one in Settings.")
        self.cfg = cfg
        self.name = f"{cfg.base_url} :: {cfg.model}"
        self.dim = int(cfg.dim or 0)
        self._client = _client(cfg)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        data = await _post(
            self._client,
            self.cfg,
            "/embeddings",
            {
                "model": self.cfg.model,
                "input": list(texts),
            },
        )
        items = sorted(data.get("data") or [], key=lambda d: d.get("index", 0))
        vecs = [list(map(float, it["embedding"])) for it in items]
        if len(vecs) != len(texts):
            raise ProviderError(
                f"Embedding endpoint returned {len(vecs)} vectors for "
                f"{len(texts)} inputs."
            )
        if vecs and not self.dim:
            self.dim = len(vecs[0])
        return vecs

    def signature(self) -> str:
        return f"openai:{self.cfg.base_url}:{self.cfg.model}:{self.dim}"

    async def close(self) -> None:
        await self._client.aclose()
