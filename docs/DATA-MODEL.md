# Omni OS data model

Atma and core use separate Postgres databases. This diagram shows the records involved in task capture, classification, completion and execution. The SQL migrations define the full physical schema.

Atma's tables map cleanly onto its three decoupled pillars:

- **Dharma** (personal task manager, routines, schedules, and completions — decoupled from any specific Soul Tree so organizations or groups can swap trees): `tasks`, `task_schedule_revisions`, `task_completions`, `atma_connections`, `atma_request_receipts`.
- **Soul Tree** (unbounded hierarchical/graph taxonomy of subjects & skills, curation tooling, and classification/training pipeline): `tags`, `task_tags`, `classification_feedback`, `agent_domains`, plus the declarative YAML source in `atma/soul_tree/`.
- **Dokim** (governance rules, verification, testing, and validated point awarding, including future Opt-Out Exams): `evidence`, `completion_evidence` and `dokim_assessments` for completion proof, `verifications` for lesson and artifact grading, governed write locks, and completion award validation.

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

Development work is tracked on the Omni board via `omni board` (`core/bin/omni-board`), stored in the `board` Postgres schema (`core/board/001_board.sql`–`003_delegation.sql`) at `OMNI_BOARD_URL` (falling back to `OMNI_DATABASE_URL`, the core database). `board.cards` holds each card's metadata, workflow status (`backlog`, `ready`, `in_progress`, `review`, `blocked`, `done`, `dropped`), scope (`base` or `instance`), priority (`1`–`5`), single-agent claim (`assignee`, `claimed_at`), delegation (`target_harness`, `review_tier`), and linked `branch`/`pr_url`. `board.card_dependencies` tracks card-to-card DAG edges (`card_id`, `depends_on_id`). `board.events` is an append-only audit log referencing `board.cards(id)` that records every transition (`created`, `edited`, `claimed`, `released`, `moved`, `commented`, `linked`, `dep_added`, `dep_removed`, `delegated`) along with the server-enforced database role (`account`), `os_user`, declared `actor` (`OMNI_AGENT`), and JSONB `data`.

Every task has a Dharma `kind`, derived by the database (migration 008) so it can't drift: `errand` when the category is `errand`, otherwise `routine` when it has a schedule, otherwise `task`. An errand is upkeep with no growth. Like `unclassified`, the `errand` category is a state outside the Soul Tree roots: an errand links no tags and its completions record 0 points, but it is tracked, scheduled and completed like any task. A recurring errand is an errand with a schedule. The classification snapshot records `kind`, who decided it (`kind_source: owner`, else Odin), the errand detector's evidence (`errand`), per-clause routing for a compound title (`compound`) and a schedule read from the title (`schedule_inferred`). Re-filing a task as an errand appends a `classification_feedback` row with `corrected_category = 'errand'`.

A structured routine stores its kind, count and IANA time zone. A database trigger journals schedule creation, replacement and removal. New completion snapshots capture the title, category, tag IDs and paths, and the source channel. Routine events also store the local date, inclusive period start, exclusive period end and target. Points remain in the completion row. Older events retain their original data and may have no snapshot.

Completion and schedule edits serialize on the task row. Completion counts distinct check-in dates in the active period before inserting an award in the same transaction. Repeated check-ins in the same period after the quota is met return zero additional points. The owner can archive a task to retain history; the existing explicit hard-delete API removes dependent records.

## Completion proof (Dokim)

Migrations 009–011 add the records Dokim needs to decide whether a completion's points can be trusted.

- **Attribution** (`009`). Each `task_completions` row records `credit_state` (`unverified`, `self_verified` or `verified`), `source` and `connection_id`. `source` is the channel: `self_report` for the owner's app, CLI or API token, and `mcp` or `rest` for the connection bridge. `connection_id` is the `atma_connections` grant behind a bridge check-in. The check-in snapshot repeats `source`. Rows from before 009 read `unverified` and `self_report` with no connection. A connection is revoked, never deleted, so the reference stays valid.
- **Evidence** (`010`). An `evidence` row points at proof. It records:
  - `kind`: `file`, `image`, `audio`, `video`, `text` or `telemetry`.
  - `uri`: where the file lives in object storage.
  - `content_hash`, size and MIME type.
  - `meta`: structured signal such as duration, device, metric, value, time window and external ID.

  Telemetry needs no file, and media bytes never go into Postgres. `completion_evidence` links evidence to completions, many to many. After insert only `state` can change, so a verdict made against a hash stays bound to those bytes. Deleting a task keeps its evidence and clears `task_id`.
- **Assessments** (`011`). `dokim_assessments` is an append-only ledger with one row per attempt to verify a completion. Each row records:
  - `tier`: `static`, `dynamic` or `agentic`.
  - `policy`, `actor`, and the grader's `skill` and version.
  - `inputs`, `verdict`, `confidence`, `rationale` and `transcript`.
  - `idempotency_key`, which is unique.

  Updates are rejected. The latest row for a completion, by `created_at` and then `id`, decides it, so revoking a bad verdict means appending a new one. `utils/dokim.latest_assessment` reads that row.

Three pieces are not wired yet:
- evidence ingestion and Dokim's MCP tools
- `auto_verify` writing assessments
- deriving `credit_state` from the latest assessment

Until they are, new completions are recorded `unverified`. `verifications` remains the record for lesson and artifact grading. The proposed flow for evidence and corrections is in the [accountability architecture](ATMA-ACCOUNTABILITY.md).

## Agent connections and refresh

Migration `006_agent_connections.sql` adds three installation-local tables. `atma_connections` stores a named grant, its permissions, a token digest, and its revocation time. `atma_request_receipts` belongs to one connection and records a request ID, argument fingerprint and committed result. This lets a sender retry a check-in after losing the response. A check-in through a connection records that connection on the completion (migration 009). An archived task retains its completion rows.

Task, tag, task-tag and completion changes advance `atma_change_clock` once per writing transaction. PostgreSQL delivers a notification on commit. The native app and MCP clients can use the revision to refresh after a burst or disconnect. It is an invalidation cursor for this single-owner installation. A durable queue with per-consumer acknowledgements would be needed for integrations that must process every individual change.
