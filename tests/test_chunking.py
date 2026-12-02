"""Chunking: the boundary rules that make or break retrieval quality."""

from __future__ import annotations

import itertools

import pytest

from backend.chunking import chunk_markdown

DOC = """# Project Atlas

Atlas is the ingest pipeline. It reads from Kafka and writes to Postgres.

## Decisions

We picked Postgres over Mongo because the access pattern is relational.

```python
def handler(event):
    # a fenced block that must never be split across chunks
    return transform(event)
```

## Open questions

Do we need a dead-letter queue? Probably yes.
"""


def test_splits_into_multiple_chunks():
    assert len(chunk_markdown(DOC, max_chars=300, overlap=60)) > 1


def test_heading_path_is_tracked():
    chunks = chunk_markdown(DOC, max_chars=300, overlap=60)
    headings = " ".join(c["heading"] or "" for c in chunks)
    assert "Decisions" in headings
    assert "Open questions" in headings


def test_code_fence_is_never_split():
    chunks = chunk_markdown(DOC, max_chars=300, overlap=60)
    holding = [c for c in chunks if "def handler" in c["text"]]
    assert len(holding) == 1
    assert "return transform(event)" in holding[0]["text"]


def test_line_numbers_are_one_based_and_monotonic():
    chunks = chunk_markdown(DOC, max_chars=300)
    assert all(c["start_line"] >= 1 for c in chunks)
    starts = [c["start_line"] for c in chunks]
    assert starts == sorted(starts)


def test_line_offset_shifts_numbering_past_frontmatter():
    plain = chunk_markdown("# A\n\nbody\n", max_chars=400)
    shifted = chunk_markdown("# A\n\nbody\n", max_chars=400, line_offset=5)
    assert shifted[0]["start_line"] == plain[0]["start_line"] + 5


@pytest.mark.parametrize(
    "text,expected",
    [
        ("", 0),
        ("   \n\n  \n", 0),
        ("one short line", 1),
    ],
)
def test_degenerate_inputs(text, expected):
    assert len(chunk_markdown(text, max_chars=1200)) == expected


def test_oversized_block_is_hard_split():
    chunks = chunk_markdown("x" * 50 + "\n" + "y" * 5000, max_chars=400)
    assert len(chunks) >= 2
    # No chunk may blow far past the budget, or the embedding call truncates.
    assert all(len(c["text"]) <= 900 for c in chunks)


def test_content_is_preserved_across_chunks():
    body = "\n\n".join(f"Paragraph {i} with unique token tok{i}." for i in range(40))
    joined = " ".join(c["text"] for c in chunk_markdown(body, max_chars=200))
    for i in range(40):
        assert f"tok{i}" in joined, f"lost paragraph {i}"


def test_overlap_repeats_context_between_neighbours():
    body = "\n\n".join(f"Sentence number {i} about pipelines." for i in range(30))
    chunks = chunk_markdown(body, max_chars=300, overlap=120)
    assert len(chunks) > 2
    overlaps = sum(
        1
        for a, b in itertools.pairwise(chunks)
        if any(line and line in b["text"] for line in a["text"].splitlines()[-2:])
    )
    assert overlaps >= 1


def test_setext_and_trailing_hash_headings_do_not_crash():
    chunks = chunk_markdown("## Heading ##\n\ntext\n", max_chars=400)
    assert chunks and chunks[0]["heading"] == "Heading"


def test_tilde_fences_are_honoured():
    doc = "~~~\nnot a heading: # fake\n~~~\n\nreal text\n"
    chunks = chunk_markdown(doc, max_chars=400)
    assert all(c["heading"] == "" for c in chunks)
