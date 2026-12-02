'use strict';

/**
 * Renderer. Talks to the Python sidecar over 127.0.0.1 and owns all UI state.
 * No Node here — everything privileged comes through the preload bridge.
 */

const $ = (sel) => document.querySelector(sel);
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const escapeHtml = (s) => s.replace(/[&<>"']/g, (c) => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const state = {
  base: '', token: '', version: '',
  vault: null, files: [], folders: [], filter: '',
  path: null, noteId: null, hash: null,
  dirty: false, saving: false, conflict: false,
  editor: null, asking: false, backendDown: false,
  preview: false,
  recent: loadRecent(),
  lastSources: [],
};

function loadRecent() {
  try { return JSON.parse(localStorage.getItem('notemind.recent') || '[]').slice(0, 20); }
  catch (_) { return []; }
}

function pushRecent(path) {
  state.recent = [path, ...state.recent.filter((p) => p !== path)].slice(0, 20);
  try { localStorage.setItem('notemind.recent', JSON.stringify(state.recent)); } catch (_) { /* ignore */ }
}

function renameInRecent(from, to) {
  state.recent = state.recent.map((p) => (
    p === from ? to : (p.startsWith(`${from}/`) ? to + p.slice(from.length) : p)));
}

/* ---- api --------------------------------------------------------------- */
class ApiError extends Error {
  constructor(message, code, detail, status) {
    super(message);
    this.name = 'ApiError';
    this.code = code || 'unknown';
    this.detail = detail || {};
    this.status = status;
  }
}

async function api(path, { method = 'GET', body, raw = false } = {}) {
  let res;
  try {
    res = await fetch(state.base + path, {
      method,
      headers: {
        'Content-Type': 'application/json',
        'X-NoteMind-Token': state.token,
      },
      body: body == null ? undefined : JSON.stringify(body),
    });
  } catch (cause) {
    throw new ApiError(
      'Lost contact with the backend.', 'offline', { cause: String(cause) }, 0);
  }
  if (raw) return res;

  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (_) { data = null; }
  if (!res.ok) {
    throw new ApiError(
      (data && (data.message || data.detail)) || `HTTP ${res.status}`,
      data && data.code, data && data.detail, res.status);
  }
  return data;
}

/** One place that decides how a failure is shown. */
function reportError(error, context) {
  const message = error instanceof ApiError
    ? error.message : String((error && error.message) || error);
  const prefix = context ? `${context}: ` : '';
  if (error instanceof ApiError && error.code === 'offline') {
    UI.toast(`${prefix}${message}`, 'error');
  } else if (error instanceof ApiError && error.status && error.status < 500) {
    UI.toast(`${prefix}${message}`, 'warn');
  } else {
    UI.toast(`${prefix}${message}`, 'error');
  }
  console.error(context || 'error', error);
}

/* ---- boot -------------------------------------------------------------- */
async function boot() {
  const info = await window.notemind.backendInfo();
  state.base = `http://127.0.0.1:${info.port}`;
  state.token = info.token;
  state.version = info.version;
  document.title = `NoteMind ${info.version}`;

  for (let i = 0; i < 100; i++) {
    try {
      const h = await api('/health');
      state.vault = h.vault || null;
      break;
    } catch (e) {
      if (i === 99) {
        $('#boot-msg').textContent = 'The backend is not responding.';
        $('#boot-err').hidden = false;
        $('#boot-err').textContent = String(e.message || e);
        return;
      }
      await new Promise((r) => setTimeout(r, 300));
    }
  }

  $('#boot').hidden = true;
  $('#app').hidden = false;
  wireUi();
  wireUpdates();
  mountEditor();
  state.editor.setEditable(false);
  if (state.vault) await afterVaultOpen();
  else {
    $('#vault-name').textContent = 'Choose a vault…';
    $('#welcome').hidden = false;
  }
  setInterval(pollStatus, 1500);
  pollStatus();
}

/* ---- vault + tree ------------------------------------------------------ */
async function pickVault() {
  const dir = await window.notemind.pickVault();
  if (!dir) return;
  $('#index-pill').textContent = 'opening…';
  try {
    const res = await api('/vault/open', { method: 'POST', body: { path: dir } });
    state.vault = res.vault;
    await afterVaultOpen();
    UI.toast(`Opened ${res.vault} — indexing started.`, 'success');
  } catch (e) {
    reportError(e, 'Could not open that folder');
  }
}

async function afterVaultOpen() {
  $('#vault-name').textContent = state.vault.split(/[\\/]/).pop() || state.vault;
  $('#welcome').hidden = true;
  await loadTree();
  if (!state.path && state.recent.length) {
    const last = state.recent.find((p) => state.files.some((f) => f.path === p));
    if (last) await openNote(last);
  }
}

async function loadTree() {
  try {
    const [{ files }, { folders }] = await Promise.all([
      api('/vault/tree'), api('/vault/folders')]);
    state.files = files;
    state.folders = folders;
    renderTree();
  } catch (_) { /* no vault open yet */ }
}

function renderTree() {
  const shown = Tree.render($('#file-tree'), {
    files: state.files,
    folders: state.folders,
    activePath: state.path,
    filter: state.filter,
    onOpen: (p) => openNote(p),
    onContext: treeContextMenu,
    onMove: (src, folder) => moveItem(src, folder),
  });
  $('#file-count').textContent = state.filter
    ? `${shown} / ${state.files.length} notes` : `${state.files.length} notes`;
}

/* ---- file operations (FR-2, FR-5) ------------------------------------- */
// Characters Windows forbids in file names, plus ASCII control characters.
// eslint-disable-next-line no-control-regex
const ILLEGAL_NAME = /[<>:"\\|?*\u0000-\u001f]/;

function validatePath(text) {
  if (!text) return 'Give it a name.';
  if (ILLEGAL_NAME.test(text)) return 'That name contains characters a file cannot have.';
  if (text.startsWith('/') || text.split('/').includes('..')) return 'Use a path inside the vault.';
  if (text.split('/').some((part) => !part.trim())) return 'Empty folder names are not allowed.';
  return null;
}

const stripMd = (p) => p.replace(/\.(md|markdown|mdx)$/i, '');
const parentOf = (p) => (p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '');
const baseName = (p) => p.split('/').pop();

function treeContextMenu(event, item) {
  const items = [];
  if (item.kind === 'file') {
    items.push(
      { label: 'Open', action: () => openNote(item.path) },
      { label: 'Rename…', action: () => renameItem(item.path, 'file') },
      { label: 'Move to…', action: () => moveDialog(item.path) },
      'separator',
      { label: 'Reveal in file manager',
        action: () => window.notemind.reveal(`${state.vault}/${item.path}`) },
      'separator',
      { label: 'Move to trash', danger: true, action: () => deleteItem(item.path, 'file') },
    );
  } else if (item.kind === 'folder') {
    items.push(
      { label: 'New note here', action: () => newNote(item.path) },
      { label: 'New folder here', action: () => newFolder(item.path) },
      'separator',
      { label: 'Rename…', action: () => renameItem(item.path, 'folder') },
      { label: 'Move to…', action: () => moveDialog(item.path) },
      'separator',
      { label: 'Move to trash', danger: true, action: () => deleteItem(item.path, 'folder') },
    );
  } else {
    items.push(
      { label: 'New note', action: () => newNote('') },
      { label: 'New folder', action: () => newFolder('') },
    );
  }
  UI.contextMenu(event.clientX, event.clientY, items);
}

/** Ask whether to rewrite links, only when something actually links here. */
async function askUpdateLinks(path) {
  let count = 0;
  try {
    const { backlinks } = await api(`/backlinks?path=${encodeURIComponent(path)}`);
    count = backlinks.length;
  } catch (_) { count = 0; }
  if (!count) return true;
  const choice = await UI.choose({
    title: 'Update links?',
    message: `${count} note${count === 1 ? ' links' : 's link'} to this note. `
      + 'Update those links to the new name?',
    buttons: [
      { label: 'Cancel', value: null },
      { label: "Don't update", value: 'no' },
      { label: 'Update links', value: 'yes' },
    ],
  });
  if (choice == null) return null;
  return choice === 'yes';
}

async function performRename(src, dst, kind) {
  if (src === dst) return;
  if (kind === 'file' && state.path === src && state.dirty) await saveNote();
  let updateLinks = true;
  if (kind === 'file' && baseName(stripMd(src)) !== baseName(stripMd(dst))) {
    updateLinks = await askUpdateLinks(src);
    if (updateLinks == null) return;
  }
  try {
    const res = await api('/note/rename', {
      method: 'POST', body: { src, dst, update_links: updateLinks },
    });
    renameInRecent(src, res.path);
    if (state.path === src) state.path = res.path;
    else if (kind === 'folder' && state.path && state.path.startsWith(`${src}/`)) {
      state.path = res.path + state.path.slice(src.length);
    }
    if (state.path) {
      $('#note-path').textContent = state.path;
      Tree.reveal(state.path);
    }
    // The open note may itself have had links rewritten.
    if (state.path && res.links_updated.includes(state.path)) await reloadFromDisk(true);
    await loadTree();
    const n = res.links_updated.length;
    UI.toast(n ? `Renamed. Updated links in ${n} note${n === 1 ? '' : 's'}.` : 'Renamed.',
      'success');
  } catch (e) {
    reportError(e, 'Could not rename');
  }
}

async function renameItem(path, kind) {
  const current = kind === 'file' ? stripMd(path) : path;
  const next = await UI.prompt({
    title: kind === 'file' ? 'Rename note' : 'Rename folder',
    label: 'New name or path',
    value: current,
    confirmLabel: 'Rename',
    validate: validatePath,
  });
  if (!next || next === current) return;
  await performRename(path, kind === 'file' ? `${next}.md` : next, kind);
}

async function moveDialog(path) {
  const folder = await UI.prompt({
    title: `Move "${baseName(path)}"`,
    label: `Destination folder (blank for the vault root). Existing: ${
      state.folders.slice(0, 8).join(', ') || 'none'}${state.folders.length > 8 ? '…' : ''}`,
    value: parentOf(path),
    confirmLabel: 'Move',
    validate: (t) => (t ? validatePath(t) : null),
  });
  if (folder == null) return;
  await moveItem(path, folder);
}

async function moveItem(src, folder) {
  const kind = state.files.some((f) => f.path === src) ? 'file' : 'folder';
  if (kind === 'folder' && (folder === src || folder.startsWith(`${src}/`))) {
    UI.toast('A folder cannot be moved into itself.', 'warn');
    return;
  }
  const dst = folder ? `${folder}/${baseName(src)}` : baseName(src);
  if (dst === src) return;
  // Moving keeps the filename, so wikilinks keep resolving; no link prompt.
  try {
    const res = await api('/note/rename', {
      method: 'POST', body: { src, dst, update_links: false },
    });
    renameInRecent(src, res.path);
    if (state.path === src) state.path = res.path;
    else if (kind === 'folder' && state.path && state.path.startsWith(`${src}/`)) {
      state.path = res.path + state.path.slice(src.length);
    }
    if (state.path) $('#note-path').textContent = state.path;
    if (folder) Tree.reveal(`${res.path}/x`);
    await loadTree();
    UI.toast(`Moved to ${folder || 'the vault root'}.`, 'success');
  } catch (e) {
    reportError(e, 'Could not move');
  }
}

async function deleteItem(path, kind) {
  const inside = kind === 'folder'
    ? state.files.filter((f) => f.path.startsWith(`${path}/`)).length : 0;
  const ok = await UI.confirm({
    title: `Move "${baseName(path)}" to the trash?`,
    message: kind === 'folder'
      ? `The folder and the ${inside} note${inside === 1 ? '' : 's'} in it go to the trash. `
        + 'You can restore them from there.'
      : 'It goes to the trash, so you can restore it from there.',
    confirmLabel: 'Move to trash',
    danger: true,
  });
  if (!ok) return;
  try {
    const res = await api('/note/delete', { method: 'POST', body: { path } });
    const gone = (p) => p === path || p.startsWith(`${path}/`);
    state.recent = state.recent.filter((p) => !gone(p));
    if (state.path && gone(state.path)) closeNote();
    await loadTree();
    UI.toast(res.trash === 'vault'
      ? 'Moved to the vault\'s .trash folder (the system trash was unavailable).'
      : 'Moved to the trash.', 'success');
  } catch (e) {
    reportError(e, 'Could not delete');
  }
}

async function newFolder(parent) {
  const name = await UI.prompt({
    title: 'New folder',
    label: parent ? `Inside ${parent}` : 'In the vault root',
    value: '',
    placeholder: 'Folder name',
    confirmLabel: 'Create',
    validate: validatePath,
  });
  if (!name) return;
  try {
    const { path } = await api('/folder/create', {
      method: 'POST', body: { path: parent ? `${parent}/${name}` : name },
    });
    Tree.reveal(`${path}/x`);
    await loadTree();
  } catch (e) {
    reportError(e, 'Could not create folder');
  }
}

function closeNote() {
  state.path = null;
  state.noteId = null;
  state.hash = null;
  state.dirty = false;
  state.conflict = false;
  state.editor.loadDoc('');
  state.editor.setEditable(false);
  $('#note-path').textContent = 'Select a note';
  $('#save-state').textContent = '';
  renderPreview();
  refreshSidePanels();
}

/* ---- editor ------------------------------------------------------------ */
let saveTimer = null;

function mountEditor() {
  state.editor = NoteMindEditor.createEditor($('#editor'), {
    doc: '',
    onChange: () => {
      if (!state.path) return;
      markDirty();
      clearTimeout(saveTimer);
      // While a conflict is unresolved, autosave would just hit it again.
      if (!state.conflict) saveTimer = setTimeout(saveNote, 1200);
      if (state.preview) schedulePreview();
    },
    onSave: () => saveNote(),
    onOpenLink: (title) => openByTitle(title),
    fetchTitles: async (q) => {
      try {
        const { titles } = await api(`/titles?q=${encodeURIComponent(q)}&limit=30`);
        return titles;
      } catch (_) { return []; }
    },
  });
}

function markDirty() {
  state.dirty = true;
  const s = $('#save-state');
  s.textContent = 'unsaved'; s.className = 'save-state dirty';
}

async function openNote(path, line) {
  if (state.dirty) {
    await saveNote();
    // A conflict on the way out must be resolved, not silently abandoned.
    if (state.dirty) return;
  }
  try {
    const note = await api(`/note?path=${encodeURIComponent(path)}`);
    state.path = path;
    state.noteId = note.note_id;
    state.hash = note.hash;
    state.dirty = false;
    state.conflict = false;
    state.editor.setEditable(true);
    state.editor.loadDoc(note.content);
    $('#note-path').textContent = path;
    $('#save-state').textContent = ''; $('#save-state').className = 'save-state';
    pushRecent(path);
    Tree.reveal(path);
    renderTree();
    renderPreview();
    if (line) state.editor.goToLine(line);
    refreshSidePanels();
  } catch (e) {
    reportError(e, 'Could not open note');
  }
}

/**
 * Pick up an edit made outside the app (Obsidian, git, sync) to the open
 * note. With no unsaved local changes it simply reloads; with unsaved
 * changes it leaves the editor alone and the next save raises the conflict.
 */
async function reloadFromDisk(quiet = false) {
  if (!state.path || state.dirty || state.saving) return;
  try {
    const note = await api(`/note?path=${encodeURIComponent(state.path)}`);
    if (note.hash === state.hash) return;
    state.hash = note.hash;
    state.noteId = note.note_id;
    state.editor.replaceDoc(note.content);
    state.dirty = false;
    $('#save-state').textContent = ''; $('#save-state').className = 'save-state';
    renderPreview();
    if (!quiet) UI.toast('This note changed on disk and was reloaded.', 'info');
  } catch (e) {
    if (e instanceof ApiError && e.code === 'note_not_found') {
      UI.toast(`"${state.path}" was deleted or moved outside NoteMind.`, 'warn');
      closeNote();
      loadTree();
    }
  }
}

/* ---- preview (FR-4) ---------------------------------------------------- */
let previewTimer = null;
function schedulePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(renderPreview, 200);
}

function assetUrl(src) {
  const q = new URLSearchParams({ src, note: state.path || '', t: state.token });
  return `${state.base}/asset?${q}`;
}

function renderPreview() {
  const host = $('#preview');
  if (!state.preview) return;
  if (!state.path) { host.replaceChildren(el('div', 'empty', 'Open a note.')); return; }
  host.innerHTML = NoteMindEditor.renderMarkdown(state.editor.getDoc(),
    { resolveImage: assetUrl });
}

function togglePreview(on) {
  state.preview = on == null ? !state.preview : on;
  $('#editor').hidden = state.preview;
  $('#preview').hidden = !state.preview;
  $('#btn-preview').classList.toggle('active', state.preview);
  $('#btn-preview').textContent = state.preview ? 'Edit' : 'Preview';
  try { localStorage.setItem('notemind.preview', state.preview ? '1' : '0'); } catch (_) { /* ignore */ }
  if (state.preview) renderPreview();
  else state.editor.focus();
}

/* ---- conflicts (FR-6) -------------------------------------------------- */
async function resolveConflict(detail, mine) {
  state.conflict = true;
  const s = $('#save-state');
  s.textContent = 'conflict'; s.className = 'save-state dirty';

  const extra = el('div', 'conflict-view');
  const left = el('div', 'conflict-col');
  left.append(el('h4', null, 'On disk now'), el('pre', null, detail.disk_content));
  const right = el('div', 'conflict-col');
  right.append(el('h4', null, 'Your version'), el('pre', null, mine));
  extra.append(left, right);

  const choice = await UI.choose({
    title: 'This note was changed outside NoteMind',
    message: 'Someone or something (Obsidian, git, a sync client) edited this file '
      + 'after you opened it. Nothing has been overwritten yet.',
    extra,
    wide: true,
    buttons: [
      { label: 'Decide later', value: null },
      { label: 'Save mine as a copy', value: 'copy' },
      { label: 'Use the disk version', value: 'theirs' },
      { label: 'Overwrite with mine', value: 'mine', kind: 'danger' },
    ],
  });

  if (choice === 'mine') {
    state.conflict = false;
    state.hash = detail.disk_hash;
    state.dirty = true;
    await saveNote();
  } else if (choice === 'theirs') {
    state.conflict = false;
    state.hash = detail.disk_hash;
    state.editor.replaceDoc(detail.disk_content);
    state.dirty = false;
    s.textContent = ''; s.className = 'save-state';
    renderPreview();
  } else if (choice === 'copy') {
    try {
      const name = `${stripMd(state.path)} (conflict ${new Date().toISOString().slice(0, 10)})`;
      const { path } = await api('/note/create', {
        method: 'POST', body: { path: `${name}.md`, content: mine },
      });
      state.conflict = false;
      state.hash = detail.disk_hash;
      state.editor.replaceDoc(detail.disk_content);
      state.dirty = false;
      s.textContent = ''; s.className = 'save-state';
      await loadTree();
      UI.toast(`Your version was saved as ${path}.`, 'success');
    } catch (e) {
      reportError(e, 'Could not save a copy');
    }
  } else {
    UI.toast('Unsaved: resolve the conflict with Ctrl+S when ready.', 'warn');
  }
}

async function openByTitle(title) {
  const lower = title.toLowerCase();
  const hit = state.files.find(
    (f) => f.name.toLowerCase() === lower || f.path.toLowerCase() === lower);
  if (hit) return openNote(hit.path);

  const create = await UI.confirm({
    title: `"${title}" doesn't exist yet`,
    message: 'Create it as a new note in the vault root?',
    confirmLabel: 'Create note',
  });
  if (!create) return;
  try {
    const { path } = await api('/note/create', {
      method: 'POST', body: { path: `${title}.md` },
    });
    await loadTree();
    await openNote(path);
  } catch (e) {
    reportError(e, 'Could not create note');
  }
}

async function saveNote() {
  if (!state.path || !state.dirty) return;
  if (state.saving) {
    // Another save is in flight; wait for it so callers can rely on
    // "after await saveNote(), the content is on disk or dirty is still set".
    await state.saving;
    if (state.dirty && !state.conflict) return saveNote();
    return;
  }
  clearTimeout(saveTimer);
  const path = state.path;
  const content = state.editor.getDoc();
  const s = $('#save-state');
  s.textContent = 'saving…'; s.className = 'save-state';
  let release;
  state.saving = new Promise((r) => { release = r; });
  try {
    const res = await api('/note', {
      method: 'PUT',
      body: { path, content, base_hash: state.hash },
    });
    if (state.path !== path) return;  // switched notes mid-save
    state.hash = res.hash;
    state.conflict = false;
    // Only clear dirty if nothing was typed while the request was in flight.
    if (state.editor.getDoc() === content) {
      state.dirty = false;
      s.textContent = 'saved'; s.className = 'save-state saved';
      setTimeout(() => {
        if (!state.dirty) { s.textContent = ''; s.className = 'save-state'; }
      }, 1800);
    } else {
      saveTimer = setTimeout(saveNote, 600);
    }
  } catch (e) {
    s.textContent = 'not saved'; s.className = 'save-state dirty';
    if (e instanceof ApiError && e.code === 'save_conflict') {
      state.saving = false;
      release();
      await resolveConflict(e.detail, content);
      return;
    }
    reportError(e, 'Save failed');
  } finally {
    if (state.saving) { state.saving = false; release(); }
  }
}

async function newNote(folder = '') {
  const name = await UI.prompt({
    title: 'New note',
    label: folder
      ? `Inside ${folder} (a path like "sub/atlas" creates folders)`
      : 'Name (a path like "projects/atlas" creates folders)',
    value: 'Untitled',
    confirmLabel: 'Create',
    validate: validatePath,
  });
  if (!name) return;
  await createNamed(folder ? `${folder}/${name}` : name);
}

async function createNamed(name) {
  try {
    const { path } = await api('/note/create', {
      method: 'POST', body: { path: `${stripMd(name)}.md` },
    });
    await loadTree();
    await openNote(path);
    UI.toast(`Created ${path}`, 'success');
  } catch (e) {
    reportError(e, 'Could not create note');
  }
}

/* ---- side panels ------------------------------------------------------- */
let sideTimer = null;
function refreshSidePanels() {
  clearTimeout(sideTimer);
  sideTimer = setTimeout(() => {
    loadRelated();
    loadLinks();
  }, 250);
}

function insertLink(title) {
  state.editor.insertAtCursor(`[[${title}]]`);
  markDirty();
  saveNote().then(() => setTimeout(loadRelated, 400));
}

async function loadRelated() {
  const host = $('#related-list');
  const un = $('#unlinked-list');
  if (!state.path) {
    host.replaceChildren(el('div', 'empty', 'Open a note.'));
    un.replaceChildren();
    return;
  }
  host.replaceChildren(el('div', 'empty', 'Looking…'));
  try {
    const { related } = await api(`/related?path=${encodeURIComponent(state.path)}`);
    host.replaceChildren();
    if (!related.length) {
      host.appendChild(el('div', 'empty',
        'No strong matches. If indexing just started, embeddings may not be ready.'));
    }
    for (const r of related) {
      const card = el('div', 'card');
      const row = el('div', 'row');
      const title = el('span', 'title', r.title);
      title.onclick = () => openNote(r.path);
      row.append(title, el('span', 'score', r.similarity.toFixed(3)));
      card.append(row, el('div', 'meta', r.path));
      const actions = el('div', 'actions');
      const btn = el('button', null, r.already_linked ? 'Already linked' : 'Insert link');
      btn.disabled = r.already_linked;
      btn.onclick = () => insertLink(r.title);
      actions.appendChild(btn);
      if (r.links_back) actions.appendChild(el('span', 'tag', 'links here'));
      card.appendChild(actions);
      host.appendChild(card);
    }
  } catch (e) {
    host.replaceChildren(el('div', 'empty', e.message));
  }

  try {
    const { mentions } = await api(`/unlinked?path=${encodeURIComponent(state.path)}`);
    un.replaceChildren();
    if (!mentions.length) un.appendChild(el('div', 'empty', 'None found.'));
    for (const m of mentions) {
      const card = el('div', 'card');
      const row = el('div', 'row');
      const title = el('span', 'title', m.title);
      title.onclick = () => openNote(m.path);
      row.append(title, el('span', 'score', `line ${m.line}`));
      card.append(row, el('div', 'snippet', m.context));
      const actions = el('div', 'actions');
      const go = el('button', null, 'Go to line');
      go.onclick = () => state.editor.goToLine(m.line);
      actions.appendChild(go);
      card.appendChild(actions);
      un.appendChild(card);
    }
  } catch (_) { un.replaceChildren(); }
}

async function loadLinks() {
  const back = $('#backlinks-list');
  const out = $('#outgoing-list');
  if (!state.path) {
    back.replaceChildren(el('div', 'empty', 'Open a note.'));
    out.replaceChildren();
    return;
  }
  try {
    const data = await api(`/backlinks?path=${encodeURIComponent(state.path)}`);
    back.replaceChildren();
    if (!data.backlinks.length) back.appendChild(el('div', 'empty', 'Nothing links here yet.'));
    for (const b of data.backlinks) {
      const card = el('div', 'card');
      const title = el('span', 'title', b.title);
      title.onclick = () => openNote(b.path);
      card.append(title, el('div', 'meta', b.path));
      back.appendChild(card);
    }
    out.replaceChildren();
    if (!data.outgoing.length) out.appendChild(el('div', 'empty', 'No outgoing links.'));
    for (const o of data.outgoing) {
      const card = el('div', 'card');
      const title = el('span', 'title', o.alias || o.title);
      if (o.resolved) title.onclick = () => openNote(o.path);
      else title.style.color = 'var(--text-faint)';
      card.append(title, el('div', 'meta', o.resolved ? o.path : 'unresolved'));
      out.appendChild(card);
    }
  } catch (e) {
    back.replaceChildren(el('div', 'empty', e.message));
    out.replaceChildren();
  }
}

/* ---- search ------------------------------------------------------------ */
let searchTimer = null;
async function runSearch(q) {
  const host = $('#search-list');
  const meta = $('#search-meta');
  if (!q.trim()) { host.replaceChildren(); meta.textContent = ''; return; }
  meta.textContent = 'Searching…';
  try {
    const res = await api('/search', { method: 'POST', body: { query: q, top_k: 12 } });
    host.replaceChildren();
    meta.textContent = res.semantic
      ? `${res.hits.length} results — keyword + semantic`
      : `${res.hits.length} results — keyword only (embeddings unavailable)`;
    if (!res.hits.length) host.appendChild(el('div', 'empty', 'Nothing matched.'));
    for (const h of res.hits) {
      const card = el('div', 'card');
      const row = el('div', 'row');
      const title = el('span', 'title', h.title);
      title.onclick = () => openNote(h.path, h.start_line);
      row.append(title, el('span', 'score', h.similarity ? h.similarity.toFixed(2) : ''));
      card.append(row);
      if (h.heading) card.append(el('div', 'meta', h.heading));
      card.append(el('div', 'snippet', h.snippet));
      host.appendChild(card);
    }
  } catch (e) {
    meta.textContent = e.message;
    host.replaceChildren();
  }
}

/* ---- ask --------------------------------------------------------------- */
function renderAnswer(node, text, sources) {
  const html = escapeHtml(text).replace(
    /\[(\d+)\]/g, (_m, n) => `<span class="cite" data-n="${n}">[${n}]</span>`);
  node.innerHTML = html;
  node.querySelectorAll('.cite').forEach((c) => {
    c.onclick = () => {
      const s = sources[Number(c.dataset.n) - 1];
      if (s) openNote(s.path, s.line);
    };
  });
}

async function ask(question) {
  if (state.asking) return;
  state.asking = true;
  $('#ask-send').disabled = true;

  const log = $('#chat-log');
  log.appendChild(Object.assign(el('div', 'msg user', question)));
  const bot = el('div', 'msg bot', '…');
  log.appendChild(bot);
  log.scrollTop = log.scrollHeight;

  let answer = '';
  let sources = [];
  let frame = 0;
  const paint = () => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      renderAnswer(bot, answer, sources);
      log.scrollTop = log.scrollHeight;
    });
  };
  // A frame still queued from the last token would run after the final
  // render below and replace it, wiping out the sources list.
  const cancelPaint = () => { if (frame) { cancelAnimationFrame(frame); frame = 0; } };

  try {
    const res = await api('/ask', { method: 'POST', body: { question }, raw: true });
    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';

    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });

      let idx;
      while ((idx = buf.indexOf('\n\n')) !== -1) {
        const frame = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        let event = 'message';
        let data = '';
        for (const line of frame.split('\n')) {
          if (line.startsWith('event:')) event = line.slice(6).trim();
          else if (line.startsWith('data:')) data += line.slice(5).trim();
        }
        if (!data) continue;
        let payload;
        try { payload = JSON.parse(data); } catch (_) { continue; }

        if (event === 'token') { answer += payload.text; paint(); }
        else if (event === 'sources') {
          sources = payload.sources || [];
          state.lastSources = sources;
        } else if (event === 'error') {
          cancelPaint();
          bot.className = 'msg err';
          bot.textContent = payload.message;
          return;
        }
      }
    }

    cancelPaint();
    renderAnswer(bot, answer || '(empty response)', sources);
    if (sources.length) {
      const box = el('div', 'sources');
      for (const s of sources) {
        const row = el('div', 'src');
        row.append(el('span', 'n', `[${s.n}]`));
        row.append(document.createTextNode(
          s.path + (s.heading ? ` — ${s.heading}` : '')));
        row.onclick = () => openNote(s.path, s.line);
        box.appendChild(row);
      }
      bot.appendChild(box);
    }
  } catch (e) {
    cancelPaint();
    bot.className = 'msg err';
    bot.textContent = String(e.message || e);
  } finally {
    state.asking = false;
    $('#ask-send').disabled = false;
    log.scrollTop = log.scrollHeight;
  }
}

