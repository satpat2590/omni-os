# Omni OS & Atma Plugin System

Omni OS plugins pull structured telemetry and personal data from external providers (such as WHOOP,
Apple Health, Google Drive, and Spotify) into a single canonical record format shared between
**Omni OS Core** and **standalone Atma**.

## Architecture

```text
lib/src/omnikit/plugins/            Shared zero-hard-dep SDK & providers
├── contract.py                     PluginManifest, PluginConfig, HealthResult, PluginRecord, JSONL helpers
├── data_contract.py                DataContract, StreamContract, PullConfig, HookRegistry
├── oauth2.py                       Shared OAuth2 interactive auth, single-flight refresh & 0600 env writer
├── registry.py                     Plugin discovery & built-in provider auto-registration
├── retention.py                    Per-stream UTC pruning across sinks
├── runtime.py                      Shared Core/Atma sync lifecycle, cooldowns & health snapshots
├── storage.py                      RecordSink, JsonlDumpSink, PostgresSink, CompositeSink
└── providers/
    ├── whoop.py                    WHOOP Developer API v2 (workouts, cycles -> daily_hr, recovery, sleep)
    ├── apple_health.py             Apple Health XML/JSON local export (workouts, daily_hr)
    ├── google_drive.py             Google Drive API v3 (files -> document_activity, changes -> file_change)
    └── spotify*.py                 Spotify Web API v1 (v2.0.0: 15 streams, OAuth PKCE, remote actions, per-stream clocks & retention)

core/                               Omni OS full-suite plugin runtime
├── migrations/003..005_plugins*.sql `plugins` schema in `omni` DB (configs, records, sync_runs, sync_version, cooldowns)
├── omni_core/plugins.py            PluginManager, sink builder, Atma CLI handoff, migrate-from-atma
├── omni_core/registry.py           Scheduled sync jobs and domain consumers
└── omni_core/cli.py                `omni plugin ...` subcommands
```

### Design Principles

1. **Zero `core` <-> `atma` database coupling**: Core reads and writes only `OMNI_DATABASE_URL`
   (`plugins` schema). When `"atma"` is listed in a plugin's `consumers`, Core pipes canonical
   JSONL records to `atma/bin/atma plugin ingest --provider <id> --managed-by omni` and then
   invokes `atma/bin/atma dokim run --provider <id>`. Core never reads `ATMA_DATABASE_URL`.
2. **One canonical record contract**: Every provider emits UTC `PluginRecord` objects with a
   deterministic `sha256:` `content_hash`. Wearable providers (`whoop`, `apple_health`) share the
   exact same `workout` and `daily_hr` normalized shapes so downstream Dokim rules work identically
   regardless of wearable.
3. **Secrets stay out of Git, YAML, and Postgres**: Plugin manifests declare environment variable
   *names* only (`OMNI_PLUGIN_<ID>_*`). Non-secret option validation rejects token/secret/password
   keys in `PluginConfig.options` and `storage_config`.

---

## Standalone Atma vs. Omni OS Full Suite

| Capability | Standalone Atma | Omni OS Full Suite |
|---|---|---|
| Runtime CLI | `atma plugin ...` | `omni plugin ...` |
| Database | `atma` DB (`public.plugin_*`) | `omni` DB (`plugins.*`) + CLI projection to Atma |
| Storage sinks | Locked to Atma DB | `omni_db`, `jsonl`, `postgres` (`dsn_env`), or `composite` fan-out |
| Consumers | Atma / Dokim only | Multi-consumer (e.g., `["atma"]`, future domains) |
| Scheduling | Per-user timer | `core/registry.yaml` + `omni launchd` + `core.runs` ledger |
| Credentials | `~/.config/omni/*.env` (`OMNI_PLUGIN_<ID>_*`) | Same (`core/bin/omni-svc`) — zero re-entry on upgrade |

---

## Secrets Configuration (`omni-svc`)

Store provider credentials in `~/.config/omni/plugins.env` (mode `600`, outside Git) and run
commands through `core/bin/omni-svc`:

