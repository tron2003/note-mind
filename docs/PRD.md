# NoteMind — Product Requirements (v1.0)

## 1. Problem

People who keep a large markdown vault (2,000+ notes) lose track of what they
already wrote. Keyword search misses notes phrased differently; links are only
as good as the discipline used to make them; and asking a question of one's own
notes means opening a dozen files. Cloud tools solve this by uploading the vault,
which many users will not accept.

## 2. Goals

| # | Goal | Measure |
|---|------|---------|
| G1 | Find notes by meaning, not only by words | Hybrid search returns a relevant note in the top 5 for paraphrased queries |
| G2 | Answer questions from the user's own notes, with proof | Every answer carries numbered citations that open the cited note at the cited line |
| G3 | Surface links the user did not make | Related-notes panel and unlinked mentions for the open note |
| G4 | Stay local and portable | Vault stays a plain folder of `.md` files; no data leaves the machine unless a remote model is configured |
| G5 | Scale to large vaults | 2,000-note vault indexes in the background without blocking the UI; restart over an unchanged vault re-indexes nothing |

## 3. Non-goals (v1.0)

- Sync, collaboration, or mobile.
- Indexing PDFs and other attachments.
- Plugin system.
- Automatically writing links into notes without a user action.

## 4. Users

- **Primary:** a technical individual with an existing Obsidian-style vault on Windows.
- **Secondary:** the same user on macOS or Linux.

## 5. Functional requirements

### Vault & editor
- **FR-1** Open any folder as a vault; remember the last vault.
- **FR-2** File tree with filter; create, rename, move and delete notes and folders.
- **FR-3** Markdown editor with syntax highlighting, `[[wikilink]]` autocomplete, Ctrl/Cmd-click to follow links, Ctrl/Cmd-S save and autosave.
- **FR-4** Rendered preview of the current note.
- **FR-5** Renaming a note updates `[[links]]` to it across the vault (opt-in prompt).
- **FR-6** Saving never silently overwrites a change made outside the app; the user chooses.
- **FR-7** Quick switcher (Ctrl/Cmd-P) to jump to any note by title.

### Intelligence
- **FR-8** Hybrid search (BM25 + vector) with snippets and jump-to-line.
- **FR-9** Q&A over the vault, streamed, with numbered citations.
- **FR-10** Related notes for the open note, with one-click link insert at cursor.
- **FR-11** Unlinked mentions of other notes' titles.
- **FR-12** Backlinks and outgoing links; graph view of the link structure.

### Models
- **FR-13** Chat via any OpenAI-compatible endpoint (OpenRouter, vLLM local or hosted, OpenAI, LM Studio, Ollama).
- **FR-14** Embeddings via local fastembed or any OpenAI-compatible `/embeddings` endpoint.
- **FR-15** Changing the embedding model triggers a full re-embed; vectors of different models never mix.
- **FR-16** "Test connection" in settings for both providers.

### Indexing
- **FR-17** Background, incremental (content-hash) indexing with visible progress.
- **FR-18** External edits (Obsidian, git) are picked up by a file watcher.
- **FR-19** One-click full rebuild.

## 6. Non-functional requirements

| ID | Requirement |
|----|-------------|
| NFR-1 | **Privacy** — backend binds to 127.0.0.1 only, requires a per-launch token. |
| NFR-2 | **Secrets** — API keys stored in the OS keychain (Windows Credential Manager, macOS Keychain, Secret Service); never returned to the UI. |
| NFR-3 | **Data safety** — writes are atomic; the index is derived and rebuildable; deletes go to the OS trash/`.trash`, not `unlink`. |
| NFR-4 | **Responsiveness** — no request blocks on indexing; parsing runs off the event loop. |
| NFR-5 | **Resilience** — if the backend crashes, the shell restarts it and the UI reconnects. |
| NFR-6 | **Observability** — rotating log files for shell and backend; Help → Open logs. |
| NFR-7 | **Distribution** — single installer per OS; end users do not need Python or Node. |
| NFR-8 | **Quality gates** — lint, type check, tests with ≥80% backend line coverage, dependency audit, all green in CI on Windows, macOS and Linux. |
| NFR-9 | **Upgrades** — index schema is versioned and migrated; config is migrated forward. |

## 7. Acceptance criteria for v1.0

1. All FR and NFR items above implemented, or listed under Known Limits with a reason.
2. `npm test` and `pytest` pass locally; CI passes on all three OSes.
3. End-to-end test launches the real Electron app, opens a vault, edits and saves a note, searches, and asks a question.
4. Installer built from a clean checkout by CI on a version tag.

## 8. Known limits (v1.0)

| Limit | Why | Revisit |
|---|---|---|
| Only `.md`/`.markdown`/`.mdx` files are indexed; PDFs and other attachments are not | Non-goal for v1.0 (§3); text extraction is a separate project | v1.x, on demand |
| Notes over 2 MB are skipped by the indexer | Almost always data dumps; embedding them costs minutes for no search value | Configurable if users ask |
| No reranker after retrieval | A cross-encoder roughly triples answer latency on CPU; RRF fusion is good enough for v1.0 | Add as a LangGraph node between retrieve and generate |
| Vector search is brute force in memory | Milliseconds at 20k chunks (ADR 0002); a vector extension adds a native dependency on three OSes | Swap behind `VectorIndex` past ~200k chunks |
| Python 3.11+ to run from source | Pillow 13 (CVE fixes) dropped 3.10. Installers bundle 3.12, so users are unaffected. | n/a |
| Unsigned builds unless signing secrets are configured | Certificates belong to the publisher, not the repository | Configure before the first public release (RELEASING.md) |