/* ---- status ------------------------------------------------------------ */
let lastPhase = null;
async function pollStatus() {
  const pill = $('#index-pill');
  try {
    const s = await api('/index/status');
    if (!s.opened) { pill.textContent = 'no vault'; pill.className = 'pill'; return; }

    if (s.phase === 'error' || (s.errors && s.errors.length)) {
      pill.className = 'pill err';
      pill.textContent = s.phase === 'error' ? 'index error' : `${s.notes} notes · warnings`;
      pill.title = (s.errors || []).join('\n');
    } else if (s.running) {
      pill.className = 'pill busy';
      pill.textContent = s.phase === 'embedding'
        ? `embedding ${s.embedded}/${s.chunks}`
        : `${s.phase} ${s.done}/${s.total}`;
      pill.title = s.message || '';
    } else {
      pill.className = 'pill ok';
      pill.textContent = `${s.notes} notes · ${s.embedded}/${s.chunks} embedded`;
      pill.title = s.message || '';
    }

    // Refresh views once a run finishes; an index run is also the signal
    // that something on disk changed, possibly the open note.
    if (lastPhase && lastPhase !== 'idle' && s.phase === 'idle') {
      loadTree();
      if (state.path) { refreshSidePanels(); reloadFromDisk(); }
    }
    lastPhase = s.phase;
  } catch (_) {
    pill.className = 'pill err';
    pill.textContent = 'backend offline';
  }
}

