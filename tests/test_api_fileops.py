"""HTTP surface for the v1.0 additions: file ops, conflicts, provider test, lock, rebuild."""

from __future__ import annotations

import time

import pytest
from test_api import H, _wait_idle, api  # noqa: F401  (fixture re-export)


def _status(client):
    return client.get("/index/status", headers=H).json()


def _wait_for(pred, tries=200):
    for _ in range(tries):
        if pred():
            return True
        time.sleep(0.05)
    return False


class TestSaveConflict:
    def test_load_returns_a_hash(self, api):  # noqa: F811
        client, *_ = api
        body = client.get("/note", params={"path": "sourdough.md"}, headers=H).json()
        assert len(body["hash"]) == 16

    def test_save_with_current_hash_succeeds(self, api, vault_dir):  # noqa: F811
        client, *_ = api
        note = client.get("/note", params={"path": "sourdough.md"}, headers=H).json()
        r = client.put(
            "/note",
            headers=H,
            json={
                "path": "sourdough.md",
                "content": "# Sourdough\n\nv2\n",
                "base_hash": note["hash"],
            },
        )
        assert r.status_code == 200
        assert r.json()["hash"] != note["hash"]

    def test_external_edit_produces_409_with_disk_content(self, api, vault_dir):  # noqa: F811
        client, *_ = api
        note = client.get("/note", params={"path": "sourdough.md"}, headers=H).json()
        (vault_dir / "sourdough.md").write_text(
            "# Sourdough\n\nfrom obsidian\n", encoding="utf-8"
        )
        r = client.put(
            "/note",
            headers=H,
            json={"path": "sourdough.md", "content": "mine", "base_hash": note["hash"]},
        )
        assert r.status_code == 409
        body = r.json()
        assert body["code"] == "save_conflict"
        assert "from obsidian" in body["detail"]["disk_content"]
        assert (vault_dir / "sourdough.md").read_text().endswith("from obsidian\n")

        # "Keep mine": resend with the disk hash from the conflict.
        r = client.put(
            "/note",
            headers=H,
            json={
                "path": "sourdough.md",
                "content": "mine",
                "base_hash": body["detail"]["disk_hash"],
            },
        )
        assert r.status_code == 200
        assert (vault_dir / "sourdough.md").read_text() == "mine"


