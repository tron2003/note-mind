# ADR 0004 — One OpenAI-compatible provider abstraction

**Status:** accepted

## Context
Users want OpenRouter, vLLM (local and hosted), OpenAI, LM Studio and Ollama.

## Decision
All of these implement `/v1/chat/completions` (and most `/v1/embeddings`), so a
single httpx client parameterised by `base_url`, `api_key`, `model` covers them.
Local fastembed (ONNX, no torch) is the second embedding backend and the default.

## Consequences
- New providers are configuration, not code.
- Provider-specific features (tool calling quirks, reasoning tokens) are not used.
- OpenRouter has no embeddings endpoint; the UI says so and defaults to local.