```bash
# WHOOP Developer API v2
OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=...
# Optional WHOOP settings:
# OMNI_PLUGIN_WHOOP_REFRESH_TOKEN=...
# OMNI_PLUGIN_WHOOP_CLIENT_ID=...
# OMNI_PLUGIN_WHOOP_CLIENT_SECRET=...
# OMNI_PLUGIN_WHOOP_API_BASE=https://api.prod.whoop.com/developer
# OMNI_PLUGIN_WHOOP_TOKEN_URL=https://api.prod.whoop.com/oauth/oauth2/token
# OMNI_PLUGIN_WHOOP_TOKEN_FILE=~/.config/omni/whoop.env       # where refreshed tokens are written back

# Apple Health local export (export.xml or export.json)
OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH=~/exports/apple-health/export.xml

# Google Drive API v3
OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN=...
# Optional Google Drive settings:
# OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN=...
# OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_ID=...
# OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_SECRET=...
# OMNI_PLUGIN_GOOGLE_DRIVE_API_BASE=https://www.googleapis.com/drive/v3

# Spotify Web API v1
OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN=...
# Optional Spotify settings:
# OMNI_PLUGIN_SPOTIFY_REFRESH_TOKEN=...
# OMNI_PLUGIN_SPOTIFY_CLIENT_ID=...
# OMNI_PLUGIN_SPOTIFY_CLIENT_SECRET=...
# OMNI_PLUGIN_SPOTIFY_API_BASE=https://api.spotify.com/v1
```

Never place tokens, passwords, or credential-bearing DSNs in `core/registry.yaml`, plugin
`--option` flags, or `storage_config`. For custom Postgres sinks, pass `dsn_env` naming an env var
loaded by `omni-svc`.

---

## Built-In Providers & Canonical Signals

### WHOOP (`whoop`)
- **API**: WHOOP Developer API **v2** (`/v2/...`). v1 is retired: `/v1/activity/workout` and
  `/v1/recovery` return 404.
- **Auth**: `oauth2` (`OMNI_PLUGIN_WHOOP_ACCESS_TOKEN`). On a 401/403 the plugin performs a
  single-flight OAuth2 `refresh_token` exchange (`threading.Lock` + `fcntl.flock` lockfile)
  against `OMNI_PLUGIN_WHOOP_TOKEN_URL` (default `https://api.prod.whoop.com/oauth/oauth2/token`)
  using `OMNI_PLUGIN_WHOOP_REFRESH_TOKEN` + `OMNI_PLUGIN_WHOOP_CLIENT_ID` +
  `OMNI_PLUGIN_WHOOP_CLIENT_SECRET`, then retries once. WHOOP rotates *both* tokens on refresh, so
  the new pair is written back (atomic, mode `0600`) into the credential env file that supplied it —
  `$OMNI_ENV_DIR/*.env` via `omni-svc`, or the explicit `OMNI_PLUGIN_WHOOP_TOKEN_FILE`. Refresh is
  skipped (and `auth_expired` reported) when no refresh token or no writable token file is present,
  so a refresh is never stranded in memory. See [WHOOP-INTEGRATION.md](WHOOP-INTEGRATION.md) for
  full setup steps.
- **Cursor & overlap window**: maintains per-stream cursors (`stream_cursors`) with a 24-hour
  default overlap window (`overlap_hours`, `DEFAULT_OVERLAP_HOURS = 24`) plus `pending_since`
  tracking for `PENDING_SCORE` workouts, so late-scored and edited records are re-fetched and
  updated in-place via `(external_id, content_hash)` without duplicates.
- **Health check**: `GET {api_base}/v2/user/profile/basic` (classifies `ok`, `auth_missing`,
  `auth_expired`, `rate_limited`, `unreachable`, `error`)
- **Endpoints**: `workouts` -> `GET /v2/activity/workout`, `cycles` -> `GET /v2/cycle`,
  `recovery` -> `GET /v2/recovery`, `sleep` -> `GET /v2/activity/sleep` (paginated with
  `limit` ≤ 25, `start`, and `nextToken`; `offset`/`next_offset` is followed when a
  response uses offset pagination)
