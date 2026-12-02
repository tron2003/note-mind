/**
 * CodeMirror 6 markdown editor.
 *
 * Bundled by esbuild into renderer/dist/editor.bundle.js and exposed as the
 * global `NoteMindEditor`. Kept deliberately separate from app.js so the UI
 * layer stays dependency-free and readable.
 */

import { EditorState, Compartment } from '@codemirror/state';
import {
  EditorView, keymap, lineNumbers, highlightActiveLine,
  highlightActiveLineGutter, drawSelection, dropCursor,
  rectangularSelection, crosshairCursor, Decoration, ViewPlugin,
  MatchDecorator,
} from '@codemirror/view';
import {
  defaultKeymap, history, historyKeymap, indentWithTab,
} from '@codemirror/commands';
import { markdown, markdownLanguage } from '@codemirror/lang-markdown';
import { languages } from '@codemirror/language-data';
import {
  syntaxHighlighting, HighlightStyle, indentOnInput, bracketMatching,
  foldGutter, foldKeymap,
} from '@codemirror/language';
import { tags as t } from '@lezer/highlight';
import { autocompletion, closeBrackets, closeBracketsKeymap } from '@codemirror/autocomplete';
import { searchKeymap, highlightSelectionMatches } from '@codemirror/search';
import { marked } from 'marked';
import DOMPurify from 'dompurify';

