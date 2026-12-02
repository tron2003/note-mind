# Contributing

Thanks for helping. This file covers the workflow; [README.md](README.md#develop)
covers setup, and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) covers how the
pieces fit.

## Workflow

1. **Open or find an issue first** for anything larger than a small fix, so
   the approach can be agreed before code is written.
2. **Branch from `main`**: `feat/<topic>`, `fix/<topic>`, `docs/<topic>`.
3. **Commit in [Conventional Commits](https://www.conventionalcommits.org/)
   style** (`feat:`, `fix:`, `docs:`, `test:`, `build:`, `ci:`, `chore:`,
   `refactor:`). The body says *why*; the diff already says what.
4. **Run `npm run check` before pushing.** It is the same set of gates CI
   enforces.
5. **Open a pull request** using the template. Every item on its checklist
   is something a reviewer will look for.
6. **Squash-merge** once CI is green and a maintainer has approved.

## Quality gates

A pull request cannot merge unless all of these pass in CI on Windows, macOS
and Linux:

| Gate | Tool | Threshold |
|---|---|---|
| Python lint and format | ruff | zero findings |
| Python types | mypy | zero errors |
| Security lint | bandit, CodeQL | zero findings |
| JavaScript lint | ESLint | zero findings |
| Backend tests | pytest | all pass, **≥ 80 % line coverage** (currently ~90 %) |
| Renderer and supervisor tests | node:test | all pass |
| End-to-end | Playwright + Electron | all pass, from source **and** from the packaged app |
| Dependencies | npm audit, pip-audit | no known vulnerabilities |
| Versions | `scripts/check-version.js` | all version strings agree |

The coverage floor only goes up. Raise `fail_under` in `pyproject.toml` when
the suite comfortably exceeds it.

### Branch protection (repository settings)

Settings → Branches → add a rule for `main`:

- Require a pull request before merging, with 1 approval
- Require status checks to pass: every job in **CI** and **CodeQL**
- Require branches to be up to date before merging
- Require linear history
- Do not allow bypassing the above settings

## Writing tests

- **Bug fixes come with a test that failed before the fix.**
- Backend tests use real files, real SQLite and the real HTTP app. Only model
  providers are faked (`tests/conftest.py`). Prefer that over mocks.
- Every test runs with an isolated app-data folder and an in-memory key
  store; never touch the real keychain or home directory.
- UI behaviour belongs in `tests/e2e/app.spec.js`, pure renderer logic in
  `tests/js/`.

## Changes that need extra care

| If you change… | Also |
|---|---|
| the index schema | Append a migration to `backend/migrations.py`. Never edit a shipped one. |
| the shape of `config.json` | Bump `CONFIG_VERSION` in `backend/config.py` and add a migration step. |
| Python dependencies | Edit `backend/requirements.txt`, run `npm run lock:py`, commit both. |
| an upper-bound override | Add it to `backend/overrides.txt` **and** justify it in SECURITY.md. |
| an HTTP route | Keep the error contract (`code`, `message`, `detail`); add it to ARCHITECTURE.md. |
| anything security-relevant | Update docs/THREAT_MODEL.md in the same PR. |
| a significant design choice | Add an ADR in `docs/adr/`. |
| user-visible behaviour | Add a line under `[Unreleased]` in CHANGELOG.md, and update docs/USER_GUIDE.md. |

## Code style

- Python: ruff decides formatting. Type everything public. Errors the user can
  cause are typed `NoteMindError` subclasses with a message written for a
  person.
- JavaScript: no framework and no Node in the renderer. DOM text goes through
  `textContent`; HTML only through the sanitiser in `editor.src.js`.
- Comments explain *why*. Code that needs a comment to explain *what* should
  be simpler code.
