"""Provider clients, driven against httpx MockTransport.

No live endpoint, but the real request construction, retry policy, SSE
parsing and error translation.
"""

from __future__ import annotations

import json

import httpx
import pytest

from backend.config import ProviderConfig
from backend.providers import ProviderError
from backend.providers.openai_compat import OpenAIChat, OpenAIEmbeddings


def chat_cfg(**kw) -> ProviderConfig:
    base = {
        "kind": "openai",
        "base_url": "https://example.test/v1",
        "model": "test-model",
        "api_key": "secret-key",
        "max_retries": 2,
    }
    base.update(kw)
    return ProviderConfig(**base)


def attach(provider, handler):
    """Swap the provider's transport without touching its headers or base URL."""
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url=provider._client.base_url,
        headers=provider._client.headers,
        timeout=provider._client.timeout,
    )
    return provider


def sse_body(deltas, done=True):
    lines = []
    for delta in deltas:
        lines.append("data: " + json.dumps({"choices": [{"delta": {"content": delta}}]}))
    if done:
        lines.append("data: [DONE]")
    return "\n\n".join(lines) + "\n\n"


class TestChat:
    async def test_streams_deltas_in_order(self):
        provider = attach(
            OpenAIChat(chat_cfg()),
            lambda _r: httpx.Response(
                200,
                text=sse_body(["Hello", " ", "world"]),
                headers={"content-type": "text/event-stream"},
            ),
        )
        out = [
            piece async for piece in provider.stream([{"role": "user", "content": "hi"}])
        ]
        assert "".join(out) == "Hello world"
        await provider.close()

    async def test_sends_model_key_and_messages(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers.get("authorization")
            seen["body"] = json.loads(request.content)
            seen["url"] = str(request.url)
            return httpx.Response(200, text=sse_body(["ok"]))

        provider = attach(OpenAIChat(chat_cfg()), handler)
        [_ async for _ in provider.stream([{"role": "user", "content": "q"}])]
        assert seen["auth"] == "Bearer secret-key"
        assert seen["body"]["model"] == "test-model"
        assert seen["body"]["stream"] is True
        assert seen["url"].endswith("/v1/chat/completions")
        await provider.close()

    async def test_malformed_sse_lines_are_skipped(self):
        body = (
            "data: not json\n\n"
            + "data: "
            + json.dumps({"choices": [{"delta": {"content": "A"}}]})
            + "\n\n: a comment\n\ndata: [DONE]\n\n"
        )
        provider = attach(
            OpenAIChat(chat_cfg()), lambda _r: httpx.Response(200, text=body)
        )
        assert "".join([p async for p in provider.stream([])]) == "A"
        await provider.close()

    async def test_http_error_becomes_a_readable_provider_error(self):
        provider = attach(
            OpenAIChat(chat_cfg()),
            lambda _r: httpx.Response(401, text='{"error":"invalid key"}'),
        )
        with pytest.raises(ProviderError) as exc:
            [_ async for _ in provider.stream([])]
        assert "401" in str(exc.value)
        await provider.close()

    async def test_connection_error_names_the_endpoint(self):
        def handler(request):
            raise httpx.ConnectError("refused", request=request)

        provider = attach(OpenAIChat(chat_cfg()), handler)
        with pytest.raises(ProviderError) as exc:
            [_ async for _ in provider.stream([])]
        assert "example.test" in str(exc.value)
        await provider.close()

    async def test_complete_returns_message_content(self):
        provider = attach(
            OpenAIChat(chat_cfg()),
            lambda _r: httpx.Response(
                200, json={"choices": [{"message": {"content": "answer"}}]}
            ),
        )
        assert await provider.complete([]) == "answer"
        await provider.close()

    async def test_empty_choices_is_an_error_not_a_silent_blank(self):
        provider = attach(
            OpenAIChat(chat_cfg()), lambda _r: httpx.Response(200, json={"choices": []})
        )
        with pytest.raises(ProviderError):
            await provider.complete([])
        await provider.close()

    async def test_retries_transient_failures_then_succeeds(self):
        calls = {"n": 0}

        def handler(_request):
            calls["n"] += 1
            if calls["n"] < 2:
                return httpx.Response(503, text="overloaded")
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        provider = attach(OpenAIChat(chat_cfg(max_retries=4)), handler)
        assert await provider.complete([]) == "ok"
        assert calls["n"] == 2
        await provider.close()

    async def test_does_not_retry_a_client_error(self):
        calls = {"n": 0}

        def handler(_request):
            calls["n"] += 1
            return httpx.Response(400, text="bad request")

        provider = attach(OpenAIChat(chat_cfg(max_retries=4)), handler)
        with pytest.raises(ProviderError):
            await provider.complete([])
        assert calls["n"] == 1, "a 400 must not be retried"
        await provider.close()

    def test_missing_model_is_rejected_at_construction(self):
        with pytest.raises(ProviderError, match="No chat model"):
            OpenAIChat(chat_cfg(model=""))

    def test_openrouter_headers_are_forwarded(self):
        provider = OpenAIChat(chat_cfg(headers={"X-Title": "NoteMind"}))
        assert provider._client.headers.get("x-title") == "NoteMind"


class TestEmbeddings:
    def _cfg(self, **kw):
        base = {
            "kind": "openai",
            "base_url": "https://example.test/v1",
            "model": "embed-model",
            "api_key": "",
        }
        base.update(kw)
        return ProviderConfig(**base)

    async def test_returns_vectors_in_input_order(self):
        def handler(request):
            payload = json.loads(request.content)
            # Deliberately out of order; the client must sort by index.
            data = [
                {"index": i, "embedding": [float(i)]}
                for i in reversed(range(len(payload["input"])))
            ]
            return httpx.Response(200, json={"data": data})

        provider = attach(OpenAIEmbeddings(self._cfg()), handler)
        assert await provider.embed(["a", "b", "c"]) == [[0.0], [1.0], [2.0]]
        await provider.close()

    async def test_dimension_is_detected_on_first_call(self):
        provider = attach(
            OpenAIEmbeddings(self._cfg()),
            lambda _r: httpx.Response(
                200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]}
            ),
        )
        assert provider.dim == 0
        await provider.embed(["x"])
        assert provider.dim == 3
        assert provider.signature().endswith(":3")
        await provider.close()

    async def test_count_mismatch_is_an_error(self):
        provider = attach(
            OpenAIEmbeddings(self._cfg()),
            lambda _r: httpx.Response(
                200, json={"data": [{"index": 0, "embedding": [0.1]}]}
            ),
        )
        with pytest.raises(ProviderError, match="1 vectors"):
            await provider.embed(["a", "b"])
        await provider.close()

    async def test_empty_input_short_circuits_without_a_request(self):
        calls = {"n": 0}

        def handler(_request):
            calls["n"] += 1
            return httpx.Response(200, json={"data": []})

        provider = attach(OpenAIEmbeddings(self._cfg()), handler)
        assert await provider.embed([]) == []
        assert calls["n"] == 0
        await provider.close()

    async def test_404_mentions_the_v1_suffix(self):
        provider = attach(
            OpenAIEmbeddings(self._cfg()),
            lambda _r: httpx.Response(404, text="not found"),
        )
        with pytest.raises(ProviderError, match="/v1"):
            await provider.embed(["a"])
        await provider.close()

    def test_missing_model_is_rejected(self):
        with pytest.raises(ProviderError, match="No embedding model"):
            OpenAIEmbeddings(self._cfg(model=""))

    def test_no_auth_header_without_a_key(self):
        provider = OpenAIEmbeddings(self._cfg())
        assert "authorization" not in provider._client.headers
