# Atma migrations

`scripts/migrate.py` applies these in number order, once each, and records them in
`public.schema_migrations`.

| File | What it does |
|---|---|
| `000_base.sql` | Creates Atma from nothing: 13 tables, 3 views, and the `tasks.updated_at` trigger. It was generated from the live schema with Supabase's RLS policies and a non-Atma table removed. |
| `001_owner_type.sql` | Makes the human owner's `tasks.owner_type` the value `owner`, in databases from before Omni OS. |
| `002_classification.sql` | Adds `tasks.classification` jsonb, a snapshot of the initial decision. Current membership stays in `task_tags`. |
| `003_unclassified.sql` | Keeps legacy domain values valid and adds `unclassified` as an inbox category outside the four roots. |
| `004_base_categories.sql` | Restricts base `tasks.category` to the four Atma roots plus `unclassified`. An instance adds extra categories in a high-numbered migration. |
| `005_routines.sql` | Adds `tasks.routine`, `task_completions.check_in`, and `task_schedule_revisions` so a schedule edit keeps its history. |
| `006_agent_connections.sql` | Adds `atma_change_clock` and the triggers that bump it when Atma projections change, so a client can sync. |
| `007_classification_feedback.sql` | Records each manual tag or category choice next to the classifier's prediction, the gold labels for evaluation and distillation. |
| `008_dharma_kinds.sql` | Adds the `errand` category and the derived `tasks.kind` (`task`, `routine` or `errand`). |
| `009_completion_attribution.sql` | Records each completion's `credit_state` (`unverified`, `self_verified`, `verified`), its `source` channel, and the `connection_id` that made it. |
| `010_evidence.sql` | Adds `evidence` (hashed, append-only pointers to completion proof: media in object storage, telemetry in `meta`) and the `completion_evidence` links. |
| `011_dokim_assessments.sql` | Adds `dokim_assessments`, Dokim's append-only ledger of completion verdicts; the latest per completion wins. |
| `012_evidence_external_id.sql` | Adds `evidence.external_id`, unique per owner and source, so one observed workout or activity is one evidence row however often it is reported. |
| `013_connection_invites.sql` | Adds `atma_connection_invites`: one-time pairing codes (stored as digests) that a client redeems for its own connection. |
| `014_external_actions.sql` | Adds `atma_external_actions`: audit log of off-Atma actions taken by external agents so the owner can review capability gaps. |
| `015_plugins.sql` | Adds `plugin_configs`, `plugin_records`, and `plugin_sync_runs` for standalone Atma plugins and Omni OS CLI-projected telemetry. |
| `016_dokim_rules_and_checks.sql` | Adds `dokim_subtree_rules` (declarative verification rules attached to Soul Tree subtrees) and `dokim_checks` (corroboration queue with retry/expiry and deduplicated pending checks). |
| `017_connection_lifecycle.sql` | Adds `last_used_at` and `expires_at` (with a partial active-expiry index) to `atma_connections` for credential lifecycle tracking and time-bounded tokens. |
| `018_dokim_workout_view.sql` | Creates the `dokim` schema and normalized daily workout views (`dokim.daily_workouts`, `dokim.whoop_daily_workouts`) over `public.plugin_records` (`record_type = 'workout'`). |
| `019_dokim_provider_precedence.sql` | Adds `dokim_provider_precedence` (per-subtree / per-record-type provider ranking) and `plugin_records.entity_group_key` for cross-provider entity resolution. |
| `020_plugins_sync_version.sql` | Adds `plugin_records.sync_version` and `plugin_configs.cursor_version` so overlapping plugin polls cannot overwrite newer records or move cursors backward. |
| `021_evidence_versioning.sql` | Versions `evidence` (`version`, `supersedes`, `reporter`) so a provider correction or conflicting report appends a new immutable version instead of being dropped against the first one; Dokim verdicts bind to the exact version they judged. |
| `022_verification_versioning.sql` | Versions a task's Dokim verification spec and subtree-rule clauses (`dokim_rule_versions`: `version`, `supersedes`, `reporter`). An identical replay reuses the current version; an edit appends the next one. Existing specs are backfilled as version 1. New assessments and checks cite the version they evaluated. |
| `024_classification_history.sql` | Makes `classification_feedback` each task's classification history: adds `actor` and `previous_paths`, and the history-only kinds `resuggest` and `cleared`, which training and live memory skip. |
| `025_classification_path_backfill.sql` | Backfills `tasks.classification->'path'` from linked tags when a manual classification stored an empty path. |
| `026_web_auth.sql` | Adds `atma_web_users` for remote Atma UI password sign-in (owner and read-only viewer accounts) issuing scoped session connections in `atma_connections`. |
| `027_exams.sql` | Adds `exam_sessions` and `exam_answers` for level exams: each question is stored as asked, with its answer key and the first response. |
| `028_dharma_calendar.sql` | Adds the optional floating `tasks.scheduled_on` date for an untimed Dharma item. |
| `029_exam_offers.sql` | Adds `exam_packs` (exams a learning guide wrote for one owner) and `exam_offers` (its offers to sit an exam, and the owner's answers). |
| `030_oauth_clients.sql` | Adds OAuth 2.1 dynamic clients, pending consent requests, and authorization codes. Issued access tokens remain `atma_connections` rows. |
| `031_passkey_connections.sql` | Adds browser-only invites, enrolled WebAuthn public keys, and expiring browser session digests. |
| `032_mastery.sql` | Adds durable mastery attempts, assessments, projections, item state, global curriculum session claims, local mastery quizzes, placement opt-out, and agent-asked quiz fallback tables. |
| `033_mastery_objectives.sql` | Stores mastery projections per curriculum objective so objectives that share a Soul Tree node cannot overwrite each other. |
| `034_verification_author.sql` | Leaves the author of a new verification unset unless the caller supplies one. Existing authors are preserved. |
| `035_community_soul_trees.sql` | Adds multi-tree Dharma mapping and node identity (`tree_id`, `node_id`, `retired_at` on `tags`; `tree_id`, `tree_version`, `tree_content_hash`, `node_id` on `task_tags`; `tree_id`, `pack_version` on `dokim_subtree_rules`). |
| `036_goals.sql` | Adds owner goals and the Soul Tree nodes each goal points at. |
| `037_completions_recent_index.sql` | Indexes `task_completions` newest first, so a page of check-in history no longer sorts every row. No data changes. |

```bash
python3 scripts/migrate.py --status        # applied and pending, change nothing
python3 scripts/migrate.py                 # apply what is pending to $ATMA_DATABASE_URL
python3 scripts/migrate.py --baseline      # an existing Atma database: record 000 as applied
```

Each new change to the schema is a new file, `NNN_short_name.sql`, numbered one past the last.
Migrations are never edited after they have been applied anywhere. They are plain SQL that `psycopg2`
can run as a single statement batch, with no `psql` meta-commands (`\restrict`, `\connect`, …).

The tests build a fresh database from these files for every run (see `tests/conftest.py`), so a
migration that doesn't apply cleanly to an empty database fails the test suite.