- **Streams & canonical `record_type`s**:
  - `workouts` -> `workout`: `duration_min`, `strain`, `sport_id`, `sport`, `avg_hr_bpm`,
    `max_hr_bpm`, `kilojoules`, `zone_duration_ms`, `elevated_minutes` (derived from HR zones 2–5;
    reads v2 `score.zone_durations`, falling back to legacy `score.zone_duration`)
  - `cycles` -> `daily_hr`: `cycle_id`, `avg_hr_bpm`, `max_hr_bpm`, `resting_hr_bpm`,
    `hr_delta_bpm` (`max_hr_bpm - resting_hr_bpm`, joined across `cycles` + `recovery` by
    `cycle_id`), `strain`, `kilojoules`, `elevated_minutes` (`null`). The stream name is the
    WHOOP collection; the canonical `record_type` stays `daily_hr` so Dokim and Apple Health
    share one type.
  - `recovery` -> `recovery`: `cycle_id`, `recovery_score`, `resting_hr_bpm`, `hrv_rmssd_milli`,
    `spo2_percentage`
  - `sleep` -> `sleep`: `duration_min`, `asleep_min`, stage minutes (`light_sleep_min`,
    `slow_wave_sleep_min`, `rem_sleep_min`, `awake_min`, `in_bed_min`), `sleep_performance_pct`,
    `sleep_efficiency_pct`, `respiratory_rate`. Requires OAuth scope `read:sleep`.
- **Atma / Dokim compatibility**: `dokim_sources=["whoop"]`,
  `signal_types=["workout", "daily_hr", "recovery", "sleep"]`,
  `suggested_subtrees=["physical", "physical/movement", "physical/sleep-and-recovery"]`

### Apple Health (`apple_health`)
- **Auth**: `local_export` (`OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH`)
- **Health check**: verifies the XML or JSON export file exists, is readable, and parses cleanly
- **Streams & canonical `record_type`s**:
  - `workouts` -> `workout` (same canonical keys as WHOOP, including `elevated_minutes` when HR
    samples fall within the workout window)
  - `daily_hr` -> `daily_hr` (aggregated per UTC day with `avg_hr_bpm`, `max_hr_bpm`,
    `resting_hr_bpm`, `hr_delta_bpm`, and `elevated_minutes`)
- **Atma / Dokim compatibility**: `dokim_sources=["apple_health"]`,
  `signal_types=["workout", "daily_hr"]`,
  `suggested_subtrees=["physical", "physical/movement", "physical/sleep-and-recovery"]`

### Google Drive (`google_drive`)
- **Auth**: `oauth2` (`OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN`, optional
  `OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN`, `OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_ID`,
  `OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_SECRET`, `OMNI_PLUGIN_GOOGLE_DRIVE_API_BASE`)
- **Health check**: `GET {api_base}/about?fields=user(permissionId),storageQuota(usage,limit)`
  (classifies `ok`, `auth_missing`, `auth_expired`, `rate_limited`, `unreachable`, `error`;
  exposes only opaque `permissionId` in `account_hint`, never email or display name)
- **Non-secret options**: `folder_id`, `mime_types`, `lookback_days`, `page_size`,
  `include_trashed` / `exclude_trashed`, `include_shared_drives`, `changes_start_page`
- **Streams & canonical `record_type`s**:
  - `files` -> `document_activity`: `name`, `mime_type`, `modified_time`, `created_time`,
    `size_bytes`, `parents`, `trashed`, `web_view_link` (paginated via `nextPageToken`)
  - `changes` -> `file_change`: `file_id`, `change_type`, `removed`, `time`, `name`,
    `mime_type`, `modified_time`, `size_bytes`, `parents`, `trashed`, `web_view_link`
    (paginated via Drive `startPageToken` / `nextPageToken` / `newStartPageToken`)
- **Atma / Dokim compatibility**: `dokim_sources=["google_drive"]`,
  `signal_types=["document_activity"]`,
  `suggested_subtrees=["mental/reading-and-research", "mental/writing-and-communication"]`

### Spotify (`spotify`, v2.0.0)
- **Auth**: `oauth2` with OAuth PKCE (`OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN`, optional
  `OMNI_PLUGIN_SPOTIFY_REFRESH_TOKEN`, `OMNI_PLUGIN_SPOTIFY_CLIENT_ID`,
  `OMNI_PLUGIN_SPOTIFY_CLIENT_SECRET`, `OMNI_PLUGIN_SPOTIFY_API_BASE`,
  `OMNI_PLUGIN_SPOTIFY_CREDENTIALS_FILE`, `OMNI_PLUGIN_SPOTIFY_EXPIRES_AT`,
  `OMNI_PLUGIN_SPOTIFY_SCOPES`)
