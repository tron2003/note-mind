'use strict';

/**
 * Locates and supervises the Python sidecar.
 *
 * Two very different worlds:
 *   dev       — a .venv or a system interpreter runs `python -m backend`
 *   packaged  — a PyInstaller binary in resources/, no Python on the machine
 *
 * The supervisor restarts the child if it dies unexpectedly, with a backoff
 * and a cap, because a sidecar that silently stops leaves a UI that looks
 * fine and does nothing.
 */

const { spawn } = require('child_process');
const fs = require('fs');
const net = require('net');
const path = require('path');

const MAX_RESTARTS = 3;
const HEALTH_TIMEOUT_MS = 120000;
const LOG_LINES_KEPT = 200;

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

/** The packaged sidecar binary, if this is a packaged build. */
function packagedBinary() {
  const name = process.platform === 'win32'
    ? 'notemind-backend.exe' : 'notemind-backend';
  const candidates = [
    path.join(process.resourcesPath || '', 'backend', name),
    path.join(process.resourcesPath || '', name),
  ];
  return candidates.find((p) => p && fs.existsSync(p)) || null;
}

/** Dev-mode interpreters, most specific first. */
function interpreters(root) {
  const win32 = process.platform === 'win32';
  const venv = win32
    ? path.join(root, '.venv', 'Scripts', 'python.exe')
    : path.join(root, '.venv', 'bin', 'python');
  const list = [];
  if (fs.existsSync(venv)) list.push({ cmd: venv, args: [] });
  if (process.env.NOTEMIND_PYTHON) {
    list.push({ cmd: process.env.NOTEMIND_PYTHON, args: [] });
  }
  if (win32) {
    list.push({ cmd: 'py', args: ['-3'] });
    list.push({ cmd: 'python', args: [] });
  } else {
    list.push({ cmd: 'python3', args: [] });
    list.push({ cmd: 'python', args: [] });
  }
  return list;
}

class Sidecar {
  constructor({ root, token, isPackaged, onLog = () => {}, onExit = () => {} }) {
    this.root = root;
    this.token = token;
    this.isPackaged = isPackaged;
    this.onLog = onLog;
    this.onExit = onExit;
    this.child = null;
    this.port = 0;
    this.logLines = [];
    this.restarts = 0;
    this.stopping = false;
    this.launch = null; // the {cmd, args} that actually worked
  }

  get recentLog() {
    return this.logLines.join('\n');
  }

  record(text) {
    for (const line of String(text).split('\n')) {
      if (!line.trim()) continue;
      this.logLines.push(line);
      this.onLog(line);
    }
    if (this.logLines.length > LOG_LINES_KEPT) {
      this.logLines = this.logLines.slice(-LOG_LINES_KEPT);
    }
  }

  candidates() {
    if (this.isPackaged) {
      const bin = packagedBinary();
      if (!bin) return [];
      return [{ cmd: bin, args: [] }];
    }
    return interpreters(this.root).map(({ cmd, args }) => ({
      cmd, args: [...args, '-m', 'backend'],
    }));
  }

  spawnOnce({ cmd, args }) {
    // A packaged app's root is inside app.asar, which is not a real
    // directory; spawning with it as cwd fails. Run beside the binary.
    const cwd = this.isPackaged ? path.dirname(cmd) : this.root;
    const child = spawn(cmd, [...args, '--port', String(this.port)], {
      cwd,
      env: {
        ...process.env,
        NOTEMIND_TOKEN: this.token,
        PYTHONUNBUFFERED: '1',
        PYTHONIOENCODING: 'utf-8',
      },
      windowsHide: true,
    });
    child.stdout.on('data', (b) => this.record(b.toString()));
    child.stderr.on('data', (b) => this.record(b.toString()));
    return child;
  }

  async healthy(timeoutMs = HEALTH_TIMEOUT_MS) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (this.child && this.child.exitCode !== null) {
        throw new Error(`Backend exited with code ${this.child.exitCode}.`);
      }
      try {
        const res = await fetch(`http://127.0.0.1:${this.port}/health`);
        if (res.ok) return true;
      } catch (_) { /* still booting */ }
      await new Promise((r) => setTimeout(r, 250));
    }
    throw new Error('Backend did not become healthy in time.');
  }

  async start() {
    this.port = await freePort();
    const options = this.candidates();
    if (!options.length) {
      throw new Error(
        'The bundled backend is missing from this installation. '
        + 'Reinstall NoteMind, or run from source with a Python environment.');
    }

    let lastError = null;
    for (const option of options) {
      this.logLines = [];
      try {
        this.child = this.spawnOnce(option);
      } catch (e) {
        lastError = e;
        continue;
      }

      const spawned = await new Promise((resolve) => {
        const ok = () => { cleanup(); resolve(true); };
        const fail = (e) => { lastError = e; cleanup(); resolve(false); };
        const cleanup = () => {
          this.child.off('spawn', ok);
          this.child.off('error', fail);
        };
        this.child.once('spawn', ok);
        this.child.once('error', fail);
      });
      if (!spawned) continue;

      try {
        await this.healthy();
        this.launch = option;
        this.supervise();
        return this.port;
      } catch (e) {
        lastError = e;
        this.kill();
      }
    }

    const how = this.isPackaged
      ? 'The bundled backend failed to start.'
      : 'Checked a .venv in the project, $NOTEMIND_PYTHON, then py/python on '
        + 'PATH.\nInstall dependencies with:\n  pip install -r backend/requirements.txt';
    throw new Error(
      `Could not start the backend.\n\n${lastError ? lastError.message : ''}\n\n`
      + `${how}\n\nLast output:\n${this.recentLog || '(none)'}`);
  }

  /** Restart on unexpected death, up to MAX_RESTARTS. */
  supervise() {
    const child = this.child;
    if (!child) return;
    child.once('exit', async (code, signal) => {
      // The flag lives on the child, not the supervisor: 'exit' arrives
      // after kill() returns, and a shared flag would already be reset,
      // making a deliberate shutdown look like a crash and respawning an
      // orphan backend during app quit.
      if (child.expectedExit || this.stopping) return;
      this.record(`[supervisor] backend exited (code=${code} signal=${signal})`);
      if (this.restarts >= MAX_RESTARTS) {
        this.onExit(new Error(
          `The backend stopped ${this.restarts + 1} times and will not be `
          + `restarted again.\n\nLast output:\n${this.recentLog}`));
        return;
      }
      this.restarts += 1;
      await new Promise((r) => setTimeout(r, 500 * this.restarts));
      try {
        this.child = this.spawnOnce(this.launch);
        await this.healthy(30000);
        this.record(`[supervisor] backend restarted (attempt ${this.restarts})`);
        this.supervise();
      } catch (e) {
        this.onExit(e);
      }
    });
  }

  /** Stop for good (app quit). No restart will follow. */
  shutdown() {
    this.stopping = true;
    this.kill();
  }

  kill() {
    if (!this.child) return;
    this.child.expectedExit = true;
    try {
      if (process.platform === 'win32') {
        // The child may have its own children (uvicorn reloader); /t gets the tree.
        spawn('taskkill', ['/pid', String(this.child.pid), '/f', '/t']);
      } else {
        this.child.kill('SIGTERM');
        const pid = this.child.pid;
        setTimeout(() => { try { process.kill(pid, 'SIGKILL'); } catch (_) {} }, 3000);
      }
    } catch (_) { /* already gone */ }
    this.child = null;
  }
}

module.exports = { Sidecar, freePort, packagedBinary };
