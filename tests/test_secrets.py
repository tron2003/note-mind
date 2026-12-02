"""API keys live in the keychain, never in config.json (NFR-2, NFR-9)."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from backend import config as cfgmod
from backend import secrets_store


def _config_file() -> dict:
    return json.loads(cfgmod.config_path().read_text("utf-8"))


class TestKeysStayOutOfConfigFile:
    def test_saved_key_is_not_on_disk(self):
        cfgmod.update({"llm": {"api_key": "sk-live-abcdef123456"}})
        raw = cfgmod.config_path().read_text("utf-8")
        assert "sk-live-abcdef123456" not in raw
        assert "api_key" not in _config_file()["llm"]

    def test_key_round_trips_through_the_store(self):
        cfgmod.update({"embeddings": {"api_key": "emb-key-999"}})
        cfgmod.reset_cache()
        assert cfgmod.load().embeddings.api_key == "emb-key-999"

    def test_clearing_a_key_deletes_it(self):
        cfgmod.update({"llm": {"api_key": "temp"}})
        cfgmod.update({"llm": {"api_key": ""}})
        assert secrets_store.get_secret("llm.api_key") == ""

    def test_config_version_is_written(self):
        cfgmod.save(cfgmod.load())
        assert _config_file()["config_version"] == cfgmod.CONFIG_VERSION


class TestMigrationFromPlaintext:
    def test_v1_plaintext_key_moves_to_store(self):
        cfgmod.config_path().write_text(
            json.dumps(
                {
                    "vault_path": "",
                    "llm": {
                        "base_url": "https://openrouter.ai/api/v1",
                        "model": "m",
                        "api_key": "or-v1-legacy-key",
                    },
                }
            ),
            encoding="utf-8",
        )
        cfg = cfgmod.load()
        assert cfg.llm.api_key == "or-v1-legacy-key"
        assert secrets_store.get_secret("llm.api_key") == "or-v1-legacy-key"
        on_disk = cfgmod.config_path().read_text("utf-8")
        assert "or-v1-legacy-key" not in on_disk, "plaintext key left behind"
        assert _config_file()["config_version"] == 2

    def test_other_settings_survive_migration(self):
        cfgmod.config_path().write_text(
            json.dumps(
                {
                    "llm": {"model": "keep-me", "api_key": "x"},
                    "rag": {"top_k": 12},
                }
            ),
            encoding="utf-8",
        )
        cfg = cfgmod.load()
        assert cfg.llm.model == "keep-me"
        assert cfg.rag.top_k == 12


class TestFileFallback:
    @pytest.fixture
    def file_backend(self, monkeypatch):
        monkeypatch.delenv("NOTEMIND_SECRETS", raising=False)
        monkeypatch.setattr(secrets_store, "_keyring_usable", lambda: False)
        secrets_store._reset_for_tests()
        assert secrets_store.backend_name() == "file"
        yield

    def test_round_trip(self, file_backend):
        secrets_store.set_secret("llm.api_key", "abc")
        assert secrets_store.get_secret("llm.api_key") == "abc"
        secrets_store.delete_secret("llm.api_key")
        assert secrets_store.get_secret("llm.api_key") == ""

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
    def test_file_is_owner_only(self, file_backend):
        secrets_store.set_secret("llm.api_key", "abc")
        mode = stat.S_IMODE(os.stat(secrets_store._file_path()).st_mode)
        assert mode == 0o600, oct(mode)

    def test_corrupt_file_reads_as_empty(self, file_backend):
        Path(secrets_store._file_path()).write_text("{not json", encoding="utf-8")
        assert secrets_store.get_secret("llm.api_key") == ""


class TestKeychainBackend:
    def test_uses_keyring_when_available(self, monkeypatch):
        store: dict = {}

        class FakeKeyring:
            def get_password(self, svc, name):
                return store.get((svc, name))

            def set_password(self, svc, name, value):
                store[(svc, name)] = value

            def delete_password(self, svc, name):
                store.pop((svc, name))

        import keyring

        fake = FakeKeyring()
        monkeypatch.delenv("NOTEMIND_SECRETS", raising=False)
        monkeypatch.setattr(keyring, "get_keyring", lambda: fake)
        for fn in ("get_password", "set_password", "delete_password"):
            monkeypatch.setattr(keyring, fn, getattr(fake, fn))
        secrets_store._reset_for_tests()

        assert secrets_store.backend_name() == "keychain"
        secrets_store.set_secret("llm.api_key", "kc-secret")
        assert store[("NoteMind", "llm.api_key")] == "kc-secret"
        assert secrets_store.get_secret("llm.api_key") == "kc-secret"
        secrets_store.delete_secret("llm.api_key")
        secrets_store.delete_secret("llm.api_key")  # absent: must not raise
        assert ("NoteMind", "llm.api_key") not in store