- **Health check**: `GET {api_base}/me` (classifies `ok`, `auth_missing`, `auth_expired`,
  `rate_limited`, `unreachable`, `error`; exposes only opaque `id` / `product` in `account_hint`,
  never email or display name)
- **Schedule & Atma compatibility**: `default_schedule="every 1m"`; `atma_compat=False`
  (domain-neutral ETL: `consumers` may list registry domains with `consume`, never `atma`)
- **Non-secret options** (`lib/src/omnikit/plugins/providers/spotify_settings.py`):
  `scope_preset` (`history`, `read`, `all`), `scopes`, `stream_intervals`, `store_raw`, `fields`,
  `lookback_days`, `page_limit` / `limit`, `max_pages`, `market`, `time_range`, `api_base_url`,
  `retention_days` (per-stream UTC pruning via `lib/src/omnikit/plugins/retention.py` on
  `PostgresSink`, `JsonlDumpSink`, and `CompositeSink`), `credentials_file`, `snapshot_mode`
  (`latest` | `history`), `request_timeout_s`, `max_retries`, `max_retry_after_s`
- **Streams & canonical `record_type`s** (15 streams; default enabled: `profile`, `recently_played`):
  - `recently_played` -> `listening_event`: `track_id`, `track_name`, `artists`, `album`,
    `duration_ms`, `context_type`, `played_at` (incremental via `after` epoch ms cursor)
  - `saved_episodes` -> `podcast_episode`: `episode_id`, `name`, `show_name`, `duration_ms`,
    `fully_played`, `resume_position_ms`, `added_at`
  - `profile` -> `spotify_profile`: `id`, `display_name`, `uri`, `external_urls`, `country`,
    `product`, `email` (omitted unless explicitly requested in `fields`)
  - `saved_tracks` -> `spotify_saved_track`, `saved_albums` -> `spotify_saved_album`
  - `playlists` -> `spotify_playlist`, `followed_artists` -> `spotify_followed_artist`
  - `top_tracks` -> `spotify_top_track`, `top_artists` -> `spotify_top_artist`
  - `playback` -> `spotify_playback`
  - `saved_shows` -> `spotify_saved_show`, `saved_audiobooks` -> `spotify_saved_audiobook`
  - `playlist_items` -> `spotify_playlist_item`: `playlist_id`, `playlist_snapshot_id`, `position`,
    `added_at`, `added_by`, `is_local`, `item_type`, `item_id`, `item`. Fans out over the owner's
    playlists and re-reads one only when its `snapshot_id` changed (cursor `playlist_snapshots`).
    Rows are keyed `playlist_items:<playlist>:<position>`, so when a playlist shrinks the old tail
    rows stay in `plugins.records`: read a playlist's current items by its latest
    `playlist_snapshot_id`. A playlist the API refuses (403/404) is skipped, listed in the cursor's
    `playlist_skipped`, and retried next poll; other errors fail the poll as usual. Don't set
    `retention_days.playlist_items`: unchanged playlists are not re-read, so pruning would delete
    their current rows.
  - `queue` -> `spotify_queue` (`currently_playing`, `queue`), `devices` -> `spotify_devices`
- **CLI** (`core/omni_core/plugins.py`):
  - `omni plugin connect spotify [--client-id ...] [--scope-preset history|read|all] [--enable]`
  - `omni plugin connection spotify` / `omni plugin disconnect spotify`
  - `omni plugin watch spotify [--cycles N]` (foreground polling loop)

---

## Omni OS CLI Usage

Ensure `003_plugins.sql` has been applied first:

```bash
omni-svc omni migrate
```

Manage plugins from the CLI:

