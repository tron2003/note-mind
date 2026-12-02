#!/usr/bin/env node
'use strict';

/**
 * Fails if the version is not the same everywhere it is written.
 *
 *   node scripts/check-version.js            compare the files
 *   node scripts/check-version.js v1.2.3     also require this tag to match
 *
 * CI runs it on every push, and on release tags with the tag name, so a
 * release can never ship with package.json saying one thing and the
 * backend's /version saying another.
 */

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const found = {
  'package.json': JSON.parse(read('package.json')).version,
  'backend/version.py': (read('backend/version.py').match(/__version__\s*=\s*"([^"]+)"/) || [])[1],
  'pyproject.toml': (read('pyproject.toml').match(/^version\s*=\s*"([^"]+)"/m) || [])[1],
  'CHANGELOG.md': (read('CHANGELOG.md').match(/^## \[(\d+\.\d+\.\d+[^\]]*)\]/m) || [])[1],
};

const tag = process.argv[2] || (process.env.GITHUB_REF_TYPE === 'tag' ? process.env.GITHUB_REF_NAME : '');
if (tag) found[`git tag ${tag}`] = tag.replace(/^v/, '');

const versions = new Set(Object.values(found));
for (const [where, v] of Object.entries(found)) console.log(`${where.padEnd(24)} ${v || '(missing)'}`);

if (versions.size !== 1 || versions.has(undefined)) {
  console.error('\nVersion mismatch. Update every file above to the same version.');
  process.exit(1);
}
console.log(`\nAll agree on ${[...versions][0]}.`);
