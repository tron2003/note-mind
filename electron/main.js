'use strict';

/**
 * Electron main process.
 *
 * Responsibilities, in order of importance: keep exactly one instance alive,
 * own the Python sidecar's lifecycle, and never leave an orphaned backend
 * process holding a lock on someone's index.
 */

const { app, BrowserWindow, Menu, dialog, ipcMain, shell } = require('electron');
const crypto = require('crypto');
const path = require('path');

const { Sidecar } = require('./sidecar');
const windowState = require('./window-state');

const ROOT = path.join(__dirname, '..');
const TOKEN = crypto.randomBytes(24).toString('base64url');

let sidecar = null;
let win = null;
let closeAllowed = false;
let updater = null;

/* ---- single instance --------------------------------------------------- */
// Two instances would race on the same SQLite index and both run a file
// watcher over the same vault.
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.focus();
  });
  main();
}

/* ---- window ------------------------------------------------------------ */
function createWindow() {
  const geometry = windowState.load(app);

  win = new BrowserWindow({
    ...geometry,
    minWidth: 900,
    minHeight: 600,
    show: false,
    backgroundColor: '#14161a',
    title: 'NoteMind',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      // The preload only uses contextBridge and ipcRenderer, both of which
      // work sandboxed; keep the renderer as locked down as Chromium allows.
      sandbox: true,
      spellcheck: true,
    },
  });

  if (geometry.maximized) win.maximize();
  windowState.track(app, win);

  win.loadFile(path.join(ROOT, 'renderer', 'index.html'));
  win.once('ready-to-show', () => win.show());
  win.on('closed', () => { win = null; });
  win.on('close', (event) => {
    if (closeAllowed) return;
    event.preventDefault();
    flushThenClose();
  });

  // External links go to the real browser; nothing navigates this window away
  // from the local app shell.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (!url.startsWith('file://')) {
      event.preventDefault();
      if (/^https?:\/\//i.test(url)) shell.openExternal(url);
    }
  });
  win.webContents.on('render-process-gone', (_e, details) => {
    dialog.showErrorBox(
      'NoteMind stopped responding',
      `The window process ended (${details.reason}). Reopen the app; your `
      + 'notes are files on disk and are unaffected.');
  });

  buildMenu();
}

function send(channel, payload) {
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload);
}

