# Core Platform: Tier 1 Agent Rules (`platform` / `omni`)

Extends root `AGENTS.md`. Guidance manifest: `.agents/agents/platform/manifest.yaml` (unfenced, `fence_mode: none`).

## Board & Dispatch

- Check `OMNI_AGENT=<you> core/bin/omni-board list` first; avoid duplicate cards.
- Every card needs scope (`base`/`instance`), domain slug, concrete acceptance criteria, and dependencies (`depend <card> --on <dep>`).
- Delegate with `core/bin/omni-dispatch delegate <id> --harness <harness>`; preview with `omni-dispatch plan <id> --json`.
- Only fenced scopes (`soul-tree`, `odin`, and `gardener`) set `OMNI_SCOPE`; `platform`, `atma`, and `raga` are unfenced. Clear stale scopes with `unset OMNI_SCOPE`.
- Never pass `~/.config/omni/*.env` secrets into child harnesses (`omni-dispatch` strips them automatically).

## Control-Plane Invariants

- **Registry (`core/omni_core/registry.py`):** Base ships `core/registry.example.yaml`; instance config lives in `core/registry.yaml`.
- **Runner (`core/omni_core/runner.py`):** Executes registered jobs without hardcoding domain logic in `core/`.
- **Run Ledger (`core/omni_core/ledger.py`):** Records outcome/timing/cost; fails closed to `None` on partial usage telemetry.
- **Launchd (`core/omni_core/launchd.py`):** Owner-approved deploys/migrations/restarts only, on the production forgery.
- **Board (`core/omni_core/board.py`):** One board for the repository, on the development machine ([The one board](../docs/DEVELOPMENT.md#the-one-board)). Migrations under `core/board/` are append-only and idempotent under empty `search_path`. Do not point an instance at it.

## Domain Plug-In Points

- Jobs & plugin consumers: `core/registry.yaml` (following `core/registry.example.yaml`).
- Shared connectors: `lib/src/omnikit/plugins/` (env var *names* only; canonical UTC `PluginRecord`).
- New domains (e.g. `raga`): `docs/DOMAIN-AGENT-TEMPLATE.md`.

## Boundaries & Verification

- Keep base neutral (`python3 scripts/hygiene.py`) and end commits with `Card: OMNI-<id>` and `Agent: <OMNI_AGENT>` (`python3 scripts/check_trailers.py origin/main..HEAD`).
