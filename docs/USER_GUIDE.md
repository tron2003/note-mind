# NoteMind user guide

## Contents

- [First run](#first-run)
- [Writing and organising notes](#writing-and-organising-notes)
- [Search, related notes and links](#search-related-notes-and-links)
- [Asking questions](#asking-questions)
- [Connect a model](#connect-a-model)
- [Privacy: what goes where](#privacy-what-goes-where)
- [Keyboard shortcuts](#keyboard-shortcuts)
- [Large vaults](#large-vaults)
- [Troubleshooting](#troubleshooting)
- [Where NoteMind keeps things](#where-notemind-keeps-things)

## First run

1. Click **Open a vault folder** and pick the folder that holds your notes.
   Any folder of `.md` files works, including an Obsidian vault, and an empty
   folder is fine too.
2. Indexing starts in the background. The pill in the top bar shows progress,
   e.g. `embedding 1200/4800`. You can write and browse while it runs.
3. Search and related notes start working as soon as indexing finishes.
   Asking questions needs a chat model; see [Connect a model](#connect-a-model).

NoteMind remembers the vault and the note you had open.

## Writing and organising notes

- **Create** a note with **+** above the tree or Ctrl/Cmd+N. A name like
  `projects/atlas` creates the folder too.
- **Link** with `[[`: type `[[` and pick a note from the list.
  Ctrl/Cmd-click a link to follow it. Linking to a note that doesn't exist
  offers to create it.
- **Preview** with Ctrl/Cmd+E. Wikilinks are clickable, task lists render,
  and images in your vault display, including `![[diagram.png]]` embeds.
  Remote images (`https://…`) are deliberately not loaded; see
  [Privacy](#privacy-what-goes-where).
- **Saving** is automatic, about a second after you stop typing. Ctrl/Cmd+S
  saves immediately. Closing the window saves first.
- **Rename, move or delete** by right-clicking a note or folder, or by
  dragging it onto a folder. Renaming a note asks whether to update the links
  that point to it. **Deleted notes go to your system trash**, or to a
  `.trash` folder inside the vault when there is no system trash, so they can
  be restored.

### When a note changes outside NoteMind

If Obsidian, git, or a sync client changes a note you have open:

- with no unsaved edits, NoteMind reloads it;
- with unsaved edits, saving shows both versions side by side and lets you
  **use the disk version**, **overwrite with yours**, or **save yours as a
  copy**. Nothing is overwritten until you choose.

## Search, related notes and links

- **Search** (Ctrl/Cmd+Shift+F) combines keyword and meaning-based matching.
  Put a phrase in quotes for exact matching. Clicking a result opens the note
  at that spot.
- **Quick switcher** (Ctrl/Cmd+P) jumps to a note by name; typing a few
  letters in order is enough (`srdgh` finds *Sourdough*). Shift+Enter creates
  a note with that name.
- **Related** (side panel) lists notes about similar things even when they
  share no words. **Insert link** adds `[[that note]]` at your cursor. Nothing
  is ever written to your notes without that click.
- **Unlinked mentions** finds other notes' titles written in this note as
  plain text, places you probably meant to link.
- **Links** shows backlinks (notes that link here) and outgoing links.
- **Graph** (Ctrl/Cmd+G) draws notes and their links: *Local* shows the open
  note's neighbourhood, *Whole vault* everything. Click a dot to open it.

## Asking questions

Open the **Ask** tab (Ctrl/Cmd+Shift+A) and ask in plain language. NoteMind
finds the most relevant passages in your notes, gives them to the chat model,
and streams back an answer with numbered citations. Click a `[2]` or a source
underneath to open that note at the cited line.

The model is told to answer only from your notes and to say when they don't
cover the question. Check the citations for anything that matters.

## Connect a model

**Settings → Chat model.** NoteMind speaks the OpenAI-compatible API, which
almost every provider and local server offers:

| Provider | Base URL | API key |
|---|---|---|
| OpenRouter | `https://openrouter.ai/api/v1` | required |
| OpenAI | `https://api.openai.com/v1` | required |
| vLLM on this machine | `http://localhost:8000/v1` | usually none |
| vLLM on your server | `http://<server>:8000/v1` | whatever you set |
| LM Studio | `http://localhost:1234/v1` | none |
| Ollama | `http://localhost:11434/v1` | none |

Enter the model name exactly as your provider lists it, then click **Test
connection**.

**Settings → Embeddings** controls how notes are turned into vectors for
search:

- **Local (default)** runs a small model on your computer. It costs nothing,
  works offline after a one-time ~70 MB download, and sends nothing anywhere.
  This is the right choice for nearly everyone.
- **OpenAI-compatible endpoint** sends note text to an `/embeddings` API
  (e.g. a vLLM server running an embedding model). OpenRouter does not offer
  embeddings.

Changing the embedding model re-embeds the whole vault automatically.

API keys are stored in your operating system's keychain (Windows Credential
Manager, macOS Keychain, or the Linux Secret Service), not in a settings file.

## Privacy: what goes where

| Data | Where it goes |
|---|---|
| Your notes | Stay in your vault folder. NoteMind never moves or uploads them. |
| Search index | `<app data>/NoteMind/indexes/`, on this computer. |
| Note excerpts for a question | To your chat endpoint, **only when you ask a question**. |
| Full note text for embeddings | Nowhere with local embeddings; to your embeddings endpoint otherwise. |
| API keys | Your OS keychain. |
| Telemetry | None. NoteMind does not phone home, except to check GitHub for updates. |

Settings marks each endpoint **Local** or **Remote** so you can see which
case you are in.

## Keyboard shortcuts

| Action | Windows / Linux | macOS |
|---|---|---|
| Quick switcher | Ctrl+P | Cmd+P |
| New note / folder | Ctrl+N / Ctrl+Shift+N | Cmd+N / Cmd+Shift+N |
| Save now | Ctrl+S | Cmd+S |
| Toggle preview | Ctrl+E | Cmd+E |
| Rename note | F2 | F2 |
| Search notes | Ctrl+Shift+F | Cmd+Shift+F |
| Ask a question | Ctrl+Shift+A | Cmd+Shift+A |
| Graph | Ctrl+G | Cmd+G |
| Find in note | Ctrl+F | Cmd+F |
| Follow a link | Ctrl+click | Cmd+click |
| Settings | Ctrl+, | Cmd+, |

## Large vaults

NoteMind is built for vaults with thousands of notes.

- The **first** index takes the longest: roughly a few minutes per thousand
  notes with local embeddings on a typical laptop. You can keep working.
- After that, only changed notes are re-indexed, so restarting is fast.
- Files over 2 MB, and files that aren't text, are skipped and listed in
  Diagnostics. They are almost always data dumps rather than notes.
- Folders starting with `.` (such as `.obsidian`, `.git` and `.trash`) are
  ignored.

## Troubleshooting

**Help → Copy Diagnostics** copies a report with versions, settings (keys
removed), index status and recent logs. Attach it to any bug report.

| Symptom | Try |
|---|---|
| "Cannot reach …" when asking | Is the local server running? Does the base URL end in `/v1`? Use **Test connection**. |
| 401 from the provider | The API key was rejected; re-enter it in Settings. |
| 404 from the provider | The model name is wrong for that provider, or the URL lacks `/v1`. |
| Related notes is empty | Embeddings may still be running (see the pill). Lower the related-note threshold in Settings for small vaults. |
| Search results look stale | **Reindex** rebuilds everything from your files. Your notes are not modified. |
| "This vault is already open" | Another NoteMind window has it. Close that one first. |
| Keys not saved (Linux) | Install `gnome-keyring` (or another Secret Service). Without one, NoteMind stores keys in an owner-only file and Diagnostics says so. |
| Windows SmartScreen / macOS Gatekeeper warning | The build is unsigned. See RELEASING.md for signed builds. |

## Where NoteMind keeps things

`<app data>` is `%APPDATA%` on Windows, `~/Library/Application Support` on
macOS, and `~/.config` on Linux.

| What | Where |
|---|---|
| Settings (no keys) | `<app data>/NoteMind/config.json` |
| Search index (one per vault) | `<app data>/NoteMind/indexes/` (safe to delete) |
| Logs | `<app data>/NoteMind/logs/` (Help → Open Log Folder) |
| Local embedding model | the fastembed cache in your user cache folder |

**Uninstalling** removes the app but keeps settings and indexes, so a
reinstall doesn't re-index your vault. Delete `<app data>/NoteMind` to remove
them too. Your notes are never touched.
