"""HTTP surface: auth, error contract, notes, retrieval, SSE answering."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from conftest import ExplodingChat, FakeChat, FakeEmbeddings
from fastapi.testclient import TestClient

from backend.version import SCHEMA_VERSION, __version__

TOKEN = "test-token"
H = {"X-NoteMind-Token": TOKEN}


@pytest.fixture
def api(tmp_path: Path, vault_dir: Path, monkeypatch):
    """A live app over a real vault, with faked model providers."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "appdata"))

    from backend import config as cfgmod

    monkeypatch.setattr(cfgmod, "_cached", None)

    import backend.main as main

    embeddings, chat = FakeEmbeddings(), FakeChat()
    monkeypatch.setattr(main, "embedding_provider", lambda _cfg: embeddings)
    monkeypatch.setattr(main, "chat_provider", lambda _cfg: chat)
    monkeypatch.setattr(main, "AUTH_TOKEN", TOKEN)
    main.state = main.State()
    # A model name is required before /ask will run; the provider itself is
    # faked, so the value only has to be non-empty.
    main.state.cfg.llm.model = "fake-model"

    with TestClient(main.app) as client:
        client.post("/vault/open", json={"path": str(vault_dir)}, headers=H)
        _wait_idle(client)
        yield client, main, chat, embeddings


def _wait_idle(client, tries=200):
    for _ in range(tries):
        status = client.get("/index/status", headers=H).json()
        if status.get("opened") and not status.get("running") and status.get("embedded"):
            return status
        time.sleep(0.05)
    return client.get("/index/status", headers=H).json()


def _sse(body: str):
    """Parse an SSE response body into (event, data_text) pairs."""
    events = []
    for frame in body.split("\n\n"):
        name, data = None, ""
        for line in frame.split("\n"):
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if name:
            events.append((name, data))
    return events


class TestAuth:
    def test_health_and_version_are_open(self, api):
        client, *_ = api
        assert client.get("/health").status_code == 200
        assert client.get("/version").status_code == 200

    @pytest.mark.parametrize("headers", [{}, {"X-NoteMind-Token": "wrong"}])
    def test_everything_else_requires_the_token(self, api, headers):
        client, *_ = api
        assert client.get("/vault/tree", headers=headers).status_code == 401

    def test_rejection_uses_the_error_contract(self, api):
        client, *_ = api
        body = client.get("/vault/tree").json()
        assert body["code"] == "unauthorized"
        assert "message" in body


class TestMeta:
    def test_version_reports_app_and_schema(self, api):
        client, *_ = api
        body = client.get("/version").json()
        assert body["version"] == __version__
        assert body["schema_version"] == SCHEMA_VERSION

    def test_diagnostics_never_leaks_a_key(self, api):
        client, *_ = api
        client.post("/config", json={"llm": {"api_key": "sk-supersecret1234"}}, headers=H)
        body = client.get("/diagnostics", headers=H).text
        assert "sk-supersecret1234" not in body
        assert '"key_set":true' in body.replace(" ", "")

    def test_diagnostics_includes_counts_and_log_path(self, api):
        client, *_ = api
        body = client.get("/diagnostics", headers=H).json()
        assert body["counts"]["notes"] == 5
        assert body["log_path"].endswith(".log")


class TestVault:
    def test_opening_indexes_the_notes(self, api):
        client, *_ = api
        assert client.get("/health", headers=H).json()["notes"] == 5

    def test_tree_excludes_dotfolders(self, api):
        client, *_ = api
        paths = {f["path"] for f in client.get("/vault/tree", headers=H).json()["files"]}
        assert "kafka-ingest.md" in paths
        assert not any(p.startswith(".obsidian") for p in paths)

    def test_missing_folder_is_a_typed_error(self, api, tmp_path):
        client, *_ = api
        res = client.post("/vault/open", json={"path": str(tmp_path / "nope")}, headers=H)
        assert res.status_code == 400
        assert res.json()["code"] == "vault_not_found"


