# ADR 0005 — API keys in the OS keychain

**Status:** accepted (supersedes plaintext keys in config.json from v0.1)

## Decision
Use the `keyring` library (Windows Credential Manager, macOS Keychain, Linux
Secret Service). The `api_key` field is removed from `config.json` on save.
If no keychain backend is available (headless Linux), fall back to a `0600`
file, log a warning, and report the store in use in Diagnostics. On first run of v1.0, any plaintext key from v0.1 is moved into the
keychain and removed from the config file.

## Consequences
- Keys are not readable by anything that can read the config file.
- The UI never receives a key, only a mask showing whether one is set.
- Implemented in `backend/secrets_store.py`; migration in
  `config._migrate_raw`; verified by `tests/test_secrets.py`.