```bash
# List available providers, auth readiness, and last sync/health status
omni-svc omni plugin list

# Interactive OAuth2 authorization & atomic 0600 token persistence (whoop, google_drive, spotify)
omni-svc omni plugin auth whoop        # standalone Atma: atma plugin auth whoop

# Enable WHOOP with default Omni DB sink and Atma consumer
omni-svc omni plugin enable whoop --streams workouts,cycles,recovery,sleep --schedule "every 30m" --consumers atma

# Configure a composite sink (Omni DB + deduped JSONL archive)
omni-svc omni plugin config whoop \
  --storage-json '{"kind":"composite","targets":[{"kind":"omni_db"},{"kind":"jsonl","path":"~/data/whoop.jsonl","dedupe":true}]}'

# Run a live health check (exit 0 when healthy, exit 1 otherwise)
omni-svc omni plugin health whoop

# Sync one plugin (or --all enabled plugins); --dry-run fetches without writing
omni-svc omni plugin sync whoop --dry-run
omni-svc omni plugin sync whoop

# Disable a plugin for sync --all. Stop any dedicated sync job separately.
omni-svc omni plugin disable whoop
```

### Schedule a sync job

Use `omni plugin enable` or `omni plugin config` to save provider settings in
`plugins.configs`. The `--schedule` option tells Core when to flag stale data.
To start periodic syncs, add a script job to the existing `jobs` mapping in
`core/registry.yaml`. If your registry has a top-level `plugins` key, remove it
before loading the registry. It never configured providers or scheduled syncs.

This WHOOP job matches the 30-minute interval in the enable command above. It uses
the `script` harness and `atma` domain from `core/registry.example.yaml`.

```yaml
jobs:
  whoop-sync:
    domain: atma
    harness: script
    launchd: org.omnios.whoop-sync
    schedule: "every 30m"
    command: [omni, plugin, sync, whoop]
```

