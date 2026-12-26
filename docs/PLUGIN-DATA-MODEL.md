# Plugin / telemetry data model & cross-provider precedence

This covers the **telemetry/plugin layer** of the Omni OS data model: how external providers map
into one canonical record shape, where those records are stored, how Dokim consumes them, and how
overlapping providers (e.g. WHOOP vs Apple Health) are resolved via cross-provider entity
resolution and declarative provider precedence. It complements `DATA-MODEL.md` (task/tag/Dokim
physical schema) and `DOKIM-ARCHITECTURE.md` (the Dokim engine).

## 1. Canonical record contract

`lib/src/omnikit/plugins/contract.py` defines `PluginRecord`:

| Field | Meaning |
|---|---|
| `plugin_id` | provider id (`whoop`, `apple_health`, …) |
| `stream` | provider stream name (`workouts`, `cycles`, `recovery`, `sleep`, …) |
| `external_id` | provider's stable id for the observation (`workout:<uuid>`, `cycle:<id>`, `recovery:<cycle_id>`, `sleep:<uuid>`) |
| `record_type` | canonical type (e.g. `workout`, `daily_hr`, `recovery`, `sleep`, `document_activity`, `file_change`, `listening_event`, `podcast_episode`, `spotify_*`, `study_session`) |
| `observed_at` / `ended_at` | UTC instants |
| `normalized` | canonical JSONB — cross-provider comparable; what Dokim rules evaluate |
| `raw` | original provider payload JSONB — audit only |
| `content_hash` | `sha256:` of the canonical fields; drives idempotent upsert |

Canonical **health/physical** record types and their shared field shapes:

- `workout`: `duration_min`, `strain`, `sport_id`, `sport`, `avg_hr_bpm`, `max_hr_bpm`,
  `kilojoules`, `zone_duration_ms`, `elevated_minutes`.
- `daily_hr`: `cycle_id`, `avg_hr_bpm`, `max_hr_bpm`, `resting_hr_bpm`, `hr_delta_bpm`,
  `strain`, `kilojoules`, `elevated_minutes`.
- `recovery`: `cycle_id`, `recovery_score`, `resting_hr_bpm`, `hrv_rmssd_milli`,
  `spo2_percentage`.
- `sleep`: `cycle_id`, `nap`, `duration_min`, `asleep_min`, `in_bed_min`, `awake_min`,
  `light_sleep_min`, `slow_wave_sleep_min`, `rem_sleep_min`, `sleep_cycle_count`,
  `disturbance_count`, `respiratory_rate`, `sleep_performance_pct`, `sleep_efficiency_pct`,
  `sleep_consistency_pct`.

WHOOP stream `cycles` keeps canonical `record_type` `daily_hr` so Dokim and Apple Health
consumers stay aligned. Stream names are provider collections; `record_type` is the shared
canonical type.

Future health types (`steps`, `hrv`, `nutrition`) should be added as additive
`record_type` values and additive fields in `normalized` (never changing an existing field's
meaning).

## 2. Storage layers (two databases, same rows)

| Layer | Table | Dedup key | Migration |
|---|---|---|---|
| Standalone Atma | `public.plugin_records` | `(owner_id, plugin_id, external_id)` | `atma/api/migrations/015_plugins.sql` |
| Omni OS Core | `plugins.records` | `(plugin_id, external_id)` | `core/migrations/003_plugins.sql` |

`atma/api/migrations/019_dokim_provider_precedence.sql` adds:

- `public.plugin_records.entity_group_key` (nullable `TEXT` + partial index) for optional
  persisted cross-provider entity grouping.
- `public.dokim_provider_precedence` keyed by `(owner_id, subtree_slug, record_type)` with
  ranked `providers TEXT[]` and `mode IN ('fallback', 'strict')`.

Provider config lives in `public.plugin_configs` (Atma) / `plugins.configs` (Core) — the single
canonical registry Dokim reads (`enabled AND dokim_registered`). `public.plugin_sync_runs` /
`plugins.sync_runs` journal each poll. Secrets never touch these tables.

## 3. Provider → canonical mapping

