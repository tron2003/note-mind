# Test plan

## Strategy

NoteMind's risks are concentrated in three places, and the test levels follow
them:

1. **Losing or corrupting the user's notes.** Saves, renames, deletes and
   conflicts get the densest coverage at every level.
2. **Wrong or unsupported answers.** Retrieval and citation plumbing are
   tested with deterministic fake models, so failures are reproducible.
3. **It works from source but not as shipped.** The frozen backend
   self-tests, and the whole e2e suite also runs against the packaged app.

Test doubles are used at exactly one boundary: **model endpoints**. Files,
SQLite, the chunker, the retriever, the HTTP server, Electron and the Python
sidecar are always real.

## Levels

| Level | Location | Runs | Count | What it proves |
|---|---|---|---|---|
| Backend unit + integration | `tests/test_*.py` | `npm run test:py` | 302 | Vault I/O, chunking, indexing, search, RAG graph, config and secrets migration, every HTTP route and its error contract, security hardening |
| Renderer unit | `tests/js/renderer.test.js` | `npm run test:js` | 23 | Preview sanitiser (XSS, tracking pixels, inputs), wikilink rendering, quick-switcher ranking, tree building, graph neighbourhoods |
| Supervisor | `tests/js/sidecar.test.js` | `npm run test:js` | 5 | Backend restarts after a crash, never after a deliberate stop, gives up after the cap (real child processes) |
| End-to-end | `tests/e2e/app.spec.js` | `npm run test:e2e` | 14 | The real app: open vault, edit and save, undo isolation, search, ask with citations, preview, switcher, graph, rename with link rewrite, conflict dialog, flush on close, privacy indicator |
| Packaged e2e | same suite, `NOTEMIND_E2E_EXECUTABLE` | CI `package` job | 14 | Same scenarios against the unpacked installer contents with the frozen sidecar |
| Build self-test | `notemind-backend --self-test` | `npm run build:backend` | 8 checks | Every runtime import and SQLite FTS5 present in the frozen binary |
| Static | ruff, mypy, ESLint, bandit, CodeQL | CI `quality`, CodeQL | n/a | Style, types, common security mistakes |
| Supply chain | pip-audit, npm audit | CI `audit` | n/a | No known-vulnerable dependency ships |

Backend line coverage is about 89 %, gated at 80 % (`pyproject.toml`).

## Fakes

- `tests/conftest.py`: `FakeEmbeddings` (hashed bag of words: notes sharing
  vocabulary are similar, deterministically), `FakeChat` (streams a fixed
  cited answer and records the prompt), `ExplodingChat` (fails mid-stream).
- `tests/e2e/fake-openai.js`: a real HTTP server implementing
  `/v1/chat/completions` (streamed and not) and `/v1/embeddings`, so the e2e
  suite exercises the production HTTP client.

## Environments

CI runs the backend, renderer and e2e suites on **Windows, macOS and Linux**
(Python 3.12), plus the backend suite on 3.11 and 3.13. The packaged e2e run
covers all three operating systems.

## Release checklist

Run by hand on the draft release's installers before publishing, on Windows
plus at least one other OS. Each item covers something automation cannot see:
real installers, OS integration, or real models.

**Install and first run**
- [ ] Installer runs. Note the SmartScreen/Gatekeeper prompt if the build is unsigned.
- [ ] App launches with no Python installed on the machine.
- [ ] Welcome screen appears; choosing a vault starts indexing.

**Real vault** (use a copy of a real 1,000+ note vault)
- [ ] First index finishes and the UI stays responsive throughout.
- [ ] Restart: re-index is near-instant (nothing changed).
- [ ] Edit a note in Obsidian while it is open in NoteMind: it reloads (no
      local edits) or shows the conflict dialog (with local edits).
- [ ] Delete a note: it appears in the OS trash.

**Real models**
- [ ] Local embeddings: model downloads once; Test connection reports dimensions.
- [ ] OpenRouter chat: Test connection succeeds; an answer streams with
      working citations.
- [ ] A local server (vLLM, LM Studio or Ollama): Test connection succeeds.
- [ ] A wrong API key gives a readable 401 message, not a stack trace.

**OS integration**
- [ ] API key survives a restart and appears in the OS keychain (Credential
      Manager, Keychain Access, or Seahorse), and **not** in `config.json`.
- [ ] Help → Open Log Folder opens the logs; Copy Diagnostics contains no key.
- [ ] Quitting leaves no `notemind-backend` process running.

**Upgrade path**
- [ ] Install the previous release, configure a key, then install this one
      over it: settings, key and index survive.
- [ ] With the previous release installed, publish this one: the update banner
      appears and **Restart now** installs it.
