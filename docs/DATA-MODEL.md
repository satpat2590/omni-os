# Omni OS data model

Atma and core use separate Postgres databases. This diagram shows the records involved in task capture, classification, completion and execution. The SQL migrations define the full physical schema.

```mermaid
erDiagram
  USERS ||--o{ TASKS : "owns or creates"
  TAGS o|--o{ TAGS : parents
  TASKS ||--o{ TASK_TAGS : has
  TAGS ||--o{ TASK_TAGS : classifies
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
          jsonb classification }
  TAGS { int id PK
         int parent_tag_id FK
         string name
         string category }
  TASK_TAGS { int task_id PK,FK
              int tag_id PK,FK }
  TASK_COMPLETIONS { int id PK
                     int task_id FK
                     int points }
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

Category is a value on a task or tag. The four graph roots are generated. A top-level tag has a null parent. Task membership is many-to-many. Reparenting changes the current rollup while the original classification snapshot retains its proposed path and selected ID. Old tasks can have a null snapshot. The native World Tree reads task membership and stored completion points. The 28-day SQL view remains available to other clients.

The YAML registry identifies jobs by name. Each run records that name and registry revision in the core database. These fields are a logical reference across storage systems. Model calls from Atma are currently direct requests and produce no core run record.

Development work is tracked on the Omni board via `omni board` (`core/bin/omni-board`), stored in the `board` Postgres schema (`core/board/001_board.sql`) at `OMNI_BOARD_URL` (falling back to `OMNI_DATABASE_URL`, the core database). `board.cards` holds each card's metadata, workflow status (`backlog`, `ready`, `in_progress`, `review`, `blocked`, `done`, `dropped`), scope (`base` or `instance`), priority (`1`–`5`), single-agent claim (`assignee`, `claimed_at`), and linked `branch`/`pr_url`. `board.events` is an append-only audit log referencing `board.cards(id)` that records every transition (`created`, `edited`, `claimed`, `released`, `moved`, `commented`, `linked`) along with the server-enforced database role (`account`), `os_user`, declared `actor` (`OMNI_AGENT`), and JSONB `data`.
