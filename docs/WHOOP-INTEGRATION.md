# WHOOP plugin: connect & verify workouts with Omni OS

The WHOOP plugin pulls workout, daily heart-rate, recovery, and sleep telemetry from the
WHOOP Developer API v2 into Omni OS / Atma, where Dokim can automatically verify "did I actually
go to the gym" and similar physical tasks — no manual proof needed.

## What it ingests

| Stream | Record type | Example fields |
|---|---|---|
| Workouts | `workout` | duration, strain, sport, avg/max HR, kilojoules, HR zones, elevated minutes |
| Cycles | `daily_hr` | avg/max/resting HR, HR delta, strain, kilojoules |
| Recovery | `recovery` | recovery score, resting HR, HRV (RMSSD), SpO2 |
| Sleep | `sleep` | duration, performance, efficiency, stage minutes, respiratory rate |

WHOOP stream `cycles` emits canonical `record_type` `daily_hr` so Dokim rules and Apple Health
records share one type. The stream name is the provider collection, not the record type.

Records are stored once per `(provider, external_id)` and deduplicated by content hash, so
re-syncing is idempotent.

## Prerequisites

1. A WHOOP membership.
2. A WHOOP Developer app (Client ID + Client Secret) — create one in the
   [WHOOP Developer Dashboard](https://developer-dashboard.whoop.com) with a Privacy Policy URL
   and Redirect URI.
3. An OAuth grant with the **`offline`** scope (this is what returns a refresh token) plus
   `read:profile`, `read:workout`, `read:cycles`, `read:recovery`, `read:sleep`.
   Existing grants without `read:sleep` must be re-authorized before the sleep stream can sync.
   - Note: when completing the OAuth2 authorization code exchange (`POST /oauth/oauth2/token`),
     include a standard `User-Agent` header (not Python's default `Python-urllib/...`) so
     Cloudflare/WAF does not return HTTP `403`.

## Credentials (where they live)

Store these in the instance's secret env file (mode `600`, never in Git/DB/YAML):

```bash
# ~/.config/omni/plugins.env   (production)   or   $OMNI_ENV_DIR/plugins.env   (e.g. UAT)
OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=...
OMNI_PLUGIN_WHOOP_REFRESH_TOKEN=...
OMNI_PLUGIN_WHOOP_CLIENT_ID=...
OMNI_PLUGIN_WHOOP_CLIENT_SECRET=...
```

Optional overrides:

```bash
# OMNI_PLUGIN_WHOOP_API_BASE=https://api.prod.whoop.com/developer
# OMNI_PLUGIN_WHOOP_TOKEN_URL=https://api.prod.whoop.com/oauth/oauth2/token
# OMNI_PLUGIN_WHOOP_TOKEN_FILE=~/.config/omni/whoop.env   # where refreshed tokens are written back
```

## Enable & sync

```bash
# Ensure plugin tables are migrated
atma migrate                    # standalone Atma
omni migrate                    # Omni OS full suite

# Authorize interactively (sets client User-Agent, offline + read:* scopes, and writes mode-600 tokens)
atma plugin auth whoop          # standalone Atma (or: omni-svc omni plugin auth whoop)

# Health check (confirms the token is accepted)
atma plugin health whoop        # standalone Atma
omni plugin health whoop        # Omni OS full suite

# Enable and pull
atma plugin enable whoop --streams workouts,cycles,recovery,sleep --schedule "every 30m"
atma plugin sync whoop
```

The scheduled job (`atma plugin sync --all` / `omni plugin sync --all`) runs every 30 minutes and
runs Dokim automatically after a successful sync. Each poll re-fetches a 24-hour overlap window
(plus any `PENDING_SCORE` workouts) using per-stream cursors and deduplicates by
`(provider, external_id)` + `content_hash`, so late-scored or edited workouts update in place.

## Token refresh (self-healing)

WHOOP access tokens expire (usually ~1 hour) and **both** tokens rotate on refresh. The plugin
handles this for you:

1. A request returns `401` (or `403`) → the plugin acquires a single-flight lock (in-process
   `threading.Lock` + `fcntl.flock` lockfile) and exchanges the refresh token for a new pair.
2. It retries once with the new access token.
3. It writes the new pair back atomically (mode `0600`) into the secret env file, so the next
   scheduled run starts fresh and concurrent health/pull calls never burn a rotated refresh token.

If the refresh token or client credentials are missing, or no writable token file is resolvable,
the plugin reports `auth_expired` instead of silently stranding a rotated token.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `auth_missing` | `OMNI_PLUGIN_WHOOP_ACCESS_TOKEN` not set or blank. |
| `auth_expired` | Access token expired and refresh can't run — add the refresh token + client id/secret, or re-authorize. |
| `rate_limited` | WHOOP rate limit; wait and retry. |
| `unreachable` | Network / DNS / API base misconfigured. |

## Where to learn more

- Agent/coder guide: `lib/src/omnikit/plugins/AGENTS.md`
- Technical provider reference: `docs/PLUGINS.md`
- Data model & cross-provider precedence: `docs/PLUGIN-DATA-MODEL.md`
