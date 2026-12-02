## What and why

<!-- One or two sentences. Link the issue if there is one. -->

## How it was tested

<!-- Commands run, and anything checked by hand in the app. -->

## Checklist

- [ ] `npm run check` passes locally (lint, types, unit, integration, e2e)
- [ ] New behaviour has tests; a bug fix has a test that failed before the fix
- [ ] User-visible change is in `CHANGELOG.md` under `[Unreleased]`
- [ ] If the index schema changed: a new migration in `backend/migrations.py`
- [ ] If config shape changed: `CONFIG_VERSION` bumped with a migration step
- [ ] No API keys, vault contents or personal data in logs, tests or fixtures