const WIKILINK = /\[\[([^\]\n|#]+)(?:#[^\]\n|]+)?(?:\|([^\]\n]+))?\]\]/g;

const theme = EditorView.theme({
  '&': { color: '#dfe3ea', backgroundColor: 'transparent', height: '100%' },
  '.cm-content': {
    caretColor: '#7cc5ff',
    fontFamily: "'JetBrains Mono', 'Cascadia Code', 'SF Mono', Consolas, monospace",
    fontSize: '14px',
    lineHeight: '1.75',
    padding: '20px 28px 45vh 28px',
    maxWidth: '860px',
  },
  '.cm-scroller': { overflow: 'auto' },
  '&.cm-focused': { outline: 'none' },
  '.cm-gutters': {
    backgroundColor: 'transparent', color: '#4a515e', border: 'none',
  },
  '.cm-activeLine': { backgroundColor: 'rgba(255,255,255,0.025)' },
  '.cm-activeLineGutter': { backgroundColor: 'transparent', color: '#7a8292' },
  '.cm-selectionBackground, &.cm-focused .cm-selectionBackground': {
    backgroundColor: 'rgba(90,140,220,0.30)',
  },
  '.cm-wikilink': {
    color: '#7cc5ff', cursor: 'pointer', textDecoration: 'none',
    borderBottom: '1px dotted rgba(124,197,255,0.45)',
  },
  '.cm-wikilink:hover': { borderBottomStyle: 'solid' },
  '.cm-tooltip': {
    backgroundColor: '#1d212a', border: '1px solid #2e3440', borderRadius: '8px',
  },
  '.cm-tooltip-autocomplete ul li[aria-selected]': {
    backgroundColor: '#2b61a8', color: '#fff',
  },
}, { dark: true });

const highlight = HighlightStyle.define([
  { tag: t.heading1, color: '#f0f3f8', fontSize: '1.5em', fontWeight: '700' },
  { tag: t.heading2, color: '#eaeef5', fontSize: '1.28em', fontWeight: '700' },
  { tag: t.heading3, color: '#e3e8f0', fontSize: '1.12em', fontWeight: '600' },
  { tag: [t.heading4, t.heading5, t.heading6], color: '#dde3ec', fontWeight: '600' },
  { tag: t.strong, color: '#f3f6fa', fontWeight: '700' },
  { tag: t.emphasis, color: '#d6dce6', fontStyle: 'italic' },
  { tag: t.strikethrough, textDecoration: 'line-through', color: '#78808f' },
  { tag: t.link, color: '#7cc5ff' },
  { tag: t.url, color: '#5f7fa6' },
  { tag: t.quote, color: '#9fb0c4', fontStyle: 'italic' },
  { tag: t.monospace, color: '#8fd9b6' },
  { tag: t.list, color: '#9ec1e8' },
  { tag: [t.meta, t.processingInstruction], color: '#5c667a' },
  { tag: t.comment, color: '#5c667a', fontStyle: 'italic' },
]);

const wikilinkDecorator = new MatchDecorator({
  regexp: WIKILINK,
  decoration: (m) => Decoration.mark({
    class: 'cm-wikilink',
    attributes: { 'data-target': m[1].trim() },
  }),
});

const wikilinkPlugin = ViewPlugin.fromClass(class {
  constructor(view) { this.decorations = wikilinkDecorator.createDeco(view); }
  update(u) { this.decorations = wikilinkDecorator.updateDeco(u, this.decorations); }
}, { decorations: (v) => v.decorations });

export function createEditor(parent, opts = {}) {
  const {
    doc = '', onChange = () => {}, onSave = () => {},
    onOpenLink = () => {}, fetchTitles = async () => [],
  } = opts;

  const editable = new Compartment();

  const wikilinkComplete = async (ctx) => {
    const before = ctx.matchBefore(/\[\[[^\]\n]*/);
    if (!before) return null;
    const query = before.text.slice(2);
    let titles = [];
    try { titles = await fetchTitles(query); } catch (_) { return null; }
    if (!titles.length) return null;
    return {
      from: before.from + 2,
      options: titles.map((row) => ({
        label: row.title,
        detail: row.path,
        type: 'text',
        apply: `${row.title}]]`,
      })),
      validFor: /^[^\]\n]*$/,
    };
  };

  // One extension set, rebuilt into a fresh EditorState per note. Swapping
  // whole states (rather than replacing the text) gives each note its own
  // undo history, and does not fire the change listener, so merely opening
  // a note never marks it dirty or triggers an autosave.
  const extensions = [
    lineNumbers(),
    highlightActiveLineGutter(),
    foldGutter(),
    history(),
    drawSelection(),
    dropCursor(),
    indentOnInput(),
    bracketMatching(),
    closeBrackets(),
    rectangularSelection(),
    crosshairCursor(),
    highlightActiveLine(),
    highlightSelectionMatches(),
    autocompletion({ override: [wikilinkComplete], activateOnTyping: true }),
    markdown({ base: markdownLanguage, codeLanguages: languages }),
    syntaxHighlighting(highlight),
    wikilinkPlugin,
    EditorView.lineWrapping,
    theme,
    keymap.of([
      {
        key: 'Mod-s',
        preventDefault: true,
        run: (v) => { onSave(v.state.doc.toString()); return true; },
      },
      ...closeBracketsKeymap,
      ...defaultKeymap,
      ...historyKeymap,
      ...searchKeymap,
      ...foldKeymap,
      indentWithTab,
    ]),
    EditorView.domEventHandlers({
      mousedown(event) {
        const el = event.target.closest?.('.cm-wikilink');
        if (el && (event.ctrlKey || event.metaKey || event.button === 1)) {
          event.preventDefault();
          onOpenLink(el.getAttribute('data-target'));
          return true;
        }
        return false;
      },
    }),
    EditorView.updateListener.of((u) => {
      if (u.docChanged) onChange(u.state.doc.toString());
    }),
    editable.of(EditorView.editable.of(true)),
  ];

  const makeState = (text) => EditorState.create({ doc: text, extensions });
  const view = new EditorView({ parent, state: makeState(doc) });

  return {
    view,
    getDoc: () => view.state.doc.toString(),
    /** Load a different note: fresh state, fresh undo history, no onChange. */
    loadDoc(text) {
      view.setState(makeState(text));
      view.scrollDOM.scrollTop = 0;
    },
    /**
     * Replace the text of the *same* note (e.g. taking the disk version in a
     * conflict). Goes through history so it can be undone, and fires onChange.
     */
    replaceDoc(text) {
      view.dispatch({
        changes: { from: 0, to: view.state.doc.length, insert: text },
      });
    },
    insertAtCursor(text) {
      const { from, to } = view.state.selection.main;
      view.dispatch({
        changes: { from, to, insert: text },
        selection: { anchor: from + text.length },
      });
      view.focus();
    },
    goToLine(line) {
      const n = Math.max(1, Math.min(line, view.state.doc.lines));
      const pos = view.state.doc.line(n).from;
      view.dispatch({
        selection: { anchor: pos },
        effects: EditorView.scrollIntoView(pos, { y: 'center' }),
      });
      view.focus();
    },
    setEditable(on) {
      view.dispatch({ effects: editable.reconfigure(EditorView.editable.of(on)) });
    },
    focus: () => view.focus(),
    destroy: () => view.destroy(),
  };
}


/* ---- preview ----------------------------------------------------------- */

const FRONTMATTER = /^---\r?\n[\s\S]*?\r?\n(?:---|\.\.\.)\r?\n?/;
const FENCE_SPLIT = /(^|\n)(```|~~~)[\s\S]*?\n\2[^\n]*(?=\n|$)/g;

function escapeAttr(text) {
  return text.replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/** Turn [[wikilinks]] into anchors, leaving fenced code alone. */
function linkify(md) {
  const parts = [];
  let last = 0;
  for (const m of md.matchAll(FENCE_SPLIT)) {
    parts.push({ code: false, text: md.slice(last, m.index) });
    parts.push({ code: true, text: m[0] });
    last = m.index + m[0].length;
  }
  parts.push({ code: false, text: md.slice(last) });
  const IMG = /\.(png|jpe?g|gif|webp|svg|bmp|avif)$/i;
  return parts.map((p) => (p.code ? p.text : p.text
    // Obsidian embeds: ![[diagram.png]] or ![[diagram.png|300]]
    .replace(/!\[\[([^\]\n|#]+)(?:\|[^\]\n]*)?\]\]/g, (all, target) => (
      IMG.test(target.trim()) ? `<img src="${escapeAttr(target.trim())}" alt="">` : all))
    .replace(WIKILINK, (_all, target, alias) => {
    const t = target.trim();
    const label = (alias || t).trim();
    return `<a class="wikilink" href="#" data-target="${escapeAttr(t)}">${escapeAttr(label)}</a>`;
  }))).join('');
}

/**
 * Markdown to sanitised HTML for the preview pane.
 *
 * `resolveImage(src)` maps a relative image path in the note to a URL the
 * renderer may load; anything it returns falsy for is dropped. Script,
 * iframes, inline event handlers and javascript: URLs are always removed by
 * DOMPurify, so a hostile note cannot run code in the app.
 */
export function renderMarkdown(text, { resolveImage } = {}) {
  const body = String(text || '').replace(FRONTMATTER, '');
  const raw = marked.parse(linkify(body), { gfm: true, breaks: false, async: false });
  const clean = DOMPurify.sanitize(raw, {
    ADD_ATTR: ['data-target'],
    FORBID_TAGS: ['style', 'form', 'button', 'textarea', 'select', 'iframe', 'object', 'embed'],
  });
  // Post-processing always runs: its guarantees (no remote images, no form
  // inputs, rel=noopener) must not depend on whether a resolver was passed.
  const tpl = document.createElement('template');
  tpl.innerHTML = clean;
  for (const img of tpl.content.querySelectorAll('img')) {
    const src = img.getAttribute('src') || '';
    if (/^data:image\//i.test(src)) continue;
    // Remote images are dropped on purpose: a tracking pixel in a note would
    // otherwise phone home every time it is previewed.
    const local = !/^[a-z][a-z0-9+.-]*:/i.test(src);
    const mapped = local && resolveImage ? resolveImage(src) : null;
    if (mapped) img.setAttribute('src', mapped);
    else img.remove();
  }
  // GFM task lists: keep the checkbox, but only ever as a read-only marker.
  for (const input of tpl.content.querySelectorAll('input')) {
    if (input.getAttribute('type') !== 'checkbox') input.remove();
    else input.setAttribute('disabled', '');
  }
  for (const a of tpl.content.querySelectorAll('a[href]:not(.wikilink)')) {
    a.setAttribute('rel', 'noopener noreferrer');
  }
  return tpl.innerHTML;
}
