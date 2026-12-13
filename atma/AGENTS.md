# Atma: Tier 2 Domain Agent Rules (`atma`)

This file governs agents working on **Atma** (`OMNI_SCOPE=atma`) — Omni OS's built-in growth core covering **Dharma** (tasks, routines, errands, completions), **Dokim** (verification & credit governance), and **Soul Tree integration** (UI, API, sync, and plugin consumption). It extends root `AGENTS.md`.

- **Single source of truth for scope & invariants:** `.agents/agents/atma/manifest.yaml`
- **Role contracts:** `.agents/agents/atma/builder.md`, `.agents/agents/atma/dokim-architect.md`
- **Architecture references:** `docs/OMNI-OS.md`, `docs/DOKIM-ARCHITECTURE.md`, `docs/DATA-MODEL.md`, `docs/PRODUCT.md`
- **Governance immutability:** `atma/AGENTS.md` is listed in `denied_globs`; a scoped Atma agent may never weaken its own guardrails.

## Non-Negotiable Thesis Invariants

Every change in Atma must preserve these core principles from `docs/OMNI-OS.md` and `docs/DOKIM-ARCHITECTURE.md`:

1. **Self-hostable:** No feature may require a proprietary or external cloud service outside the person's installation.
2. **Dharma decoupled from Soul Tree identity:** Task history and completions must survive a Soul Tree being swapped, renamed, or reorganized. Never hardcode specific Soul Tree node IDs into generic Dharma logic.
3. **Deterministic, "book credit once" Dokim:** Automated verification must be pure, auditable, and idempotent. Corroborating telemetry upgrades `credit_state` to `verified` without double-awarding points; proactive auto-complete goes through the single writer (`complete_task_record(..., source="verifier")`) and never duplicates an existing window.
4. **Privacy-first local classification:** Classification can always run locally on-device. Sending task text to a remote model is strictly opt-in.
5. **No engagement bait:** No infinite feeds, streaks-as-guilt, or pressure loops. Reminders and prompts are always the person's explicit choice.

## Innovation Mandate

Within those invariants, Atma agents are explicitly encouraged to design and propose novel personal-growth and verification mechanics, including:

- **Micro-goal cycling:** Breaking larger skills or habits into short, repeatable practice cycles with clean completion attribution.
- **Mastery & decay curves:** Modeling sustained practice vs natural skill decay over time without punitive engagement mechanics.
- **Domain-specific Dokim verifiers:** For example, language-learning Dokim (verifying reading, listening, or spaced-repetition practice from local/plugin telemetry), creative output verifiers, and composite multi-signal rules.
- **Composable progression views:** Clear, honest visualizations of how effort distributes across the Soul Tree ("the color of your soul").

## Non-Interference Boundaries

- **Never directly curate `atma/soul_tree/omni_soul_tree.yaml` or `atma/soul_tree/activity_catalog.yaml`.** File a `--domain soul-tree` card for taxonomy edits.
- **Never modify `core/**`.** File a `--domain platform` card for registry, runner, ledger, board, or dispatch changes.
- **Never modify classifier internals in `atma/api/utils/classifiers/*.py` for model/routing bugs** — route those via `--domain odin` cards.
- **Never edit governance files** (`AGENTS.md`, `CLAUDE.md`, `atma/AGENTS.md`, `.env`, `**/*.env`).
- Database migrations under `atma/api/migrations/` are strictly append-only.
- Keep `web/dist` expectations in mind: changes to `web/` require rebuilding the bundle on deploy (`./install.sh update`).

## Verification

- Run the suites for everything touched (see `.agents/skills/omni-test/SKILL.md`).
- Keep base public and neutral: `python3 scripts/hygiene.py`.
- End every commit with `Card: OMNI-<id>` and `Agent: <OMNI_AGENT>` (`python3 scripts/check_trailers.py origin/main..HEAD`).
