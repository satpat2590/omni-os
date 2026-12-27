# Dokim verifies completion evidence

[Dokim](ATMA-ARCHITECTURE.md) checks the evidence for a Dharma completion and
records a verdict. Odin determines where a task belongs. Dokim determines how
much trust its credit carries. Gardener can link nodes to shared proof requirements.

Dharma books points once. Without corroboration, a completion can remain
`unverified`. The owner can confirm a pending check as `self_verified`, and
device or service evidence can raise trust to `verified` without a second award.

## End-to-End Architecture

```text
External Provider (WHOOP, Apple Health, Google Drive, Spotify, ...)
        │
        ▼
Shared Plugin SDK (lib/src/omnikit/plugins/)
  • PluginManifest (AuthSpec env var names only, streams, AtmaCompatSpec)
  • Canonical UTC PluginRecord (normalized + raw + sha256 content_hash)
        │
        ├── Standalone Atma (`atma plugin sync`)
        │     └─► writes public.plugin_records -> calls dokim_runner.run_dokim_checks()
        │
        └── Omni OS Full Suite (`omni plugin sync`)
              └─► writes plugins.records (omni DB)
              └─► pipes JSONL -> `atma plugin ingest --provider <id> --managed-by omni`
              └─► invokes     -> `atma dokim run --provider <id>`
                                        │
                                        ▼
                       ┌────────────────────────────────────┐
                       │  Dokim Verification Engine (Atma)  │
                       │  • Provider discovery:             │
                       │    public.plugin_configs           │
                       │    (enabled AND dokim_registered)  │
                       │    + built-in verifiers            │
                       │  • Signal adapter:                 │
                       │    dokim_signals.py                │
                       │    (plugin_records + evidence +    │
                       │     recovery -> daily_hr join)     │
                       │  • Declarative rule engine:        │
                       │    dokim_rules.py                  │
                       │    (task.verification > subtree    │
                       │     ancestry in dokim_subtree_rules)│
                       │  • Check queue & runner:           │
                       │    public.dokim_checks +           │
                       │    dokim_runner.py                 │
                       └────────────────┬───────────────────┘
                                        │
               ┌────────────────────────┴────────────────────────┐
               ▼                                                 ▼
  Corroborate existing check-in                     Proactive auto-complete
  (unverified / self_verified -> verified)          (when no check-in exists yet)
    • Lock completion row FOR UPDATE                  • Single writer:
    • Dedupe proof in public.evidence                   complete_task_record(..., source="verifier")
    • Guard single-claim per (evidence, task)         • Link completion_evidence
    • Link completion_evidence                        • Append dynamic dokim_assessments
    • Append dynamic dokim_assessments                • Never duplicates existing window
    • UPDATE credit_state='verified'
      (points unchanged; fires invalidate_atma)
```

## Core Components

### 1. Single Canonical Provider Registry (Zero Duplication)

Dokim does **not** maintain a duplicate provider table. Available providers are discovered directly
from:

- **`public.plugin_configs`** (`WHERE owner_id = %s AND enabled = TRUE AND dokim_registered = TRUE`),
  populated automatically when a compatible plugin is enabled (`atma plugin enable`) or ingested
  from Omni Core (`atma plugin ingest`).
- **Built-in non-plugin verifiers** registered in `atma/api/utils/verifiers.py` (`whoop_workout`,
  `whoop_deficit`, `vault_poem`, `vault_roamings`, `daily_note_reading`, `git_ship`), merged in
  code by `utils/dokim_signals.py:list_dokim_providers`.

### 2. Unified Signal Adapter (`atma/api/utils/dokim_signals.py`)

`fetch_signals(owner_id, window_start, window_end, ...)` normalizes observations from:

1. `public.plugin_records` for enabled, `dokim_registered` plugins.
2. Already-pushed `public.evidence` rows (`kind = 'telemetry'`), deduplicated against
   `plugin_records` by `(provider_id, external_id)`.
3. Legacy `utils/verifiers.py` fallback shim for tasks using `{"verifier": "<name>"}`.

For wearable providers (`whoop`, `apple_health`), canonical signals are `workout`, `daily_hr`, and
`recovery`. When a `daily_hr` record does not already carry `hr_delta_bpm`, the signal adapter joins
the same-cycle or same-day `recovery` record from the same provider and derives:

```text
hr_delta_bpm = max_hr_bpm - resting_hr_bpm
```

