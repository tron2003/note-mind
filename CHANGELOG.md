# Changelog

All notable changes to NoteMind are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/). The top entry's version must match
`package.json`; CI enforces it.

## [Unreleased]

## [1.0.0] - 2026-10-24

First production release.

### Added
- Hierarchical file tree with collapsible folders, drag-to-move, and a
  context menu for rename, move, new note/folder and move-to-trash.
- Renaming a note offers to rewrite every `[[link]]` to it across the vault,
  keeping aliases and heading anchors and skipping code blocks.
- Save-conflict detection: if a note changes on disk (Obsidian, git, sync)
  after you open it, saving shows both versions and lets you keep the disk
  version, overwrite, or save yours as a copy. Clean notes reload silently.
- Rendered preview (Ctrl/Cmd+E) with clickable wikilinks, task lists and
  vault images, including Obsidian `![[image.png]]` embeds.
- Quick switcher (Ctrl/Cmd+P) with fuzzy matching and recent notes;
  Shift+Enter creates a note.
- Graph view (Ctrl/Cmd+G), local or whole-vault.
- "Test connection" buttons for the chat and embedding providers.
- Auto-update from GitHub Releases, with a restart prompt once downloaded.
- Installers for Windows (NSIS), macOS (dmg, arm64 and x64) and Linux
  (AppImage, deb). Python is bundled; users install nothing else.
- Welcome screen on first run, and the last open note reopens on launch.
- `notemind-backend --self-test` for checking a build or an install.

### Changed
- API keys are stored in the OS keychain (Windows Credential Manager, macOS
  Keychain, Secret Service). Keys saved by 0.1.x in `config.json` are moved
  to the keychain automatically on first launch.
- Deleting a note sends it to the system trash (or the vault's `.trash`
  folder when there is none) instead of removing it.
- Indexing runs its parsing in a worker thread, so the app stays responsive
  during the first index of a large vault.
- The renderer runs with Chromium's sandbox enabled.

### Fixed
- Rebuild index did nothing: the background worker never restarted its scan.
- Opening a note marked it as modified and autosave rewrote it unchanged.
- Undo could restore text from the previously open note.
- Closing the window within a second of typing lost the last edit.
- The sources list under an answer could disappear when streaming finished.
- All four side panels rendered at once instead of one tab at a time.
- Quitting could restart the backend and leave it running in the background.
- Two NoteMind processes could index the same vault at once.
- Moving or deleting a folder from outside the app left stale notes in the index.

### Security
- Preview HTML is sanitised: scripts, event handlers, `javascript:` links,
  iframes and form controls are removed, and remote images are blocked so a
  note cannot load a tracking pixel.
- Tighter Content-Security-Policy; image requests to the backend use a
  dedicated, read-only, image-only route.
- Pillow raised to 13.0.0 in the bundled backend to resolve open CVEs (see
  SECURITY.md for the dependency override).

## [0.1.0] - 2026-10-23

Prototype: markdown editor, background indexing, hybrid search, related
notes and question answering with citations.

[Unreleased]: https://github.com/tron2003/notemind/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/tron2003/notemind/compare/v0.1.0...v1.0.0
[0.1.0]: https://github.com/tron2003/notemind/releases/tag/v0.1.0
