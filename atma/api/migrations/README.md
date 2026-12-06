# Atma migrations

`scripts/migrate.py` applies these in number order, once each, and records them in
`public.schema_migrations`.

| File | What it does |
|---|---|
| `000_base.sql` | Creates Atma from nothing: 13 tables, 3 views, and the `tasks.updated_at` trigger. It was generated from the live schema with Supabase's RLS policies and a non-Atma table removed. |
| `001_owner_type.sql` | Makes the human owner's `tasks.owner_type` the value `owner`, in databases from before Omni OS. |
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
