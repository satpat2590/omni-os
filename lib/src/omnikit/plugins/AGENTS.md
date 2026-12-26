# Omni OS plugin SDK — agent guide

This directory is the shared, zero-hard-dependency plugin SDK used by **Omni OS Core**
(`omni plugin ...`) and **standalone Atma** (`atma plugin ...`). It defines the canonical
telemetry record contract every external provider (WHOOP, Apple Health, Google Drive, Spotify)
maps into, plus the storage sinks and the provider implementations themselves.

## File map

| File | Role |
|---|---|
| `contract.py` | `Plugin` protocol, `PluginManifest` / `AuthSpec` / `StreamSpec` / `AtmaCompatSpec`, `PluginConfig`, `HealthResult`, `PluginRecord`, `SyncResult`, JSONL + `content_hash` helpers. No third-party deps. |
| `data_contract.py` | Declarative `DataContract`, `StreamContract`, `PullConfig`, and `HookRegistry` extension hooks. |
| `oauth2.py` | Interactive OAuth2 authorization, single-flight refresh, and atomic mode-`0600` `.env` token persistence (`whoop`, `google_drive`, `spotify`). |
| `registry.py` | Built-in provider discovery (`ensure_builtin_plugins`) and register/get/list. |
| `retention.py` | Per-stream UTC record pruning across storage sinks. |
| `runtime.py` | Shared Core and Atma sync lifecycle, rate-limit cooldowns, and health snapshots. |
| `storage.py` | `RecordSink` protocol; `JsonlDumpSink`, `PostgresSink`, `CompositeSink`. |
| `providers/whoop.py` | WHOOP Developer API v2 (`workouts`, `cycles`→`daily_hr`, `recovery`, `sleep`), single-flight OAuth2 refresh-on-401 with persisted token rotation, per-stream cursors + 24h overlap window. |
| `providers/apple_health.py` | Local XML/JSON export → `workout`, `daily_hr`. |
| `providers/google_drive.py` | Drive API v3 → `document_activity`, `file_change`. |
| `providers/spotify*.py` | Spotify Web API v1 (v2.0.0: 15 library/player streams, PKCE auth, foreground Connect remote actions, per-stream clocks & retention; `compatible=False`, consumed by domains such as `raga`). |

## Canonical record contract

Every provider emits `PluginRecord` (in `contract.py`) with UTC `observed_at`/`ended_at`, a
deterministic `sha256:` `content_hash`, and two JSONB payloads:

- `normalized` — canonical, cross-provider-comparable fields (what Dokim rules evaluate).
- `raw` — the provider's original payload (audit only; never trusted by rules).

Canonical health/physical `record_type`s are `workout`, `daily_hr`, `recovery`, and `sleep`.
WHOOP stream `cycles` emits canonical `daily_hr` (the stream name is the provider collection;
`record_type` is the cross-provider type). `whoop` and `apple_health` share the exact same
`workout`/`daily_hr` shapes so Dokim rules work identically regardless of wearable. See
`docs/PLUGIN-DATA-MODEL.md` for the full data model and the cross-provider precedence question.

## The Plugin protocol

`contract.Plugin` (runtime-checkable) requires three methods:

- `manifest() -> PluginManifest` — declares identity, auth (env var **names** only), streams,
  capabilities, default schedule, and `AtmaCompatSpec`.
- `health_check(config, env) -> HealthResult` — must classify every status in
  `HEALTH_STATUSES` = `ok | auth_missing | auth_expired | rate_limited | unreachable | error`.
- `pull(config, env, *, since=None, cursor=None) -> SyncResult` — returns `records` +
  `next_cursor`; an empty poll must preserve the prior cursor (never invent `last_sync_at`).

Providers are registered once in `registry.ensure_builtin_plugins()` and exported from
`providers/__init__.py`.

## Secrets model (never break this)

