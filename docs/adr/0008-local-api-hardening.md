# ADR 0008: Treat the loopback API as reachable by hostile web pages

**Status:** accepted (v1.0)

## Context
Binding to 127.0.0.1 keeps other machines out but not the user's own browser.
Any web page can send requests to `http://127.0.0.1:<port>`, and with
permissive CORS can read the responses. In 0.1 CORS allowed `*` and the
unauthenticated `/health` returned the vault path, so a page could learn where
a user's notes live. DNS rebinding could also make a page same-origin with
the API and bypass CORS entirely.

## Decision
- CORS grants only the `null` origin (the app's `file://` window).
- Requests whose `Host` header is not a loopback name get `421` before
  anything else runs, which defeats DNS rebinding.
- `/health` stays open for the supervisor but returns only `{ok, version}`
  without the token.
- Interactive OpenAPI docs are off unless `NOTEMIND_DEV_DOCS=1`.
- Bodies over 10 MB are refused before parsing; fields have explicit bounds.
- `<img>` cannot send headers, so the token may appear as `?t=` on **only**
  the read-only, image-only `/asset` route.

## Consequences
- A web page can tell that *something* listens on a port (it can do that
  regardless), but cannot read anything from it or act on it.
- A 192-bit token generated at each launch remains the real authentication
  layer; these measures stop leaks around it.
- Tests in `test_api.py::TestLocalOnlyHardening` and
  `test_api_fileops.py::TestAssets` pin the behaviour.