/* ---- settings ---------------------------------------------------------- */
async function openSettings() {
  const cfg = await api('/config');
  $('#llm-base').value = cfg.llm.base_url || '';
  $('#llm-model').value = cfg.llm.model || '';
  $('#llm-key').value = cfg.llm.api_key || '';
  $('#emb-kind').value = cfg.embeddings.kind || 'local';
  $('#emb-model').value = cfg.embeddings.model || '';
  $('#emb-base').value = cfg.embeddings.base_url || '';
  $('#emb-key').value = cfg.embeddings.api_key || '';
  $('#emb-batch').value = cfg.embeddings.batch_size || 64;
  $('#rag-topk').value = cfg.rag.top_k || 8;
  $('#rel-threshold').value = cfg.index.related_threshold ?? 0.6;
  $('#rag-expand').checked = !!cfg.rag.query_expansion;
  $('#llm-test-result').textContent = '';
  $('#emb-test-result').textContent = '';
  toggleEmbFields();
  $('#settings').showModal();
}

function formOverrides(section) {
  if (section === 'llm') {
    return {
      kind: 'openai',
      base_url: $('#llm-base').value.trim(),
      model: $('#llm-model').value.trim(),
      api_key: $('#llm-key').value,
    };
  }
  return {
    kind: $('#emb-kind').value,
    model: $('#emb-model').value.trim(),
    base_url: $('#emb-base').value.trim(),
    api_key: $('#emb-key').value,
  };
}

