"""Rename, move, delete, link rewriting and save conflicts (FR-2, FR-5, FR-6, NFR-3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.vault import TargetExists, Vault, WriteConflict, content_hash


@pytest.fixture
def v(tmp_path: Path) -> Vault:
    root = tmp_path / "v"
    (root / "projects").mkdir(parents=True)
    (root / "Alpha.md").write_text(
        "# Alpha\n\nSee [[Beta]] and [[beta|the B note]].\n", encoding="utf-8"
    )
    (root / "Beta.md").write_text(
        "# Beta\n\nBack to [[Alpha#Intro]].\n", encoding="utf-8"
    )
    (root / "projects" / "Gamma.md").write_text(
        "Links: [[Beta]]\n\n```\n[[Beta]] inside code stays\n```\n[[projects/Beta]]\n",
        encoding="utf-8",
    )
    return Vault(str(root), [".trash"])


class TestConflictDetection:
    def test_matching_base_hash_writes(self, v: Vault):
        _text, h = v.read_with_hash("Alpha.md")
        info = v.write_text("Alpha.md", "# Alpha\n\nnew\n", base_hash=h)
        assert info["hash"] == content_hash(b"# Alpha\n\nnew\n")

    def test_stale_base_hash_is_refused(self, v: Vault):
        _text, h = v.read_with_hash("Alpha.md")
        (v.root / "Alpha.md").write_text("edited in Obsidian\n", encoding="utf-8")
        with pytest.raises(WriteConflict) as exc:
            v.write_text("Alpha.md", "my version\n", base_hash=h)
        assert exc.value.disk_content == "edited in Obsidian\n"
        assert (v.root / "Alpha.md").read_text() == "edited in Obsidian\n", (
            "the external edit was overwritten"
        )

    def test_no_base_hash_overwrites(self, v: Vault):
        (v.root / "Alpha.md").write_text("external\n", encoding="utf-8")
        v.write_text("Alpha.md", "forced\n")
        assert (v.root / "Alpha.md").read_text() == "forced\n"

    def test_base_hash_for_new_file_is_fine(self, v: Vault):
        v.write_text("New.md", "hello", base_hash="0" * 16)
        assert (v.root / "New.md").exists()

    def test_line_endings_are_preserved(self, v: Vault):
        v.write_text("crlf.md", "a\r\nb\r\n")
        assert (v.root / "crlf.md").read_bytes() == b"a\r\nb\r\n"


class TestRename:
    def test_rename_note(self, v: Vault):
        assert v.rename("Alpha.md", "Omega.md") == "Omega.md"
        assert (v.root / "Omega.md").exists() and not (v.root / "Alpha.md").exists()

    def test_extension_is_kept_when_omitted(self, v: Vault):
        assert v.rename("Alpha.md", "Omega") == "Omega.md"

    def test_move_into_folder(self, v: Vault):
        assert v.rename("Alpha.md", "projects/Alpha.md") == "projects/Alpha.md"

    def test_move_into_new_folder_creates_it(self, v: Vault):
        assert v.rename("Alpha.md", "new/deep/Alpha.md") == "new/deep/Alpha.md"

    def test_refuses_to_overwrite(self, v: Vault):
        with pytest.raises(TargetExists):
            v.rename("Alpha.md", "Beta.md")
        assert (v.root / "Alpha.md").exists() and (v.root / "Beta.md").exists()

    def test_case_only_rename(self, v: Vault):
        assert v.rename("Alpha.md", "alpha.md") == "alpha.md"
        assert [p.name for p in v.root.glob("*lpha.md")] == ["alpha.md"]

    def test_rename_folder(self, v: Vault):
        assert v.rename("projects", "work") == "work"
        assert (v.root / "work" / "Gamma.md").exists()

    def test_folder_into_itself_is_refused(self, v: Vault):
        with pytest.raises(ValueError):
            v.rename("projects", "projects/sub")

    def test_cannot_escape_vault(self, v: Vault):
        with pytest.raises(ValueError):
            v.rename("Alpha.md", "../outside.md")

    def test_missing_source(self, v: Vault):
        with pytest.raises(FileNotFoundError):
            v.rename("nope.md", "x.md")


class TestLinkRewrite:
    def test_rewrites_plain_alias_and_heading_forms(self, v: Vault):
        changed = v.rewrite_links(["Beta"], "Bravo")
        assert sorted(changed) == ["Alpha.md", "projects/Gamma.md"]
        alpha = (v.root / "Alpha.md").read_text()
        assert "[[Bravo]]" in alpha
        assert "[[Bravo|the B note]]" in alpha, "alias lost or case match failed"

    def test_heading_part_is_kept(self, v: Vault):
        v.rewrite_links(["Alpha"], "Omega")
        assert "[[Omega#Intro]]" in (v.root / "Beta.md").read_text()

    def test_code_blocks_are_untouched(self, v: Vault):
        v.rewrite_links(["Beta"], "Bravo")
        gamma = (v.root / "projects" / "Gamma.md").read_text()
        assert "[[Beta]] inside code stays" in gamma

    def test_path_qualified_links_match_on_name(self, v: Vault):
        v.rewrite_links(["Beta"], "Bravo")
        assert "[[projects/Beta]]" not in (v.root / "projects" / "Gamma.md").read_text()

    def test_unrelated_links_unchanged(self, v: Vault):
        before = (v.root / "Beta.md").read_text()
        assert v.rewrite_links(["Nonexistent"], "X") == []
        assert (v.root / "Beta.md").read_text() == before

    def test_empty_names_do_nothing(self, v: Vault):
        assert v.rewrite_links(["", "  "], "X") == []


class TestDeleteAndFolders:
    def test_delete_falls_back_to_vault_trash(self, v: Vault, monkeypatch):
        import send2trash

        def boom(_p):
            raise OSError("no trash here")

        monkeypatch.setattr(send2trash, "send2trash", boom)
        result = v.delete("Alpha.md")
        assert result["trash"] == "vault"
        assert (v.root / ".trash" / "Alpha.md").exists()
        assert not (v.root / "Alpha.md").exists()

    def test_vault_trash_never_overwrites(self, v: Vault, monkeypatch):
        import send2trash

        monkeypatch.setattr(
            send2trash, "send2trash", lambda _p: (_ for _ in ()).throw(OSError())
        )
        (v.root / "x.md").write_text("one")
        v.delete("x.md")
        (v.root / "x.md").write_text("two")
        v.delete("x.md")
        texts = sorted(p.read_text() for p in (v.root / ".trash").iterdir())
        assert texts == ["one", "two"]

    def test_delete_uses_system_trash_when_available(self, v: Vault, monkeypatch):
        import send2trash

        sent = []
        monkeypatch.setattr(send2trash, "send2trash", sent.append)
        assert v.delete("Beta.md")["trash"] == "system"
        assert sent and sent[0].endswith("Beta.md")

    def test_cannot_delete_root(self, v: Vault):
        with pytest.raises(ValueError):
            v.delete(".")

    def test_notes_under_folder(self, v: Vault):
        assert v.notes_under("projects") == ["projects/Gamma.md"]
        assert v.notes_under("Alpha.md") == ["Alpha.md"]

    def test_create_folder(self, v: Vault):
        assert v.create_folder("new/one") == "new/one"
        with pytest.raises(TargetExists):
            v.create_folder("new/one")