class TestNotes:
    def test_read_returns_content_and_index_state(self, api):
        client, *_ = api
        body = client.get("/note", params={"path": "kafka-ingest.md"}, headers=H).json()
        assert "Backpressure" in body["content"]
        assert body["indexed"] is True

    def test_traversal_is_refused_with_a_code(self, api):
        client, *_ = api
        res = client.get("/note", params={"path": "../../etc/passwd"}, headers=H)
        assert res.status_code == 400
        assert res.json()["code"] == "path_outside_vault"

    def test_missing_note_is_404(self, api):
        client, *_ = api
        res = client.get("/note", params={"path": "ghost.md"}, headers=H)
        assert res.status_code == 404
        assert res.json()["code"] == "note_not_found"

    def test_save_writes_through_to_disk(self, api, vault_dir: Path):
        client, *_ = api
        res = client.put(
            "/note",
            json={"path": "sourdough.md", "content": "# Sourdough\n\nrye\n"},
            headers=H,
        )
        assert res.status_code == 200
        assert "rye" in (vault_dir / "sourdough.md").read_text()

    def test_create_then_deconflict(self, api, vault_dir: Path):
        client, *_ = api
        first = client.post("/note/create", json={"path": "Fresh.md"}, headers=H).json()[
            "path"
        ]
        second = client.post("/note/create", json={"path": "Fresh.md"}, headers=H).json()[
            "path"
        ]
        assert first == "Fresh.md" and second != first
        assert (vault_dir / second).exists()

    def test_unicode_content_survives_a_round_trip(self, api):
        client, *_ = api
        text = "# 日本語\n\nCafé — naïve — 🎯\n"
        client.put("/note", json={"path": "unicode.md", "content": text}, headers=H)
        assert (
            client.get("/note", params={"path": "unicode.md"}, headers=H).json()[
                "content"
            ]
            == text
        )


class TestRetrieval:
    def test_search_returns_scored_hits(self, api):
        client, *_ = api
        body = client.post(
            "/search", json={"query": "postgres backpressure", "top_k": 5}, headers=H
        ).json()
        assert body["hits"] and body["semantic"] is True

    def test_titles_autocomplete_matches_substrings(self, api):
        client, *_ = api
        body = client.get("/titles", params={"q": "kaf"}, headers=H).json()
        assert any(t["title"] == "Kafka Ingest" for t in body["titles"])

    def test_backlinks_and_outgoing(self, api):
        client, *_ = api
        body = client.get(
            "/backlinks", params={"path": "kafka-ingest.md"}, headers=H
        ).json()
        assert any(b["path"] == "roadmap.md" for b in body["backlinks"])

    def test_related_excludes_the_note_itself(self, api):
        client, *_ = api
        body = client.get(
            "/related", params={"path": "kafka-ingest.md"}, headers=H
        ).json()
        assert all(r["path"] != "kafka-ingest.md" for r in body["related"])

    def test_related_on_an_unindexed_path_is_typed(self, api):
        client, *_ = api
        res = client.get("/related", params={"path": "ghost.md"}, headers=H)
        assert res.status_code == 409
        assert res.json()["code"] == "not_indexed"

    def test_graph_edges_reference_real_nodes(self, api):
        client, *_ = api
        body = client.get("/graph", headers=H).json()
        ids = {n["id"] for n in body["nodes"]}
        assert body["edges"]
        assert all(e["source"] in ids and e["target"] in ids for e in body["edges"])


class TestAsk:
    def _ask(self, client, question="How does ingest handle backpressure?"):
        with client.stream("POST", "/ask", json={"question": question}, headers=H) as res:
            assert res.status_code == 200
            return _sse("".join(res.iter_text()))

    def test_streams_sources_then_tokens_then_done(self, api):
        client, *_ = api
        events = [name for name, _data in self._ask(client)]
        assert events[0] == "sources"
        assert events.count("token") >= 3
        assert events[-1] == "done"
        assert "error" not in events

    def test_prompt_carries_numbered_sources_and_the_question(self, api):
        client, _main, chat, _emb = api
        self._ask(client)
        prompt = chat.last_messages[-1]["content"]
        assert "[1]" in prompt
        assert "backpressure" in prompt.lower()

    def test_sources_resolve_to_a_note_and_line(self, api):
        client, *_ = api
        import json as _json

        sources = next(
            _json.loads(data) for name, data in self._ask(client) if name == "sources"
        )["sources"]
        assert sources and all(s["path"] and s["line"] >= 1 for s in sources)
        assert [s["n"] for s in sources] == list(range(1, len(sources) + 1))

    def test_provider_failure_mid_stream_emits_an_error_event(self, api, monkeypatch):
        client, main, _chat, _emb = api
        broken = ExplodingChat()
        monkeypatch.setattr(main, "chat_provider", lambda _cfg: broken)
        main.state.rag._chat_factory = lambda _cfg: broken
        events = [name for name, _d in self._ask(client)]
        assert "error" in events
        assert events[-1] == "done"

    def test_missing_model_is_refused_before_streaming(self, api):
        client, main, *_ = api
        main.state.cfg.llm.model = ""
        res = client.post("/ask", json={"question": "anything"}, headers=H)
        assert res.status_code == 502
        assert res.json()["code"] == "provider_failed"


