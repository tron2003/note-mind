'use strict';

/**
 * Sidecar supervisor (NFR-5): restart on crash, never on a deliberate stop,
 * give up after the cap. Uses a real child process — a tiny Node HTTP
 * server standing in for the Python backend — because the bugs here are
 * about process lifecycle timing, which a mock would hide.
 */

const { test, describe, afterEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { Sidecar } = require('../../electron/sidecar');

const FAKE_BACKEND = `
const http = require('http');
const port = Number(process.argv[process.argv.indexOf('--port') + 1]);
http.createServer((req, res) => {
  res.writeHead(req.url === '/health' ? 200 : 404, {'Content-Type': 'application/json'});
  res.end('{"ok":true}');
}).listen(port, '127.0.0.1', () => console.log('fake backend up on ' + port));
`;

const script = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'nm-sidecar-')), 'fake.js');
fs.writeFileSync(script, FAKE_BACKEND);

class TestSidecar extends Sidecar {
  candidates() { return [{ cmd: process.execPath, args: [script] }]; }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(pred, ms = 8000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await pred()) return true;
    await sleep(50);
  }
  return false;
}
const healthy = async (port) => {
  try { return (await fetch(`http://127.0.0.1:${port}/health`)).ok; } catch (_) { return false; }
};

let current = null;
afterEach(() => { if (current) current.shutdown(); current = null; });

describe('sidecar supervisor', () => {
  test('starts the backend and reports its port', async () => {
    current = new TestSidecar({ root: process.cwd(), token: 't', isPackaged: false });
    const port = await current.start();
    assert.ok(port > 0);
    assert.ok(await healthy(port));
    assert.match(current.recentLog, /fake backend up/);
  });

  test('restarts the backend after a crash', async () => {
    current = new TestSidecar({ root: process.cwd(), token: 't', isPackaged: false });
    const port = await current.start();
    const firstPid = current.child.pid;
    process.kill(firstPid, 'SIGKILL');
    assert.ok(await until(() => current.restarts === 1 && current.child
      && current.child.pid !== firstPid), 'no restart after crash');
    assert.ok(await until(() => healthy(port)), 'restarted backend not healthy');
  });

  test('a deliberate shutdown is never followed by a restart', async () => {
    current = new TestSidecar({ root: process.cwd(), token: 't', isPackaged: false });
    const port = await current.start();
    const child = current.child;
    const exited = new Promise((r) => child.once('exit', r));
    current.shutdown();
    await exited;
    await sleep(1500);  // longer than the first restart backoff
    assert.equal(current.child, null, 'a new backend was spawned after shutdown');
    assert.equal(current.restarts, 0);
    assert.equal(await healthy(port), false);
    current = null;
  });

  test('gives up after repeated crashes and reports it', async () => {
    let reported = null;
    current = new TestSidecar({
      root: process.cwd(), token: 't', isPackaged: false,
      onExit: (err) => { reported = err; },
    });
    await current.start();
    for (let i = 0; i < 4; i++) {
      const pid = current.child && current.child.pid;
      if (!pid) break;
      process.kill(pid, 'SIGKILL');
      await until(() => reported || (current.child && current.child.pid !== pid), 10000);
      await until(() => reported || (current.child && current.child.exitCode === null
        && current.child.pid !== pid), 10000);
      if (reported) break;
      await sleep(300);
    }
    assert.ok(await until(() => reported, 15000), 'never reported giving up');
    assert.match(String(reported.message), /will not be restarted/);
  });

  test('a missing packaged binary fails with a clear message', async () => {
    const s = new Sidecar({ root: process.cwd(), token: 't', isPackaged: true });
    await assert.rejects(() => s.start(), /bundled backend is missing/);
  });
});
