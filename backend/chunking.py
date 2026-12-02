"""Heading-aware markdown chunking.

Splitting on a fixed character window destroys the structure that makes
notes retrievable. This splits on heading boundaries first, then packs
paragraphs up to a size budget, never cutting a fenced code block in half,
and carries each chunk's heading path so citations can point at a section
rather than a byte offset.
"""

from __future__ import annotations

import re
from typing import Any

H_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def chunk_markdown(
    body: str, *, max_chars: int = 1200, overlap: int = 200, line_offset: int = 0
) -> list[dict[str, Any]]:
    lines = body.splitlines()
    blocks = _blocks(lines)
    chunks: list[dict[str, Any]] = []

    buf: list[str] = []
    buf_len = 0
    buf_start = 0
    buf_heading = ""

    def flush(end_line: int) -> None:
        nonlocal buf, buf_len, buf_start, buf_heading
        text = "\n".join(buf).strip()
        if text:
            chunks.append(
                {
                    "heading": buf_heading,
                    "text": text,
                    "start_line": buf_start + line_offset + 1,
                    "end_line": end_line + line_offset + 1,
                }
            )
        buf, buf_len = [], 0

    for blk in blocks:
        text = "\n".join(blk["lines"])
        size = len(text) + 1

        # A new heading always starts a new chunk.
        if blk["is_heading"] and buf:
            flush(blk["start"] - 1)
            buf_start = blk["start"]
        if not buf:
            buf_start = blk["start"]
            buf_heading = blk["heading"]

        # An oversized single block (long code fence, giant table) is hard-split.
        if size > max_chars and not buf:
            for piece_start, piece in _hard_split(blk["lines"], max_chars):
                chunks.append(
                    {
                        "heading": blk["heading"],
                        "text": piece.strip(),
                        "start_line": blk["start"] + piece_start + line_offset + 1,
                        "end_line": blk["start"]
                        + piece_start
                        + len(piece.splitlines())
                        + line_offset,
                    }
                )
            buf_start = blk["end"] + 1
            continue

        if buf_len + size > max_chars and buf:
            flush(blk["start"] - 1)
            tail = _tail(chunks[-1]["text"], overlap) if chunks else ""
            if tail:
                buf = [tail]
                buf_len = len(tail)
            buf_start = blk["start"]
            buf_heading = blk["heading"]

        buf.append(text)
        buf_len += size

    if buf:
        flush(blocks[-1]["end"] if blocks else 0)
    return chunks


def _blocks(lines: list[str]) -> list[dict[str, Any]]:
    """Group lines into paragraph/heading/fence blocks with a heading path."""
    blocks: list[dict[str, Any]] = []
    stack: list[str] = []
    cur: list[str] = []
    cur_start = 0
    in_fence = False
    fence_tok = ""

    def heading_path() -> str:
        # Levels can be skipped (an H3 under an H1), leaving holes in the
        # stack. Those are padding, not headings, and must not appear as
        # empty segments in the path.
        return " > ".join(part for part in stack if part)

    def close(end: int, is_heading: bool = False) -> None:
        nonlocal cur, cur_start
        if cur and any(line.strip() for line in cur):
            blocks.append(
                {
                    "lines": list(cur),
                    "start": cur_start,
                    "end": end,
                    "heading": heading_path(),
                    "is_heading": is_heading,
                }
            )
        cur = []

    for i, line in enumerate(lines):
        fence = FENCE_RE.match(line)
        if fence and not in_fence:
            close(i - 1)
            in_fence, fence_tok = True, fence.group(1)
            cur_start = i
            cur = [line]
            continue
        if in_fence:
            cur.append(line)
            if line.strip().startswith(fence_tok):
                in_fence = False
                close(i)
                cur_start = i + 1
            continue

        m = H_RE.match(line)
        if m:
            close(i - 1)
            level = len(m.group(1))
            stack[:] = stack[: level - 1]
            while len(stack) < level - 1:
                stack.append("")
            stack.append(m.group(2).strip())
            cur_start = i
            cur = [line]
            close(i, is_heading=True)
            cur_start = i + 1
            continue

        if not line.strip():
            close(i - 1)
            cur_start = i + 1
            continue

        if not cur:
            cur_start = i
        cur.append(line)

    close(len(lines) - 1)
    return blocks


def _tail(text: str, overlap: int) -> str:
    if overlap <= 0 or len(text) <= overlap:
        return ""
    cut = text[-overlap:]
    nl = cut.find("\n")
    return cut[nl + 1 :] if nl != -1 else cut


def _hard_split(lines: list[str], max_chars: int):
    """Last-resort splitter for a block that exceeds the budget on its own.

    Prefers line boundaries, but a single very long line — a minified blob, a
    base64 payload, a one-line CSV dump — has none, so it is cut at character
    boundaries rather than handed to the embedding endpoint whole.
    """
    buf: list[str] = []
    size = 0
    start = 0
    for i, line in enumerate(lines):
        if len(line) > max_chars:
            if buf:
                yield start, "\n".join(buf)
                buf, size = [], 0
            for offset in range(0, len(line), max_chars):
                yield i, line[offset : offset + max_chars]
            start = i + 1
            continue
        if size + len(line) + 1 > max_chars and buf:
            yield start, "\n".join(buf)
            buf, size, start = [], 0, i
        buf.append(line)
        size += len(line) + 1
    if buf:
        yield start, "\n".join(buf)