Choose a launchd label unique to this installation. Preview the timer with
`omni launchd diff whoop-sync`. With the owner's approval, install it with
`omni launchd apply whoop-sync`. A job naming one provider syncs it even when
disabled. Use `omni plugin sync --all` for a shared job that polls only enabled
providers. See [Raga](RAGA.md#setting-it-up-on-an-instance) for Spotify's per-stream intervals.

### Domain consumers

`consumers` names who receives each synced batch. `atma` is built in (ingest + Dokim). Any other
name must be a registry domain that declares `consume`:

```yaml
# core/registry.yaml
domains:
  raga: {workdir: ~/omni/raga, consume: [bin/raga, ingest], consume_env: [OMNI_DATABASE_URL]}
```

```bash
omni-svc omni plugin config spotify --consumers raga
```

After the sink write, core runs `<workdir>/bin/raga ingest --provider spotify` in the domain's
workdir with the batch as canonical JSONL (`PluginRecord.to_dict()`, `raw` included) on stdin, and
records the outcome in `plugins.sync_runs.consumer_results.raga`. The consumer's environment holds
only `PATH`, `HOME`, `USER`, `LOGNAME`, locale, `TZ`, `TMPDIR` and the names in `consume_env`:
core runs with every machine secret loaded, and none of them reach a domain unless it names them. A non-zero exit fails the sync and
leaves the cursor where it was, so the next poll re-sends the records: consumers must be idempotent.
Empty batches are not handed off. Core never imports domain code or reads a domain's database.
`omni plugin enable|config --consumers` rejects a name that is neither `atma` nor such a domain.

---

## Rate limits, cooldown and stale data

A provider that answers HTTP 429 with a `Retry-After` (Spotify also sends `QUOTA_EXCEEDED`, with waits
of many hours) must be left alone, not retried every schedule tick. A failed `pull()` can set
`SyncResult.retry_after_s`; core then:

- stores `plugins.configs.blocked_until` and `blocked_reason` (capped at two days, so a bad header
  cannot park a plugin for good) and records the health status `rate_limited` from the pull itself,
  without a health probe that would spend more of the quota;
- skips every later `sync` and `health` until `blocked_until` passes, with no request and no run
  recorded. `omni plugin sync` prints `paused   until <time> (<reason>)` and exits 0, so a scheduled job
  shows a wait, not a failure. `omni plugin list` shows `PAUSED until <time>`;
- clears the cooldown on the next successful sync. `--ignore-cooldown` on `sync` or `health` goes
  ahead anyway, for an operator who knows the limit has lifted.

The Spotify provider reports the `Retry-After` of a 429 on every stream, including the history reader.
Other providers opt in by setting `retry_after_s` on a failed `SyncResult`.

**Status in the app.** The app reads the status Atma has stored. A good sync records `ok`. The bridge
usually has no plugin credentials, so its "Check health" reports what the last sync proved instead of
`auth_missing`; a sync older than 48 hours counts as an error. When Omni core polls a plugin without
the `atma` consumer (Spotify for Raga, say), it sends Atma the status, streams and schedule with
`atma plugin health-report --sync-status`, and never a record. The app shows that plugin as managed by
Omni, with its settings locked.

**Not configured.** An enabled plugin with no credentials (`health_check` status `auth_missing`,
for example Google Drive on a machine that was never connected) is not a sync failure.
`atma plugin sync` and `omni plugin sync` store plugin health as `not_configured`, log
`skipped: not configured` once at info, and exit 0 when every connected plugin succeeded.
Later ticks stay quiet. A pull that errors while credentials are present, including
`auth_expired`, still fails that plugin and the job exits non-zero.

**Stale data.** An enabled plugin is stale when no sync has succeeded for three schedule intervals
(never less than ten minutes). A plugin that never synced is measured from when its config was
created. Set `options.stale_after_s` to override the threshold. `omni plugin list` marks
`STALE (last ok sync <time>)`, the JSON has `stale`, `last_ok_at`, `stale_after_s` and `paused`, and
`omni plugin list --check` exits 1 when an enabled plugin is paused or stale, which is what a monitor
or scheduled job should call.

## Upgrading from Standalone Atma to Omni OS

When upgrading an existing standalone Atma installation to full Omni OS:

```bash
# Preview what will be migrated without making changes
omni-svc omni plugin migrate-from-atma --dry-run

# Import standalone configs + historical records into Omni DB and hand off ownership
omni-svc omni plugin migrate-from-atma
```

What `migrate-from-atma` does:
1. Calls `atma/bin/atma plugin export --json` to read standalone configs and records over CLI.
2. Idempotently upserts configs into `plugins.configs` (preserving streams, schedule, cursor, and
   non-secret options, with `consumers=["atma"]`) and records into `plugins.records` (deduped by
   `(plugin_id, external_id)` and `content_hash`).
3. Calls `atma/bin/atma plugin handoff --provider <id> --managed-by omni` so standalone Atma marks
   the provider as Omni-managed and avoids double polling.

---

## Adding a New Provider

1. Create `lib/src/omnikit/plugins/providers/<provider>.py` implementing the `Plugin` protocol:
   - `manifest() -> PluginManifest` (declare `AuthSpec` env var *names* only and `AtmaCompatSpec`)
   - `health_check(config, env) -> HealthResult`
   - `pull(config, env, *, since=None, cursor=None) -> SyncResult`
2. Accept an injectable transport or local file path so unit tests run 100% offline with zero live
   credentials.
3. Register the provider in `lib/src/omnikit/plugins/registry.py` (`ensure_builtin_plugins`) and
   export it from `lib/src/omnikit/plugins/providers/__init__.py`.
4. Add offline unit tests under `lib/tests/test_<provider>_plugin.py` covering manifest metadata,
   all `health_check` classifications, pagination/parsing, and canonical record normalization.

---

## Data Contracts & Extension Hooks

Plugin **connection/auth management** (`AuthSpec`, OAuth token stores, and `~/.config/omni/*.env`) is
explicitly separated from **Data Contracts** (`lib/src/omnikit/plugins/data_contract.py`):

- **`DataContract` / `StreamContract` / `FieldSpec` / `PullConfig`**: Declarative, non-secret schemas
  and default pull schedules/limits. Built-in contracts are registered out-of-the-box for `whoop`
  (`WHOOP_DATA_CONTRACT`) and `spotify` (`SPOTIFY_DATA_CONTRACT`).
- **Inspect contracts**:
  ```bash
  omni plugin contract              # list all registered data contracts
  omni plugin contract spotify --json
  ```
- **Extension Hooks (`HookRegistry`)**: Technical users can register custom `register_pull_hook(...)`
  (additive records) and `register_transform_hook(...)` (per-record enrichment/filtering) hooks
  without altering default schemas. Every record produced by `apply_hooks(...)` is validated against
  the plugin's `DataContract` before being persisted in `PluginManager.sync()` or `atma.api.utils.plugins.sync_plugin()`.
- Secrets remain strictly in `~/.config/omni/*.env` and never enter `PullConfig` or `DataContract`.
