'use strict';

/**
 * Renderer unit tests: run with `node --test tests/js`.
 *
 * The preview sanitiser gets the most attention: a note is untrusted input
 * (it may have been synced from anywhere), and the preview renders it as
 * HTML inside a window that holds the backend token.
 */

const { test, describe, before } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const ROOT = path.resolve(__dirname, '..', '..');
const BUNDLE = path.join(ROOT, 'renderer', 'dist', 'editor.bundle.js');

let window;

before(() => {
  if (!fs.existsSync(BUNDLE)) {
    throw new Error('Build the editor bundle first: npm run build:editor');
  }
  const dom = new JSDOM('<!doctype html><html><body></body></html>', {
    runScripts: 'outside-only',
    url: 'http://127.0.0.1/',
  });
  window = dom.window;
  // localStorage is used by tree.js; jsdom provides it for http origins.
  window.eval(fs.readFileSync(BUNDLE, 'utf8'));
  for (const f of ['ui.js', 'tree.js', 'graph.js']) {
    window.eval(fs.readFileSync(path.join(ROOT, 'renderer', f), 'utf8')
      // Top-level const declarations do not become window properties.
      .replace(/^const (UI|Tree|Switcher|Graph) =/gm, 'window.$1 ='));
  }
});

const render = (md, opts) => window.NoteMindEditor.renderMarkdown(md, opts);
const frag = (html) => {
  const t = window.document.createElement('template');
  t.innerHTML = html;
  return t.content;
};

describe('preview sanitiser', () => {
  test('strips script tags', () => {
    const html = render('hello\n\n<script>window.pwned = 1</script>');
    assert.equal(frag(html).querySelector('script'), null);
  });

  test('strips inline event handlers', () => {
    const html = render('<img src="x.png" onerror="alert(1)">\n<b onclick="x()">b</b>',
      { resolveImage: (s) => `http://127.0.0.1/asset?src=${s}` });
    assert.ok(!/onerror|onclick/i.test(html), html);
  });

  test('neutralises javascript: links', () => {
    const html = render('[click](javascript:alert(1)) <a href="javascript:x()">y</a>');
    assert.ok(!/javascript:/i.test(html), html);
  });

  test('removes iframes, objects, forms and style', () => {
    const html = render('<iframe src="https://x"></iframe><object></object>'
      + '<form><button>x</button></form><style>body{}</style>');
    const f = frag(html);
    for (const tag of ['iframe', 'object', 'form', 'button', 'style']) {
      assert.equal(f.querySelector(tag), null, tag);
    }
  });

  test('drops remote images (no tracking pixels)', () => {
    const html = render('![t](https://tracker.example/p.gif)',
      { resolveImage: () => 'http://127.0.0.1/asset' });
    assert.equal(frag(html).querySelector('img'), null);
  });

  test('keeps inline data images', () => {
    const html = render('![d](data:image/png;base64,iVBORw0KGgo=)',
      { resolveImage: () => null });
    assert.ok(frag(html).querySelector('img[src^="data:image/png"]'));
  });

  test('maps relative and embedded images through resolveImage', () => {
    const seen = [];
    const html = render('![a](img/a.png)\n\n![[diagram.png]]', {
      resolveImage: (s) => { seen.push(s); return `http://127.0.0.1/asset?src=${s}`; },
    });
    assert.deepEqual(seen.sort(), ['diagram.png', 'img/a.png']);
    assert.equal(frag(html).querySelectorAll('img').length, 2);
  });

  test('task list checkboxes survive but are read-only', () => {
    const f = frag(render('- [x] done\n- [ ] todo'));
    const boxes = f.querySelectorAll('input[type=checkbox]');
    assert.equal(boxes.length, 2);
    for (const b of boxes) assert.ok(b.hasAttribute('disabled'));
  });

  test('non-checkbox inputs are removed', () => {
    const f = frag(render('<input type="text" value="x"><input type="password">'));
    assert.equal(f.querySelector('input'), null);
  });
});

