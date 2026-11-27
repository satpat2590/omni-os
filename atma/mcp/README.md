# Connect an agent to Atma

One installed Omni account owns this bridge. MCP clients and ordinary scripts can list tasks, read tag paths and history, create and edit tasks and routines, archive them, and log check-ins. Atma applies the same tagging, quota, and points rules as the Mac app. Archive retains prior completions.

## Give a client access

Run these commands as the Mac user who installed Omni, from the checkout after running `./install.sh`. Choose a new private credential file for each client.

```sh
./.omni-local/api/bin/python scripts/atma_agent.py grant phone --allow read check_in --file "$HOME/.atma-phone"
export ATMA_CONNECTION_FILE="$HOME/.atma-phone"
./.omni-local/api/bin/python atma/mcp/test_mcp_client.py
./.omni-local/api/bin/python scripts/atma_agent.py list
```

Every connection can read the owner's tasks, tags and completion notes. Add `check_in` for logging activity and `manage` for creating, editing and archiving tasks. Both are independent. To revoke a connection, run `./.omni-local/api/bin/python scripts/atma_agent.py revoke CONNECTION_UUID`. The next tool call checks revocation, including in an established stdio session.

For a trusted client running on the same Mac account, copy the command and environment from [the client configuration](client.example.json) and replace both paths. The launcher starts a stdio MCP server. A client running arbitrary code as the Mac owner already has that account's filesystem permissions.

## Telegram phone pilot

The adapter uses a dedicated Telegram bot and one numeric Telegram user ID. Run it on the Mac under the installation account. Provide the bot token through your secret manager as `TELEGRAM_BOT_TOKEN`, set `ATMA_TELEGRAM_USER_ID` to your own numeric ID, and use the read/check-in grant above. Then run:

```sh
./.omni-local/api/bin/python atma/mcp/telegram_agent.py
```

Open the bot's private chat. Send `/tasks` to see progress, then `/done TASK_ID`. Tap **Confirm check-in** within ten minutes. The adapter ignores other users and group chats. Repeated delivery of the same confirmation reuses its receipt. Telegram handles the messages and can see their contents. The adapter needs the Mac awake, Omni running, and outbound internet access. A dedicated bot token must be available for long polling without an active webhook or a competing poller. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates)

## Hosted clients

For an agent running elsewhere, the Mac owner can start the authenticated Streamable HTTP bridge with `ATMA_TRANSPORT=streamable-http atma/mcp/run_atma_mcp.sh`. It listens on `127.0.0.1:8765/mcp`. An operator providing remote access must configure a TLS reverse proxy to that listener, set `ATMA_PUBLIC_URL` to the exact external HTTPS URL ending in `/mcp` before launch, and put this client's credential in its secret header configuration as `Authorization: Bearer <credential>`. Route only the MCP endpoint. Keep the legacy REST service, database, and grant commands private. The installer does not publish an endpoint.

Grok Bot documents both a command that runs on the bot's computer and a remote HTTPS MCP server with custom headers. For a hosted bot, configure the external URL and a dedicated grant. Start with read access and call `atma_whoami`. The pilot supports pre-issued bearer credentials. Clients requiring an interactive OAuth flow need a future authorization service with discovery, consent, and resource-bound tokens. [Grok Bot connection options](https://docs.x.ai/grok-bot/computer-and-apps) · [MCP authorization](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)

## Write and refresh contract

Pass one stable `request_id` per user action and preserve it across retries. Each connection has its own ID namespace. Reusing an ID with different arguments returns an error. A successful write and its receipt commit together. A check-in records a self-report at the server's acceptance time.

Call `atma_wait_for_progress` without a cursor for the active-task snapshot. Save its `revision` after processing the snapshot. Pass that revision as `after` on subsequent calls. A changed revision returns a new snapshot. An unchanged timeout returns only the cursor and `changed: false`. Reconnect using the last processed revision and reread history or tags when needed. Several committed changes may be covered by one snapshot. Consumers that need an individual record of every side effect will need a separate durable event log.

The optional legacy launcher accepts `ATMA_BASE_URL` and the existing REST credentials for a trusted stdio client. Its tool contract predates the installed bridge. Use the installed bridge for scoped agents and remote clients.
