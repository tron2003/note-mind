# ADR 0002 — SQLite for everything, brute-force vector search

**Status:** accepted

## Context
Needs: metadata, keyword search, vector search, links — for vaults up to ~10k notes.

## Decision
One SQLite file per vault: FTS5 for BM25, float32 BLOBs for vectors, loaded into
a normalised numpy matrix for exact cosine search.

## Consequences
- One dependency-free file, transactional, easy to delete and rebuild.
- 20k chunks × 768 dims ≈ 60MB in RAM; a full scan is single-digit milliseconds.
- Exact results, no ANN tuning.
- Past ~200k chunks this becomes the bottleneck. `VectorIndex` is the only class
  that would change; sqlite-vec or LanceDB can be dropped in behind it.
