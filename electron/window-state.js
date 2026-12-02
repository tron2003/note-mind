'use strict';

/** Remembers window geometry between launches, defensively. */

const { screen } = require('electron');
const fs = require('fs');
const path = require('path');

const DEFAULTS = { width: 1420, height: 900, maximized: false };

function filePath(app) {
  return path.join(app.getPath('userData'), 'window-state.json');
}

/**
 * A saved position can point at a monitor that no longer exists — undocking
 * a laptop is enough. Anything not intersecting a current display falls back
 * to letting the OS place the window.
 */
function onScreen(bounds) {
  if (!bounds || bounds.x == null || bounds.y == null) return false;
  return screen.getAllDisplays().some(({ workArea: a }) => (
    bounds.x < a.x + a.width && bounds.x + bounds.width > a.x
    && bounds.y < a.y + a.height && bounds.y + bounds.height > a.y
  ));
}

function load(app) {
  let saved = {};
  try {
    saved = JSON.parse(fs.readFileSync(filePath(app), 'utf8'));
  } catch (_) { /* first run, or the file was corrupted */ }

  const out = {
    width: Number(saved.width) || DEFAULTS.width,
    height: Number(saved.height) || DEFAULTS.height,
    maximized: Boolean(saved.maximized),
  };
  if (onScreen(saved)) {
    out.x = saved.x;
    out.y = saved.y;
  }
  return out;
}

/** Persists on move/resize (debounced) and on close. */
function track(app, win) {
  let timer = null;

  const save = () => {
    try {
      const maximized = win.isMaximized();
      // Normal bounds, not current: saving a maximized window's bounds means
      // un-maximizing restores to fullscreen size.
      const bounds = win.getNormalBounds ? win.getNormalBounds() : win.getBounds();
      fs.writeFileSync(
        filePath(app),
        JSON.stringify({ ...bounds, maximized }, null, 2),
      );
    } catch (_) { /* geometry is a convenience, never fail the app over it */ }
  };

  const debounced = () => {
    clearTimeout(timer);
    timer = setTimeout(save, 400);
  };

  win.on('resize', debounced);
  win.on('move', debounced);
  win.on('maximize', debounced);
  win.on('unmaximize', debounced);
  win.on('close', () => { clearTimeout(timer); save(); });
}

module.exports = { load, track };