class TestConfigEndpoint:
    def test_key_is_masked_on_read(self, api):
        client, *_ = api
        client.post("/config", json={"llm": {"api_key": "secret-123"}}, headers=H)
        assert client.get("/config", headers=H).json()["llm"]["api_key"] == "********"

    def test_masked_value_does_not_overwrite_the_stored_key(self, api):
        client, main, *_ = api
        client.post("/config", json={"llm": {"api_key": "secret-123"}}, headers=H)
        client.post("/config", json={"llm": {"api_key": "********"}}, headers=H)
        assert main.state.cfg.llm.api_key == "secret-123"

    def test_valid_patch_applies(self, api):
        client, *_ = api
        body = client.post("/config", json={"rag": {"top_k": 11}}, headers=H).json()
        assert body["rag"]["top_k"] == 11

    def test_invalid_patch_is_rejected_with_problems(self, api):
        client, main, *_ = api
        before = main.state.cfg.rag.top_k
        res = client.post("/config", json={"rag": {"top_k": 0}}, headers=H)
        assert res.status_code == 422
        assert res.json()["code"] == "config_invalid"
        assert res.json()["detail"]["problems"]
        assert main.state.cfg.rag.top_k == before, "a bad patch was partly applied"

    def test_missing_v1_suffix_is_a_warning_not_a_rejection(self, api):
        client, *_ = api
        res = client.post(
            "/config", json={"llm": {"base_url": "https://x.test"}}, headers=H
        )
        assert res.status_code == 200


class TestNoVault:
    def test_endpoints_report_no_vault_rather_than_crashing(self, api):
        client, main, *_ = api
        main.state.db.close()
        main.state.db = None
        main.state.vault = None
        res = client.get("/vault/tree", headers=H)
        assert res.status_code == 409
        assert res.json()["code"] == "no_vault"


class TestLocalOnlyHardening:
    """THREAT_MODEL T1 and T10: nothing but the app's own window may talk to us."""

    def test_foreign_host_header_is_refused(self, api):
        client, *_ = api
        r = client.get("/health", headers={"Host": "evil.example:1234"})
        assert r.status_code == 421
        assert r.json()["code"] == "bad_host"

    def test_loopback_hosts_are_accepted(self, api):
        client, *_ = api
        for host in ("127.0.0.1:5000", "localhost:5000", "[::1]:5000"):
            assert client.get("/health", headers={"Host": host}).status_code == 200, host

    def test_web_origins_get_no_cors_grant(self, api):
        client, *_ = api
        r = client.get("/health", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in {k.lower() for k in r.headers}

    def test_file_origin_is_granted(self, api):
        client, *_ = api
        r = client.get("/health", headers={"Origin": "null"})
        assert r.headers.get("access-control-allow-origin") == "null"

    def test_health_hides_vault_without_token(self, api):
        client, *_ = api
        open_body = client.get("/health").json()
        assert open_body == {"ok": True, "version": open_body["version"]}
        assert "vault" in client.get("/health", headers=H).json()

    def test_docs_are_disabled(self, api):
        client, *_ = api
        for path in ("/docs", "/openapi.json", "/redoc"):
            assert client.get(path).status_code in (401, 404), path

    def test_oversized_body_is_refused_before_parsing(self, api):
        client, *_ = api
        r = client.put(
            "/note", headers={**H, "Content-Length": str(11 * 1024 * 1024)}, content=b"{}"
        )
        assert r.status_code == 413

    def test_question_length_is_capped(self, api):
        client, *_ = api
        r = client.post("/ask", headers=H, json={"question": "x" * 5000})
        assert r.status_code == 422

    def test_empty_question_is_rejected(self, api):
        client, *_ = api
        assert client.post("/ask", headers=H, json={"question": ""}).status_code == 422

    def test_search_top_k_is_bounded(self, api):
        client, *_ = api
        r = client.post("/search", headers=H, json={"query": "x", "top_k": 10000})
        assert r.status_code == 422