- **WHOOP** (`whoop`): `/v2/activity/workout` → `workout`, `/v2/cycle` → `daily_hr`,
  `/v2/recovery` → `recovery`, `/v2/activity/sleep` → `sleep`; joins `cycles` + `recovery`
  by `cycle_id` to compute `hr_delta_bpm = max_hr_bpm - resting_hr_bpm`. Collection fetches
  follow WHOOP `nextToken`/`next_token` cursors and `offset`/`next_offset` when a response
  uses offset pagination. OAuth2 refresh-on-401 with persisted rotation.
- **Apple Health** (`apple_health`): local XML/JSON export → `workout` + `daily_hr` (no
  `recovery` stream yet); derives `elevated_minutes` from granular HR samples.

Both wearables deliberately emit the **same** `workout`/`daily_hr` shapes.

## 4. How Dokim consumes signals

`atma/api/utils/dokim_signals.py:fetch_signals` reads `public.plugin_records` (enabled +
`dokim_registered`) and already-pushed `public.evidence` (`kind='telemetry'`), and joins
same-day/cycle `recovery` to fill `hr_delta_bpm`. `dokim_rules.evaluate_rule` then evaluates
declarative clauses; each clause can name a `provider` (string, list, or `*`).

## 5. Rule & provider precedence

Rule resolution order (`atma/api/utils/dokim_rules.py`):

1. Task-level `tasks.verification` rule wins over subtree rules.
2. Subtree rules resolve most-specific-first along Soul Tree ancestry (ties by lowest `priority`,
   then lowest `id`).
3. Shipping Soul Tree Dokim group (`atma/soul_tree/dokim_groups.yaml`), unless `tasks.verification`
   sets `{"verifier": "manual"}`.

Provider precedence resolution order (`atma/api/utils/dokim_precedence.py`, OMNI-143):

1. Task-level `tasks.verification.provider_precedence` (list or per-`record_type` mapping).
2. Most-specific enabled row in `public.dokim_provider_precedence` along the task's Soul Tree
   ancestry (`physical/movement/strength` → `physical/movement` → `physical`).
3. Owner default (`subtree_slug = '*'`).

At each specificity level, an exact `record_type` match (e.g. `workout`) wins over `record_type = '*'`.

## 6. Cross-provider entity resolution & precedence filtering

Implemented in `atma/api/utils/dokim_signals.py` and wired into `dokim_rules.evaluate_rule` and
`dokim_runner.run_dokim_checks`:

1. **Entity resolution (`resolve_signal_groups`)**:
   - Signals sharing an explicit `entity_group_key` cluster together.
   - Cross-provider `workout` signals cluster into one logical event when `observed_at` is within
     the start-time tolerance (default 15 min / 900s), `duration_min` is within tolerance
     (`max(5 min, 25%)`), and canonicalized `sport` matches (when both specify a non-generic sport).
   - Cross-provider `daily_hr` and `recovery` signals cluster by UTC calendar date.
2. **Precedence filtering (`apply_provider_precedence`)**:
   - **`fallback` mode** (default): within each entity group, keeps only the highest-ranked
     provider's signal(s); if the top-ranked provider has no signal for that event, falls back to
     the next-ranked provider.
   - **`strict` mode**: only keeps signals from `providers[0]`; does not fall back to lower-ranked
     providers.
   - Within `evaluate_rule`, candidate signals also rank by provider precedence before quality,
     primary score, and timestamp.
3. **Observability**:
   - `atma dokim providers` / `GET /api/dokim/providers` includes each provider's `precedence`
     (`best_rank` and configured `rules`).
   - `atma dokim checks` / `GET /api/dokim/checks` includes the effective `precedence` per check.
   - `GET/POST /api/dokim/precedence` and `DELETE /api/dokim/precedence/{id}` manage precedence
     rules.

## 7. Related docs

- `lib/src/omnikit/plugins/AGENTS.md` — how the SDK is coded.
- `docs/PLUGINS.md` — provider reference & secrets.
- `docs/WHOOP-INTEGRATION.md` — user-facing WHOOP guide.
- `docs/APPLE-HEALTH-FEASIBILITY.md` — whether Apple Health can be pulled without per-type consent.
- `docs/DOKIM-ARCHITECTURE.md` — Dokim engine.
- `docs/DATA-MODEL.md` — task/tag/Dokim physical schema.