/** FR-16: test the values in the form, saved or not. */
async function testConnection(section) {
  const out = $(section === 'llm' ? '#llm-test-result' : '#emb-test-result');
  const btn = $(section === 'llm' ? '#llm-test' : '#emb-test');
  out.className = 'test-result';
  out.textContent = section === 'embeddings' && $('#emb-kind').value === 'local'
    ? 'Loading the local model (the first run downloads it)…' : 'Testing…';
  btn.disabled = true;
  try {
    const r = await api('/providers/test', {
      method: 'POST', body: { section, overrides: formOverrides(section) },
    });
    if (r.ok) {
      out.className = 'test-result ok';
      out.textContent = section === 'llm'
        ? `Connected in ${r.latency_ms} ms${r.reply ? ` — replied "${r.reply}"` : ''}.`
        : `Connected in ${r.latency_ms} ms — ${r.dim}-dimensional vectors.`;
    } else {
      out.className = 'test-result bad';
      out.textContent = r.message;
    }
  } catch (e) {
    out.className = 'test-result bad';
    out.textContent = e.message;
  } finally {
    btn.disabled = false;
  }
}

/* ---- graph + switcher -------------------------------------------------- */
async function openGraph() {
  try {
    const data = await api('/graph');
    if (!data.nodes.length) { UI.toast('Nothing indexed yet.', 'info'); return; }
    Graph.open({ data, focusId: state.noteId, onOpen: (p) => openNote(p) });
  } catch (e) {
    reportError(e, 'Could not load the graph');
  }
}