When a `workout` record carries `zone_duration_ms`, the signal adapter (and `dokim.daily_workouts`,
Migration `018`) also derives `zone3_plus_minutes = (zone_3 + zone_4 + zone_5) / 60000.0` so
rules such as "Go to the gym" (`go_to_the_gym_verification_rule()` / `GO_TO_THE_GYM_RULE`) can
verify sustained Zone 3+ heart-rate duration alongside `duration_min` and `daily_hr`.

### 3. Declarative Zero-Agentic Rule Engine (`atma/api/utils/dokim_rules.py`)

Rules are pure, deterministic JSON specifications evaluated with zero LLM calls.

#### Task-Level (`tasks.verification`)

`tasks.verification` supports three compatible sections that can be combined on a single task:

```json
{
  "accept": ["owner", "verifier", "agent"],
  "agent": {"sources": ["whoop", "apple_health"], "min_duration": 20},
  "confirm_above_quality": 4,
  "automated": {
    "match": "any",
    "window_hours": 24,
    "grace_hours": 12,
    "auto_complete": true,
    "clauses": [
      {
        "label": "logged workout",
        "provider": "whoop",
        "signal": "workout",
        "predicates": [{"field": "duration_min", "op": ">=", "value": 20}],
        "quality_from": {"field": "strain", "bands": [[10, 5], [6, 4]], "default": 3}
      },
      {
        "label": "daily heart-rate elevation",
        "provider": "whoop",
        "signal": "daily_hr",
        "predicates": [
          {"field": "hr_delta_bpm", "op": ">=", "value": 35},
          {"field": "strain", "op": ">=", "value": 8}
        ],
        "quality_from": {"field": "strain", "bands": [[12, 5], [10, 4]], "default": 3}
      }
    ]
  }
}
```

- Supported predicate operators: `>=`, `<=`, `>`, `<`, `==`, `!=`, `in`, `exists`.
- Dotted field paths (e.g., `zone_duration_ms.zone_three_milli`) are supported.
- Legacy `{"verifier": "whoop_workout"}` specs remain fully supported.
- Edits are versioned (migration `022`). `tasks.verification_version` is the live spec. Each distinct spec is an immutable `dokim_rule_versions` row (`version`, `supersedes`, `reporter`). An identical replay reuses that row. Assessments cite it as `inputs.rule_version`, and checks cite it on `rule_snapshot.rule_version`, so a later edit does not retarget a verdict already recorded. Subtree rules use the same table (`scope = subtree`) and expose the live number as `dokim_subtree_rules.version`.

#### Subtree-Level (`public.dokim_subtree_rules`, Migration `016`)

Rules can be attached once to any Soul Tree subtree slug (e.g., `physical/movement`, `physical`)
so every task in that branch inherits automated verification automatically.

**Resolution Precedence:**
1. Task-level `tasks.verification` (declarative rule or legacy verifier).
2. Most-specific enabled `public.dokim_subtree_rules` along the task's Soul Tree tag ancestry
   (e.g., `physical/movement/strength` -> `physical/movement` -> `physical`), breaking ties by
   lowest `priority`, then lowest `id`.
3. The Dokim group that ships with the tree, unless the task says `{"verifier": "manual"}`.

#### Dokim groups (`atma/soul_tree/dokim_groups.yaml`)

A cluster of nodes shares one kind of proof: strength nodes are proven by a strength workout, every
language node by a quiz or study session. A group lists its nodes, and their children belong to it
unless a more specific group claims them. Groups use the rule format above, with these limits:

- A group confirms a check-in. It never creates one, so `auto_complete` is refused.
- The sport has to fit the node. `sport_key` is the workout's `sport` in snake_case. A workout with no
  sport named counts for strenuous groups when it lasted 20 minutes at strain 8 or more.
- The workout must start within 12 hours of the check-in, whatever the time zone.
- No check is queued unless an enabled plugin emits the group's signal.
- `rule: null` marks nodes nothing can prove yet (languages without an exam, speaking and writing, weight goals). They stay unverified.
- The proof is the session, not the exact exercise: one gym session can confirm both a squat and a
  bench press task.

Assessments keep the group's id, its file's revision and the whole rule. `atma dokim groups [--node
physical/strength-training]` shows them, and `atma soul-tree validate` checks them against the tree.
`ATMA_DOKIM_GROUPS` names another file, or turns groups off when empty.

### 4. Corroboration, Check Queue & Invariants

