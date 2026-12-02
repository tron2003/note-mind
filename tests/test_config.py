"""Config loading, validation, redaction and recovery."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend import config as cfgmod
from backend.config import Config, ProviderConfig
from backend.logging_setup import redact


@pytest.fixture(autouse=True)
def isolated_config(tmp_path: Path, monkeypatch):
    """Point the app-data directory at a temp folder for every test here."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "appdata"))
    monkeypatch.setattr(cfgmod, "_cached", None)
    yield
    monkeypatch.setattr(cfgmod, "_cached", None)


class TestRoundTrip:
    def test_defaults_load_when_no_file_exists(self):
        assert cfgmod.load().vault_path == ""

    def test_save_then_load_preserves_values(self):
        cfg = cfgmod.load()
        cfg.vault_path = "/tmp/notes"
        cfg.llm.model = "some-model"
        cfgmod.save(cfg)
        cfgmod._cached = None
        assert cfgmod.load().llm.model == "some-model"

    def test_update_merges_sections_without_clobbering(self):
        cfgmod.update({"llm": {"model": "m1", "api_key": "k1"}})
        cfgmod.update({"llm": {"model": "m2"}})
        cfg = cfgmod.load()
        assert cfg.llm.model == "m2"
        assert cfg.llm.api_key == "k1", "an unrelated field was wiped"

    def test_unknown_keys_are_ignored_not_fatal(self):
        cfg = Config.from_dict({"llm": {"nonsense": 1, "model": "m"}})
        assert cfg.llm.model == "m"
        assert not hasattr(cfg.llm, "nonsense")

    def test_corrupt_file_is_preserved_and_defaults_used(self, tmp_path: Path):
        path = cfgmod.config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ this is not json", encoding="utf-8")
        cfgmod._cached = None
        assert cfgmod.load().vault_path == ""
        # The old file must survive: it may hold the only copy of an API key.
        assert path.with_suffix(".invalid.json").exists()

    def test_index_path_is_stable_per_vault(self):
        first = cfgmod.index_path("/home/u/notes")
        again = cfgmod.index_path("/home/u/notes")
        other = cfgmod.index_path("/home/u/other")
        assert first == again and first != other


class TestValidation:
    def test_defaults_are_valid(self):
        assert Config().validate() == []

    @pytest.mark.parametrize(
        "mutate,fragment",
        [
            (lambda c: setattr(c.llm, "kind", "weird"), "kind"),
            (lambda c: setattr(c.llm, "base_url", "ftp://nope/v1"), "base_url"),
            (lambda c: setattr(c.embeddings, "batch_size", 0), "batch_size"),
            (lambda c: setattr(c.embeddings, "batch_size", 9999), "batch_size"),
            (lambda c: setattr(c.llm, "timeout", -1), "timeout"),
            (lambda c: setattr(c.rag, "top_k", 0), "top_k"),
            (lambda c: setattr(c.rag, "top_k", 999), "top_k"),
            (lambda c: setattr(c.index, "related_threshold", 2.0), "related_threshold"),
            (lambda c: setattr(c.index, "max_chars", 10), "max_chars"),
        ],
    )
    def test_catches_bad_values(self, mutate, fragment):
        cfg = Config()
        mutate(cfg)
        assert any(fragment in problem for problem in cfg.validate())

    def test_candidates_below_top_k_is_rejected(self):
        cfg = Config()
        cfg.rag.top_k, cfg.rag.candidates = 20, 5
        assert any("candidates" in p for p in cfg.validate())

    def test_overlap_must_be_smaller_than_the_chunk(self):
        cfg = Config()
        cfg.index.overlap = cfg.index.max_chars
        assert any("overlap" in p for p in cfg.validate())

    def test_missing_v1_suffix_warns_but_is_not_fatal(self):
        cfg = Config()
        cfg.llm.base_url = "https://example.test"
        problems = cfg.validate()
        assert any("/v1" in p for p in problems)

    def test_local_embeddings_need_no_url(self):
        cfg = Config()
        cfg.embeddings.kind = "local"
        cfg.embeddings.base_url = ""
        assert not any("base_url" in p for p in cfg.validate())


class TestSignatures:
    def test_signature_changes_with_the_model(self):
        a = ProviderConfig(model="m1", dim=384)
        b = ProviderConfig(model="m2", dim=384)
        assert a.signature() != b.signature()

    def test_signature_changes_with_the_dimension(self):
        a = ProviderConfig(model="m", dim=384)
        b = ProviderConfig(model="m", dim=768)
        assert a.signature() != b.signature()


class TestRedaction:
    @pytest.mark.parametrize(
        "text",
        [
            "Authorization: Bearer sk-abcdefghijklmnop",
            'api_key: "or-v1-0123456789abcdef"',
            "{'api-key': 'hf_AAAABBBBCCCCDDDD'}",
            "authorization=sk-proj-9999999999999",
        ],
    )
    def test_credentials_never_reach_the_log(self, text):
        cleaned = redact(text)
        assert "<redacted>" in cleaned
        for secret in (
            "abcdefghijklmnop",
            "0123456789abcdef",
            "AAAABBBBCCCCDDDD",
            "9999999999999",
        ):
            assert secret not in cleaned

    def test_ordinary_text_is_untouched(self):
        line = "indexed 2000 notes in 41.2s"
        assert redact(line) == line

    def test_redaction_survives_odd_input(self):
        assert isinstance(redact(""), str)
        assert isinstance(redact("key=" + "x" * 5000), str)


class TestApiKeyMasking:
    def test_to_dict_keeps_the_key_for_persistence(self):
        """Masking happens at the HTTP boundary, not in the stored file."""
        cfg = Config()
        cfg.llm.api_key = "real-key"
        assert json.dumps(cfg.to_dict()).count("real-key") == 1
