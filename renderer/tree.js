'use strict';

/**
 * Hierarchical file tree with collapsible folders, drag-to-move and a
 * context menu hook. Pure rendering: all file operations are delegated to
 * callbacks so the tree never talks to the backend itself.
 */

const Tree = (() => {
  const STORE_KEY = 'notemind.tree.collapsed';

  function loadCollapsed() {
    try {
      return new Set(JSON.parse(localStorage.getItem(STORE_KEY) || '[]'));
    } catch (_) {
      return new Set();
    }
  }

  function saveCollapsed(set) {
    try { localStorage.setItem(STORE_KEY, JSON.stringify([...set])); } catch (_) { /* ignore */ }
  }

  const collapsed = loadCollapsed();

  /** Build {name, path, folders: Map, files: []} from flat lists. */
  function buildTree(files, folders) {
    const root = { name: '', path: '', folders: new Map(), files: [] };
    const ensure = (dir) => {
      if (!dir) return root;
      let node = root;
      let acc = '';
      for (const part of dir.split('/')) {
        acc = acc ? `${acc}/${part}` : part;
        if (!node.folders.has(part)) {
          node.folders.set(part, { name: part, path: acc, folders: new Map(), files: [] });
        }
        node = node.folders.get(part);
      }
      return node;
    };
    for (const f of folders) ensure(f);
    for (const f of files) ensure(f.dir).files.push(f);
    return root;
  }

  function matches(file, q) {
    return file.name.toLowerCase().includes(q) || file.path.toLowerCase().includes(q);
  }

  function render(host, opts) {
    const {
      files, folders = [], activePath, filter = '',
      onOpen, onContext, onMove,
    } = opts;
    host.replaceChildren();
    const q = filter.trim().toLowerCase();
    const root = buildTree(q ? files.filter((f) => matches(f, q)) : files,
      q ? [] : folders);
    let shown = 0;

    const row = (cls, label, depth, data) => {
      const node = document.createElement('div');
      node.className = cls;
      node.style.paddingLeft = `${10 + depth * 14}px`;
      node.textContent = label;
      node.tabIndex = -1;
      Object.assign(node.dataset, data);
      return node;
    };

    const wireDrop = (node, folderPath) => {
      node.addEventListener('dragover', (e) => {
        if (!e.dataTransfer.types.includes('application/x-notemind-path')) return;
        e.preventDefault();
        node.classList.add('drop');
      });
      node.addEventListener('dragleave', () => node.classList.remove('drop'));
      node.addEventListener('drop', (e) => {
        e.preventDefault();
        e.stopPropagation();
        node.classList.remove('drop');
        const src = e.dataTransfer.getData('application/x-notemind-path');
        if (src && onMove) onMove(src, folderPath);
      });
    };

    const walk = (folder, depth) => {
      const subs = [...folder.folders.values()]
        .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }));
      for (const sub of subs) {
        const isCollapsed = !q && collapsed.has(sub.path);
        const node = row(`folder-row${isCollapsed ? ' collapsed' : ''}`, sub.name, depth,
          { path: sub.path, kind: 'folder' });
        node.setAttribute('role', 'treeitem');
        node.setAttribute('aria-expanded', String(!isCollapsed));
        node.draggable = true;
        node.onclick = () => {
          if (collapsed.has(sub.path)) collapsed.delete(sub.path);
          else collapsed.add(sub.path);
          saveCollapsed(collapsed);
          render(host, opts);
        };
        node.oncontextmenu = (e) => {
          e.preventDefault();
          onContext && onContext(e, { kind: 'folder', path: sub.path });
        };
        node.addEventListener('dragstart', (e) => {
          e.dataTransfer.setData('application/x-notemind-path', sub.path);
          e.dataTransfer.effectAllowed = 'move';
        });
        wireDrop(node, sub.path);
        host.appendChild(node);
        if (!isCollapsed) walk(sub, depth + 1);
      }
      const sorted = [...folder.files]
        .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }));
      for (const f of sorted) {
        const node = row(`file${f.path === activePath ? ' active' : ''}`, f.name, depth,
          { path: f.path, kind: 'file' });
        node.setAttribute('role', 'treeitem');
        node.title = f.path;
        node.draggable = true;
        node.onclick = () => onOpen(f.path);
        node.oncontextmenu = (e) => {
          e.preventDefault();
          onContext && onContext(e, { kind: 'file', path: f.path });
        };
        node.addEventListener('dragstart', (e) => {
          e.dataTransfer.setData('application/x-notemind-path', f.path);
          e.dataTransfer.effectAllowed = 'move';
        });
        host.appendChild(node);
        shown++;
      }
    };
    walk(root, 0);

    // Dropping on empty space moves to the vault root.
    if (!host._rootDropWired) {
      host._rootDropWired = true;
      host.addEventListener('dragover', (e) => {
        if (e.dataTransfer.types.includes('application/x-notemind-path')) e.preventDefault();
      });
      host.addEventListener('drop', (e) => {
        if (e.target !== host) return;
        e.preventDefault();
        const src = e.dataTransfer.getData('application/x-notemind-path');
        if (src && host._onMove) host._onMove(src, '');
      });
      host.addEventListener('contextmenu', (e) => {
        if (e.target !== host) return;
        e.preventDefault();
        host._onContext && host._onContext(e, { kind: 'root', path: '' });
      });
    }
    host._onMove = onMove;
    host._onContext = onContext;

    if (!shown && !host.querySelector('.folder-row')) {
      const empty = document.createElement('div');
      empty.className = 'empty';
      empty.textContent = q ? 'No notes match.' : 'This vault has no notes yet.';
      host.appendChild(empty);
    }
    return shown;
  }

  /** Expand every folder above `path` so the active note is visible. */
  function reveal(path) {
    const parts = path.split('/').slice(0, -1);
    let acc = '';
    let changed = false;
    for (const p of parts) {
      acc = acc ? `${acc}/${p}` : p;
      if (collapsed.delete(acc)) changed = true;
    }
    if (changed) saveCollapsed(collapsed);
    return changed;
  }

  return { render, reveal, _buildTree: buildTree };
})();

