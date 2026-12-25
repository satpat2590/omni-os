---
name: omni-architecture
description: Map of Omni OS components, their boundaries, data flows and where a given change belongs (core, Atma API, MCP, web and desktop app, Raga, native apps, local installer, omnikit, classify, SDLC). Use when you need to understand how a part works or decide where new code goes.
---

# How Omni OS fits together

Read `docs/OMNI-OS.md` for what Omni OS is (Atma plus the subsystems that run domains),
`docs/PRODUCT.md` for what the base does today, and `docs/DATA-MODEL.md` for records. This skill
is the map.

## Atma's three-pillar architecture

Atma is organized into three decoupled pillars so any person, organization, or group can swap its
own taxonomy without coupling task history or governance rules to a single fixed tree:

1. **Dharma** — Personal task manager, routines, schedules, and completions (`atma dharma ...` /
   `atma task ...`, `tasks`, `task_schedule_revisions`, `task_completions`). Decoupled from the
   Soul Tree so tasks and history survive tree swaps and reorganizations.
2. **Soul Tree** — Unbounded hierarchical/graph taxonomy of subjects & skills, curation tooling
   (`atma tree` / `atma soul-tree`, `atma/soul_tree/omni_soul_tree.yaml`), and the classification &
   training pipeline (`atma/api/utils/classifiers/`, `scripts/atma-classify`, `scripts/atma-distill`,
   `scripts/atma-train`).
3. **Dokim** — Governance rules, verification, testing, and validated point awarding
   (`atma/api/utils/governance.py`, `utils/verifiers.py`, `utils/dokim.py`). Completion proof
   lives in `evidence`, `completion_evidence` and the append-only `dokim_assessments` ledger;
   `verifications` covers lesson grading. Opt-Out Exams are future work.

## Components and what each owns

| Path | Owns | Never does |
|---|---|---|
| `core/omni_core/` | The **registry** (`registry.py`) binding jobs to harnesses; the **runner** (`runner.py`, `adapters.py`: script, hermes, opencode, pi, dsh); the **run ledger** (`ledger.py`, Postgres `core.runs`, spend caps); **launchd** plists from the registry (`launchd.py`); `status`/`plan`/`diagram`; the **development board** (`board.py`, `board_graph.py`, `dispatch.py`, schema `board`) | Interpret a domain's data |
| `core/bin/` | `omni-svc` (loads `~/.config/omni/*.env`), `omni-job` (what launchd runs), `omni-board` (the board CLI with env loaded) | Hold secrets |
| `atma/soul_tree/` & `atma/cli.py` | The decoupled declarative **Soul Tree** (`omni_soul_tree.yaml`, `schema.py`) and **CLI-first Atma backend** (`atma/bin/atma`: interactive & `--json` **Dharma** `dharma`/`task`, **Soul Tree** `tree`/`soul-tree`, and migration commands) | Couple Dharma task history to one Soul Tree |
| `atma/api/` | Atma's domain logic, and its legacy REST service (`main.py`, FastAPI adapters only). **Dokim**: `utils/governance.py` (governed task creation and tag moves under a table lock), `utils/verifiers.py` (evidence checks), `utils/dokim.py` (the deciding assessment for a completion). **Soul Tree**: `utils/taxonomy.py` (activity catalog), `utils/classifiers/` (the `flat_fusion` router, swappable backends, training & eval harness), `utils/daily.py` (daily classification pass). **Dharma**: `utils/dharma.py` (tasks, check-ins and summaries; every surface calls it), `utils/skill_tree.py` (point rollups), `utils/routines.py` & `utils/connections.py` (routines, receipts, scoped grants). Shared: `utils/db.py` (query builder over psycopg2), `utils/auth.py` (bearer tokens), `migrations/` + `scripts/migrate.py` | Call a paid model unless the owner configured one |
| `atma/mcp/` | Scoped local MCP and REST bridge (`local_server.py`; one row per operation, wired by `bridge_registry.py`), Telegram check-in pilot (`telegram_agent.py`), and legacy remote HTTP adapter | Bypass domain rules or leak credentials |
| `scripts/hooks/`, `scripts/install_hooks.py`, `scripts/review_gate.py`, `scripts/omni-dispatch`, `scripts/atma-classify`, `scripts/atma-distill`, `scripts/atma-train` | Repo-managed git hooks (`pre-commit`, `commit-msg`, `pre-push`), risk-tiered review gate (`auto` vs `human`), multi-harness card dispatch, and Soul Tree classifier/training CLIs | Touch production services |
| `web/` | The Omni app: one React frontend served by the bridge at `/app/` and wrapped by the Tauri desktop shell (`web/src-tauri/`). `web/DESIGN.md` is its design contract | Run a classifier or bypass the bridge |
| `raga/` | The music and listening domain: provider ingest, its own `raga` schema, the host library, and the desktop studio (`raga/desktop`, `raga/engine`) | Call provider APIs or read Atma's database |
| `.pi/`, `scripts/gardener*` | Gardener, the standalone Soul Tree curation agent (`docs/GARDENER.md`) | Merge its own release PRs |
| `mac/Desktop.swift` | One SwiftUI binary, built as two apps: **Atma.app** (Dharma capture and history, Soul Tree) and **Omni.app** (start/stop, domains, automations, classifier settings) | Hold business logic; every action goes through `scripts/desktop.py` |
| `scripts/local.py` | The installer (`./install.sh`): prerequisites, the private Postgres cluster in `.omni-local/`, the venvs (`api`, `base`), migrations, app bundles, the classifier schedule | Touch another checkout or system daemons |
| `scripts/desktop.py` | The apps' local RPC: one JSON request on stdin, one reply on stdout, under a file lock | Listen on a port |
| `scripts/classifier.py` | Classifier settings, the 03:00 LaunchAgent (`dev.omni.atma-classifier`), the daily run and its report | Run while Omni is stopped |
| `lib/src/omnikit/` | Shared clients: `jev` (decision models) and `providers` (OpenAI-compatible completion: HTTPS or loopback only, no redirects) | Know about any one domain |
| `classify/` | The ontology-driven "where does this belong" classifier | |
| `omni-sdlc/` | Agent branches in worktrees, the gated merge lane, and the repo audit | Move the production checkout's branch |
| `dashboard.py`, `system_page.py`, `static/` | The base web dashboard (system page; `/mindmap` points/redirects to the Atma web app at `/app/`) | |

