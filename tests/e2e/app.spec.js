'use strict';

/**
 * End-to-end: the real Electron app, the real Python sidecar, a real vault
 * on disk. Only the model endpoint is fake (tests/e2e/fake-openai.js).
 *
 * Covers PRD acceptance criterion 3 (open a vault, edit and save, search,
 * ask) plus the v1.0 behaviours most likely to regress: conflicts, rename
 * with link rewrite, preview, quick switcher, graph and flush-on-close.
 */

const { test, expect, _electron: electron } = require('@playwright/test');
const fs = require('fs');
const os = require('os');
const path = require('path');
const fake = require('./fake-openai');

const ROOT = path.resolve(__dirname, '..', '..');
const MOD = process.platform === 'darwin' ? 'Meta' : 'Control';

const NOTES = {
  'Kafka Ingest.md': '# Kafka Ingest\n\nThe ingest service consumes Kafka topics and writes '
    + 'rows into Postgres.\n\n## Backpressure\n\nWhen Postgres lags the consumer pauses '
    + 'partitions rather than buffering.\n',
  'Postgres Schema.md': '# Postgres Schema\n\nPostgres stores the ingest rows, partitioned '
    + 'by day. The Kafka consumer writes here in batches.\n',
  'Roadmap.md': '# Roadmap\n\nQ3 is about ingest reliability. See [[Kafka Ingest]].\n',
  'cooking/Sourdough.md': '# Sourdough\n\nFeed the starter twice a day.\n',
};

function makeVault(dir) {
  for (const [rel, body] of Object.entries(NOTES)) {
    const p = path.join(dir, rel);
    fs.mkdirSync(path.dirname(p), { recursive: true });
    fs.writeFileSync(p, body);
  }
}

/** Where backend/config.py looks on each OS, given our env overrides. */
function configDir(home) {
  if (process.platform === 'win32') return path.join(home, 'appdata', 'NoteMind');
  if (process.platform === 'darwin') {
    return path.join(home, 'Library', 'Application Support', 'NoteMind');
  }
  return path.join(home, 'config', 'NoteMind');
}

async function launch(home, vault, server) {
  const cfgDir = configDir(home);
  fs.mkdirSync(cfgDir, { recursive: true });
  fs.writeFileSync(path.join(cfgDir, 'config.json'), JSON.stringify({
    config_version: 2,
    vault_path: vault,
    llm: { kind: 'openai', base_url: server.url, model: 'fake-chat', max_retries: 1 },
    embeddings: { kind: 'openai', base_url: server.url, model: 'fake-embed', batch_size: 32 },
  }));

  // NOTEMIND_E2E_EXECUTABLE points at a packaged build (release/*-unpacked
  // binary or the .app's executable). Then the app runs exactly as shipped:
  // asar, frozen Python sidecar, no Python on PATH required.
  const packaged = process.env.NOTEMIND_E2E_EXECUTABLE;
  const args = packaged ? [] : [ROOT];
  if (process.platform === 'linux') args.push('--no-sandbox');
  const app = await electron.launch({
    ...(packaged ? { executablePath: packaged } : {}),
    args,
    env: {
      ...process.env,
      HOME: home,
      USERPROFILE: home,
      APPDATA: path.join(home, 'appdata'),
      XDG_CONFIG_HOME: path.join(home, 'config'),
      NOTEMIND_SECRETS: 'memory',
      NOTEMIND_DISABLE_UPDATES: '1',
      ELECTRON_DISABLE_SECURITY_WARNINGS: '1',
    },
    timeout: 90000,
  });
  const win = await app.firstWindow();
  await win.waitForSelector('#app:not([hidden])', { timeout: 90000 });
  return { app, win };
}

async function waitIndexed(win, notes) {
  await expect(win.locator('#index-pill')).toHaveText(
    new RegExp(`${notes} notes · (\\d+)/\\1 embedded`), { timeout: 60000 });
}