function openSwitcher() {
  if (!state.vault) { pickVault(); return; }
  Switcher.open({
    files: state.files,
    recent: state.recent,
    onOpen: (p) => openNote(p),
    onCreate: (name) => {
      const problem = validatePath(name);
      if (problem) { UI.toast(problem, 'warn'); return; }
      createNamed(name);
    },
  });
}

function toggleEmbFields() {
  const remote = $('#emb-kind').value !== 'local';
  document.querySelectorAll('.remote-only').forEach((n) => { n.hidden = !remote; });
  describeEndpoints();
}

/** Loopback and private-network hosts stay on hardware the user controls. */
function isLocalHost(hostname) {
  const h = hostname.replace(/^\[|\]$/g, '').toLowerCase();
  return h === 'localhost' || h === '::1' || h.endsWith('.local')
    || /^127\./.test(h) || /^10\./.test(h) || /^192\.168\./.test(h)
    || /^172\.(1[6-9]|2\d|3[01])\./.test(h);
}

/** THREAT_MODEL T6: say plainly when note text will leave this machine. */
function describeEndpoints() {
  const show = (node, url, what) => {
    let host = '';
    try { host = new URL(url).hostname; } catch (_) { host = ''; }
    if (!host) { node.textContent = ''; node.className = 'where-note'; return; }
    const local = isLocalHost(host);
    node.className = `where-note ${local ? 'local' : 'remote'}`;
    node.textContent = local
      ? `Local: ${what} stay on this machine or your network (${host}).`
      : `Remote: ${what} are sent to ${host}.`;
  };
  show($('#llm-where'), $('#llm-base').value.trim(),
    'questions and the note excerpts used to answer them');
  if ($('#emb-kind').value === 'local') {
    const n = $('#emb-where');
    n.className = 'where-note local';
    n.textContent = 'Local: embeddings are computed on this computer.';
  } else {
    show($('#emb-where'), $('#emb-base').value.trim(), 'the full text of every note');
  }
}

