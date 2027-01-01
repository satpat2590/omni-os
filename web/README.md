# Atma app

An installable web app (PWA) for Atma and Omni Host: the living Soul Tree canvas, Dharma routines/tasks/errands and Day/Week Calendar, check-in history with Dokim credit states, Level Exams and guide exam offers, and Omni Host management (`Host Overview`, `Jobs & Ledger`, `Plugins`, `Classifier`, `Settings & Access`). It talks to the Atma bridge's REST API as one more paired connection. It runs no classifier: Atma files each task, and picking a Soul Tree path is optional.

The same build runs in the Omni desktop app (`src-tauri/`, Tauri 2) on macOS, Windows and Linux, and as an unsigned iOS/Android scaffold. The desktop app ships its own copy of the UI, so it updates itself from signed GitHub releases; see [Desktop updates](../docs/DEVELOPMENT.md#desktop-updates).

## Use it

1. Build it on the machine that runs the bridge (Node from `.node-version`). After `git pull`, the update and deploy commands do this when `web/` sources or `package-lock.json` changed:

   ```sh
   ./install.sh update          # or: omni deploy
   ```

   A failed build exits non-zero and leaves the previous `web/dist` in place. Do not treat that update as done. The first install (`./install.sh` with no arguments) does not build the app; run the command above once, or `cd web && npm ci && npm run build`.

   The bridge serves the result at `https://HOST:PORT/app/`. It reads `web/dist` from disk, so a later rebuild does not need a restart. The built `index.html` carries `<meta name="omni-build" content="<git sha>">`, and `web/dist/build.json` repeats that SHA. `GET /.well-known/atma` reports it as `web_build`, the checkout HEAD as `commit`, and `web_stale: true` when `web/` no longer matches the stamp. `version` stays `1`.
2. On the bridge machine, issue a pairing code with every permission the app uses:

   ```sh
   ./.omni-local/api/bin/python scripts/atma_agent.py invite my-phone --allow manage check_in confirm
   ```

   `confirm` lets the app settle check-ins that wait for the owner. Leave it out for a device someone else holds.
3. Open `/app/` on the device, enter the code, and install the app from the browser's menu (Add to Home Screen on iOS).

If the bridge uses its own certificate (`atma_agent.py tls`), install its CA on the device first, or the browser refuses the connection. The pairing screen suggests the bridge that served the app. To run the app from another origin, add that origin to the bridge's `ATMA_CORS_ORIGINS`; loopback origins are allowed already. The desktop app needs no entry: it sends its requests from the native shell, which also checks a pinned CA fingerprint when the profile has one (see [the bridge README](../atma/mcp/README.md#rest)).

### Verified-device passkeys

Set `ATMA_PASSKEY_ORIGIN` on the bridge to the exact HTTPS origin serving `/app/`, apply the Atma migrations, and issue one invite per approved authenticator:

```sh
./.omni-local/api/bin/python scripts/atma_agent.py invite my-laptop --passkey --allow manage check_in confirm
```

Open `/app/` at that origin, enter the invite and select **Enroll a passkey**. Use a device-bound platform passkey or a physical FIDO2 key that supports discoverable credentials and user verification. Syncable passkeys are refused. After the eight-hour session expires or after signing out, use **Sign in with a passkey**. The session lives in a Secure, HttpOnly cookie. Signing out keeps saved check-ins for the same connection. Revoke a lost device from Settings or with `scripts/atma_agent.py revoke CONNECTION_UUID`. Existing bearer connections, password sign-in and ordinary invites still work. See [remote Atma UI access](../docs/ATMA-REMOTE-ACCESS.md).

## How it keeps your data

- Pairing and password sessions keep the credential in this browser's IndexedDB only. It is sent as a bearer header to the bridge and never put in a URL, web storage, a cookie or a log. Passkey sessions use a Secure, HttpOnly, SameSite=Strict cookie instead, and the page never sees the session secret. Settings → Sign out ends that session.
- Reads are saved, so the app opens and shows the last copy offline. The service worker caches only the app's own files, never the API.
- The saved copy and the queue are kept per host (its bridge address and user). The desktop app, which can hold several hosts, shows each host only its own copy and sends each host only its own check-ins. Unpairing one host there forgets only that host's copy and queue. Pairing a host with a code and later signing in to it with a password counts as a different user, so send or settle any queued check-ins before switching how you sign in.
- A check-in gets a request id before it is sent and is queued first. Offline, or when the bridge fails, it stays queued and is sent when the device is back online, with the same id, so the bridge records it once. A check-in the bridge refuses (an archived task, a missing permission) is dropped and reported.

## Credit states

History shows each check-in's credit: **Verified** (a device or the task's policy vouched for it), **Self-verified** (the owner attested it), **Needs you** (Dokim's verdict was `needs_owner`: the task's policy wants evidence or the owner's word), and **Unverified** (the task has no policy). The app's own check-ins come through the REST channel, so on a task with a trust policy they wait for the owner like any agent's. Confirm settles them.

The web and desktop apps use the bridge’s Soul Tree totals. **All** counts eligible points, **Trusted** counts verified and self-verified points, and **Verified** counts verified points alone. A task that requires verified proof contributes nothing to any total until verified. History labels the active filter and shows the recorded awards separately. Those awards stay visible even when a filter or proof requirement excludes them from the total.

## Develop

```sh
npm ci
npm run dev          # Vite dev server; a local bridge allows loopback origins
npm run check        # Biome lint and format
npm run typecheck
npm test             # Vitest + Testing Library
npm run build
npm run gen:api      # regenerate src/api/schema.d.ts from openapi/atma.json
```

`openapi/atma.json` is the bridge's own OpenAPI document (`GET /api/openapi.json`), written by `npm run gen:spec` from `atma/mcp/local_server.py`, and `npm run gen:api` types the client from it. The app ships with its bridge (served at `/app/` from the same checkout), so it targets that bridge's routes only.

### End-to-end tests

Playwright runs the built app on Chromium, Firefox and WebKit against a throwaway bridge and database: pairing, adding, completing and confirming, the offline queue, offline reads, a second origin through CORS, and a refused code. `e2e/bridge.py` creates a database named `atma_e2e_*` on a **local** Postgres server, builds it from the migrations, serves the bridge on `127.0.0.1`, and drops the database when it stops. It never touches an existing database.

```sh
npx playwright install chromium firefox webkit   # once
npm run build
ATMA_TEST_SERVER_URL="postgresql:///postgres?host=/path/to/socket&port=5432" \
ATMA_PYTHON=../atma/api/.venv/bin/python npm run e2e
```

Each run starts the bridge and preview on separate, dynamically allocated loopback ports. Set `E2E_BRIDGE_PORT` or `E2E_PREVIEW_PORT` to pin either server to a specific port.

To check concurrent runs, use `node --test scripts/test-e2e-ports.mjs` with the same environment after building. It runs the Chromium cross-origin pairing test twice in parallel.
