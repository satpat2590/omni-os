# Omni OS data model

Atma and core use separate Postgres databases. This diagram shows the records involved in task capture, classification, completion and execution. The SQL migrations define the full physical schema.

Atma has three data pillars. The [four keepers](ATMA-ARCHITECTURE.md) describe
who acts on them. Gardener curates the vocabulary and Odin classifies against it.
Dharma history and Dokim evidence survive a change of tree.

- **Dharma** (personal task manager, routines, schedules, completions, and optional goals — decoupled from any specific Soul Tree so organizations or groups can swap trees): `tasks` (including floating `scheduled_on` dates from `028`), `task_schedule_revisions`, `task_completions`, `goals`, `goal_nodes`, `atma_connections`, `atma_connection_invites`, `atma_request_receipts`, `atma_external_actions`, `atma_change_clock`, plus web/OAuth/passkey session and plugin tables (`atma_web_users`, `atma_oauth_*`, `atma_passkeys`, `atma_browser_sessions`, `plugin_configs`, `plugin_records`, `plugin_sync_runs`).
- **Soul Tree** (vocabulary, task links and Odin feedback): `tags`, `task_tags`, `classification_feedback`, `agent_domains`, plus the sharded YAML source in `atma/soul_tree/` (`omni_soul_tree.yaml` + `tree/<root>/<l1>.yaml`).
- **Dokim** (governance rules, verification, exams, and validated point awarding, including opt-out placement and mastery): `evidence`, `completion_evidence`, `dokim_assessments`, `dokim_subtree_rules`, `dokim_checks`, `dokim_rule_versions`, and `dokim_provider_precedence` for completion proof; `exam_sessions`, `exam_answers`, `exam_packs`, and `exam_offers` for level and guide exams; `mastery_attempts`, `mastery_assessments`, `mastery_projections`, `mastery_objective_projections`, `mastery_item_state`, `mastery_quiz_sessions`, `placement_opt_outs`, `agent_quiz_sessions`, and `agent_quiz_promotions` for bounded recall; `curriculum_session_claims` so one study session credits one task; `verifications` for lesson and artifact grading; governed write locks; and completion award validation.

```mermaid
erDiagram
  USERS ||--o{ TASKS : "owns or creates"
  TAGS o|--o{ TAGS : parents
  TASKS ||--o{ TASK_TAGS : has
  TAGS ||--o{ TASK_TAGS : classifies
  TASKS ||--o{ TASK_SCHEDULE_REVISIONS : revises
  TASKS ||--o{ TASK_COMPLETIONS : earns
  ATMA_CONNECTIONS o|--o{ TASK_COMPLETIONS : records
  TASKS o|--o{ EVIDENCE : concerns
  TASK_COMPLETIONS ||--o{ COMPLETION_EVIDENCE : "is supported by"
  EVIDENCE ||--o{ COMPLETION_EVIDENCE : supports
  TASK_COMPLETIONS ||--o{ DOKIM_ASSESSMENTS : "is assessed by"
  TASKS o|--o{ VERIFICATIONS : supports
  TAGS o|--o{ VERIFICATIONS : examines
  USERS ||--o{ AGENT_DOMAINS : covers
  TAGS ||--o{ AGENT_DOMAINS : assigns
  USERS { int id PK }
  TASKS { int id PK
          int assigned_to FK
          int created_by FK
          string category
          string kind
          int priority
          jsonb classification
          jsonb routine }
  TASK_SCHEDULE_REVISIONS { bigint id PK
          int task_id FK
          timestamptz changed_at
          jsonb routine }
  TAGS { int id PK
         int parent_tag_id FK
         string name
         string category }
  TASK_TAGS { int task_id PK,FK
              int tag_id PK,FK }
  TASK_COMPLETIONS { int id PK
                     int task_id FK
                     int points
                     jsonb check_in
                     string credit_state
                     string source
                     uuid connection_id FK }
  ATMA_CONNECTIONS { uuid id PK
                     string name
                     timestamptz revoked_at }
  EVIDENCE { uuid id PK
             int task_id FK
             string kind
             string uri
             string content_hash
             string source
             string external_id
             jsonb meta
             string state }
  COMPLETION_EVIDENCE { int completion_id PK,FK
                        uuid evidence_id PK,FK }
  DOKIM_ASSESSMENTS { bigint id PK
                      int completion_id FK
                      string tier
                      string actor
                      string verdict
                      numeric confidence
                      string idempotency_key }
  RUNS { bigint id PK
         string job
         string registry_sha
         string status
         numeric cost_usd }
  BOARD_CARDS ||--o{ BOARD_EVENTS : logs
  BOARD_CARDS { bigint id PK
                string title
                string status
                string scope
                int priority
                string assignee
                string branch
                string pr_url }
  BOARD_EVENTS { bigint id PK
                 bigint card_id FK
                 timestamptz at
                 string account
                 string os_user
                 string actor
                 string kind
                 jsonb data }
```