async function saveSettings() {
  const patch = {
    llm: {
      kind: 'openai',
      base_url: $('#llm-base').value.trim(),
      model: $('#llm-model').value.trim(),
      api_key: $('#llm-key').value,
    },
    embeddings: {
      kind: $('#emb-kind').value,
      model: $('#emb-model').value.trim(),
      base_url: $('#emb-base').value.trim(),
      api_key: $('#emb-key').value,
      batch_size: Number($('#emb-batch').value) || 64,
    },
    rag: {
      top_k: Number($('#rag-topk').value) || 8,
      query_expansion: $('#rag-expand').checked,
    },
    index: { related_threshold: Number($('#rel-threshold').value) },
  };
  try {
    await api('/config', { method: 'POST', body: patch });
    UI.toast('Settings saved.', 'success');
  } catch (e) {
    if (e instanceof ApiError && e.code === 'config_invalid') {
      const problems = (e.detail && e.detail.problems) || [];
      UI.toast(`Settings not saved — ${problems.join('; ')}`, 'warn',
               { timeout: 8000 });
    } else {
      reportError(e, 'Could not save settings');
    }
  }
}

async function showDiagnostics() {
  try {
    const data = await api('/diagnostics?log_lines=300');
    const backendLog = await window.notemind.backendLog();
    const report = [
      `NoteMind ${data.version} (schema v${data.schema_version})`,
      `python ${data.python} on ${data.platform}, up ${data.uptime_seconds}s`,
      `vault open: ${data.vault_open}`,
      `counts: ${JSON.stringify(data.counts)}`,
      `chat: ${data.providers.chat.kind} ${data.providers.chat.base_url} `
        + `${data.providers.chat.model || '(no model)'} key=${data.providers.chat.key_set}`,
      `embeddings: ${data.providers.embeddings.kind} `
        + `${data.providers.embeddings.model || '(no model)'} `
        + `key=${data.providers.embeddings.key_set}`,
      `secrets stored in: ${data.secrets_backend}`,
      data.config_problems.length
        ? `config problems:\n  ${data.config_problems.join('\n  ')}`
        : 'config problems: none',
      `index status: ${JSON.stringify(data.index_status, null, 2)}`,
      '',
      `--- sidecar stdout ---`,
      backendLog || '(none)',
      '',
      `--- log tail (${data.log_path}) ---`,
      data.log_tail,
    ].join('\n');
    UI.showText({ title: 'Diagnostics', body: report, copyLabel: 'Copy report' });
  } catch (e) {
    reportError(e, 'Could not collect diagnostics');
  }
}

