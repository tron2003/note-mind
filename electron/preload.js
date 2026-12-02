'use strict';

const { contextBridge, ipcRenderer } = require('electron');

/**
 * The renderer has no Node. It gets a fixed, enumerated surface: where the
 * backend is, a folder picker, two shell helpers, and two inbound channels.
 * Nothing here takes a path from page content and runs it.
 */
contextBridge.exposeInMainWorld('notemind', {
  backendInfo: () => ipcRenderer.invoke('backend-info'),
  pickVault: () => ipcRenderer.invoke('pick-vault'),
  reveal: (absPath) => ipcRenderer.invoke('reveal', absPath),
  openLogs: () => ipcRenderer.invoke('open-logs'),
  backendLog: () => ipcRenderer.invoke('backend-log'),

  /** Menu accelerators arrive here; the renderer owns the actual behaviour. */
  onMenu: (handler) => {
    ipcRenderer.on('menu', (_event, action) => handler(action));
  },
  /** Main asks us to save before the window closes; reply with flushDone. */
  onFlushRequest: (handler) => {
    ipcRenderer.on('flush-request', () => handler());
  },
  flushDone: (payload) => ipcRenderer.send('flush-done', payload),

  /** Auto-update progress from electron-updater. */
  onUpdate: (handler) => {
    ipcRenderer.on('update', (_event, info) => handler(info));
  },
  installUpdate: () => ipcRenderer.invoke('install-update'),

  /** The supervisor gave up restarting the sidecar. */
  onBackendDown: (handler) => {
    ipcRenderer.on('backend-down', (_event, message) => handler(message));
  },

  platform: process.platform,
});