Category is a value on a task or tag. The four graph roots are generated. A top-level tag has a null parent. Task membership is many-to-many. Reparenting changes the current rollup while the original classification snapshot retains its proposed path and selected ID. Old tasks can have a null snapshot. The native Soul Tree reads task membership and stored completion points. The 28-day SQL view remains available to other clients.

The YAML registry identifies jobs by name. Each run records that name and registry revision in the core database. These fields are a logical reference across storage systems. Model calls from Atma are currently direct requests and produce no core run record.

Development work is tracked on [the one board](DEVELOPMENT.md#the-one-board) via `omni board` (`core/bin/omni-board`), stored in the `board` Postgres schema (`core/board/001_board.sql`–`005_board_identity.sql`) at `OMNI_BOARD_URL` only. `config/board.yaml` names the repository and board id; `board.identity` must declare the same pair. `board.cards.version` is the compare-and-set token for concurrent writes. `board.cards` holds each card's metadata, workflow status (`backlog`, `ready`, `in_progress`, `review`, `blocked`, `done`, `dropped`), scope (`base` or `instance`), priority (`1`–`5`), single-agent claim (`assignee`, `claimed_at`), delegation (`target_harness`, `review_tier`), and linked `branch`/`pr_url`. `board.card_dependencies` tracks card-to-card DAG edges (`card_id`, `depends_on_id`). `board.events` is an append-only audit log referencing `board.cards(id)` that records every transition (`created`, `edited`, `claimed`, `released`, `moved`, `commented`, `linked`, `dep_added`, `dep_removed`, `delegated`) along with the server-enforced database role (`account`), `os_user`, declared `actor` (`OMNI_AGENT`), and JSONB `data`.

Every task has a Dharma `kind`, derived by the database (migration 008) so it can't drift: `errand` when the category is `errand`, otherwise `routine` when it has a schedule, otherwise `task`. An errand is upkeep with no growth. Like `unclassified`, the `errand` category is a state outside the Soul Tree roots: an errand links no tags and its completions record 0 points, but it is tracked, scheduled and completed like any task. A recurring errand is an errand with a schedule. An errand routine cannot carry Dokim `verification`; create and edit refuse that combination. The classification snapshot records `kind`, who decided it (`kind_source: owner`, else Odin), the errand detector's evidence (`errand`), per-clause routing for a compound title (`compound`) and a schedule read from the title (`schedule_inferred`). Re-filing a task as an errand appends a `classification_feedback` row with `corrected_category = 'errand'`.

A structured routine stores its kind, count and IANA time zone. A database trigger journals schedule creation, replacement and removal. New completion snapshots capture the title, category, tag IDs and paths, the source channel, the actor (`{kind: owner}`, `{kind: connection, connection_id, name}` with the name the connection had when it acted, or `{kind: verifier, verifier}`) and a summary of any evidence offered. Routine events also store the local date, inclusive period start, exclusive period end and target. Points remain in the completion row. Older events retain their original data and may have no snapshot.

Completion and schedule edits serialize on the task row. Completion counts distinct check-in dates in the active period before inserting an award in the same transaction. Repeated check-ins in the same period after the quota is met return zero additional points. The owner can archive a task to retain its history.

The hard-delete API removes the task, notifications, tag links, completions and their proof links in one transaction. Database cascades also remove dependent assessments, Dokim checks, schedule revisions and classification feedback. Evidence and external action records are retained with their task reference cleared. A restrictive legacy dependency, such as a self-assessment, delegation, skill requirement or lesson verification, causes the entire delete to roll back.

### Dharma Goals and Compass cache

- **Goals (`goals`, `goal_nodes`).** `goals` stores optional user intentions (`id`, `owner_id`, `title`, `description`, `status` in `active|paused|achieved|archived`, `priority` in `primary|exploring`, timestamps). `goal_nodes` anchors goals to Soul Tree nodes (`goal_id`, `tree_id`, `node_id`, `role` in `target|supporting`, `source` in `manual|agent|search`) using the same `tree_id` + `node_id` decoupling as `task_tags` (migration `035`) so swapping Soul Trees never deletes user goals. Neither table auto-creates Dharma tasks.
- **Atma Compass index.** Atma Compass's local node-embedding `.npz` index is an ephemeral, `content_hash`-keyed local cache derived from the active Soul Tree YAML and is not authoritative database state.

## Completion proof (Dokim)

Migrations `009`–`012`, `016`, `018`–`019`, `021`–`022`, `027`, `029`, and `032`–`033` define the records Dokim uses to decide whether a completion's points and skill mastery can be trusted. Every completion, from the app, the CLI, the connection bridge or the nightly verifier, is written by one function, `utils.dharma.complete_task_record`, so all of them get the same snapshot, recurrence and routine-quota rules, evidence handling and assessment.

- **Attribution** (`009`). Each `task_completions` row records `credit_state` (`unverified`, `self_verified` or `verified`), `source` and `connection_id`. `source` is the channel: `self_report` for the owner's app, CLI or API token, `mcp` or `rest` for the connection bridge, and `verifier` for the nightly device and data verifiers (`atma/api/scripts/auto_verify.py` / `utils/dokim_runner.py`). `connection_id` is the `atma_connections` grant behind a bridge check-in. The check-in snapshot repeats `source`. Rows from before 009 read `unverified` and `self_report` with no connection. A connection is revoked, never deleted, so the reference stays valid.
- **Evidence** (`010`). An `evidence` row points at proof. It records:
  - `kind`: `file`, `image`, `audio`, `video`, `text` or `telemetry`.
  - `uri`: where the file lives in object storage.
  - `content_hash`, size and MIME type.
  - `meta`: structured signal such as duration, device, metric, value, time window and external ID.

  - `source`: the instrument or service the proof came from (`whoop`, `apple_health`, `strava`, `photo`), not the agent that relayed it.
  - `external_id` (`012`, versioned in `021`): that service's ID for the observed thing, such as a workout ID. Identical payloads reuse the existing `(owner_id, source, external_id, version)` row so a retried report, a second agent, or the nightly verifier seeing the same workout does not duplicate it, while a changed/corrected payload appends an immutable `version + 1` (`supersedes`, `reporter`) so earlier verdicts stay bound to the exact version they judged. That evidence can complete a given task only once; the same workout may support completions of different tasks.

  A check-in carries evidence as `CompletionData.evidence` (`atma_complete_task`'s `evidence`, or `evidence` in the REST check-in body). Telemetry needs no file, and media bytes never go into Postgres. `completion_evidence` links evidence to completions, many to many. After insert a version row's content is immutable (only `state` can change), so a verdict made against a hash stays bound to those bytes. Deleting a task keeps its evidence and clears `task_id`.
- **Assessments** (`011`). `dokim_assessments` is an append-only ledger with one row per attempt to verify a completion. Each row records:
  - `tier`: `static`, `dynamic` or `agentic`.
  - `policy`, `actor`, and the grader's `skill` and version.
  - `inputs`, `verdict`, `confidence`, `rationale` and `transcript`.
  - `idempotency_key`, which is unique.

  Updates are rejected. The latest row for a completion, by `created_at` and then `id`, decides it, so revoking a bad verdict means appending a new one. `utils/dokim.latest_assessment` reads that row.

- **Trust policy.** `tasks.verification` names the nightly verifier and may also say how far to trust a completion (`utils/dokim.py`):

  ```json
  {"verifier": "whoop_workout",
   "accept": ["owner", "verifier", "agent"],
   "agent": {"sources": ["whoop", "apple_health"], "min_duration": 20},
   "confirm_above_quality": 4}
  ```

  `accept` lists who may complete the task; a check-in through another channel is refused (403). At check-in Dokim's static tier judges the record and appends an assessment, and `credit_state` follows it: the owner's check-in is `self_verified`; an agent's is `verified` when its evidence comes from a listed source and meets `min_duration`, and otherwise stays `unverified` with verdict `needs_owner`, as does an agent's claim above `confirm_above_quality`. A task with no policy keys keeps the earlier behaviour: `unverified`, no assessment.

  **Rule versions** (`022`). Editing `tasks.verification`, or a `dokim_subtree_rules` clause set, appends an immutable row in `dokim_rule_versions` (`version`, `supersedes`, `reporter`, `spec`, `content_hash`) instead of leaving only the overwritten spec. The same spec again reuses the current version. Rows that already had a spec are version 1 (`reporter` `backfill`). `tasks.verification_version` is the live spec's version, or null when the task has no current spec; a clear is itself a version and is still in the history. A new assessment stores that citation on `inputs.rule_version`, and a new check stores it on `rule_snapshot.rule_version`. Those citations are not rewritten, so a verdict stays tied to the spec it used after the rules change. Assessments written before 022 are left as they are: the ledger is append-only, and their `policy` snapshot is still the spec they judged.
- **Device verification.** `atma dokim run` (or `atma/api/scripts/auto_verify.py`) checks recurring tasks and routines with a verifier. A Dokim proactive run walks each local day of the routine's current period through the run's clock, one credit per day, and the writer applies the period quota, so a 3x/week routine gets at most one completion a day and stops at three. Qualifying records from earlier in that period count, including records observed before the task was created. A verified completion has `source = 'verifier'`, the verifier's evidence (a Whoop workout carries its workout ID), and a `dynamic` assessment that marks it `verified`.

- **Owner confirmation.** A client holding the `confirm` permission (the owner's own app) settles a `needs_owner` completion: `atma_confirm_completion`, or `POST /api/completions/{id}/confirm`. It appends an accepted static assessment (skill `owner_confirm`, its `inputs` naming the assessment it supersedes), and the credit becomes `self_verified`. Completion history carries the latest assessment's `verdict` and `rationale`.
- **Normalized workout view (`018`).** `dokim.daily_workouts` (and `dokim.whoop_daily_workouts` for `plugin_id = 'whoop'`) aggregates `public.plugin_records` (`record_type = 'workout'`) by `(owner_id, plugin_id, as_of_date)` in UTC, projecting `did_workout`, nullable `workout_duration` (minutes), nullable `calories_burned` (`kilojoules / 4.184`), nullable `zone3_plus_minutes` (zones 3+4+5 ms / `60000.0`), `strain`, and `sport`.

Not wired yet: an MCP tool for appending external assessments directly, and agentic-tier open-ended grading (reading assessments over MCP is wired as `atma_list_assessments`). `verifications` remains the record for lesson and artifact grading. The accountability context for evidence and corrections is in the [accountability architecture](ATMA-ACCOUNTABILITY.md).

## Agent connections and refresh

Migration `006_agent_connections.sql` adds three installation-local tables. `atma_connections` stores a named grant, its permissions, a token digest, and its revocation time. `atma_request_receipts` belongs to one connection and records a request ID, argument fingerprint and committed result. This lets a sender retry a check-in after losing the response. A check-in through a connection records that connection on the completion (migration 009). An archived task retains its completion rows.

Task, tag, task-tag and completion changes advance `atma_change_clock` once per writing transaction. PostgreSQL delivers a notification on commit. The native app and MCP clients can use the revision to refresh after a burst or disconnect. It is an invalidation cursor for this single-owner installation. A durable queue with per-consumer acknowledgements would be needed for integrations that must process every individual change.