When `utils/dharma.py`'s `complete_task_record()` records an `unverified` or `self_verified` completion for a task
that resolves to an automated Dokim rule, it atomically enqueues a `pending` row in
`public.dokim_checks` (deduplicated per `(owner_id, completion_id)` via a partial unique index).

When `dokim_runner.run_dokim_checks()` executes (triggered after plugin sync, by `atma dokim run`,
by `POST /api/dokim/run`, or by `atma/api/scripts/auto_verify.py`):

0. **Pre-Flight Eligibility Gate & Tier Gate (`preflight_dokim_eligibility`):**
   - Runs a single cheap SQL `EXISTS(...)` scan checking whether any due `pending` check or any
     active, uncompleted task (one-off, recurring, or routine) with a task-level `verification` or
     enabled `dokim_subtree_rules` exists for `owner_id`.
   - If nothing is eligible, `run_dokim_checks()` **short-circuits immediately** (`short_circuited=True`,
     `eligible=False`) with zero telemetry signal queries or verifier calls.
   - A `tier` gate (`deterministic` default, `agentic`, or `all`) ensures deterministic rules and
     future LLM-based `agentic` checks only execute on eligible tasks matching their tier.

1. **Pending Check Pass:** Evaluates due `pending` checks in `[window_start, window_end]`.
   - **Match:** Calls `dokim.corroborate()`:
     - Locks the `task_completions` row `FOR UPDATE`.
     - Records immutable proof in `public.evidence` (deduplicated by `(owner_id, source, external_id)`).
     - **Double-claim guard:** Refuses to reuse an `evidence_id` that already backs a different
       completion of the same `task_id`.
     - Links `public.completion_evidence`.
     - Appends an idempotent `dynamic` row to `public.dokim_assessments`.
     - Updates `task_completions.credit_state = 'verified'` **without modifying or double-awarding
       `task_completions.points`** ("book credit once"). The existing `invalidate_atma` trigger
       automatically advances `atma_change_clock` for live clients.
     - Marks `dokim_checks.status = 'verified'`.
   - **Miss:** Increments `attempts` and reschedules `next_run_at` with bounded exponential backoff
     (5m -> 10m -> 20m -> 40m -> 60m). Once past `window_end + grace_hours` or
     `attempts >= max_attempts`, marks the check `expired`.
2. **Proactive Pass (`proactive=True`):** For active recurring tasks and routines whose resolved
   rule sets `auto_complete=True` (or uses a legacy `verifier`). A routine is checked one local
   day at a time across its current period (the Monday–Sunday week, or the creation-anchored
   interval block), from the period start through the run's `now`, including qualifying records
   observed before the task was created. The writer applies the period quota, so a 6x/week routine
   gets at most one completion a day and stops at six. A non-routine recurring task still uses one
   window for the whole period. A verified completion is created through
   `complete_task_record(..., source="verifier")` plus a `dynamic` assessment. Existing completions
   are never duplicated. `checked` counts due `dokim_checks` rows only; preflight's
   `has_proactive_candidates` flag is a coarser "some active task has a rule" gate and does not
   mean a pending check was evaluated.

### 5. Verification Ledger & Soul Tree Model

- **`public.evidence` (Migrations `010`, `012`, `021`)**: Immutable versioned proof rows, keyed by
  `(owner_id, source, external_id, version)`.
- **`public.dokim_assessments` (Migration `011`)**: Strictly append-only verdict ledger across
  three tiers (`static`, `dynamic`, `agentic`). The latest row by `(created_at DESC, id DESC)`
  supersedes earlier verdicts—allowing a later dynamic corroboration to upgrade an earlier
  `needs_owner` or `self_verified` decision, or a future revocation to supersede a bad verdict
  without mutating historical rows.
- **`task_completions.credit_state` (Migration `009`)**: Tracks `unverified`, `self_verified`, and
  `verified` independently of `task_completions.points`, enabling downstream Soul Tree rollups to
  segment verified vs. unverified credit cleanly without altering historical point awards.
- **`dokim.daily_workouts` & `dokim.whoop_daily_workouts` (Migration `018`)**: Schema-qualified
  normalized SQL views over `public.plugin_records` (`record_type = 'workout'`) aggregating
  `[owner_id, plugin_id, as_of_date, did_workout, workout_duration, calories_burned, zone3_plus_minutes, strain, sport]`
  by UTC date, with nullable `workout_duration`, `calories_burned` (`kilojoules / 4.184`), and
  `zone3_plus_minutes` (HR zones 3+4+5 ms / 60000.0).

