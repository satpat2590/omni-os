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
   (`atma tree` / `atma soul-tree`, `atma/soul_tree/omni_soul_tree.yaml` + `atma/soul_tree/tree/`), and the classification &
   training pipeline (`atma/api/utils/classifiers/`, `scripts/atma-classify`, `scripts/atma-distill`,
   `scripts/atma-train`, `scripts/atma-prototype-refresh`).
3. **Dokim** — Governance rules, verification, exams, mastery, and validated point awarding
   (`atma/api/utils/governance.py`, `utils/verifiers.py`, `utils/dokim.py`, `utils/dokim_rules.py`,
   `utils/exams.py`, `utils/mastery.py`, `utils/placement.py`). Completion proof lives in
   `evidence`, `completion_evidence`, `dokim_checks`, and the append-only `dokim_assessments`
   ledger; `exam_*` and `mastery_*` cover level exams, bounded recall mastery, and opt-out
   placement; `verifications` covers lesson grading.

## Components and what each owns

| Path | Owns | Never does |
|---|---|---|
| `core/omni_core/` | The **registry** (`registry.py`) binding jobs to harnesses; the **runner** (`runner.py`, `adapters.py`: script, hermes, opencode, pi, dsh); the **run ledger** (`ledger.py`, Postgres `core.runs`, spend caps); **launchd** plists from the registry (`launchd.py`); `status`/`plan`/`diagram`; the **development board** (`board.py`, `board_graph.py`, `dispatch.py`, schema `board`) | Interpret a domain's data |
| `core/bin/` | `omni-svc` (loads `~/.config/omni/*.env`), `omni-job` (what launchd runs), `omni-board` (the board CLI with env loaded) | Hold secrets |
| `atma/soul_tree/` & `atma/cli.py` | The decoupled declarative **Soul Tree** (`omni_soul_tree.yaml` + `tree/<root>/<l1>.yaml`, `schema.py`, `affinity.py`) and **CLI-first Atma backend** (`atma/bin/atma`: interactive & `--json` **Dharma** `dharma`/`task`, **Soul Tree** `tree`/`soul-tree`, **Dokim** `dokim`/`mastery`, `plugin`, and migration commands) | Couple Dharma task history to one Soul Tree |
| `atma/api/` | Atma's domain logic, and its legacy REST service (`main.py`, FastAPI adapters only). **Dokim**: `utils/governance.py` (governed task creation and tag moves under a table lock), `utils/verifiers.py`, `utils/dokim.py`, `utils/dokim_rules.py`, `utils/dokim_precedence.py`, `utils/dokim_signals.py`, `utils/exams.py`, `utils/guide_exams.py`, `utils/mastery.py`, `utils/placement.py`. **Soul Tree**: `utils/taxonomy.py` (activity catalog), `utils/classifiers/` (the `flat_fusion` router, swappable backends, training & eval harness), `utils/daily.py` (daily classification pass). **Dharma**: `utils/dharma.py` (tasks, check-ins and summaries; every surface calls it), `utils/points.py` (path-level & weekly-streak points), `utils/skill_tree.py` (point rollups), `utils/routines.py` & `utils/connections.py`, `utils/oauth.py`, `utils/web_auth.py`. Shared: `utils/db.py` (query builder over psycopg2), `utils/auth.py` (bearer tokens), `migrations/` + `scripts/migrate.py` | Call a paid model unless the owner configured one |
| `atma/mcp/` | Scoped local MCP and REST bridge (`local_server.py`; wired by `bridge_registry.py`, `dharma_routes.py`, `exam_routes.py`, `mastery_routes.py`, `host_routes.py`, `oauth_http.py` OAuth 2.1, `browser_passkeys.py` WebAuthn passkeys) and Telegram check-in pilot (`telegram_agent.py`) | Bypass domain rules or leak credentials |
| `scripts/hooks/`, `scripts/install_hooks.py`, `scripts/review_gate.py`, `scripts/omni-dispatch`, `scripts/atma-classify`, `scripts/atma-distill`, `scripts/atma-train` | Repo-managed git hooks (`pre-commit`, `commit-msg`, `pre-push`), risk-tiered review gate (`auto` vs `human`), multi-harness card dispatch, and Soul Tree classifier/training CLIs | Touch production services |
| `web/` | The Omni app: one React frontend served by the bridge at `/app/` and wrapped by the Tauri desktop shell (`web/src-tauri/`). `web/DESIGN.md` is its design contract | Run a classifier or bypass the bridge |
| `raga/` | The music and listening domain: provider ingest, its own `raga` schema, the host library, and the desktop studio (`raga/desktop`, `raga/engine`) | Call provider APIs or read Atma's database |
| `.pi/`, `scripts/gardener*` | Gardener, the standalone Soul Tree curation agent (`docs/GARDENER.md`) | Merge its own release PRs |
| `mac/Desktop.swift` | One SwiftUI binary, built as two apps: **Atma.app** (Dharma capture and history, Soul Tree) and **Omni.app** (start/stop, domains, automations, classifier settings) | Hold business logic; every action goes through `scripts/desktop.py` |
| `scripts/local.py`, `scripts/host_service.py`, `scripts/autostart.py` | The cross-platform host installer (`./install.sh` on macOS/Linux, `.\install.ps1` on Windows): prerequisites, private Postgres cluster in `.omni-local/`, venvs (`api`, `base`), migrations, macOS boot LaunchDaemons / user services (`systemctl --user` on Linux, Task Scheduler on Windows), macOS app bundles | Touch another checkout |
| `scripts/desktop.py` | The apps' local RPC: one JSON request on stdin, one reply on stdout, under a file lock | Listen on a port |
| `scripts/classifier.py` | Classifier settings, the 03:00 daily schedule (`dev.omni.atma-classifier` / `omni-atma-classifier.timer` / `Omni Atma Classifier`), the daily run and its report | Run while Omni's database is stopped |
| `lib/src/omnikit/` | Shared packages: `jev` & `jev_decider` (decision models), `providers` (OpenAI-compatible completion: HTTPS or loopback only, no redirects), `connect` (redacted DB error reasons), `classifier_settings` (`classifier.json`), and `plugins/` (shared Plugin SDK, runtime, OAuth2 & built-in providers) | Know about any one domain |
| `classify/` | The ontology-driven "where does this belong" classifier | |
| `omni-sdlc/` | Agent branches in worktrees, the gated merge lane, and the repo audit | Move the production checkout's branch |
| `dashboard.py`, `system_page.py`, `static/` | The base web dashboard (system page; `/mindmap` redirects `302` when `ATMA_APP_URL` is set, else serves a `410` retired page pointing to `/app/`) | |

## Two installs on one host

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
   **Classify now**. It works through the catalog, then Odin's Soul Tree router (`router.route`,
   default `flat_fusion` with local ONNX/lexical scoring and errand detection, abstaining below the
   confidence gate), then the configured LLM provider when enabled, within a per-pass call budget. It
   never changes tags the owner linked by hand; every decision goes into `tasks.classification`.
3. **Completion (Dharma + Dokim).** `complete_task_record` writes `task_completions` with validated
   points (`10 × path level × routine streak`, adjusted for one-off quality and halved when late; `0`
   for errands, per `utils/points.py`). Each row records its channel (`source`), the connection that
   made it, and `credit_state` (`unverified` until Dokim assesses it). The Soul Tree rolls points up
   the current ancestry.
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
- A client used by several domains → `lib/src/omnikit/`.
- A rule for agents → `AGENTS.md` (short) or a skill here (detailed).