function buildMenu() {
  const isMac = process.platform === 'darwin';
  const template = [
    ...(isMac ? [{ role: 'appMenu' }] : []),
    {
      label: 'File',
      submenu: [
        {
          label: 'New Note',
          accelerator: 'CmdOrCtrl+N',
          click: () => send('menu', 'new-note'),
        },
        {
          label: 'New Folder',
          accelerator: 'CmdOrCtrl+Shift+N',
          click: () => send('menu', 'new-folder'),
        },
        {
          label: 'Rename Note…',
          accelerator: 'F2',
          click: () => send('menu', 'rename'),
        },
        {
          label: 'Open Vault…',
          accelerator: 'CmdOrCtrl+O',
          click: () => send('menu', 'open-vault'),
        },
        {
          label: 'Save',
          accelerator: 'CmdOrCtrl+S',
          click: () => send('menu', 'save'),
        },
        { type: 'separator' },
        {
          label: 'Settings…',
          accelerator: 'CmdOrCtrl+,',
          click: () => send('menu', 'settings'),
        },
        { type: 'separator' },
        isMac ? { role: 'close' } : { role: 'quit' },
      ],
    },
    { role: 'editMenu' },
    {
      label: 'Go',
      submenu: [
        {
          label: 'Quick Switch',
          accelerator: 'CmdOrCtrl+P',
          click: () => send('menu', 'quick-switch'),
        },
        {
          label: 'Graph',
          accelerator: 'CmdOrCtrl+G',
          click: () => send('menu', 'graph'),
        },
        {
          label: 'Search Notes',
          accelerator: 'CmdOrCtrl+Shift+F',
          click: () => send('menu', 'search'),
        },
        {
          label: 'Ask a Question',
          accelerator: 'CmdOrCtrl+Shift+A',
          click: () => send('menu', 'ask'),
        },
      ],
    },
    {
      label: 'View',
      submenu: [
        {
          label: 'Toggle Preview',
          accelerator: 'CmdOrCtrl+E',
          click: () => send('menu', 'toggle-preview'),
        },
        { type: 'separator' },
        ...(app.isPackaged ? [] : [{ role: 'reload' }, { role: 'forceReload' }]),
        { role: 'toggleDevTools' },
        { type: 'separator' },
        { role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' },
        { type: 'separator' },
        { role: 'togglefullscreen' },
      ],
    },
    {
      label: 'Help',
      submenu: [
        {
          label: 'Open Log Folder',
          click: () => shell.openPath(path.join(app.getPath('userData'), 'logs')),
        },
        {
          label: 'Copy Diagnostics',
          click: () => send('menu', 'diagnostics'),
        },
        {
          label: 'Check for Updates…',
          enabled: app.isPackaged,
          click: () => checkForUpdates(true),
        },
        { type: 'separator' },
        {
          label: 'About NoteMind',
          click: () => dialog.showMessageBox(win, {
            type: 'info',
            title: 'About NoteMind',
            message: `NoteMind ${app.getVersion()}`,
            detail: `Electron ${process.versions.electron}\n`
              + `Chromium ${process.versions.chrome}\n`
              + `Node ${process.versions.node}`,
          }),
        },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

/* ---- ipc --------------------------------------------------------------- */
ipcMain.handle('backend-info', () => ({
  port: sidecar ? sidecar.port : 0,
  token: TOKEN,
  version: app.getVersion(),
  packaged: app.isPackaged,
}));

ipcMain.handle('pick-vault', async () => {
  const res = await dialog.showOpenDialog(win, {
    title: 'Choose your vault folder',
    properties: ['openDirectory', 'createDirectory'],
  });
  return res.canceled ? null : res.filePaths[0];
});

ipcMain.handle('reveal', async (_e, absPath) => shell.showItemInFolder(absPath));

ipcMain.handle('open-logs', async () => (
  shell.openPath(path.join(app.getPath('userData'), 'logs'))));

ipcMain.handle('backend-log', () => (sidecar ? sidecar.recentLog : ''));

ipcMain.handle('install-update', () => {
  if (!updater) return;
  closeAllowed = true;
  shutdown();
  updater.quitAndInstall();
});

/* ---- close: flush unsaved edits first ---------------------------------- */
// beforeunload cannot await a network save, so autosave's debounce window
// would otherwise be lost on close. Ask the renderer to save, wait for it
// (bounded), and only then let the window go.
let flushing = false;
async function flushThenClose(quitAfter = false) {
  if (flushing) return;
  if (!win) { closeAllowed = true; if (quitAfter) app.quit(); return; }
  flushing = true;
  const result = await new Promise((resolve) => {
    const timer = setTimeout(() => resolve({ timeout: true }), 5000);
    ipcMain.once('flush-done', (_e, payload) => {
      clearTimeout(timer);
      resolve(payload || {});
    });
    send('flush-request');
  });
  flushing = false;
  if (result.unsaved || result.timeout) {
    const choice = await dialog.showMessageBox(win, {
      type: 'warning',
      title: 'Unsaved changes',
      message: result.timeout
        ? 'NoteMind could not confirm your last edit was saved.'
        : `"${result.path}" has changes that could not be saved.`,
      detail: 'If you close now, those changes are lost.',
      buttons: ['Keep editing', 'Close anyway'],
      defaultId: 0,
      cancelId: 0,
    });
    if (choice.response === 0) return;
  }
  closeAllowed = true;
  if (quitAfter) app.quit();
  else if (win) win.close();
}

/* ---- auto-update ------------------------------------------------------- */
// Releases are published to GitHub Releases by CI; electron-updater reads
// latest*.yml from there. Disabled for unpackaged runs and when
// NOTEMIND_DISABLE_UPDATES is set (managed machines, tests).
function setupUpdater() {
  if (!app.isPackaged || process.env.NOTEMIND_DISABLE_UPDATES) return;
  try {
    ({ autoUpdater: updater } = require('electron-updater'));
  } catch (e) {
    console.warn('electron-updater unavailable:', e.message);
    return;
  }
  updater.autoDownload = true;
  updater.autoInstallOnAppQuit = true;
  updater.on('update-downloaded', (info) => {
    send('update', { state: 'downloaded', version: info.version });
  });
  updater.on('error', (err) => console.warn('update check failed:', err && err.message));
  checkForUpdates(false);
  setInterval(() => checkForUpdates(false), 6 * 60 * 60 * 1000).unref();
}

async function checkForUpdates(interactive) {
  if (!updater) {
    if (interactive) {
      dialog.showMessageBox(win, { type: 'info', message: 'Updates are disabled in this build.' });
    }
    return;
  }
  try {
    const res = await updater.checkForUpdates();
    if (interactive) {
      const latest = res && res.updateInfo && res.updateInfo.version;
      dialog.showMessageBox(win, {
        type: 'info',
        message: latest && latest !== app.getVersion()
          ? `Downloading NoteMind ${latest}. You will be asked to restart when it is ready.`
          : `NoteMind ${app.getVersion()} is the latest version.`,
      });
    }
  } catch (e) {
    if (interactive) {
      dialog.showMessageBox(win, {
        type: 'warning', message: 'Could not check for updates.', detail: String(e.message || e),
      });
    }
  }
}

/* ---- lifecycle --------------------------------------------------------- */
function fatal(error) {
  const message = String((error && error.message) || error);
  const choice = dialog.showMessageBoxSync({
    type: 'error',
    title: 'NoteMind could not start',
    message: 'The backend did not start.',
    detail: message.slice(0, 4000),
    buttons: ['Open Log Folder', 'Quit'],
    defaultId: 1,
  });
  if (choice === 0) shell.openPath(path.join(app.getPath('userData'), 'logs'));
  app.exit(1);
}

async function main() {
  await app.whenReady();

  sidecar = new Sidecar({
    root: ROOT,
    token: TOKEN,
    isPackaged: app.isPackaged,
    onLog: (line) => process.stdout.write(`[backend] ${line}\n`),
    onExit: (error) => {
      send('backend-down', String((error && error.message) || error));
    },
  });

  try {
    await sidecar.start();
  } catch (error) {
    fatal(error);
    return;
  }

  createWindow();
  setupUpdater();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
}

function shutdown() {
  if (sidecar) sidecar.shutdown();
}

app.on('window-all-closed', () => {
  shutdown();
  if (process.platform !== 'darwin') app.quit();
});
app.on('before-quit', (event) => {
  // Quit (Cmd+Q, File > Quit, an update install) must flush before the
  // backend is stopped, or the final save would go to a dead process.
  if (!closeAllowed && win) {
    event.preventDefault();
    flushThenClose(true);
    return;
  }
  shutdown();
});
app.on('will-quit', shutdown);
process.on('exit', shutdown);
process.on('SIGINT', () => { shutdown(); app.exit(0); });
process.on('SIGTERM', () => { shutdown(); app.exit(0); });
process.on('uncaughtException', (error) => {
  console.error('uncaught exception in main process:', error);
  shutdown();
  fatal(error);
});
