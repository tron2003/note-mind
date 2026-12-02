# Requirements traceability

Every requirement in [PRD.md](PRD.md), where it is implemented, and the tests
that would fail if it broke. "e2e" means `tests/e2e/app.spec.js`, which also
runs against the packaged app in CI.

## Functional requirements

| ID | Requirement | Implementation | Verified by |
|---|---|---|---|
| FR-1 | Open any folder as a vault; remember it | `backend/main.py` `State.open_vault`, `config.vault_path`; `renderer/app.js` `pickVault`, `afterVaultOpen` | `test_api.py::TestVault`; e2e *opens the vault…* |
| FR-2 | Tree with filter; create, rename, move, delete notes and folders | `backend/vault.py` `create`, `rename`, `delete`, `create_folder`; routes `/note/rename`, `/note/delete`, `/folder/create`, `/vault/folders`; `renderer/tree.js` | `test_fileops.py`, `test_api_fileops.py`, `tests/js/renderer.test.js` (tree); e2e *rename through the tree…* |
| FR-3 | Editor with highlighting, `[[` autocomplete, follow links, save and autosave | `renderer/editor.src.js` (CodeMirror 6), `/titles`; `renderer/app.js` `saveNote` | `test_api.py` (titles); e2e *edits and saves*, *opening a note does not rewrite it*, *undo does not cross notes* |
| FR-4 | Rendered preview | `editor.src.js` `renderMarkdown` (marked + DOMPurify); `/asset` | `tests/js/renderer.test.js` (preview sanitiser, preview markdown); e2e *preview renders markdown…* |
| FR-5 | Renaming updates `[[links]]` (opt-in) | `vault.rewrite_links`; `/note/rename` `update_links`; `app.js` `askUpdateLinks` | `test_fileops.py::TestLinkRewrite`, `test_api_fileops.py::TestRenameEndpoint`; e2e *rename… rewrites links* |
| FR-6 | Saving never silently overwrites an external change | `vault.write_text(base_hash)`, `SaveConflict` (409); `app.js` `resolveConflict`, `reloadFromDisk` | `test_fileops.py::TestConflictDetection`, `test_api_fileops.py::TestSaveConflict`; e2e *an external edit raises a conflict…* |
| FR-7 | Quick switcher | `renderer/tree.js` `Switcher` | `tests/js/renderer.test.js` (quick switcher ranking); e2e *quick switcher…* |
| FR-8 | Hybrid search with snippets and jump-to-line | `backend/search.py` (FTS5 BM25 + vectors, RRF) | `test_search.py` (FtsQuery, Rrf, VectorIndex, HybridSearch), `test_api.py::TestRetrieval`; e2e *hybrid search…* |
| FR-9 | Streamed Q&A with numbered citations | `backend/rag.py` (LangGraph), `/ask` SSE; `app.js` `ask` | `test_rag.py::TestGraph`, `test_api.py::TestAsk`; e2e *asks a question…* |
| FR-10 | Related notes with one-click insert | `backend/related.py` `related_notes` (centroids + MMR); `app.js` `insertLink` | `test_indexer.py::TestRelated`, `test_api.py::TestRetrieval` |
| FR-11 | Unlinked mentions | `related.unlinked_mentions` | `test_indexer.py::TestLinksAndMentions` |
| FR-12 | Backlinks, outgoing links, graph | `db.backlinks`, `/backlinks`, `/graph`; `renderer/graph.js` | `test_db.py::TestLinkResolution`, `test_api.py::TestRetrieval`, `tests/js/renderer.test.js` (graph); e2e *graph view opens* |
| FR-13 | Chat via any OpenAI-compatible endpoint | `backend/providers/openai_compat.py` | `test_providers.py::TestChat` |
| FR-14 | Embeddings local or remote | `providers/local_embeddings.py`, `OpenAIEmbeddings` | `test_providers.py`; self-test (fastembed import); e2e (remote embeddings via fake server) |
| FR-15 | Model change re-embeds; vectors never mix | `indexer._check_signature`, `db.wipe_vectors`, dimension guard in `search.VectorIndex` | `test_indexer.py::TestEmbeddingModelChanges` |
| FR-16 | Test connection | `/providers/test`; `app.js` `testConnection` | `test_api_fileops.py::TestProviderTest` |
| FR-17 | Background incremental indexing with progress | `backend/indexer.py` (content hash, worker thread), `/index/status` | `test_indexer.py::TestFullScan`, `TestIncremental`, `TestSkips` |
| FR-18 | External edits picked up | watchdog handler in `indexer._start_watcher`, folder events trigger rescan | `test_indexer.py::TestIncremental`; e2e *an external edit…* |
| FR-19 | One-click full rebuild | `indexer.rebuild` (restarts the worker) | `test_api_fileops.py::TestRebuild` |

## Non-functional requirements

| ID | Requirement | Implementation | Verified by |
|---|---|---|---|
| NFR-1 | Loopback only, per-launch token | `main.py` auth middleware, Host check, CORS `null`; `electron/main.js` token | `test_api.py::TestAuth`, `TestLocalOnlyHardening`; `test_vault.py::TestPathSafety` |
| NFR-2 | Keys in OS keychain, never returned | `backend/secrets_store.py`, `config.save`, `/config` mask | `test_secrets.py`, `test_api.py::TestConfigEndpoint`, `TestMeta` (diagnostics never leaks a key) |
| NFR-3 | Atomic writes; derived index; deletes to trash | `vault.write_text` (temp + replace), `vault.delete` (send2trash, `.trash` fallback) | `test_fileops.py::TestDeleteAndFolders`, `test_vault.py::TestWrites` |
| NFR-4 | No request blocks on indexing | `asyncio.to_thread` in `indexer`; batched embedding | `test_indexer.py::TestFullScan`; e2e (UI responsive while indexing) |
| NFR-5 | Backend crash → restart, UI reconnects | `electron/sidecar.js` `supervise`; `backend-down` banner | `tests/js/sidecar.test.js` |
| NFR-6 | Rotating logs; Open logs; diagnostics | `backend/logging_setup.py`, `/diagnostics`, Help menu | `test_api.py::TestMeta`, `test_config.py::TestRedaction` |
| NFR-7 | Single installer per OS, no Python/Node needed | `packaging/notemind-backend.spec`, `electron-builder.config.js` | `scripts/build_backend.py` self-test; CI `package` job (e2e against packaged app) |
| NFR-8 | Quality gates in CI on 3 OSes | `.github/workflows/ci.yml`, `codeql.yml` | CI itself; see [TEST_PLAN.md](TEST_PLAN.md) |
| NFR-9 | Versioned schema and config, migrated forward | `backend/migrations.py`, `config._migrate_raw` (`CONFIG_VERSION`) | `test_db.py::TestMigrations`, `test_secrets.py::TestMigrationFromPlaintext` |

## Acceptance criteria (PRD §7)

| # | Criterion | Status |
|---|---|---|
| 1 | All FR and NFR implemented or listed as known limits | All implemented (tables above). Limits are in PRD §8. |
| 2 | Tests pass locally; CI passes on all three OSes | Local: 302 + 28 + 14 passing. CI: runs on first push to GitHub. |
| 3 | E2E launches the real app: open vault, edit, save, search, ask | `tests/e2e/app.spec.js`, 14 scenarios, also against the packaged build |
| 4 | Installer built from a clean checkout by CI on a version tag | `.github/workflows/release.yml`. Linux AppImage verified locally. |
