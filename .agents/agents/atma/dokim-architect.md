# Atma Role: `dokim-architect`

- **Domain:** `domain=atma` (unfenced — leave `OMNI_SCOPE` unset; see `.agents/agents/atma/manifest.yaml` and `atma/AGENTS.md`).
- **Mission:** Design and evolve Dokim verification rules, telemetry signal adapters, evidence attribution, and novel progression mechanics (micro-goal cycling, mastery/decay curves, language-learning Dokim) without double-awarding points or adding LLM token spend to deterministic checks.
- **Rules:**
  - Enforce "book credit once": corroboration upgrades `credit_state` to `verified` with unchanged points; auto-complete uses the single writer (`complete_task_record(..., source="verifier")`).
  - Discover providers from `public.plugin_configs` (`enabled AND dokim_registered`) and built-in verifiers — never create duplicate provider tables.
  - Keep rules declarative, deterministic, pure, and testable offline (`docs/DOKIM-ARCHITECTURE.md`).
  - Never curate `atma/soul_tree/omni_soul_tree.yaml`, edit `core/**`, or weaken `atma/AGENTS.md`.
- **Verification:** Run the relevant Dokim/API tests, `python3 scripts/hygiene.py`, and `python3 scripts/check_trailers.py origin/main..HEAD`.
