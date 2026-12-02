# Security policy

## Reporting a vulnerability

Please **do not open a public issue.** Report privately through
**Security → Report a vulnerability** on the GitHub repository, or email
kanishm245@gmail.com with "NoteMind security" in the subject.

Include what you found, how to reproduce it, and the impact you expect.
You will get an acknowledgement within 3 working days and a status update at
least weekly until it is resolved. Fixes are released as a patch version and
credited in the changelog unless you prefer otherwise.

## Supported versions

| Version | Supported |
|---|---|
| 1.x (latest minor) | ✅ security fixes |
| < 1.0 | ❌ please upgrade; 0.1 stored API keys in plaintext |

## How NoteMind protects you

The full analysis is in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md). In short:

- **Local only.** The backend listens on `127.0.0.1`, requires a random token
  generated at each launch, rejects any non-loopback `Host` header (DNS
  rebinding), and grants CORS only to the app's own window.
- **Keys in the OS keychain**, never in a settings file, never sent to the UI,
  and redacted from logs.
- **Untrusted notes can't run code.** The preview is sanitised with DOMPurify,
  the renderer runs sandboxed with no Node access under a strict
  Content-Security-Policy, and remote images are blocked.
- **No silent data loss.** Atomic writes, conflict detection on external
  edits, and deletes go to the trash.
- **Supply chain.** Hash-pinned Python lock, committed npm lockfile,
  pip-audit and npm audit in CI, CodeQL, and weekly Dependabot updates.

## Reviewed dependency overrides

Occasionally a dependency declares an upper bound that pins a vulnerable
release. When the dependency demonstrably does not use the affected code, we
override the bound rather than ship the vulnerability. Every override lives in
`backend/overrides.txt` and is recorded here.

| Package | Declared by | Bound | Override | Why it is safe | Review by |
|---|---|---|---|---|---|
| pillow | fastembed 0.9 | `<13` | `>=13.0.0` | fastembed imports Pillow only for its image-embedding path. NoteMind uses text embeddings only, and the frozen backend's `--self-test` plus the embedding tests exercise that path. Pillow 12.x has open CVEs fixed in 13.0.0. | Remove when fastembed lifts the cap. |

## Known limitations

- On Linux without a Secret Service (GNOME Keyring, KWallet), keys fall back
  to an owner-only (`0600`) file. Diagnostics shows which store is in use.
- Unsigned builds (no code-signing secrets configured) trigger SmartScreen on
  Windows and Gatekeeper on macOS. Official releases should be signed; see
  RELEASING.md.
- Anything that runs as your user can read your notes directly from disk.
  That is outside NoteMind's control and out of scope.