/**
 * Quick switcher (FR-7): fuzzy jump to any note by title or path.
 */
const Switcher = (() => {
  /** Subsequence match; lower score is better. Returns null for no match. */
  function score(query, text) {
    const q = query.toLowerCase();
    const t = text.toLowerCase();
    if (!q) return 0;
    const direct = t.indexOf(q);
    if (direct !== -1) return direct === 0 ? -1000 : direct - 500;
    let ti = 0;
    let gaps = 0;
    let last = -1;
    for (const ch of q) {
      const found = t.indexOf(ch, ti);
      if (found === -1) return null;
      if (last !== -1) gaps += found - last - 1;
      last = found;
      ti = found + 1;
    }
    return gaps + t.length * 0.01;
  }

  function rank(query, files, limit = 50) {
    const out = [];
    for (const f of files) {
      const byName = score(query, f.name);
      const byPath = score(query, f.path);
      const best = byName == null ? (byPath == null ? null : byPath + 50)
        : (byPath == null ? byName : Math.min(byName, byPath + 50));
      if (best != null) out.push({ f, s: best });
    }
    out.sort((a, b) => a.s - b.s || a.f.name.localeCompare(b.f.name));
    return out.slice(0, limit).map((x) => x.f);
  }

  function open({ files, recent = [], onOpen, onCreate }) {
    const dlg = document.createElement('dialog');
    dlg.className = 'modal switcher';
    const input = document.createElement('input');
    input.type = 'text';
    input.placeholder = 'Jump to a note…';
    input.spellcheck = false;
    input.setAttribute('aria-label', 'Note name');
    const list = document.createElement('div');
    list.className = 'switcher-list';
    list.setAttribute('role', 'listbox');
    const hint = document.createElement('p');
    hint.className = 'hint';
    hint.textContent = '↑↓ to move · Enter to open · Shift+Enter to create';
    dlg.append(input, list, hint);
    document.body.appendChild(dlg);

    let items = [];
    let sel = 0;
    const byPath = new Map(files.map((f) => [f.path, f]));

    const paint = () => {
      list.replaceChildren();
      const q = input.value.trim();
      items = q ? rank(q, files)
        : [...recent.map((p) => byPath.get(p)).filter(Boolean),
           ...files.filter((f) => !recent.includes(f.path))].slice(0, 50);
      sel = Math.min(sel, Math.max(0, items.length - 1));
      items.forEach((f, i) => {
        const row = document.createElement('div');
        row.className = `switcher-item${i === sel ? ' selected' : ''}`;
        row.setAttribute('role', 'option');
        row.setAttribute('aria-selected', String(i === sel));
        const name = document.createElement('span');
        name.className = 'name';
        name.textContent = f.name;
        const where = document.createElement('span');
        where.className = 'where';
        where.textContent = f.dir || '/';
        row.append(name, where);
        row.onmousedown = (e) => { e.preventDefault(); done(f.path); };
        list.appendChild(row);
      });
      if (!items.length) {
        const empty = document.createElement('div');
        empty.className = 'empty';
        empty.textContent = q ? `No match. Shift+Enter creates "${q}".` : 'No notes yet.';
        list.appendChild(empty);
      }
      const current = list.querySelector('.selected');
      if (current) current.scrollIntoView({ block: 'nearest' });
    };

    let finished = false;
    const done = (path, create) => {
      if (finished) return;
      finished = true;
      dlg.close();
      if (create) onCreate && onCreate(create);
      else if (path) onOpen(path);
    };

    input.addEventListener('input', () => { sel = 0; paint(); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown') { e.preventDefault(); sel = Math.min(sel + 1, items.length - 1); paint(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); sel = Math.max(sel - 1, 0); paint(); }
      else if (e.key === 'Enter') {
        e.preventDefault();
        const q = input.value.trim();
        if (e.shiftKey && q) done(null, q);
        else if (items[sel]) done(items[sel].path);
        else if (q) done(null, q);
      }
    });
    dlg.addEventListener('close', () => setTimeout(() => dlg.remove(), 0));
    dlg.showModal();
    paint();
    input.focus();
    return dlg;
  }

  return { open, rank, score };
})();

if (typeof module !== 'undefined' && module.exports) module.exports = { Tree, Switcher };
