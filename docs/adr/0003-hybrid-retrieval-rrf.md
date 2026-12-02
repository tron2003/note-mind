# ADR 0003 — Hybrid retrieval fused with Reciprocal Rank Fusion

**Status:** accepted

## Context
Dense retrieval misses exact tokens (filenames, error codes, names). BM25 misses
paraphrase. Personal notes are full of both.

## Decision
Run both, fuse by RRF (k=60, dense weight 1.0, BM25 weight 0.8), cap two chunks
per note. If embeddings are unavailable, degrade to BM25 alone rather than fail.

## Consequences
- No score normalisation needed — RRF uses ranks only.
- Robust to a slow or broken embedding provider.
- No reranker in v1.0; a cross-encoder node can be inserted between `retrieve`
  and `generate` in the LangGraph pipeline.
