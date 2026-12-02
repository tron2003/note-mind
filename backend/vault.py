"""Vault access: scanning, frontmatter, wikilinks, safe reads and writes."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

MD_EXTENSIONS = {".md", ".markdown", ".mdx"}

# A "note" larger than this is almost always a pasted data dump, a generated
# log, or a file with the wrong extension. Indexing it would spend minutes of
# embedding budget on something nobody will search for.
MAX_NOTE_BYTES = 2 * 1024 * 1024

WIKILINK_RE = re.compile(r"\[\[([^\]\|#\n]+)(?:#([^\]\|\n]+))?(?:\|([^\]\n]+))?\]\]")
TAG_RE = re.compile(r"(?:(?<=\s)|^)#([A-Za-z][A-Za-z0-9_\-/]*)")
H_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


class NoteTooLarge(Exception):
    def __init__(self, path: str, size: int, limit: int):
        super().__init__(f"{path} is {size} bytes, over the {limit} byte limit")
        self.path, self.size, self.limit = path, size, limit


class NotTextFile(Exception):
    def __init__(self, path: str):
        super().__init__(f"{path} contains NUL bytes; not treated as text")
        self.path = path


class WriteConflict(Exception):
    """The file changed on disk since the caller read it."""

    def __init__(self, path: str, disk_content: str, disk_hash: str):
        super().__init__(f"{path} changed on disk")
        self.path, self.disk_content, self.disk_hash = path, disk_content, disk_hash


class TargetExists(Exception):
    def __init__(self, path: str):
        super().__init__(f"{path} already exists")
        self.path = path


def content_hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:16]


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def _replace_links_outside_code(text: str, wanted: set[str], new_name: str) -> str:
    def swap(m: re.Match) -> str:
        target = m.group(1).strip()
        bare = Path(target).stem if target.lower().endswith(".md") else target
        # A link may be path-qualified ("folder/Note"); compare the last part
        # as well as the whole thing.
        if bare.lower() not in wanted and bare.split("/")[-1].lower() not in wanted:
            return m.group(0)
        out = "[[" + new_name
        if m.group(2):
            out += "#" + m.group(2)
        if m.group(3):
            out += "|" + m.group(3)
        return out + "]]"

    lines = text.split("\n")
    in_fence = False
    for i, line in enumerate(lines):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence and "[[" in line:
            lines[i] = WIKILINK_RE.sub(swap, line)
    return "\n".join(lines)


def _as_list(value: Any, strip: str = "") -> set:
    """Frontmatter values arrive as a list, a comma string, or a bare scalar."""
    if value is None:
        return set()
    if isinstance(value, str):
        parts = [v.strip() for v in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        parts = [str(v).strip() for v in value]
    else:
        parts = [str(value).strip()]
    out = {p.lstrip(strip) if strip else p for p in parts if p and p.strip()}
    return {p for p in out if p}


@dataclass
class ParsedNote:
    path: str  # vault-relative, posix separators
    title: str
    frontmatter: dict[str, Any]
    body: str  # content with frontmatter stripped
    body_offset: int  # lines consumed by frontmatter
    tags: list[str]
    aliases: list[str]  # frontmatter aliases plus the filename stem
    links: list[dict[str, Any]]
    word_count: int
    mtime: float
    size: int
    hash: str


class Vault:
    def __init__(self, root: str, exclude_dirs: list[str] | None = None):
        self.root = Path(root).resolve()
        self.exclude = set(exclude_dirs or [])

    # ---- path safety ---------------------------------------------------
    def abs_path(self, rel: str) -> Path:
        """Resolve a vault-relative path, refusing anything that escapes."""
        p = (self.root / rel).resolve()
        try:
            p.relative_to(self.root)
        except ValueError:
            raise ValueError(f"path escapes vault: {rel}") from None
        return p

    def rel_path(self, p: Path) -> str:
        return p.resolve().relative_to(self.root).as_posix()

    def _skip_dir(self, name: str) -> bool:
        return name in self.exclude or (name.startswith(".") and name not in {"."})

    # ---- scanning ------------------------------------------------------
    def scan(self) -> Iterator[tuple[str, float, int]]:
        """Yield (relative_path, mtime, size) for every markdown file."""
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not self._skip_dir(d)]
            for fn in filenames:
                if Path(fn).suffix.lower() not in MD_EXTENSIONS:
                    continue
                full = Path(dirpath) / fn
                try:
                    st = full.stat()
                except OSError:
                    continue
                yield (self.rel_path(full), st.st_mtime, st.st_size)

    def tree(self) -> list[dict[str, Any]]:
        """Flat list of markdown files; the UI builds the hierarchy."""
        out: list[dict[str, Any]] = []
        for rel, mtime, size in self.scan():
            out.append(
                {
                    "path": rel,
                    "name": Path(rel).stem,
                    "dir": str(Path(rel).parent.as_posix())
                    if Path(rel).parent != Path(".")
                    else "",
                    "mtime": mtime,
                    "size": size,
                }
            )
        out.sort(key=lambda r: (r["dir"].lower(), r["name"].lower()))
        return out

    # ---- read / write --------------------------------------------------
    def read_text(self, rel: str) -> str:
        return self.abs_path(rel).read_text(encoding="utf-8", errors="replace")

    def read_with_hash(self, rel: str) -> tuple[str, str]:
        raw = self.abs_path(rel).read_bytes()
        return raw.decode("utf-8", errors="replace"), content_hash(raw)

    def current_hash(self, rel: str) -> str | None:
        p = self.abs_path(rel)
        try:
            return content_hash(p.read_bytes())
        except FileNotFoundError:
            return None

    def write_text(
        self, rel: str, content: str, base_hash: str | None = None
    ) -> dict[str, Any]:
        """Atomic write: temp file in the same directory, then replace.

        If `base_hash` is given it must match the file as it is on disk now;
        otherwise someone else (Obsidian, git, a sync client) changed it since
        the caller read it, and writing would silently destroy that change.
        """
        p = self.abs_path(rel)
        if base_hash is not None:
            disk = self.current_hash(rel)
            if disk is not None and disk != base_hash:
                raise WriteConflict(rel, self.read_text(rel), disk)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".notemind.tmp")
        data = content.encode("utf-8")
        tmp.write_bytes(data)
        tmp.replace(p)
        st = p.stat()
        return {
            "path": rel,
            "mtime": st.st_mtime,
            "size": st.st_size,
            "hash": content_hash(data),
        }

    # ---- file operations ----------------------------------------------
    def create_folder(self, rel: str) -> str:
        p = self.abs_path(rel)
        if p.exists():
            raise TargetExists(rel)
        p.mkdir(parents=True)
        return self.rel_path(p)

    def rename(self, src: str, dst: str) -> str:
        """Move or rename a note or folder. Refuses to overwrite."""
        sp = self.abs_path(src)
        if not sp.exists():
            raise FileNotFoundError(src)
        if sp.is_file() and not dst.lower().endswith(tuple(MD_EXTENSIONS)):
            dst = dst + sp.suffix
        dp = self.abs_path(dst)
        if dp == self.root or sp == self.root:
            raise ValueError("cannot move the vault root")
        # Case-only renames ("note.md" -> "Note.md") are legal on
        # case-insensitive filesystems, where dp.exists() is already true.
        if dp.exists() and not _same_file(sp, dp):
            raise TargetExists(dst)
        if sp.is_dir() and dp.is_relative_to(sp):
            raise ValueError("cannot move a folder into itself")
        dp.parent.mkdir(parents=True, exist_ok=True)
        if _same_file(sp, dp) and sp.name != dp.name:
            # Two-step via a temp name so case-insensitive filesystems pick
            # up the new casing.
            tmp = sp.with_name(sp.name + ".notemind-rename")
            sp.rename(tmp)
            tmp.rename(dp)
        else:
            sp.rename(dp)
        return self.rel_path(dp)

    def delete(self, rel: str) -> dict[str, str]:
        """Move a note or folder to the OS trash; never unlink.

        Falls back to the vault's own `.trash/` folder (Obsidian's convention)
        when the OS trash is unavailable, e.g. a network drive or a headless
        Linux session.
        """
        p = self.abs_path(rel)
        if p == self.root:
            raise ValueError("cannot delete the vault root")
        if not p.exists():
            raise FileNotFoundError(rel)
        try:
            from send2trash import send2trash

            send2trash(str(p))
            return {"path": rel, "trash": "system"}
        except Exception:
            trash = self.root / ".trash"
            trash.mkdir(exist_ok=True)
            target = trash / p.name
            i = 1
            while target.exists():
                target = trash / f"{p.stem} {i}{p.suffix}"
                i += 1
            p.rename(target)
            return {"path": rel, "trash": "vault"}

    def notes_under(self, rel: str) -> list[str]:
        """All markdown paths at or below `rel` (a file or a folder)."""
        p = self.abs_path(rel)
        if p.is_file():
            return [rel]
        prefix = self.rel_path(p).rstrip("/") + "/"
        return [r for r, _m, _s in self.scan() if r.startswith(prefix)]

    def rewrite_links(self, old_names: list[str], new_name: str) -> list[str]:
        """Point `[[old]]`, `[[old|alias]]` and `[[old#heading]]` at `new_name`.

        Matching is case-insensitive like Obsidian's resolution; the alias
        and heading parts are kept; code blocks are left alone. Returns the
        paths that changed.
        """
        wanted = {n.strip().lower() for n in old_names if n and n.strip()}
        if not wanted:
            return []
        changed: list[str] = []
        for rel, _mtime, size in self.scan():
            if size > MAX_NOTE_BYTES:
                continue
            try:
                text = self.read_text(rel)
            except OSError:
                continue
            if "[[" not in text:
                continue
            new_text = _replace_links_outside_code(text, wanted, new_name)
            if new_text != text:
                self.write_text(rel, new_text)
                changed.append(rel)
        return changed

    def create(self, rel: str, content: str = "") -> str:
        if not rel.lower().endswith(tuple(MD_EXTENSIONS)):
            rel = rel + ".md"
        p = self.abs_path(rel)
        if p.exists():
            stem, suffix, i = p.stem, p.suffix, 1
            while p.exists():
                p = p.with_name(f"{stem} {i}{suffix}")
                i += 1
            rel = self.rel_path(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        if not content:
            content = f"# {Path(rel).stem}\n\n"
        p.write_text(content, encoding="utf-8")
        return rel

    def parse(self, rel: str, max_bytes: int = MAX_NOTE_BYTES) -> ParsedNote:
        p = self.abs_path(rel)
        st = p.stat()
        if st.st_size > max_bytes:
            raise NoteTooLarge(rel, st.st_size, max_bytes)
        raw_bytes = p.read_bytes()
        if b"\x00" in raw_bytes[:4096]:
            raise NotTextFile(rel)
        raw = raw_bytes.decode("utf-8", errors="replace")
        fm, body, offset = split_frontmatter(raw)
        stem = Path(rel).stem
        title = pick_title(fm, body, stem)
        visible = strip_code(body)
        tags = set(TAG_RE.findall(visible))
        tags |= _as_list(fm.get("tags"), strip="#")
        aliases = _as_list(fm.get("aliases")) | _as_list(fm.get("alias"))
        # The filename is how wikilinks address a note in Obsidian, so it is
        # always resolvable even when the title differs.
        aliases.add(stem)
        aliases.discard(title)
        return ParsedNote(
            path=rel,
            title=title,
            frontmatter=fm,
            body=body,
            body_offset=offset,
            tags=sorted(tags),
            aliases=sorted(aliases),
            links=extract_links(body),
            word_count=len(visible.split()),
            mtime=st.st_mtime,
            size=st.st_size,
            hash=content_hash(raw_bytes),
        )


# ---- module-level helpers ----------------------------------------------
def split_frontmatter(raw: str) -> tuple[dict[str, Any], str, int]:
    if not raw.startswith("---"):
        return {}, raw, 0
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, raw, 0
    for i in range(1, min(len(lines), 400)):
        if lines[i].strip() in ("---", "..."):
            block = "\n".join(lines[1:i])
            data: dict[str, Any] = {}
            try:
                loaded = yaml.safe_load(block)
                if isinstance(loaded, dict):
                    data = loaded
            except yaml.YAMLError:
                # Obsidian accepts sloppy frontmatter; recover what we can
                # rather than dropping the title and tags.
                data = _naive_yaml(block)
            return data, "\n".join(lines[i + 1 :]), i + 1
    return {}, raw, 0


def _naive_yaml(block: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for line in block.splitlines():
        if ":" in line and not line.startswith((" ", "-", "#")):
            k, _, v = line.partition(":")
            out[k.strip()] = v.strip().strip("\"'")
    return out


def pick_title(fm: dict[str, Any], body: str, fallback: str) -> str:
    t = fm.get("title")
    if isinstance(t, str) and t.strip():
        return t.strip()
    in_fence = False
    for line in body.splitlines()[:80]:
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = H_RE.match(line)
        if m and len(m.group(1)) == 1 and m.group(2).strip():
            return m.group(2).strip()
    return fallback


def strip_code(body: str) -> str:
    """Remove fenced code blocks so tags/links inside code are ignored."""
    out, in_fence = [], False
    for line in body.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append(line)
    return "\n".join(out)


def extract_links(body: str) -> list[dict[str, Any]]:
    seen, links = set(), []
    for m in WIKILINK_RE.finditer(strip_code(body)):
        target = m.group(1).strip()
        if not target:
            continue
        target = Path(target).stem if target.lower().endswith(".md") else target
        key = target.lower()
        if key in seen:
            continue
        seen.add(key)
        links.append(
            {
                "target_title": target,
                "heading": (m.group(2) or "").strip() or None,
                "alias": (m.group(3) or "").strip() or None,
            }
        )
    return links
