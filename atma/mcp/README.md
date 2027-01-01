# Connect an agent to Atma

One installed Omni account owns this bridge. MCP clients and ordinary scripts can list tasks, read tag paths and history, create and edit tasks and routines, archive them, and log check-ins, and, when the host has the development board, read and file its cards. Atma applies the same tagging, quota, and points rules as the desktop and web apps. Archive retains prior completions.

For teaching, start with the [optional Atma Guiding Agent](../guides/README.md). It packages the
lesson and exam workflows for MCP clients and hosts that can run Python.

## Give a client access

Run these commands on the host account where Omni is installed, from the checkout after running `./install.sh`. Choose a new private credential file for each client.

```sh
./.omni-local/api/bin/python scripts/atma_agent.py grant phone --allow read check_in --file "$HOME/.atma-phone"
export ATMA_CONNECTION_FILE="$HOME/.atma-phone"
./.omni-local/api/bin/python atma/mcp/test_mcp_client.py
./.omni-local/api/bin/python scripts/atma_agent.py list
```

Every connection can read the owner's tasks, tags and completion notes. Add `check_in` for logging activity, `manage` for creating, editing and archiving tasks, and `log_external` for recording external-action capability audit entries (`POST /api/external-actions`). These are independent. `confirm` lets a client attest for the owner: it settles a check-in that Dokim left waiting for the owner (verdict `needs_owner`), and is required to sit exams or quizzes. Grant it only to a client that the owner alone uses, such as their own [Atma app](../../web/README.md). To revoke a connection, run `./.omni-local/api/bin/python scripts/atma_agent.py revoke CONNECTION_UUID`. The next tool call checks revocation, including in an established stdio session.

## Read and file board cards

The bridge can expose the shared Omni development board to an agent that has no SSH access to the host. It uses the same connection credential and permissions as the rest of Atma: `read` covers `board_list` and `board_show`, and `manage` covers `board_add` and `board_comment`. A guiding agent therefore needs no new token or permission. There are deliberately no claim, move, link or edit tools on the bridge, so an agent that only files findings can never be assigned or moved a card.

- `board_list(status="all", scope=?, domain=?, label=?)` returns every status by default, including `done` and `dropped`, so a client can deduplicate before filing. Pass `status="open"` for unfinished cards, or one specific status. `board_show(card_id)` returns the card with its dependencies, blockers and event history.
- `board_add(request_id, title, body?, scope?, priority?, status?, domain?, labels?, metadata?)` creates a card. The defaults are `base`, priority 3, `backlog`, the `platform` domain and no labels. Only domains and labels already in use on the board are accepted (`platform` is always available); omit labels for none. The new card is unassigned.
- `board_comment(request_id, card_id, text)` appends a comment.

The connection's name is the board agent identity, normalized like `OMNI_AGENT` (for example, a connection named `remote-agent` is attributed as `remote-agent`). The caller cannot choose it, and the board database stamps its own role and OS user on every event. A retry with the same `request_id` (or `Idempotency-Key`) returns the original card or comment; reusing the key for a different change is a 400. Revoking the connection makes the next board call fail like any other Atma call.

