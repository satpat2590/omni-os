# Omni OS data model

Atma and core use separate Postgres databases. This diagram shows the records involved in task capture, classification, completion and execution. The SQL migrations define the full physical schema.

```mermaid
erDiagram
  USERS ||--o{ TASKS : "owns or creates"
  TAGS o|--o{ TAGS : parents
  TASKS ||--o{ TASK_TAGS : has
  TAGS ||--o{ TASK_TAGS : classifies
  TASKS ||--o{ TASK_SCHEDULE_REVISIONS : revises
  TASKS ||--o{ TASK_COMPLETIONS : earns
  TASKS o|--o{ VERIFICATIONS : supports
  TAGS o|--o{ VERIFICATIONS : examines
  USERS ||--o{ AGENT_DOMAINS : covers
  TAGS ||--o{ AGENT_DOMAINS : assigns
  USERS { int id PK }
  TASKS { int id PK
          int assigned_to FK
          int created_by FK
          string category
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
                     jsonb check_in }
  RUNS { bigint id PK
         string job
         string registry_sha
         string status
         numeric cost_usd }
```

Category is a value on a task or tag. The four graph roots are generated. A top-level tag has a null parent. Task membership is many-to-many. Reparenting changes the current rollup while the original classification snapshot retains its proposed path and selected ID. Old tasks can have a null snapshot. The native World Tree reads task membership and stored completion points. The 28-day SQL view remains available to other clients.

The YAML registry identifies jobs by name. Each run records that name and registry revision in the core database. These fields are a logical reference across storage systems. Model calls from Atma are currently direct requests and produce no core run record. Company sprint cards live outside both databases.


A structured routine stores its kind, count and IANA time zone. A database trigger journals schedule creation, replacement and removal. New completion snapshots capture the title, category, tag IDs and paths, and self-report source. Routine events also store the local date, inclusive period start, exclusive period end and target. Points remain in the completion row. Older events retain their original data and may have no snapshot.

Completion and schedule edits serialize on the task row. Completion counts distinct check-in dates in the active period before inserting an award in the same transaction. Repeated check-ins in the same period after the quota is met return zero additional points. The owner can archive a task to retain history; the existing explicit hard-delete API removes dependent records. Future evidence references and correction events are described in the [accountability architecture](ATMA-ACCOUNTABILITY.md).

## Agent connections and refresh

Migration 005 adds three installation-local tables. `atma_connections` stores a named grant, its permissions, a token digest, and its revocation time. `atma_request_receipts` belongs to one connection and records a request ID, argument fingerprint and committed result. This lets a sender retry a check-in after losing the response. An archived task retains its completion rows.

Task, tag, task-tag and completion changes advance `atma_change_clock` once per writing transaction. PostgreSQL delivers a notification on commit. The native app and MCP clients can use the revision to refresh after a burst or disconnect. It is an invalidation cursor for this single-owner installation. A durable queue with per-consumer acknowledgements would be needed for integrations that must process every individual change.
