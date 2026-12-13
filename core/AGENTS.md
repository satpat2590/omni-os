# Core Platform: Tier 1 Agent Rules (`platform` / `omni`)

This file governs agents working on the Omni OS **Tier 1** platform layer (`OMNI_SCOPE=platform`, alias `omni`). It extends root `AGENTS.md`.

- **Single source of truth for scope & invariants:** `.agents/agents/platform/manifest.yaml`
- **Role:** Keep the control plane, shared SDK, development board, dispatch, CI, and governance contracts clean, self-hostable, and domain-agnostic.

## Kanban Board Stewardship & Ticket Structuring

- Check existing cards first (`OMNI_AGENT=<you> core/bin/omni-board list`) so work is never duplicated.
- Structure every card with:
  1. Clear scope (`base` vs `instance`) and domain slug (`platform`, `atma`, `soul-tree`, `odin`, or a custom domain slug).
  2. Concrete acceptance criteria and target paths in `--description`.
  3. Dependencies via `core/bin/omni-board depend <card> --on <dep>` when sequencing work.
- Move cards cleanly through `ready` -> `in_progress` -> `review` -> `done`, posting exact verification output via `comment` and linking branches/PRs via `link`.
- Release abandoned claims (`release <id> --note ...`) instead of leaving cards locked.

## Multi-Agent Delegation & Dispatch

- Delegate cards to coding harnesses via `core/bin/omni-dispatch delegate <id> --harness <harness> [--review-tier auto|human]`.
- Preview isolated worktrees, resolved `OMNI_SCOPE`, sibling/dependency context, and launch commands with `core/bin/omni-dispatch plan <id> --json` before running `--execute`.
- `core/omni_core/dispatch.py` discovers domain profiles dynamically from `.agents/agents/*/manifest.yaml` (mapping `omni` -> `platform`).
- Never pass Omni machine secrets (`~/.config/omni/*.env`) into child harness environments; `omni-dispatch` strips sensitive keys automatically.

## Core Control-Plane Invariants

- **Registry (`core/omni_core/registry.py`):** Base ships `core/registry.example.yaml`; instance-specific jobs, domains, and plugins live in `core/registry.yaml` (never committed to base).
- **Runner (`core/omni_core/runner.py`):** Executes registered domain jobs through harness/script adapters without hardcoding domain logic into `core/`.
- **Run Ledger (`core/omni_core/ledger.py`):** Records every run's outcome, timing, and cost; fail closed to unknown cost (`None`) when usage telemetry is partial or uncosted.
- **Launchd (`core/omni_core/launchd.py`):** `omni launchd apply` and `launchctl` run only on the production forgery for owner-approved deploys, migrations, or restarts.
- **Board (`core/omni_core/board.py`):** Schema migrations under `core/board/` are append-only and idempotent under an empty `search_path`.

## How Domains Plug In

1. **Registry:** Domains register jobs and plugin consumers in `core/registry.yaml` following `core/registry.example.yaml`.
2. **Plugins SDK:** Shared provider connectors live in `lib/src/omnikit/plugins/` (see `lib/src/omnikit/plugins/AGENTS.md`). Providers declare auth env var *names* only in their manifest and emit canonical UTC `PluginRecord` rows.
3. **Domain Onboarding:** New domains (e.g., `raga`) follow `docs/DOMAIN-AGENT-TEMPLATE.md` to declare their own folder-local `AGENTS.md`, `.agents/agents/<domain>/manifest.yaml`, and non-interference rules.

## Scope Boundaries

- Under `OMNI_SCOPE=platform` (or `omni`), do not edit `atma/soul_tree/omni_soul_tree.yaml`, `.env`, or `**/*.env`.
- File separate `--domain soul-tree`, `--domain atma`, or `--domain odin` cards for Tier 2/3 changes instead of crossing boundaries.
- Keep base 100% public and machine-neutral (`python3 scripts/hygiene.py`). End every commit with `Card: OMNI-<id>` and `Agent: <OMNI_AGENT>` (`python3 scripts/check_trailers.py origin/main..HEAD`).