The bridge uses the same resolver as `core/bin/omni-board` ([The one board](../../docs/DEVELOPMENT.md#the-one-board)). Production and UAT are not given `OMNI_BOARD_URL`. Where a development bridge does have it, the value is the member credential for that one board, and `board.identity` must match `config/board.yaml`. There is no fallback to `OMNI_DATABASE_URL`. If the URL is unset or the identity row is missing, every board route returns `400` `{"error": "board not configured"}`. A different identity is `400` `{"error": "board identity mismatch: ..."}`. MCP tools return `isError` with that same message, prefixed the way every other tool error is (`Error executing tool board_list: board not configured`). A conflicting card write is `board conflict: OMNI-<id> changed; retry`: re-read and retry. The caller's role needs the board `ACCESS` grant.

## Pair a client with a one-time code

Instead of copying a credential file to another machine, give the client a pairing code and let it set itself up. On your Omni host, with the bridge running:

```sh
./.omni-local/api/bin/python scripts/atma_agent.py invite laptop-claude-code --allow check_in manage --url https://my-host.local:8766
```

This prints a code such as `K7QW2-M9XRT`, valid once for 15 minutes (`--minutes`), and the command to run on the client:

```sh
python3 atma_pair.py https://my-host.local:8766 K7QW2-M9XRT --fingerprint SHA256:AB:CD:… --client claude-code
```

[`atma_pair.py`](atma_pair.py) uses only the Python standard library, so it runs on Windows, macOS and Linux, and an agent can run it itself. It downloads the bridge's private CA, keeps it only if it matches the fingerprint, and redeems the code over the verified connection. It then saves the credential (mode 600) and the CA under `~/.config/atma` (`%APPDATA%\atma` on Windows), and prints the setup for `claude-code`, `claude-desktop`, `remote-mcp`, `mcp-json`, `curl` or `env` (all six by default). The credential itself is never printed. Behind a tunnel or another publicly trusted certificate, leave out `--fingerprint`.

How the pieces fit:

- A code is single-use and expires. Only its SHA-256 is stored (migration 013), and the invite stays on record with the connection it created.
- `POST /api/pair`, `GET /.well-known/atma` and `GET /api/openapi.json` need no credential. Discovery returns the MCP URL, the REST base, the OpenAPI URL, the auth scheme, the pairing endpoint and the CA fingerprint, and no owner data. It also returns `commit` (the checkout git SHA), `web_build` (the SHA stamped into the served app), and `web_stale` (true when that app does not match `web/`). `version` stays `1`. The OpenAPI document's version stays `1.0.0`. The CA itself is at `/.well-known/atma/ca.pem` (`ATMA_TLS_CA`, or `ca.pem` beside `ATMA_TLS_CERT`). Known protected paths need a bearer credential (401 without one). An unknown path is 404 even without a credential.
- OAuth 2.1 clients discover this bridge at `GET /.well-known/oauth-protected-resource` (RFC 9728) and the authorization server at `GET /.well-known/oauth-authorization-server` (RFC 8414). Register with `POST /oauth/register` (RFC 7591). Authorize with PKCE S256 at `GET /oauth/authorize`; the owner approves scopes `read`, `check_in`, and `manage` with a pairing code, owner web password, or an existing manage connection. Exchange the code at `POST /oauth/token`. Issued access tokens are `atma_connections` rows, so revoke, expiry, scopes, and attribution match paired grants.
- A wrong, expired or used code gets the same answer. After 10 failures from one address, or 60 in total, within a minute, pairing answers 429 for a minute.
- A client that loses the pairing response needs a new code. Revoke the connection with `revoke` as usual.

For a trusted client running on the same host account, copy the command and environment from [the client configuration](client.example.json) and replace both paths. The launcher starts a stdio MCP server. A client running arbitrary code as the host owner already has that account's filesystem permissions.

`atma/mcp/run_atma_mcp.sh` starts the installed bridge for `stdio` (the default) and `streamable-http`. It looks for Python at `.omni-local/api/bin/python`, then `atma/api/.venv/bin/python`, then `atma/mcp/.venv/bin/python`, then `python3` on `PATH`. Stdio needs `ATMA_CONNECTION_FILE` (preferred) or `ATMA_TOKEN` (the secret printed by `atma_agent.py export --format env`). A missing credential, unreadable file, or unreachable database exits with one line on stderr and writes nothing to stdout. `ATMA_TRANSPORT=sse` is rejected; use `stdio` or `streamable-http`.

A leftover `atma/mcp/.env` or `ATMA_BASE_URL` does not select a different server. The launcher always starts the installed bridge.

## Telegram phone pilot

The adapter uses a dedicated Telegram bot and one numeric Telegram user ID. Run it on your Omni host under the installation account. Provide the bot token through your secret manager as `TELEGRAM_BOT_TOKEN`, set `ATMA_TELEGRAM_USER_ID` to your own numeric ID, and use the read/check-in grant above. Then run:

```sh
./.omni-local/api/bin/python atma/mcp/telegram_agent.py
```

Open the bot's private chat. Send `/tasks` to see progress, then `/done TASK_ID`. Tap **Confirm check-in** within ten minutes. The adapter ignores other users and group chats. Repeated delivery of the same confirmation reuses its receipt. Telegram handles the messages and can see their contents. The adapter needs the host awake, Omni running, and outbound internet access. A dedicated bot token must be available for long polling without an active webhook or a competing poller. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates)

## Other computers on your network

The HTTP bridge can serve your local network directly, so you can add tasks from another computer without logging in to the host. Anything beyond loopback must use TLS: the bridge refuses to start on a LAN address without a certificate and the exact URLs clients use.

1. Issue a certificate for every name clients will use: the host's address (`192.0.2.20` below) and its `.local` name. This creates a private CA that can vouch only for `.local` and `localhost` names and the names you list. It places no constraint on IP addresses, because BoringSSL (Electron) rejects IP name constraints.

   ```sh
   ./.omni-local/api/bin/python scripts/atma_agent.py tls 192.0.2.20 my-host.local --dir "$HOME/.config/omni/atma-tls"
   ```

   Give your host a fixed address (a DHCP reservation) or use its `.local` name, and rerun the command if the address changes. The CA is kept, so clients keep trusting it.

2. Start the bridge:

   ```sh
   ATMA_TRANSPORT=streamable-http ATMA_BIND_HOST=0.0.0.0 ATMA_PORT=8766 \
   ATMA_TLS_CERT="$HOME/.config/omni/atma-tls/server.pem" ATMA_TLS_KEY="$HOME/.config/omni/atma-tls/server.key" \
   ATMA_PUBLIC_URL="https://192.0.2.20:8766/mcp,https://my-host.local:8766/mcp" \
   OMNI_HOST_NAME="Home Host" \
   atma/mcp/run_atma_mcp.sh
   ```

   Set `OMNI_HOST_NAME` to give this host a friendly display name in Omni Studio (`GET /api/host/capabilities`); when unset, it defaults to `"Omni Host"` rather than exposing the raw OS or mDNS hostname.

   The bridge uses this checkout's database. To serve the database your `atma` CLI uses instead, run it under `omni-svc` so `ATMA_DATABASE_URL` comes from the same env file. Run `grant` the same way, so credentials land in that database.

3. Grant each client its own connection (`--allow manage check_in` to create tasks and log check-ins), and copy its credential file to that client over a private channel.

4. On each client computer, trust `ca.pem` (never `ca.key`):
   - Windows: `certutil -user -addstore Root ca.pem` (or double-click it and install into *Trusted Root Certification Authorities*). curl, PowerShell and browsers then trust the bridge.
   - Node-based clients such as Claude Code and `mcp-remote` also need `NODE_EXTRA_CA_CERTS` set to the `ca.pem` path.
   - Python clients: pass the file as `verify=` (httpx, requests) or set `SSL_CERT_FILE`.

### Connecting a client

Claude Code:

```sh
claude mcp add --transport http atma https://my-host.local:8766/mcp --header "Authorization: Bearer CREDENTIAL"
```

Claude Desktop runs local servers, so bridge to the URL with `mcp-remote` in `claude_desktop_config.json`:

```json
{"mcpServers": {"atma": {"command": "npx", "args": ["-y", "mcp-remote", "https://my-host.local:8766/mcp",
  "--header", "Authorization:${ATMA_AUTH}"],
  "env": {"ATMA_AUTH": "Bearer CREDENTIAL", "NODE_EXTRA_CA_CERTS": "C:\\path\\to\\ca.pem"}}}}
```

Any other harness that speaks Streamable HTTP MCP takes the URL and the `Authorization: Bearer` header.

### REST

The same listener answers plain HTTP for scripts, harnesses and app clients without MCP, with the same credentials and permissions. Every MCP tool has a REST twin (both come from one row in `OPERATIONS`; see `bridge_registry.py` to add one), and a write records the same receipt either way:

| Request | MCP tool | Permission | Does |
|---|---|---|---|
| `GET /api/whoami` | `atma_whoami` | read | The connection's name and permissions |
| `GET /api/tasks` | `atma_list_active_tasks` | read | Active tasks, with `kind` and routine progress |
| `GET /api/tasks/{id}` | `atma_get_task` | read | One task, including an archived one; 404 if unknown |
| `GET /api/calendar?start=DATE&days=7&timezone=ZONE` | `atma_calendar` | read | What is due each day, and flexible weekly goals with progress (`days` 1–42) |
| `POST /api/calendar/feeds` | | manage, confirm | Create a private iCalendar link. The link itself, `GET /api/calendar.ics?key=…`, needs no bearer token |
| `GET /api/tags` | `atma_list_tags` | read | Tags with their category and path, for choosing `tag_id` |
| `GET /api/completions?limit=20&offset=0` | `atma_list_completed_tasks` | read | Check-in history, newest first (`limit` 1–100). Optional `task_id` keeps one task. Each row has `credit_state` and Dokim's latest `verdict` and `rationale` |
| `GET /api/progress?after=REV&seconds=20` | `atma_wait_for_progress` | read | Without `after`, a snapshot with its `revision`. With it, waits up to `seconds` (0–25) and returns `{"changed": false}` or the new active tasks |
| `GET /api/preview?title=…` | `atma_preview_task` | read | How a title would be filed, without saving it |
| `POST /api/tasks` | `atma_create_task` | manage | Create a task: `{"title", "description"?, "kind"?, "routine"?, "tag_id"?}`; returns 201 |
| `PATCH /api/tasks/{id}` | `atma_update_task` | manage | Change only the fields sent, including on an archived task: `{"title"?, "description"?, "routine"?, "tag_id"?, "kind"?}`. An explicit `null` clears a routine or a manual tag; `kind` refiles the task. 404 if the task is unknown |
| `POST /api/tasks/{id}/archive` | `atma_archive_task` | manage | Take a task off the active list; its history stays |
| `POST /api/tasks/{id}/classification` | `atma_reclassify_task` | manage | Reclassify an active or archived task onto a chosen tag or category |
| `POST /api/tasks/{id}/complete` | `atma_complete_task` | check_in | Log a check-in: `{"notes"?, "quality"? (1–5), "evidence"?}` |
| `POST /api/completions/{id}/confirm` | `atma_confirm_completion` | confirm | The owner confirms a `needs_owner` check-in; its credit becomes `self_verified`. 404 if unknown, 409 if it isn't waiting |
| `GET /api/skill-tree`, `/nodes/{tag_id}`, `/categories/{category}` | `atma_get_skill_tree`, `atma_get_skill_tree_node`, `atma_get_skill_tree_category` | read | Soul Tree point rollups and drill-down views |
| `GET /api/dokim/providers`, `GET /api/completions/{id}/assessments` | `atma_list_dokim_providers`, `atma_list_assessments` | read | Registered Dokim providers/verifiers and a completion's assessment history |
| `PUT /api/tasks/{id}/verification`, `POST /api/dokim/run` | `atma_set_task_verification`, `atma_run_dokim_check` | manage | Set or clear `tasks.verification`, or run Dokim corroboration and proactive checks |
| `GET /api/plugins`, `GET /api/plugins/{id}/records` | `atma_list_plugins`, `atma_list_plugin_records` | read | Plugin sync/health status and ingested canonical telemetry records |
| `GET /api/external-actions`, `POST /api/external-actions` | `atma_list_external_actions`, `atma_log_external_action` | read / log_external | Inspect or log off-Atma external agent actions |
| `GET /api/exams`, `GET /api/exams/offers` | `atma_list_exams`, `atma_list_exam_offers` | read | Level exam packs, results, and guide exam offers |
| `POST /api/exams/offers`, `POST /api/exams/written` | `atma_offer_exam`, `atma_write_exam` | manage | Offer an exam or submit a guide-written exam pack |
| `GET /api/mastery`, `GET /api/mastery/node`, `GET /api/mastery/placement` | `atma_list_mastery`, `atma_get_mastery_node`, `atma_placement_status` | read | Dokim recall mastery overview, per-node projections, and placement status |
| `POST /api/mastery/evidence`, `POST /api/mastery/agent-quizzes/promotions/{id}` | `atma_ingest_mastery_evidence`, `atma_promote_agent_quiz` | manage | Ingest governed study/immersion evidence or promote a reviewed agent-asked quiz |
| `GET /api/board` | `board_list` | read | Board cards, every status by default (`status` is `open`, `all`, or one status; also `scope`, `domain`, `label`) |
| `GET /api/board/{id}` | `board_show` | read | One card with its dependencies, blockers and event history |
| `POST /api/board` | `board_add` | manage | File a card: `{"title", "body"?, "scope"?, "priority"?, "status"?, "domain"?, "labels"?, "metadata"?}`; returns 201. The connection's name is the actor |
| `POST /api/board/{id}/comments` | `board_comment` | manage | Append a comment: `{"text"}`; returns 201 |

Additional REST-only endpoints live in `dharma_routes.py`, `exam_routes.py`, `mastery_routes.py`, `browser_passkeys.py`, and `host_routes.py` (full schema in `GET /api/openapi.json`):

| Request | Permission | Does |
|---|---|---|
| `GET /api/tasks/remainder`, `/api/tasks/overdue`, `/api/tasks/due-soon` | read | Active tasks with the hours left on each |
| `GET /api/summary/domains`, `/api/summary/maintenance` | read | Points per category; what needs attention |
| `PATCH /api/completions/{id}` | manage | Replace a check-in's notes |
| `DELETE /api/tasks/{id}` | manage and confirm | Permanently delete a task and its history |
| `PATCH /api/tags/{id}/parent` | manage and confirm | Move a tag and everything under it |
| `/api/dokim/rules`, `/api/dokim/precedence` | read; manage to change | Dokim's rules per subtree and provider rankings (`GET`, `POST`, `DELETE /{id}`) |
| `GET /api/dokim/checks` | read | Dokim's check queue |
| `/api/exams/offers/{id}/reply`, `/api/exams/sessions*` | confirm | Accept/decline an exam offer and sit or stop a level exam |
| `/api/mastery/quizzes*`, `/api/mastery/placement/opt-out\|allocate`, `/api/mastery/agent-quizzes*` | confirm | Sit a timed mastery quiz, opt out of or allocate placement, and run agent-asked quizzes |
| `/api/auth/*`, `/api/passkeys/*`, `/api/connections*` | owner / session | Web password sign-in, device-bound WebAuthn passkeys, and connection management |
| `/api/host/*` | read / manage + confirm | Omni Host Gateway (`capabilities`, `overview`, `jobs`, `ledger`, `domains`, `plugins`, `classifier`) |

`kind` is `auto` (the default: Atma decides, and words like "3x a week" make a routine), `task`, `routine` or `errand`. Send an `Idempotency-Key` header (or `request_id` in the body) when a client may retry a write: the retry returns the original result, and the same key for a different change is a 400. Keys are shared with MCP's `request_id`. Errors are `{"error": "…"}` with 400 (refused), 401 (no valid credential), 403 (missing permission), 404 (unknown task) or 422 (a field failed validation, or a query parameter the route does not declare). A 422 names the parameter in `error` and lists field errors in `detail`. `GET /api/plugins/{id}/records` accepts `stream` (the provider stream, such as `cycles` or `workouts`) along with `record_type`, `since`, and `limit`.

`GET /api/openapi.json` is the OpenAPI 3.1 description of all of the above, plus pairing and discovery. It needs no credential, so a web or desktop client can generate its types from a running bridge; discovery links it as `openapi_url`.

**Browser clients.** A web app served from another origin calls cross-origin, so the bridge answers CORS. Loopback origins on any port (`http://localhost:5173`, `http://127.0.0.1:1420`) are allowed for development. Anything else must be listed in `ATMA_CORS_ORIGINS`, comma-separated exact origins such as `https://app.example.test`; wildcards and paths are refused at startup. The Omni desktop app needs no entry: it sends every request from its native shell, not from its webview, so CORS does not apply to it. A Tauri build that does call from its webview would list `tauri://localhost` (macOS, Linux) or `http://tauri.localhost` (Windows). CORS only lets a page read the answers: every request still needs its bearer credential, and the bridge sets no cookies.

```powershell
$h = @{ Authorization = "Bearer CREDENTIAL" }
Invoke-RestMethod https://my-host.local:8766/api/tasks -Method Post -Headers $h -ContentType application/json -Body '{"title":"Practice scales 3x a week"}'
```

### The Atma app

The bridge serves the [Atma app](../../web/README.md) (an installable web app) at `/app/` from `web/dist` (or `ATMA_APP_DIR`) on disk. `./install.sh update` and `omni deploy` rebuild that directory when web sources or the lockfile changed; `cd web && npm ci && npm run build` does the same by hand. Those files are public; the app holds no data until it pairs, and every `/api` call it makes carries its own credential. To use the app from another origin (a hosted copy or a desktop shell), list that origin in `ATMA_CORS_ORIGINS` (see Browser clients above); loopback origins such as the Vite dev server need nothing.

## Export bundles, rotation, and connection lifecycle

For hosted remote MCP clients that cannot run `atma_pair.py`, export a scoped configuration bundle directly:

```sh
./.omni-local/api/bin/python scripts/atma_agent.py export hosted-bot \
  --allow read check_in \
  --url https://bridge.example.test/mcp \
  --expires-in 30d \
  --format remote-mcp \
  --out "$HOME/.config/omni/hosted-bot.json"
```

Supported `--format` values are `remote-mcp` (default, JSON with `mcp_url`, `rest_base`, `headers`, `permissions`, `expires_at`, `ca_fingerprint`), `mcp-json` (standard `mcpServers` JSON), `env`, `curl`, and `bundle` (all formats combined). Passing `--out <path>` writes the file atomically with mode `0600` and prints only the file path to stdout without echoing the token.

Connections record `last_used_at` on each authenticated call and support an optional `expires_at` deadline (migration 017); expired connections are rejected just like revoked ones. Manage the lifecycle from the same CLI:

```sh
# Inspect active, expired, and revoked connections (including last_used_at and expires_at)
./.omni-local/api/bin/python scripts/atma_agent.py list
./.omni-local/api/bin/python scripts/atma_agent.py list --json

# Atomically rotate a connection's bearer token (invalidates the old token immediately)
./.omni-local/api/bin/python scripts/atma_agent.py rotate hosted-bot \
  --expires-in 30d --format remote-mcp --out "$HOME/.config/omni/hosted-bot.json"

# Inspect pending, redeemed, and expired pairing invites (secrets are never shown)
./.omni-local/api/bin/python scripts/atma_agent.py invites
./.omni-local/api/bin/python scripts/atma_agent.py invites --json
```

## Hosted clients

For an agent running elsewhere, the host owner can start the authenticated Streamable HTTP bridge with `ATMA_TRANSPORT=streamable-http atma/mcp/run_atma_mcp.sh`. It listens on `127.0.0.1:8765/mcp`. Remote access goes through a TLS reverse proxy or tunnel (for example a Cloudflare Tunnel, optionally behind Cloudflare Access service tokens) to that loopback listener:

- Keep the bridge on loopback without its own TLS; the proxy terminates TLS with a publicly trusted certificate.
- Set `ATMA_PUBLIC_URL` to the exact external HTTPS URL ending in `/mcp` before launch (comma-separate several). Discovery and pairing answer with it, and MCP accepts only those hosts.
- Route `/mcp`, `/api/`, `/oauth/` and `/.well-known/` to the bridge. Keep the legacy REST service, the database and the grant commands private.
- Pair the remote client with `invite` and no `--fingerprint`, or put a granted credential in its secret header configuration as `Authorization: Bearer <credential>`. An access layer in front (Access service tokens, mTLS) adds its own headers; the bridge still requires its bearer credential. Browser passkey sessions are optional and sit beside that bearer path: set `ATMA_PASSKEY_ORIGIN` and issue `invite --passkey`. See [remote Atma UI access](../../docs/ATMA-REMOTE-ACCESS.md).
- Pairing throttles by the `CF-Connecting-IP` or `X-Forwarded-For` address the proxy sends; the total cap holds whatever those headers say.

The installer does not publish an endpoint.

Grok Bot documents both a command that runs on the bot's computer and a remote HTTPS MCP server with custom headers. For a hosted bot, configure the external URL and a dedicated grant, or complete the OAuth consent flow. Start with read access and call `atma_whoami`. Bearer credentials, pre-issued, obtained by pairing, or issued by OAuth, are supported. A 401 still means "send Authorization: Bearer"; the `WWW-Authenticate` header names the protected-resource metadata URL. [Grok Bot connection options](https://docs.x.ai/grok-bot/computer-and-apps) · [MCP authorization](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)

## Write and refresh contract

Pass one stable `request_id` per user action and preserve it across retries. Each connection has its own ID namespace. Reusing an ID with different arguments returns an error. A successful write and its receipt commit together. `atma_reclassify_task` matches its REST twin (`POST /api/tasks/{id}/classification`) by accepting an optional `request_id` (generating a per-call ID when omitted, while honoring a stable key for retries). A check-in records a self-report at the server's acceptance time. The completion is attributed to your connection, with `source` set to `mcp` or `rest`, the connection's ID, and (in its snapshot) the connection's name at that moment.

### Check-ins with evidence

When an activity came from a device or service, say so. Pass `evidence` to `atma_complete_task` (or in the REST body):

```json
{"source": "whoop", "external_id": "<the workout's ID>", "summary": "Weightlifting 45 min, strain 9.1",
 "meta": {"duration_min": 45, "started_at": "2026-12-01T17:05:00Z"}}
```

- `source` names the service the proof came from (`whoop`, `apple_health`, `strava`), not your agent. Lowercase, no spaces.
- `external_id` is that service's ID for the workout or activity. The same `(source, external_id)` completes a task once, whatever request ID or connection reports it, and the nightly verifier recognises it too. A repeat returns `Already recorded: this evidence already completed the task`.
- `kind` defaults to `telemetry`; `file`, `image`, `audio`, `video` and `text` take a `uri` and `content_hash` instead of putting bytes in Atma.

Whether the completion counts as verified depends on the task's trust policy (`verification` on the task, see `docs/DATA-MODEL.md`): an agent's check-in with evidence that meets the policy is `verified`; without a policy, or without matching evidence, it stays `unverified` until the owner confirms it. A task whose policy does not accept agents refuses the check-in with 403.

Call `atma_wait_for_progress` without a cursor for the active-task snapshot. Save its `revision` after processing the snapshot. Pass that revision as `after` on subsequent calls. A changed revision returns a new snapshot. An unchanged timeout returns only the cursor and `changed: false`. Reconnect using the last processed revision and reread history or tags when needed. Several committed changes may be covered by one snapshot. Consumers that need an individual record of every side effect will need a separate durable event log.
