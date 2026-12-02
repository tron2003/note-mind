/**
 * electron-builder configuration.
 *
 *   npm run dist        installers for the current OS into release/
 *   npm run release     same, and publish to GitHub Releases (CI only)
 *
 * The frozen Python sidecar from `npm run build:backend` is shipped as an
 * extra resource at resources/backend/, where electron/sidecar.js looks.
 *
 * Signing is driven entirely by environment variables, so an unsigned local
 * build and a signed CI build use the same file:
 *   Windows  CSC_LINK / CSC_KEY_PASSWORD (a .pfx), or WIN_CSC_LINK
 *   macOS    CSC_LINK / CSC_KEY_PASSWORD (Developer ID .p12), plus
 *            APPLE_ID / APPLE_APP_SPECIFIC_PASSWORD / APPLE_TEAM_ID to notarize
 * With none set, builds are unsigned (fine for testing; users will see an
 * "unknown publisher" warning on Windows and Gatekeeper on macOS).
 */

const fs = require('fs');
const path = require('path');

const backendDir = path.join(__dirname, 'build', 'backend', 'notemind-backend');

// Where releases are published. GitHub Actions sets GITHUB_REPOSITORY, so a
// fork publishes to itself; otherwise NOTEMIND_GH_REPO, then package.json.
const pkgRepo = (require('./package.json').repository || {}).url || '';
const fromPkg = (pkgRepo.match(/github\.com[/:]([^/]+\/[^/.]+)/) || [])[1] || '';
const repo = process.env.GITHUB_REPOSITORY || process.env.NOTEMIND_GH_REPO || fromPkg;
const [owner, name] = repo.split('/');

const notarize = Boolean(process.env.APPLE_ID && process.env.APPLE_TEAM_ID);

module.exports = {
  appId: 'dev.notemind.app',
  productName: 'NoteMind',
  copyright: `Copyright © ${new Date().getFullYear()} Kanish`,
  artifactName: '${productName}-${version}-${os}-${arch}.${ext}',

  directories: {
    output: 'release',
    buildResources: 'build-resources',
  },

  files: [
    'package.json',
    'electron/**',
    'renderer/**',
    '!renderer/editor.src.js',
    '!**/*.map',
  ],

  extraResources: [
    { from: backendDir, to: 'backend', filter: ['**/*'] },
  ],

  asar: true,

  beforePack: async () => {
    if (!fs.existsSync(path.join(backendDir, process.platform === 'win32'
      ? 'notemind-backend.exe' : 'notemind-backend'))) {
      throw new Error('Frozen backend missing. Run `npm run build:backend` first.');
    }
    if (!fs.existsSync(path.join(__dirname, 'renderer', 'dist', 'editor.bundle.js'))) {
      throw new Error('Editor bundle missing. Run `npm run build:editor` first.');
    }
  },

  win: {
    target: [{ target: 'nsis', arch: ['x64'] }],
    icon: 'build-resources/icon.ico',
    // The sidecar is a separate executable; sign it too when a cert exists.
    signExts: ['.exe', '.dll', '.pyd'],
  },
  nsis: {
    oneClick: false,
    perMachine: false,
    allowToChangeInstallationDirectory: true,
    createDesktopShortcut: true,
    createStartMenuShortcut: true,
    // Notes live in the user's vault, never in the install dir; settings and
    // the rebuildable index live in %APPDATA%. Keep them on uninstall so a
    // reinstall does not re-embed the vault from scratch.
    deleteAppDataOnUninstall: false,
  },

  mac: {
    target: [
      { target: 'dmg', arch: ['arm64', 'x64'] },
      // electron-updater on macOS updates from the zip, not the dmg.
      { target: 'zip', arch: ['arm64', 'x64'] },
    ],
    category: 'public.app-category.productivity',
    icon: 'build-resources/icon.png',
    hardenedRuntime: true,
    gatekeeperAssess: false,
    entitlements: 'build-resources/entitlements.mac.plist',
    entitlementsInherit: 'build-resources/entitlements.mac.plist',
    notarize,
  },

  linux: {
    target: [
      { target: 'AppImage', arch: ['x64'] },
      { target: 'deb', arch: ['x64'] },
    ],
    category: 'Office',
    syncDesktopName: true,
    icon: 'build-resources/icon.png',
    maintainer: 'Kanish <kanishm245@gmail.com>',
    synopsis: 'Local-first AI notes: semantic search, Q&A and related notes',
    // The OS keychain on Linux is the Secret Service (GNOME Keyring/KWallet).
    // Without it NoteMind falls back to an owner-only file; recommend, not require.
  },
  deb: {
    recommends: ['gnome-keyring'],
  },

  publish: owner && name
    ? [{ provider: 'github', owner, repo: name, releaseType: 'draft' }]
    : null,
};
