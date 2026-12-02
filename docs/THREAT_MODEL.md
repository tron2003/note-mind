# Threat model

Scope: a single-user desktop app on a machine the user controls. Each
mitigation below names the code that implements it and the test that
verifies it. A claim with no test is a claim nobody is checking.

## Assets

1. **Note contents**: private, possibly sensitive.
2. **API keys** for paid model providers.
3. **Vault integrity**: no corruption, no unwanted writes, no silent loss.
4. **The vault's location and shape**: folder path and note titles reveal a
   lot about a person.

## Trust boundaries

```
 web pages ─╳─┐                       ┌─ remote model provider (HTTPS, opt-in)
              ▼                       │
 renderer ──IPC──► main ──spawn──► sidecar ──► filesystem (vault, app data)
 (sandboxed)  preload       loopback HTTP + token
              (fixed API)
```

Untrusted inputs: **note contents** (synced from anywhere), **responses from
model providers**, and **anything else on the network or the machine** that
can reach the loopback port.

## Threats and mitigations

| # | Threat | Mitigation | Implemented in | Verified by |
|---|---|---|---|---|
| T1 | A web page or local process reads notes through the sidecar | Binds 127.0.0.1; 192-bit per-launch token on every route except `/health` and `/version`; `/health` reveals no vault details without the token; CORS grants only the app's own `null` origin | `main.py` `auth_and_errors`, `health`, CORS config; `electron/main.js` token | `test_api.py::TestAuth`, `TestLocalOnlyHardening` |
| T2 | DNS rebinding: a page points its hostname at 127.0.0.1 to become same-origin | Requests whose `Host` is not loopback get 421 | `main.py` `_LOOPBACK_HOSTS` | `TestLocalOnlyHardening::test_foreign_host_header_is_refused` |
| T3 | Path traversal (`../`, absolute paths) reads or writes outside the vault | Every path resolved, symlinks included, then checked with `relative_to(root)`; renames and moves too | `vault.Vault.abs_path` | `test_vault.py::TestPathSafety`, `test_fileops.py::test_cannot_escape_vault`, `test_api_fileops.py::test_rename_escaping_vault_is_refused` |
| T4 | A malicious note runs script in the renderer (XSS via preview, snippets or answers) | Preview through DOMPurify with forms, iframes, style and non-checkbox inputs forbidden; snippets and answers set via `textContent` or escaped; CSP `script-src 'self'` with no inline script, `object-src 'none'`, `base-uri 'none'` | `editor.src.js` `renderMarkdown`; `app.js` `renderAnswer`; `index.html` CSP | `tests/js/renderer.test.js` (preview sanitiser) |
| T5 | XSS escalates to code execution | `contextIsolation`, `nodeIntegration: false`, `sandbox: true`; preload exposes a fixed list of calls, none taking a path or command from the page; navigation and new windows blocked; external links open in the system browser | `electron/main.js`, `electron/preload.js` | Code review; e2e runs with these settings |
| T6 | A note leaks that it was opened (tracking pixel, remote resource) | Remote images are dropped from the preview; only `data:` images and vault files via `/asset` load | `editor.src.js` `renderMarkdown` | `renderer.test.js::drops remote images` |
| T7 | `/asset` used to read arbitrary files | Image extensions only; vault-confined path resolution; 25 MB cap; `nosniff` and a restrictive CSP on the response; it is the only route accepting the token as a query parameter | `main.py` `asset` | `test_api_fileops.py::TestAssets` |
| T8 | API keys leak (disk, UI, logs, bug reports) | OS keychain via `keyring`, with a 0600-file fallback reported in Diagnostics; removed from `config.json`; `/config` returns a mask; logs redact bearer tokens and key patterns; v0.1 plaintext keys migrated out | `secrets_store.py`, `config.py`, `logging_setup.redact` | `test_secrets.py`, `test_config.py::TestRedaction`, `test_api.py::TestMeta::test_diagnostics_never_leaks_a_key` |
| T9 | Note contents sent to a third party the user did not intend | Nothing is sent unless the user configures an endpoint; Settings labels each endpoint **Local** or **Remote**, naming the host; local embeddings are the default | `app.js` `describeEndpoints`; `config.py` defaults | e2e *settings say whether data leaves the machine* |
| T10 | Data loss on crash mid-save | Atomic write: temp file in the same folder, then `os.replace` | `vault.write_text` | `test_vault.py::TestWrites` |
| T11 | Silent overwrite of an external edit | Saves carry the loaded content's hash; a mismatch returns 409 with the disk version and the user chooses | `vault.write_text(base_hash)`, `SaveConflict`, `app.js` `resolveConflict` | `test_fileops.py::TestConflictDetection`, e2e *an external edit raises a conflict…* |
| T12 | Accidental or malicious deletion | Deletes go to the OS trash, or `<vault>/.trash/`; never `unlink`; the vault root cannot be deleted | `vault.delete` | `test_fileops.py::TestDeleteAndFolders` |
| T13 | Resource exhaustion through large requests | 10 MB body cap before parsing; 5 MB note; 4,000-character question; `top_k` ≤ 50; indexer skips files over 2 MB | `main.py` limits; `vault.MAX_NOTE_BYTES` | `TestLocalOnlyHardening`, `test_indexer.py::TestSkips` |
| T14 | Two processes corrupt one index | Electron single-instance lock; OS file lock per vault index, released automatically if the process dies | `electron/main.js`; `backend/filelock.py` | `test_api_fileops.py::TestVaultLock` |
| T15 | Compromised or vulnerable dependency | Hash-pinned Python lock; committed `package-lock.json`; pip-audit and npm audit in CI; CodeQL; Dependabot; overrides reviewed and recorded in SECURITY.md | `backend/requirements.lock`, `.github/` | CI `audit` job |
| T16 | A tampered installer or update | Signed builds when certificates are configured; electron-updater verifies the sha512 in `latest*.yml`; releases are drafts until a maintainer publishes them | `electron-builder.config.js`, `release.yml` | Release checklist (TEST_PLAN.md) |

## Residual risks

- **Unsigned builds**: until signing secrets are configured, users cannot
  verify the publisher. Mitigated in part by SHA256SUMS on each release.
- **Model-provider trust**: a configured remote provider sees the excerpts it
  is sent. That is inherent, and T9 makes it visible.
- **Prompt injection from notes**: a note can contain text aimed at the chat
  model. The model's output is only displayed (escaped) and never executed or
  used to take actions, so the impact is limited to a misleading answer. The
  citations let the user check.

## Out of scope

Malware or another user with the same OS account (it can read the vault
directly), a compromised OS keychain, and physical access.