async function openFromTree(win, name) {
  await win.locator('#file-tree .file', { hasText: new RegExp(`^${name}$`) }).click();
  await expect(win.locator('#note-path')).toContainText(name);
}

async function typeAtEnd(win, text) {
  await win.locator('.cm-content').click();
  await win.keyboard.press(`${MOD}+End`);
  await win.keyboard.type(text);
}

let server;
let home;
let vault;
let app;
let win;

test.describe.configure({ mode: 'serial' });

test.beforeAll(async () => {
  server = await fake.start();
  home = fs.mkdtempSync(path.join(os.tmpdir(), 'notemind-e2e-'));
  vault = path.join(home, 'vault');
  makeVault(vault);
  ({ app, win } = await launch(home, vault, server));
  await waitIndexed(win, 4);
});

test.afterAll(async () => {
  if (app) await app.close().catch(() => {});
  if (server) await server.close();
  if (home) fs.rmSync(home, { recursive: true, force: true });
});

test('opens the vault and shows a folder tree', async () => {
  await expect(win.locator('#vault-name')).toHaveText('vault');
  await expect(win.locator('#file-tree .folder-row', { hasText: 'cooking' })).toBeVisible();
  await expect(win.locator('#file-tree .file')).toHaveCount(4);
});

test('only the active side tab is visible', async () => {
  await expect(win.locator('#tab-related')).toBeVisible();
  for (const id of ['#tab-links', '#tab-search', '#tab-ask']) {
    await expect(win.locator(id)).toBeHidden();
  }
  await win.locator('.tab[data-tab="search"]').click();
  await expect(win.locator('#tab-search')).toBeVisible();
  await expect(win.locator('#tab-related')).toBeHidden();
  await win.locator('.tab[data-tab="related"]').click();
});

test('edits and saves a note to disk', async () => {
  await openFromTree(win, 'Postgres Schema');
  await typeAtEnd(win, '\nAdded from the e2e test.');
  await win.keyboard.press(`${MOD}+s`);
  await expect(win.locator('#save-state')).toHaveText(/saved|^$/, { timeout: 10000 });
  await expect.poll(() => fs.readFileSync(path.join(vault, 'Postgres Schema.md'), 'utf8'))
    .toContain('Added from the e2e test.');
});

test('opening a note does not rewrite it', async () => {
  const file = path.join(vault, 'Roadmap.md');
  const before = fs.statSync(file).mtimeMs;
  await openFromTree(win, 'Roadmap');
  await win.waitForTimeout(2000);  // longer than the autosave debounce
  expect(fs.statSync(file).mtimeMs).toBe(before);
});

test('undo does not cross notes', async () => {
  await openFromTree(win, 'Kafka Ingest');
  await win.locator('.cm-content').click();
  await win.keyboard.press(`${MOD}+z`);
  await win.keyboard.press(`${MOD}+z`);
  await expect(win.locator('.cm-content')).toContainText('Backpressure');
  await expect(win.locator('.cm-content')).not.toContainText('Feed the starter');
});

test('hybrid search finds a note and jumps to it', async () => {
  await win.locator('.tab[data-tab="search"]').click();
  await win.locator('#search-input').fill('backpressure partitions');
  const hit = win.locator('#search-list .card .title', { hasText: 'Kafka Ingest' }).first();
  await expect(hit).toBeVisible({ timeout: 15000 });
  await expect(win.locator('#search-meta')).toContainText('semantic');
  await hit.click();
  await expect(win.locator('#note-path')).toContainText('Kafka Ingest');
});

test('asks a question and gets a cited, clickable answer', async () => {
  await openFromTree(win, 'Roadmap');
  await win.locator('.tab[data-tab="ask"]').click();
  await win.locator('#ask-input').fill('How does ingest handle backpressure?');
  await win.locator('#ask-send').click();
  const answer = win.locator('.msg.bot').last();
  await expect(answer).toContainText('Backpressure pauses', { timeout: 30000 });
  await expect(answer.locator('.sources .src').first()).toBeVisible();
  expect(server.calls.lastPrompt).toContain('[1]');
  await answer.locator('.cite').first().click();
  await expect(win.locator('#note-path')).not.toHaveText('Roadmap.md');
});

