# ADR 0007: Optimistic concurrency for saves, keyed by content hash

**Status:** accepted (v1.0)

## Context
Users keep their vault open in other tools (Obsidian, an editor, git, a sync
client) at the same time. In 0.1, saving always wrote, so an edit made
elsewhere while a note was open in NoteMind was silently destroyed by the next
autosave (FR-6).

## Decision
`GET /note` returns a hash of the bytes on disk. `PUT /note` sends it back as
`base_hash`. The backend re-hashes the file and, on mismatch, refuses with
`409 save_conflict`, including the disk content and its hash. The renderer
shows both versions and offers: use the disk version, overwrite (resend with
the disk hash), or save mine as a copy. A note with no local edits reloads
silently when the window regains focus or after an indexing run.

## Consequences
- No external edit is ever overwritten without an explicit choice.
- Hashing content rather than comparing mtimes is robust to sync tools and
  archive extraction, which preserve mtimes, and to clock skew.
- Cost: one extra file read per save (notes are small, capped at 5 MB).
- No automatic three-way merge. Merging prose is error-prone; showing both
  versions keeps the user in control.

## Alternatives considered
- **mtime comparison**: cheaper, but wrong whenever mtimes are preserved.
- **File locking**: other editors do not honour it, and it blocks them.
- **Automatic merge**: surprising results in prose; may revisit with a diff view.