/* ---- wiring ------------------------------------------------------------ */
function wireUi() {
  $('#btn-vault').onclick = pickVault;
  $('#btn-welcome-open').onclick = pickVault;
  $('#btn-new').onclick = () => newNote('');
  $('#btn-new-folder').onclick = () => newFolder('');
  $('#btn-graph').onclick = openGraph;
  $('#btn-preview').onclick = () => togglePreview();
  $('#llm-test').onclick = () => testConnection('llm');
  $('#emb-test').onclick = () => testConnection('embeddings');
  $('#btn-settings').onclick = openSettings;

  // Wikilinks and plain links inside the rendered preview.
  $('#preview').addEventListener('click', (e) => {
    const a = e.target.closest('a');
    if (!a) return;
    e.preventDefault();
    if (a.classList.contains('wikilink')) openByTitle(a.dataset.target);
    else if (/^https?:/i.test(a.getAttribute('href') || '')) window.open(a.href, '_blank');
  });

  // Another app may have touched the open note while we were in the background.
  window.addEventListener('focus', () => reloadFromDisk());

  try {
    if (localStorage.getItem('notemind.preview') === '1') togglePreview(true);
  } catch (_) { /* ignore */ }
  $('#btn-diagnostics').onclick = showDiagnostics;
  $('#btn-reindex').onclick = async () => {
    const go = await UI.confirm({
      title: 'Rebuild the whole index?',
      message: 'Every note is re-chunked and re-embedded. On a large vault '
             + 'this can take several minutes. Your notes are not modified.',
      confirmLabel: 'Rebuild',
      danger: true,
    });
    if (!go) return;
    try {
      await api('/index/rebuild', { method: 'POST' });
      UI.toast('Rebuild started.', 'info');
    } catch (e) {
      reportError(e, 'Rebuild failed');
    }
  };

  $('#file-filter').oninput = (e) => { state.filter = e.target.value; renderTree(); };

  document.querySelectorAll('.tab').forEach((tab) => {
    tab.onclick = () => {
      document.querySelectorAll('.tab').forEach((t) => t.classList.remove('active'));
      tab.classList.add('active');
      for (const name of ['related', 'links', 'search', 'ask']) {
        $(`#tab-${name}`).hidden = name !== tab.dataset.tab;
      }
      if (tab.dataset.tab === 'search') $('#search-input').focus();
      if (tab.dataset.tab === 'ask') $('#ask-input').focus();
    };
  });

  $('#search-input').oninput = (e) => {
    clearTimeout(searchTimer);
    const q = e.target.value;
    searchTimer = setTimeout(() => runSearch(q), 220);
  };

  $('#ask-form').onsubmit = (e) => {
    e.preventDefault();
    const q = $('#ask-input').value.trim();
    if (!q) return;
    $('#ask-input').value = '';
    ask(q);
  };
  $('#ask-input').onkeydown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      $('#ask-form').requestSubmit();
    }
  };

  $('#emb-kind').onchange = toggleEmbFields;
  $('#llm-base').oninput = describeEndpoints;
  $('#emb-base').oninput = describeEndpoints;
  $('#settings').addEventListener('close', () => {
    if ($('#settings').returnValue === 'save') saveSettings();
  });

  // Closing the window: the main process asks us to flush first, because an
  // async save in beforeunload never completes (FR-3 autosave must not lose
  // the last second of typing).
  window.notemind.onFlushRequest(async () => {
    try {
      if (state.dirty && !state.conflict) await saveNote();
    } catch (_) { /* reported already */ }
    const unsaved = state.dirty;
    window.notemind.flushDone({ unsaved, path: state.path });
  });

  // Shortcuts arrive by two routes: the native menu accelerator (via IPC)
  // and the renderer's own keydown. Which one fires, or whether both do,
  // differs by platform, so both go through runAction, which ignores a
  // repeat of the same action within 300 ms. Toggles then toggle once.
  const KEYMAP = {
    s: 'save', e: 'toggle-preview', p: 'quick-switch', g: 'graph', n: 'new-note',
  };
  document.addEventListener('keydown', (e) => {
    const mod = e.ctrlKey || e.metaKey;
    if (!mod || e.altKey) return;
    const key = e.key.toLowerCase();
    let action = KEYMAP[key];
    if (e.shiftKey) action = { f: 'search', a: 'ask', n: 'new-folder' }[key];
    if (!action) return;
    e.preventDefault();
    runAction(action);
  });
  window.notemind.onMenu((action) => runAction(action));
}