test('preview renders markdown and follows wikilinks', async () => {
  await openFromTree(win, 'Roadmap');
  await win.locator('#btn-preview').click();
  await expect(win.locator('#preview h1')).toHaveText('Roadmap');
  await win.locator('#preview a.wikilink', { hasText: 'Kafka Ingest' }).click();
  await expect(win.locator('#note-path')).toContainText('Kafka Ingest');
  await win.locator('#btn-preview').click();
  await expect(win.locator('#editor')).toBeVisible();
});

test('quick switcher jumps to a note', async () => {
  await win.locator('.cm-content').click();
  await win.keyboard.press(`${MOD}+p`);
  const input = win.locator('dialog.switcher input');
  await expect(input).toBeVisible();
  await input.fill('sourd');
  await win.keyboard.press('Enter');
  await expect(win.locator('#note-path')).toHaveText('cooking/Sourdough.md');
});

test('graph view opens', async () => {
  await win.locator('#btn-graph').click();
  await expect(win.locator('dialog.modal-graph .graph-count')).toContainText('notes');
  await win.locator('dialog.modal-graph .graph-close').click();
  await expect(win.locator('dialog.modal-graph')).toHaveCount(0);
});

test('rename through the tree rewrites links', async () => {
  await win.locator('#file-tree .file', { hasText: /^Kafka Ingest$/ })
    .click({ button: 'right' });
  await win.locator('.ctx-menu .ctx-item', { hasText: 'Rename' }).click();
  const input = win.locator('dialog.modal input[type=text]');
  await input.fill('Kafka Pipeline');
  await win.keyboard.press('Enter');
  await win.locator('dialog.modal button', { hasText: 'Update links' }).click();
  await expect.poll(() => fs.existsSync(path.join(vault, 'Kafka Pipeline.md'))).toBe(true);
  expect(fs.existsSync(path.join(vault, 'Kafka Ingest.md'))).toBe(false);
  await expect.poll(() => fs.readFileSync(path.join(vault, 'Roadmap.md'), 'utf8'))
    .toContain('[[Kafka Pipeline]]');
});

test('an external edit raises a conflict instead of being overwritten', async () => {
  await openFromTree(win, 'Sourdough');
  // Simulate Obsidian saving the same note while it is open here.
  fs.writeFileSync(path.join(vault, 'cooking', 'Sourdough.md'),
    '# Sourdough\n\nEdited in another app.\n');
  await typeAtEnd(win, '\nmine');
  await win.keyboard.press(`${MOD}+s`);
  const dlg = win.locator('dialog.modal', { hasText: 'changed outside NoteMind' });
  await expect(dlg).toBeVisible({ timeout: 10000 });
  expect(fs.readFileSync(path.join(vault, 'cooking', 'Sourdough.md'), 'utf8'))
    .toContain('Edited in another app.');
  await dlg.locator('button', { hasText: 'Use the disk version' }).click();
  await expect(win.locator('.cm-content')).toContainText('Edited in another app.');
});

test('settings say whether data leaves the machine', async () => {
  await win.locator('#btn-settings').click();
  await expect(win.locator('#llm-where')).toContainText('Local');
  await win.locator('#llm-base').fill('https://openrouter.ai/api/v1');
  await expect(win.locator('#llm-where')).toContainText('Remote');
  await expect(win.locator('#llm-where')).toContainText('openrouter.ai');
  await win.locator('#settings button[value="cancel"]').click();
  await expect(win.locator('#settings')).not.toBeVisible();
});

test('closing right after typing still saves', async () => {
  await openFromTree(win, 'Postgres Schema');
  await typeAtEnd(win, '\nTyped just before closing.');
  await app.close();
  app = null;
  expect(fs.readFileSync(path.join(vault, 'Postgres Schema.md'), 'utf8'))
    .toContain('Typed just before closing.');
});