## Interfaces

### CLI (`atma dokim ...`)

```bash
# Discover registered plugin providers, built-in verifiers, and shipping Dokim groups
atma dokim providers [--json]
atma dokim groups [--node <slug>] [--json]

# Configure a subtree rule (custom JSON or built-in gym preset)
atma dokim rules set physical/movement gym-whoop --preset gym
atma dokim rules list [--subtree physical/movement] [--json]
atma dokim rules delete <id>

# Inspect the check queue and overall status
atma dokim checks [--status pending] [--task-id <id>] [--json]
atma dokim status [--json]

# Run corroboration + proactive sweep (also invoked by Omni Core post-ingest)
atma dokim run [--provider whoop] [--task-id <id>] [--no-proactive] [--dry-run] [--json]

# Attach verification rules directly on a task
atma dharma add "Go to the gym" --schedule "3x a week" --verification '{"verifier":"whoop_workout"}'
atma dharma edit <id> --verification '{"automated": ...}'

# Standalone plugin sync triggers Dokim automatically unless --no-dokim is passed
atma plugin sync whoop
atma plugin sync whoop --no-dokim
```

### REST API & MCP Bridge

| MCP Tool | REST Twin | Permission | Description |
|---|---|---|---|
| `atma_list_dokim_providers` | `GET /api/dokim/providers` | `read` | Enabled & registered plugins + built-in verifiers |
| `atma_list_assessments` | `GET /api/completions/{id}/assessments` | `read` | Append-only assessments for a completion |
| `atma_set_task_verification` | `PUT /api/tasks/{id}/verification` | `manage` | Set or clear validated `tasks.verification` (idempotent) |
| `atma_run_dokim_check` | `POST /api/dokim/run` | `manage` | Run check queue corroboration + proactive sweep (idempotent) |

REST also has `/api/dokim/rules` and `/api/dokim/precedence` (`GET`, `POST`, `DELETE /{id}`) and
`/api/dokim/checks` (`GET`), in `atma/mcp/dharma_routes.py`. Reads need `read`, writes `manage`.

### Scheduling

- **Standalone Atma:** `atma plugin sync <provider>` runs Dokim automatically upon successful sync,
  and `atma dokim run` (or `atma/api/scripts/auto_verify.py`) can be scheduled periodically for
  retried checks and proactive sweeps.
- **Omni OS Full Suite:** `omni plugin sync` projects records via `atma plugin ingest` and invokes
  `atma dokim run --provider <id>`. A commented `dokim-sweep` example job is provided in
  `core/registry.example.yaml` for periodic queue sweeps in `core/registry.yaml`.

### Provider Health Propagation, Degradation Flagging & Fallback (OMNI-147)

When Omni Core runs `omni plugin health` / `omni plugin health --all` or encounters a pull failure
during `omni plugin sync`, `core/omni_core/plugins.py` propagates the health status to Atma via
`atma plugin health-report` (persisting `last_health_status`, `last_health_detail`, and
`last_health_at` in `public.plugin_configs`).

`dokim_signals.classify_health_state()` maps provider health into:

- `healthy`: `ok` / `healthy` / `None`
- `non_functional`: `auth_missing`, `auth_expired`, `config_error`, `non_functional`, `not_configured`
- `degraded`: `rate_limited`, `unreachable`, or other transient failures

During `dokim_runner.run_dokim_checks()`:

1. If a rule's primary provider is `degraded` or `non_functional` and fails to match, Dokim
   explicitly flags the check (`health_state`, `degraded_providers`, and a `missing source data`
   reason in `last_error`) instead of silently expiring with a generic miss.
2. If a backup is configured—via `fallback` / `fallback_provider` on the rule or via
   `public.dokim_provider_precedence` in `fallback` mode—Dokim automatically evaluates the healthy
   fallback provider/rule and records `used_fallback=True` in `rule_snapshot` and
   `dokim_assessments.inputs`.
3. `atma dokim providers` and `atma dokim checks` expose `health_state`, `degraded_providers`, and
   `used_fallback` in both JSON and text output.

## Learning progression

[Dokim mastery](DOKIM-MASTERY.md) implements bounded mastery, session credit claims,
trusted grading, Japanese evidence adapters, opt-out placement and the agent-asked
fallback. The [Japanese learning design](DOKIM-JAPANESE-LEARNING.md) is the product
contract.