describe('preview markdown', () => {
  test('wikilinks become clickable anchors with their target', () => {
    const f = frag(render('See [[Kafka Ingest]] and [[Postgres|the db]].'));
    const links = [...f.querySelectorAll('a.wikilink')];
    assert.deepEqual(links.map((a) => a.dataset.target), ['Kafka Ingest', 'Postgres']);
    assert.equal(links[1].textContent, 'the db');
  });

  test('wikilinks inside code fences are left as text', () => {
    const f = frag(render('```\n[[Not A Link]]\n```'));
    assert.equal(f.querySelector('a.wikilink'), null);
    assert.ok(f.querySelector('code').textContent.includes('[[Not A Link]]'));
  });

  test('frontmatter is not rendered', () => {
    const html = render('---\ntitle: Secret\ntags: [a]\n---\n# Heading\n');
    assert.ok(!html.includes('tags:'), html);
    assert.ok(frag(html).querySelector('h1'));
  });

  test('wikilink targets are attribute-escaped', () => {
    const f = frag(render('[[a" onmouseover="x]]'));
    const a = f.querySelector('a.wikilink');
    assert.ok(a);
    assert.equal(a.getAttribute('onmouseover'), null);
  });

  test('external links get noopener', () => {
    const a = frag(render('[x](https://example.com)')).querySelector('a');
    assert.equal(a.getAttribute('rel'), 'noopener noreferrer');
  });
});

describe('quick switcher ranking', () => {
  const files = [
    { name: 'Kafka Ingest', path: 'Kafka Ingest.md', dir: '' },
    { name: 'Ingest Roadmap', path: 'plans/Ingest Roadmap.md', dir: 'plans' },
    { name: 'Sourdough', path: 'cooking/Sourdough.md', dir: 'cooking' },
    { name: 'Notes', path: 'kafka/Notes.md', dir: 'kafka' },
  ];

  test('prefix beats substring beats subsequence', () => {
    const r = Array.from(window.Switcher.rank('ingest', files), (f) => f.name);
    assert.deepEqual(r.slice(0, 2), ['Ingest Roadmap', 'Kafka Ingest']);
  });

  test('subsequence matching', () => {
    const r = Array.from(window.Switcher.rank('srdgh', files), (f) => f.name);
    assert.deepEqual(r, ['Sourdough']);
  });

  test('path matches rank below name matches', () => {
    const r = Array.from(window.Switcher.rank('kafka', files), (f) => f.name);
    assert.deepEqual(r, ['Kafka Ingest', 'Notes']);
  });

  test('no match returns nothing', () => {
    assert.equal(window.Switcher.rank('zzzz', files).length, 0);
  });
});

describe('tree', () => {
  test('builds nested folders, including empty ones', () => {
    const root = window.Tree._buildTree(
      [{ name: 'a', path: 'x/y/a.md', dir: 'x/y' }, { name: 'b', path: 'b.md', dir: '' }],
      ['empty', 'x'],
    );
    assert.deepEqual(Array.from(root.folders.keys()).sort(), ['empty', 'x']);
    assert.equal(root.folders.get('x').folders.get('y').files[0].name, 'a');
    assert.equal(root.files[0].name, 'b');
  });

  test('render honours the filter and reports the count', () => {
    const host = window.document.createElement('div');
    const files = [
      { name: 'alpha', path: 'alpha.md', dir: '' },
      { name: 'beta', path: 'sub/beta.md', dir: 'sub' },
    ];
    const n = window.Tree.render(host, { files, folders: ['sub'], filter: 'bet',
      onOpen() {} });
    assert.equal(n, 1);
    assert.equal(host.querySelectorAll('.file').length, 1);
  });

  test('marks the active note', () => {
    const host = window.document.createElement('div');
    window.Tree.render(host, {
      files: [{ name: 'a', path: 'a.md', dir: '' }], folders: [],
      activePath: 'a.md', onOpen() {},
    });
    assert.ok(host.querySelector('.file.active'));
  });
});

describe('graph neighbourhood', () => {
  const data = {
    nodes: [1, 2, 3, 4, 5].map((id) => ({ id, title: `n${id}`, path: `${id}.md` })),
    edges: [{ source: 1, target: 2 }, { source: 2, target: 3 }, { source: 3, target: 4 }],
  };

  test('local view keeps two hops', () => {
    const sub = window.Graph._neighbourhood(data, 1, 2);
    assert.deepEqual(Array.from(sub.nodes, (n) => n.id).sort(), [1, 2, 3]);
    assert.equal(sub.edges.length, 2);
  });

  test('unknown focus returns everything', () => {
    assert.equal(window.Graph._neighbourhood(data, 99, 2).nodes.length, 5);
  });
});