## Two installs on one Mac

- **Installed checkout** (`./install.sh`): a private cluster at `<checkout>/.omni-local/socket`, databases
  `atma` and `omni`, apps in `~/Applications`, and per-user state in `.omni-local/`. Several
  checkouts can each have their own install, but the app bundles in `~/Applications` point at
  the last one installed.
- **Production checkout** (`$OMNI_ROOT`, default `$HOME/omni`, on the production forgery): that
  machine's registry, Postgres, and `~/.config/omni/*.env`. Launchd labels `dev.omni.*` can run
  the Atma API (port 8602), the MCP server, and the dashboards. Agents develop in worktrees beside
  it and deploy merged `main` into it only with the owner's OK. Base code must work for both
  installs, so every machine-specific value is configuration.

The owner's personal test instance is a separate account. Agents must not run, be scheduled, or
read or write there. Roles are in `AGENTS.md`.

## The main flows

1. **Capture (Dharma + Dokim).** In Atma.app or CLI (`atma dharma add`): `desktop.py add` →
   `governance.create`. Over HTTP: `POST /api/tasks` (governed when `ATMA_GOVERNANCE=1` or when no
   category is given). Governance runs `taxonomy.match` against the activity catalog
   (`atma/soul_tree/activity_catalog.yaml`): a known everyday activity is tagged immediately with
   confidence 1.0 (`source: catalog`), or filed as an errand; anything else goes to the router.
2. **Classification (Soul Tree).** `scripts/classifier.py` runs `utils/daily.run` at 03:00, or on
   **Classify now**. It works through the catalog, then local NLP (`semantic.choose`, which abstains
   when unsure), then the provider when the owner enabled one, within a per-pass call budget. It
   never changes tags the owner linked by hand; every decision goes into `tasks.classification`.
3. **Completion (Dharma + Dokim).** `complete_task_record` writes `task_completions` with validated
   points (10 × priority, adjusted for recurrence, quality and lateness). Each row records its
   channel (`source`), the connection that made it, and `credit_state` (`unverified` until Dokim
   assesses it). The Soul Tree rolls points up the current ancestry.
4. **Automation.** `omni run JOB` (or **Run** in Omni.app) reads the registry, checks the cap,
   runs the harness, and writes `core.runs`.
5. **Development.** Cards on [the one board](../../../docs/DEVELOPMENT.md#the-one-board) → agent branches in worktrees on the production forgery
   → GitHub PRs → CI and review → merge to `main` → owner-approved deploy of public `main` into
   the production checkout (`omni-release`), including `./install.sh update` so `web/dist` matches
   the pulled `web/` tree. The owner's personal test instance is never part of this flow. Roles
   are in `AGENTS.md`.

## Where does my change go?

- A new automation for one machine → that instance's `core/registry.yaml`, not base.
- A new Atma capability → `atma/api` (logic, tests, a migration if needed), then `desktop.py`
  and `mac/` if the apps expose it.
- Anything about how jobs run, cost or get scheduled → `core`.
- A client used by several domains → `lib/omnikit`.
- A rule for agents → `AGENTS.md` (short) or a skill here (detailed).
