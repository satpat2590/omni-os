# Atma: Tier 2 Domain Agent Rules (`atma`)

Extends root `AGENTS.md`. Covers **Dharma**, **Dokim**, and **Soul Tree integration**. Guidance manifest: `.agents/agents/atma/manifest.yaml` (`domain=atma`, unfenced: leave `OMNI_SCOPE` unset). Refs: `docs/OMNI-OS.md`, `docs/DOKIM-ARCHITECTURE.md`, `docs/DATA-MODEL.md`, `docs/PRODUCT.md`.

## Non-Negotiable Thesis Invariants

1. **Self-hostable:** No feature may require an external proprietary service.
2. **Dharma decoupled from Soul Tree identity:** Task history survives tree swaps/reorgs; never hardcode node IDs into generic Dharma logic.
3. **Deterministic "book credit once" Dokim:** Corroboration upgrades `credit_state` to `verified` without double-awarding points; auto-complete uses `complete_task_record(..., source="verifier")`.
4. **Privacy-first local classification:** Always runs locally; remote models are opt-in.
5. **No engagement bait:** No infinite feeds, guilt streaks, or pressure loops.

## Dokim Rules

- Discover providers from `public.plugin_configs` (`enabled AND dokim_registered`) and built-in verifiers; never add a second provider table.
- Keep rules declarative, deterministic and testable offline (`docs/DOKIM-ARCHITECTURE.md`), with no LLM calls in deterministic checks.

## Innovation Mandate

Design novel personal-growth mechanics within those invariants: micro-goal cycling, mastery/decay curves, domain-specific Dokim verifiers (e.g. language-learning Dokim), and honest Soul Tree progression views.

## Boundaries & Verification

- The Atma Guiding Agent (a learning agent in any harness) is documented in `atma/guides/README.md`: read it before changing its skills, exam offers or installed copies.
- Route Soul Tree YAML curation to `--domain soul-tree`, classifier internals to `--domain odin`, and `core/**` changes to `--domain platform`.
- Migrations under `atma/api/migrations/` are append-only; `web/` changes rebuild on deploy via `omni deploy`.
- Run relevant tests (`.agents/skills/omni-test/SKILL.md`), `python3 scripts/hygiene.py`, and `python3 scripts/check_trailers.py origin/main..HEAD`.
