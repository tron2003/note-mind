'use strict';

/**
 * Dialogs and toasts.
 *
 * Electron does not implement window.prompt at all — it is a silent no-op —
 * and alert/confirm block the whole renderer process. Everything the app
 * needs is built here on <dialog> instead, so it is async, styleable, and
 * actually works.
 */

const UI = (() => {
  const container = () => {
    let host = document.getElementById('toast-host');
    if (!host) {
      host = document.createElement('div');
      host.id = 'toast-host';
      host.className = 'toast-host';
      document.body.appendChild(host);
    }
    return host;
  };

  /** kind: info | success | warn | error. Errors stay until dismissed. */
  function toast(message, kind = 'info', { timeout } = {}) {
    const node = document.createElement('div');
    node.className = `toast toast-${kind}`;
    node.setAttribute('role', kind === 'error' ? 'alert' : 'status');

    const text = document.createElement('span');
    text.className = 'toast-text';
    text.textContent = String(message);
    node.appendChild(text);

    const close = document.createElement('button');
    close.className = 'toast-close';
    close.type = 'button';
    close.setAttribute('aria-label', 'Dismiss');
    close.textContent = '×';
    close.onclick = () => dismiss();
    node.appendChild(close);

    container().appendChild(node);

    let timer = null;
    const ms = timeout != null ? timeout : (kind === 'error' ? 0 : 4000);
    if (ms > 0) timer = setTimeout(() => dismiss(), ms);

    function dismiss() {
      clearTimeout(timer);
      node.classList.add('leaving');
      setTimeout(() => node.remove(), 180);
    }
    return dismiss;
  }

  function buildDialog(className) {
    const dlg = document.createElement('dialog');
    dlg.className = className;
    document.body.appendChild(dlg);
    // Escape resolves as a cancel rather than leaving a stray node behind.
    dlg.addEventListener('close', () => setTimeout(() => dlg.remove(), 0));
    return dlg;
  }

  /**
   * Replacement for window.prompt.
   * Resolves to the trimmed string, or null if cancelled.
   */
  function prompt({ title, label = '', value = '', placeholder = '',
                    confirmLabel = 'OK', validate } = {}) {
    return new Promise((resolve) => {
      const dlg = buildDialog('modal');
      const form = document.createElement('form');
      form.method = 'dialog';
      form.className = 'modal-form';

      const h = document.createElement('h3');
      h.textContent = title || 'Enter a value';
      form.appendChild(h);

      if (label) {
        const l = document.createElement('label');
        l.className = 'modal-label';
        l.textContent = label;
        form.appendChild(l);
      }

      const input = document.createElement('input');
      input.type = 'text';
      input.value = value;
      input.placeholder = placeholder;
      input.spellcheck = false;
      form.appendChild(input);

      const err = document.createElement('p');
      err.className = 'modal-error';
      err.hidden = true;
      form.appendChild(err);

      const menu = document.createElement('menu');
      const cancel = document.createElement('button');
      cancel.type = 'button';
      cancel.className = 'ghost';
      cancel.textContent = 'Cancel';
      const ok = document.createElement('button');
      ok.type = 'submit';
      ok.className = 'primary';
      ok.textContent = confirmLabel;
      menu.append(cancel, ok);
      form.appendChild(menu);

      let settled = false;
      const finish = (result) => {
        if (settled) return;
        settled = true;
        resolve(result);
        if (dlg.open) dlg.close();
      };

      cancel.onclick = () => finish(null);
      dlg.addEventListener('cancel', () => finish(null));
      form.onsubmit = (event) => {
        event.preventDefault();
        const text = input.value.trim();
        const problem = validate ? validate(text) : (text ? null : 'Required.');
        if (problem) {
          err.textContent = problem;
          err.hidden = false;
          input.focus();
          return;
        }
        finish(text);
      };

      dlg.appendChild(form);
      dlg.showModal();
      input.focus();
      input.select();
    });
  }

  /** Replacement for window.confirm. Resolves true/false. */
  function confirm({ title, message, confirmLabel = 'Confirm',
                     cancelLabel = 'Cancel', danger = false } = {}) {
    return new Promise((resolve) => {
      const dlg = buildDialog('modal');
      const form = document.createElement('form');
      form.method = 'dialog';
      form.className = 'modal-form';

      const h = document.createElement('h3');
      h.textContent = title || 'Are you sure?';
      form.appendChild(h);

      if (message) {
        const p = document.createElement('p');
        p.className = 'modal-message';
        p.textContent = message;
        form.appendChild(p);
      }

      const menu = document.createElement('menu');
      const cancel = document.createElement('button');
      cancel.type = 'button';
      cancel.className = 'ghost';
      cancel.textContent = cancelLabel;
      const ok = document.createElement('button');
      ok.type = 'submit';
      ok.className = danger ? 'danger' : 'primary';
      ok.textContent = confirmLabel;
      menu.append(cancel, ok);
      form.appendChild(menu);

      let settled = false;
      const finish = (result) => {
        if (settled) return;
        settled = true;
        resolve(result);
        if (dlg.open) dlg.close();
      };

      cancel.onclick = () => finish(false);
      dlg.addEventListener('cancel', () => finish(false));
      form.onsubmit = (event) => { event.preventDefault(); finish(true); };

      dlg.appendChild(form);
      dlg.showModal();
      // Cancel takes focus: a destructive default is a misclick waiting to happen.
      cancel.focus();
    });
  }

  /**
   * A dialog with several outcomes. Resolves to the chosen button's `value`,
   * or null on Escape. `buttons` are rendered left to right; the last one is
   * the primary action. `extra` is an optional node placed above the buttons.
   */
  function choose({ title, message, buttons = [], extra = null, wide = false } = {}) {
    return new Promise((resolve) => {
      const dlg = buildDialog(wide ? 'modal modal-wide' : 'modal');
      const form = document.createElement('form');
      form.method = 'dialog';
      form.className = 'modal-form';

      const h = document.createElement('h3');
      h.textContent = title || 'Choose';
      form.appendChild(h);
      if (message) {
        const p = document.createElement('p');
        p.className = 'modal-message';
        p.textContent = message;
        form.appendChild(p);
      }
      if (extra) form.appendChild(extra);

      let settled = false;
      const finish = (value) => {
        if (settled) return;
        settled = true;
        resolve(value);
        if (dlg.open) dlg.close();
      };

      const menu = document.createElement('menu');
      let first = null;
      buttons.forEach((b, i) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = b.kind || (i === buttons.length - 1 ? 'primary' : 'ghost');
        btn.textContent = b.label;
        btn.onclick = () => finish(b.value);
        menu.appendChild(btn);
        if (!first) first = btn;
      });
      form.appendChild(menu);
      dlg.addEventListener('cancel', () => finish(null));
      form.onsubmit = (e) => e.preventDefault();

      dlg.appendChild(form);
      dlg.showModal();
      if (first) first.focus();
    });
  }

  /** Right-click menu. items: [{label, action, danger?, disabled?} | 'separator']. */
  function contextMenu(x, y, items) {
    closeContextMenu();
    const menu = document.createElement('div');
    menu.className = 'ctx-menu';
    menu.setAttribute('role', 'menu');
    const buttons = [];
    for (const item of items) {
      if (item === 'separator') {
        menu.appendChild(Object.assign(document.createElement('div'),
          { className: 'ctx-sep' }));
        continue;
      }
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.setAttribute('role', 'menuitem');
      btn.className = item.danger ? 'ctx-item danger' : 'ctx-item';
      btn.textContent = item.label;
      btn.disabled = !!item.disabled;
      btn.onclick = () => { closeContextMenu(); item.action(); };
      menu.appendChild(btn);
      buttons.push(btn);
    }
    document.body.appendChild(menu);
    // Keep the menu on screen.
    const r = menu.getBoundingClientRect();
    menu.style.left = `${Math.min(x, window.innerWidth - r.width - 6)}px`;
    menu.style.top = `${Math.min(y, window.innerHeight - r.height - 6)}px`;

    let idx = 0;
    const enabled = buttons.filter((b) => !b.disabled);
    if (enabled[0]) enabled[0].focus();
    menu.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        idx = (idx + (e.key === 'ArrowDown' ? 1 : -1) + enabled.length) % enabled.length;
        enabled[idx].focus();
      } else if (e.key === 'Escape') {
        closeContextMenu();
      }
    });
    setTimeout(() => {
      document.addEventListener('mousedown', outside, true);
      window.addEventListener('blur', closeContextMenu, { once: true });
    }, 0);
    function outside(e) {
      if (!menu.contains(e.target)) closeContextMenu();
    }
    menu._cleanup = () => document.removeEventListener('mousedown', outside, true);
  }

  function closeContextMenu() {
    document.querySelectorAll('.ctx-menu').forEach((m) => {
      if (m._cleanup) m._cleanup();
      m.remove();
    });
  }

  /** Scrollable read-only text, with a copy button. For diagnostics. */
  function showText({ title, body, copyLabel = 'Copy' } = {}) {
    const dlg = buildDialog('modal modal-wide');
    const wrap = document.createElement('div');
    wrap.className = 'modal-form';

    const h = document.createElement('h3');
    h.textContent = title || 'Details';
    wrap.appendChild(h);

    const pre = document.createElement('pre');
    pre.className = 'modal-pre';
    pre.textContent = body;
    wrap.appendChild(pre);

    const menu = document.createElement('menu');
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'ghost';
    copy.textContent = copyLabel;
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(body);
        copy.textContent = 'Copied';
        setTimeout(() => { copy.textContent = copyLabel; }, 1500);
      } catch (_) {
        toast('Could not reach the clipboard.', 'warn');
      }
    };
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'primary';
    close.textContent = 'Close';
    close.onclick = () => dlg.close();
    menu.append(copy, close);
    wrap.appendChild(menu);

    dlg.appendChild(wrap);
    dlg.showModal();
    close.focus();
    return dlg;
  }

  /** A persistent bar across the top for states the user must notice. */
  function banner(message, { action, actionLabel } = {}) {
    let bar = document.getElementById('app-banner');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'app-banner';
      bar.className = 'banner';
      document.body.prepend(bar);
    }
    bar.replaceChildren();
    const text = document.createElement('span');
    text.textContent = message;
    bar.appendChild(text);
    if (action && actionLabel) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = actionLabel;
      btn.onclick = action;
      bar.appendChild(btn);
    }
    bar.hidden = false;
    return () => { bar.hidden = true; };
  }

  return { toast, prompt, confirm, choose, contextMenu, closeContextMenu,
           showText, banner };
})();

if (typeof module !== 'undefined' && module.exports) module.exports = UI;
