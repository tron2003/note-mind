// ESLint flat config. Three environments: the Electron main process (Node,
// CommonJS), the renderer (browser globals, scripts sharing one global
// scope), and the e2e tests (Node + Playwright).
const js = require('@eslint/js');
const globals = require('globals');

const rendererShared = {
  // Each renderer script defines one global that the others use.
  UI: 'readonly',
  Tree: 'readonly',
  Switcher: 'readonly',
  Graph: 'readonly',
  NoteMindEditor: 'readonly',
};

module.exports = [
  {
    ignores: ['node_modules/**', 'renderer/dist/**', 'build/**', 'dist/**',
      'release/**', 'test-results/**', 'playwright-report/**', '.venv/**'],
  },
  js.configs.recommended,
  {
    rules: {
      'no-unused-vars': ['error', { argsIgnorePattern: '^_', varsIgnorePattern: '^_',
        caughtErrorsIgnorePattern: '^_' }],
      'no-empty': ['error', { allowEmptyCatch: true }],
      eqeqeq: ['error', 'smart'],
      'no-implied-eval': 'error',
      'no-new-func': 'error',
      'prefer-const': 'error',
    },
  },
  {
    files: ['electron/**/*.js', 'tests/e2e/**/*.js', 'scripts/**/*.js', '*.config.js',
      'eslint.config.js'],
    languageOptions: { sourceType: 'commonjs', globals: { ...globals.node } },
  },
  {
    files: ['renderer/*.js'],
    ignores: ['renderer/editor.src.js'],
    languageOptions: {
      sourceType: 'script',
      globals: { ...globals.browser, ...rendererShared, module: 'readonly' },
    },
    rules: {
      // Renderer scripts declare globals consumed by sibling scripts.
      'no-unused-vars': ['error', { vars: 'local', argsIgnorePattern: '^_',
        caughtErrorsIgnorePattern: '^_' }],
      'no-redeclare': 'off',
    },
  },
  {
    files: ['renderer/editor.src.js'],
    languageOptions: { sourceType: 'module', globals: { ...globals.browser } },
  },
  {
    files: ['tests/js/**/*.js'],
    languageOptions: { sourceType: 'commonjs', globals: { ...globals.node } },
  },
];
