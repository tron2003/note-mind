# Releasing

Releases are built by CI from a version tag. Nobody builds release installers
on a laptop.

## Versioning

[Semantic Versioning](https://semver.org/):

- **patch** (1.0.1): fixes only, no new settings or behaviour;
- **minor** (1.1.0): new features, backwards-compatible; may add an index
  migration;
- **major** (2.0.0): anything that needs the user to act, or drops a platform.

## Cutting a release

1. **Make sure `main` is green**: CI, CodeQL, and the packaged-app e2e job.
2. **Bump the version in four places** (CI refuses the tag if they differ):
   - `package.json` → `"version"`
   - `backend/version.py` → `__version__`
   - `pyproject.toml` → `version`
   - `CHANGELOG.md` → rename `[Unreleased]` to `[x.y.z] - YYYY-MM-DD`, add a
     fresh empty `[Unreleased]` above it, and update the compare links.

   `npm run version:check` confirms they agree.
3. **Commit and tag:**
   ```bash
   git commit -am "chore(release): vX.Y.Z"
   git tag -a vX.Y.Z -m "NoteMind X.Y.Z"
   git push origin main vX.Y.Z
   ```
4. **The Release workflow** verifies the tag, reruns the tests, builds
   Windows, macOS (arm64 + x64) and Linux installers, and uploads them to a
   **draft** GitHub Release with `SHA256SUMS-*.txt` and the CHANGELOG section
   as notes.
5. **Smoke-test the draft** using the manual checklist in
   [docs/TEST_PLAN.md](docs/TEST_PLAN.md#release-checklist), on at least
   Windows plus one other OS.
6. **Publish the draft.** Auto-update only sees published releases, so this
   is the moment users start receiving it.

## If something is wrong after publishing

- **Before many users have updated:** edit the release back to *draft*.
  Auto-update stops offering it immediately.
- **Then ship a fix forward** as the next patch version. Never re-use or move
  a published tag; clients cache by version.
- If a release corrupts the **index**, users can always use **Reindex**: the
  index is derived data. If it could corrupt **notes**, unpublish first,
  investigate second.

## Code signing (one-time setup)

Unsigned builds work but warn users. To sign, add repository secrets
(Settings → Secrets and variables → Actions):

| Secret | What |
|---|---|
| `WIN_CSC_LINK` | base64 of your Windows code-signing `.pfx` (`base64 -w0 cert.pfx`) |
| `WIN_CSC_KEY_PASSWORD` | its password |
| `MAC_CSC_LINK` | base64 of a *Developer ID Application* `.p12` |
| `MAC_CSC_KEY_PASSWORD` | its password |
| `APPLE_ID` | Apple ID email used for notarisation |
| `APPLE_APP_SPECIFIC_PASSWORD` | an app-specific password for that ID |
| `APPLE_TEAM_ID` | your 10-character team ID |

With the macOS secrets present the build is signed with the hardened runtime
and notarised automatically. The frozen Python backend is signed along with
the app. Its entitlements are in `build-resources/entitlements.mac.plist`.

## Building locally (testing only)

```bash
npm run dist       # freeze backend (self-tested), then installers for this OS
npm run dist:dir   # unpacked app only, faster
NOTEMIND_E2E_EXECUTABLE=release/linux-unpacked/notemind npx playwright test
```

The last line runs the end-to-end suite against the packaged app. On Windows
the path is `release/win-unpacked/NoteMind.exe`; on macOS
`release/mac-arm64/NoteMind.app/Contents/MacOS/NoteMind`.
