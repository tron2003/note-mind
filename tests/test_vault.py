"""Vault parsing, path safety and atomic writes."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.vault import (
    MAX_NOTE_BYTES,
    NoteTooLarge,
    NotTextFile,
    Vault,
    extract_links,
    pick_title,
    split_frontmatter,
    strip_code,
)


class TestFrontmatter:
    def test_parses_yaml_block(self):
        fm, body, offset = split_frontmatter(
            "---\ntitle: Real Title\ntags: [a, b]\n---\n\n# Heading\n\nbody\n"
        )
        assert fm["title"] == "Real Title"
        assert body.lstrip().startswith("# Heading")
        assert offset == 4

    def test_absent_frontmatter_is_a_noop(self):
        fm, body, offset = split_frontmatter("# Just a doc\n")
        assert fm == {} and offset == 0 and body.startswith("# Just")

    def test_unterminated_block_is_not_swallowed(self):
        raw = "---\ntitle: oops\n\n# Heading\n"
        fm, body, offset = split_frontmatter(raw)
        assert fm == {} and offset == 0 and body == raw

    def test_malformed_yaml_falls_back_instead_of_raising(self):
        fm, _body, _o = split_frontmatter("---\n\tbad: [unclosed\n---\nbody\n")
        assert isinstance(fm, dict)


class TestTitle:
    @pytest.mark.parametrize(
        "fm,body,stem,expected",
        [
            ({"title": "FM"}, "# H1\n", "stem", "FM"),
            ({}, "# H1 Here\n", "stem", "H1 Here"),
            ({}, "no heading at all", "stem", "stem"),
            ({}, "## Only H2\n", "stem", "stem"),
            ({"title": "  "}, "# H1\n", "stem", "H1"),
        ],
    )
    def test_precedence(self, fm, body, stem, expected):
        assert pick_title(fm, body, stem) == expected

    def test_h1_inside_a_code_fence_is_ignored(self):
        assert pick_title({}, "```\n# Not A Title\n```\n", "stem") == "stem"


class TestLinks:
    def test_extracts_targets_aliases_and_headings(self):
        links = extract_links("See [[Other Note]] and [[Target#Section|an alias]].")
        assert [link["target_title"] for link in links] == ["Other Note", "Target"]
        assert links[1]["alias"] == "an alias"
        assert links[1]["heading"] == "Section"

    def test_ignores_links_inside_code_and_collapses_duplicates(self):
        links = extract_links("[[A]]\n```\n[[NotALink]]\n```\n[[A]] again\n")
        titles = [link["target_title"] for link in links]
        assert titles == ["A"]

    def test_md_suffix_is_stripped(self):
        assert extract_links("[[note.md]]")[0]["target_title"] == "note"

    def test_strip_code_removes_fenced_blocks(self):
        assert "secret" not in strip_code("a\n```\nsecret\n```\nb")


class TestPathSafety:
    @pytest.mark.parametrize(
        "bad",
        [
            "../outside.md",
            "../../etc/passwd",
            "sub/../../escape.md",
        ],
    )
    def test_traversal_is_refused(self, vault: Vault, bad):
        with pytest.raises(ValueError):
            vault.abs_path(bad)

    def test_nested_paths_inside_the_vault_are_allowed(self, vault: Vault):
        assert vault.abs_path("archive/old.md").exists()


class TestScanning:
    def test_dotfolders_are_excluded(self, vault: Vault):
        paths = {rel for rel, _m, _s in vault.scan()}
        assert "kafka-ingest.md" in paths
        assert "archive/old.md" in paths
        assert not any(p.startswith(".obsidian") for p in paths)

    def test_tree_is_sorted_and_carries_folders(self, vault: Vault):
        rows = vault.tree()
        assert rows[0]["dir"] == "" or rows[0]["dir"] == "archive"
        assert {r["path"] for r in rows} == {rel for rel, _m, _s in vault.scan()}


class TestParse:
    def test_aliases_include_frontmatter_and_filename_stem(self, vault: Vault):
        note = vault.parse("kafka-ingest.md")
        assert note.title == "Kafka Ingest"
        assert "ingest" in note.aliases
        assert "kafka pipeline" in note.aliases
        assert "kafka-ingest" in note.aliases  # the stem, for [[kafka-ingest]]
        assert note.title not in note.aliases  # no redundant self-alias

    def test_tags_merge_frontmatter_and_inline(self, vault: Vault, vault_dir: Path):
        (vault_dir / "tagged.md").write_text(
            "---\ntags: [alpha, beta]\n---\n\n# T\n\nBody with #gamma inline.\n",
            encoding="utf-8",
        )
        note = vault.parse("tagged.md")
        assert {"alpha", "beta", "gamma"} <= set(note.tags)

    def test_word_count_excludes_code(self, vault: Vault, vault_dir: Path):
        (vault_dir / "wc.md").write_text(
            "one two three\n\n```\nfour five six seven eight\n```\n", encoding="utf-8"
        )
        assert vault.parse("wc.md").word_count == 3

    def test_oversized_note_is_rejected(self, vault: Vault, vault_dir: Path):
        (vault_dir / "huge.md").write_bytes(b"x" * (MAX_NOTE_BYTES + 1))
        with pytest.raises(NoteTooLarge):
            vault.parse("huge.md")

    def test_binary_content_is_rejected(self, vault: Vault, vault_dir: Path):
        (vault_dir / "binary.md").write_bytes(b"PK\x03\x04\x00\x00binary")
        with pytest.raises(NotTextFile):
            vault.parse("binary.md")

    def test_invalid_utf8_is_replaced_not_fatal(self, vault: Vault, vault_dir: Path):
        (vault_dir / "latin.md").write_bytes(b"# Caf\xe9\n\nbody\n")
        assert vault.parse("latin.md").title.startswith("Caf")

    def test_hash_changes_with_content(self, vault: Vault, vault_dir: Path):
        before = vault.parse("sourdough.md").hash
        (vault_dir / "sourdough.md").write_text("# Sourdough\n\nrye\n", encoding="utf-8")
        assert vault.parse("sourdough.md").hash != before


class TestWrites:
    def test_write_is_atomic_and_leaves_no_temp_file(self, vault: Vault, vault_dir: Path):
        vault.write_text("sourdough.md", "# New\n")
        assert (vault_dir / "sourdough.md").read_text() == "# New\n"
        assert not list(vault_dir.glob("*.notemind.tmp"))

    def test_create_adds_the_md_suffix(self, vault: Vault):
        assert vault.create("Fresh Note") == "Fresh Note.md"

    def test_create_deconflicts_instead_of_overwriting(
        self, vault: Vault, vault_dir: Path
    ):
        original = (vault_dir / "sourdough.md").read_text()
        rel = vault.create("sourdough.md")
        assert rel != "sourdough.md"
        assert (vault_dir / "sourdough.md").read_text() == original

    def test_create_makes_intermediate_folders(self, vault: Vault, vault_dir: Path):
        rel = vault.create("projects/atlas/design.md")
        assert (vault_dir / rel).exists()

    def test_write_outside_the_vault_is_refused(self, vault: Vault):
        with pytest.raises(ValueError):
            vault.write_text("../escape.md", "nope")