const lastRun = new Map();
function runAction(action) {
  const now = Date.now();
  if (now - (lastRun.get(action) || 0) < 300) return;
  lastRun.set(action, now);
  // A dialog is open: let it own the keyboard.
  if (document.querySelector('dialog[open]') && action !== 'save') return;
  {
    const actions = {
      'new-note': () => newNote(''),
      'new-folder': () => newFolder(''),
      'open-vault': pickVault,
      save: () => { state.conflict = false; saveNote(); },
      settings: openSettings,
      diagnostics: showDiagnostics,
      'quick-switch': openSwitcher,
      'toggle-preview': () => togglePreview(),
      graph: openGraph,
      rename: () => state.path && renameItem(state.path, 'file'),
      search: () => { focusTab('search'); $('#search-input').focus(); },
      ask: () => { focusTab('ask'); $('#ask-input').focus(); },
    };
    (actions[action] || (() => {}))();
  }
}

function wireUpdates() {
  window.notemind.onUpdate((info) => {
    if (info.state === 'downloaded') {
      UI.banner(`NoteMind ${info.version} is ready to install.`, {
        actionLabel: 'Restart now',
        action: async () => {
          if (state.dirty) await saveNote();
          window.notemind.installUpdate();
        },
      });
    }
  });

  window.notemind.onBackendDown((message) => {
    state.backendDown = true;
    UI.banner(
      'The backend stopped and could not be restarted. Your notes are safe on '
      + 'disk; restart NoteMind to continue.',
      { actionLabel: 'Details', action: () => UI.showText({
          title: 'Backend failure', body: message }) });
  });
}

function focusTab(name) {
  const tab = document.querySelector(`.tab[data-tab="${name}"]`);
  if (tab) tab.click();
}

boot().catch((e) => {
  $('#boot-msg').textContent = 'Startup failed.';
  $('#boot-err').hidden = false;
  $('#boot-err').textContent = String(e && e.stack || e);
});