- Manifests declare env var **names** only (`OMNI_PLUGIN_<ID>_*`). Values are injected by
  `core/bin/omni-svc` from `$OMNI_ENV_DIR/*.env` (default `~/.config/omni/*.env`).
- `contract.validate_non_secret_options` rejects token/secret/password keys in
  `PluginConfig.options`, `registry.yaml`, and `storage_config`.
- Never put a secret value in a manifest, config, DB row, log line, `detail`, or result.
- OAuth2 providers using `oauth2.persist_env_tokens` / `SpotifyAuth` (`whoop`, `google_drive`,
  `spotify`) write rotated token pairs back into the credential env file (atomic, mode `0600`), and
  only when a writable token file is resolvable.

## Health check & pull conventions

- Use an injectable `transport` callable so unit tests run 100% offline (see `whoop.py`
  `HttpTransport`; `apple_health.py` instead reads a local file path).
- `HealthResult.detail` / `SyncResult.errors` must never contain token values.
- On 401/403, `whoop` performs a single-flight OAuth2 refresh (`threading.Lock` + `fcntl.flock`
  lockfile) + retry and persists the rotated pair atomically (mode `0600`). If refresh is
  impossible (missing refresh token/client creds, or no writable token file) it reports
  `auth_expired` / a `401`-bearing error rather than `error`, and never rotates a token it cannot
  persist.
- `whoop` uses per-stream cursors (`stream_cursors`) with a 24h overlap window
  (`DEFAULT_OVERLAP_HOURS = 24`) and `pending_since` tracking so `PENDING_SCORE` and edited records
  are re-fetched and updated in-place via `content_hash`.

## Storage

Two parallel sinks, same canonical rows:

- Standalone Atma → `public.plugin_records` (`UNIQUE (owner_id, plugin_id, external_id)`),
  migration `atma/api/migrations/015_plugins.sql`.
- Omni OS Core → `plugins.records` (`UNIQUE (plugin_id, external_id)`),
  migration `core/migrations/003_plugins.sql`.

The dedup/upsert key is `(plugin_id, external_id)`; a changed `content_hash` updates the row and
an identical hash skips. See `storage.PostgresSink`.

## Dokim compatibility

Set `AtmaCompatSpec(compatible=True, dokim_sources=("whoop",), signal_types=(...),
suggested_subtrees=(...))` to feed Atma/Dokim. Dokim reads only `enabled AND dokim_registered`
providers (`atma/api/utils/dokim_signals.py:fetch_signals`) and evaluates declarative rules whose
clauses filter by `provider` (`atma/api/utils/dokim_rules.py`).

**Cross-provider entity resolution and precedence** (`atma/api/utils/dokim_signals.py`,
`dokim_precedence.py`, migration `019_dokim_provider_precedence.sql`): overlapping observations from
multiple wearables/providers (e.g. the same workout or UTC day seen by both WHOOP and Apple Health)
cluster via `resolve_signal_groups` (`entity_group_key`, or start-time/duration/sport tolerances)
and filter through `public.dokim_provider_precedence` (task override → most-specific Soul Tree
subtree → owner `*`, in `fallback` or `strict` mode) before clause evaluation. See
`docs/PLUGIN-DATA-MODEL.md` for full details.

## Adding a provider

1. Create `providers/<id>.py` implementing `Plugin` (manifest + health_check + pull).
2. Use an injectable transport or a local file path so tests stay offline.
3. Register it in `registry.ensure_builtin_plugins()` and export it in `providers/__init__.py`.
4. Add offline tests under `lib/tests/test_<id>_plugin.py` (manifest metadata, every
   `health_check` classification, pagination/parsing, canonical normalization).
5. Document its env vars in `docs/PLUGINS.md`.

## Testing

```bash
PYTHONPATH=.:lib/src uv run --python 3.12 --with pytest pytest -q lib/tests
# or, using the repo's interpreter:
PYTHONPATH=.:lib/src $PY -m pytest -q lib/tests
```

Suites run offline with zero live credentials. See `.agents/skills/omni-test/SKILL.md`.