class TestRenameEndpoint:
    def test_rename_rewrites_links_and_reindexes(self, api, vault_dir):  # noqa: F811
        client, *_ = api
        (vault_dir / "pointer.md").write_text(
            "see [[sourdough]] and [[Sourdough|bread]]\n", encoding="utf-8"
        )
        _wait_for(
            lambda: (
                client.get("/note", params={"path": "pointer.md"}, headers=H)
                .json()
                .get("indexed")
            )
        )
        r = client.post(
            "/note/rename",
            headers=H,
            json={"src": "sourdough.md", "dst": "baking/bread.md"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["path"] == "baking/bread.md"
        assert "pointer.md" in body["links_updated"]
        text = (vault_dir / "pointer.md").read_text()
        assert "[[bread]]" in text and "[[bread|bread]]" in text
        assert _wait_for(
            lambda: any(
                f["path"] == "baking/bread.md"
                for f in client.get("/vault/tree", headers=H).json()["files"]
            )
        )
        assert _wait_for(
            lambda: client.get(
                "/note", params={"path": "baking/bread.md"}, headers=H
            ).json()["indexed"]
        )
        assert _wait_for(
            lambda: (
                client.get(
                    "/related", params={"path": "sourdough.md"}, headers=H
                ).status_code
                == 409
            )
        )

    def test_rename_without_link_update(self, api, vault_dir):  # noqa: F811
        client, *_ = api
        r = client.post(
            "/note/rename",
            headers=H,
            json={"src": "roadmap.md", "dst": "plan.md", "update_links": False},
        )
        assert r.json()["links_updated"] == []

    def test_rename_onto_existing_is_409(self, api):  # noqa: F811
        client, *_ = api
        r = client.post(
            "/note/rename", headers=H, json={"src": "roadmap.md", "dst": "sourdough.md"}
        )
        assert r.status_code == 409
        assert r.json()["code"] == "already_exists"

    def test_rename_missing_is_404(self, api):  # noqa: F811
        client, *_ = api
        r = client.post("/note/rename", headers=H, json={"src": "x.md", "dst": "y.md"})
        assert r.json()["code"] == "note_not_found"

    def test_rename_escaping_vault_is_refused(self, api):  # noqa: F811
        client, *_ = api
        r = client.post(
            "/note/rename", headers=H, json={"src": "roadmap.md", "dst": "../../evil.md"}
        )
        assert r.json()["code"] == "path_outside_vault"

    def test_rename_folder(self, api, vault_dir):  # noqa: F811
        client, *_ = api
        r = client.post("/note/rename", headers=H, json={"src": "archive", "dst": "old"})
        assert r.status_code == 200
        assert (vault_dir / "old" / "old.md").exists()
        assert _wait_for(
            lambda: client.get("/note", params={"path": "old/old.md"}, headers=H).json()[
                "indexed"
            ]
        )


class TestDeleteAndFolders:
    def test_delete_goes_to_trash_and_leaves_index(self, api, vault_dir, monkeypatch):  # noqa: F811
        import send2trash

        sent = []
        monkeypatch.setattr(
            send2trash,
            "send2trash",
            lambda p: (sent.append(p), __import__("os").remove(p)),
        )
        client, *_ = api
        r = client.post("/note/delete", headers=H, json={"path": "sourdough.md"})
        assert r.status_code == 200
        assert r.json()["trash"] == "system"
        assert sent
        assert _wait_for(lambda: _status(client)["notes"] == 4)

    def test_delete_folder_removes_its_notes(self, api, vault_dir, monkeypatch):  # noqa: F811
        import send2trash

        monkeypatch.setattr(
            send2trash,
            "send2trash",
            lambda _p: (_ for _ in ()).throw(OSError("no trash")),
        )
        client, *_ = api
        r = client.post("/note/delete", headers=H, json={"path": "archive"})
        assert r.json()["trash"] == "vault"
        assert r.json()["notes"] == ["archive/old.md"]
        assert (vault_dir / ".trash" / "archive" / "old.md").exists()
        assert _wait_for(lambda: _status(client)["notes"] == 4)

    def test_delete_root_is_refused(self, api):  # noqa: F811
        client, *_ = api
        r = client.post("/note/delete", headers=H, json={"path": "."})
        assert r.json()["code"] == "invalid_operation"

    def test_create_folder_and_list(self, api):  # noqa: F811
        client, *_ = api
        assert (
            client.post("/folder/create", headers=H, json={"path": "ideas"}).status_code
            == 200
        )
        folders = client.get("/vault/folders", headers=H).json()["folders"]
        assert "ideas" in folders and "archive" in folders
        assert not any(f.startswith(".") for f in folders)
        assert (
            client.post("/folder/create", headers=H, json={"path": "ideas"}).json()[
                "code"
            ]
            == "already_exists"
        )


class TestRebuild:
    def test_rebuild_rechunks_everything(self, api, monkeypatch):  # noqa: F811
        client, main, _chat, embeddings = api
        calls_before = embeddings.calls
        indexed = []
        real = main.state.indexer._index_note

        def spy(rel):
            indexed.append(rel)
            return real(rel)

        monkeypatch.setattr(main.state.indexer, "_index_note", spy)
        assert client.post("/index/rebuild", headers=H).status_code == 200
        assert _wait_for(lambda: len(indexed) >= 5 and not _status(client)["running"])
        assert len(set(indexed)) == 5, "rebuild did not re-index every note"
        status = _wait_idle(client)
        assert status["embedded"] == status["chunks"]
        assert embeddings.calls > calls_before


class TestProviderTest:
    def test_chat_ok(self, api, monkeypatch):  # noqa: F811
        client, main, chat, _ = api
        monkeypatch.setattr(main, "build_chat", lambda _c: chat)
        r = client.post("/providers/test", headers=H, json={"section": "llm"}).json()
        assert r["ok"] is True and "latency_ms" in r

    def test_embeddings_reports_dimension(self, api, monkeypatch):  # noqa: F811
        client, main, _chat, embeddings = api
        monkeypatch.setattr(main, "build_embeddings", lambda _c: embeddings)
        r = client.post(
            "/providers/test", headers=H, json={"section": "embeddings"}
        ).json()
        assert r == {**r, "ok": True, "dim": 64}

    def test_failure_is_reported_not_raised(self, api, monkeypatch):  # noqa: F811
        from backend.providers import ProviderError

        client, main, *_ = api

        def bad(_c):
            raise ProviderError("401 from endpoint: key rejected")

        monkeypatch.setattr(main, "build_chat", bad)
        r = client.post("/providers/test", headers=H, json={"section": "llm"})
        assert r.status_code == 200
        assert r.json()["ok"] is False
        assert "401" in r.json()["message"]

    def test_masked_key_override_uses_stored_key(self, api, monkeypatch):  # noqa: F811
        client, main, chat, _ = api
        seen = {}
        main.state.cfg.llm.api_key = "stored-key"

        def capture(c):
            seen["key"], seen["model"] = c.api_key, c.model
            return chat

        monkeypatch.setattr(main, "build_chat", capture)
        client.post(
            "/providers/test",
            headers=H,
            json={
                "section": "llm",
                "overrides": {"api_key": "********", "model": "unsaved-model"},
            },
        )
        assert seen == {"key": "stored-key", "model": "unsaved-model"}

    def test_bad_section(self, api):  # noqa: F811
        client, *_ = api
        r = client.post("/providers/test", headers=H, json={"section": "nope"})
        assert r.json()["code"] == "invalid_operation"


class TestVaultLock:
    def test_second_open_of_same_vault_is_refused(self, api, vault_dir):  # noqa: F811
        from backend import config as cfgmod
        from backend.filelock import FileLock, LockHeld

        lock = FileLock(cfgmod.index_path(str(vault_dir)).with_suffix(".lock"))
        if __import__("os").name != "nt":
            # flock is per open-file-description: a second handle in the same
            # process conflicts just like another process would.
            with pytest.raises(LockHeld):
                lock.acquire()

    def test_lock_released_on_close_and_reopen_works(self, api, vault_dir):  # noqa: F811
        client, main, *_ = api
        r = client.post("/vault/open", headers=H, json={"path": str(vault_dir)})
        assert r.status_code == 200, r.text
        assert main.state.lock is not None and main.state.lock.held

    def test_held_lock_gives_typed_error(self, api, tmp_path):  # noqa: F811
        from backend import config as cfgmod
        from backend.filelock import FileLock

        client, *_ = api
        other = tmp_path / "other"
        other.mkdir()
        lock = FileLock(cfgmod.index_path(str(other)).with_suffix(".lock")).acquire()
        try:
            if __import__("os").name != "nt":
                r = client.post("/vault/open", headers=H, json={"path": str(other)})
                assert r.status_code == 409
                assert r.json()["code"] == "vault_locked"
        finally:
            lock.release()


PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01"
    b"\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


class TestAssets:
    """THREAT_MODEL T7: /asset serves vault images to the preview, nothing else."""

    @pytest.fixture
    def images(self, vault_dir):
        (vault_dir / "archive" / "chart.png").write_bytes(PNG)
        (vault_dir / "attachments").mkdir()
        (vault_dir / "attachments" / "deep.png").write_bytes(PNG)
        (vault_dir / "root.png").write_bytes(PNG)
        (vault_dir / "secret.txt").write_text("not an image")
        return vault_dir

    def test_resolves_relative_to_the_note(self, api, images):  # noqa: F811
        client, *_ = api
        r = client.get(
            "/asset", headers=H, params={"src": "chart.png", "note": "archive/old.md"}
        )
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/png"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.content == PNG

    def test_falls_back_to_vault_root(self, api, images):  # noqa: F811
        client, *_ = api
        r = client.get(
            "/asset", headers=H, params={"src": "root.png", "note": "archive/old.md"}
        )
        assert r.status_code == 200

    def test_finds_obsidian_style_bare_names_anywhere(self, api, images):  # noqa: F811
        client, *_ = api
        r = client.get(
            "/asset", headers=H, params={"src": "deep.png", "note": "roadmap.md"}
        )
        assert r.status_code == 200

    def test_token_in_query_works_for_img_tags(self, api, images):  # noqa: F811
        client, *_ = api
        r = client.get("/asset", params={"src": "root.png", "t": "test-token"})
        assert r.status_code == 200

    def test_query_token_is_accepted_on_asset_only(self, api):  # noqa: F811
        client, *_ = api
        assert client.get("/vault/tree", params={"t": "test-token"}).status_code == 401

    def test_missing_token_is_refused(self, api, images):  # noqa: F811
        client, *_ = api
        assert client.get("/asset", params={"src": "root.png"}).status_code == 401

    def test_non_images_are_refused(self, api, images):  # noqa: F811
        client, *_ = api
        r = client.get("/asset", headers=H, params={"src": "secret.txt"})
        assert r.status_code == 400
        assert r.json()["code"] == "invalid_operation"

    def test_traversal_is_refused(self, api, images, tmp_path):  # noqa: F811
        (tmp_path / "outside.png").write_bytes(PNG)
        client, *_ = api
        r = client.get("/asset", headers=H, params={"src": "../outside.png"})
        assert r.status_code == 400
        assert r.json()["code"] == "path_outside_vault"

    def test_missing_image_is_404(self, api, images):  # noqa: F811
        client, *_ = api
        r = client.get("/asset", headers=H, params={"src": "nope.png"})
        assert r.status_code == 404
