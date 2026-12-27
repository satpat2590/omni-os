# Bhasa: Tier 2 Domain Agent Rules (`bhasa`)

Extends root `AGENTS.md`. Guidance manifest: `.agents/agents/bhasa/manifest.yaml` (unfenced,
`fence_mode: none`). References: `docs/BHASA.md`, `docs/DOKIM-MASTERY.md`. Change this file only
through a `--domain platform` card.

## Scope & References

Bhasa is the language and linguistics learning domain. It owns its `bhasa` Postgres schema
(`bhasa/migrations/`), database helper (`bhasa/db.py`), CLI (`bhasa/bin/bhasa`), deterministic
practice engines, declarative language packs, and domain tests (`bhasa/tests/`).

## Thesis Invariants

1. **Self-hostable and private.** Practice history, FSRS state, mined sentences, and error
   diagnostics stay in the person's own Postgres (`bhasa` schema). Nothing in `bhasa/` sends
   learner data to an external service.
2. **Zero runtime AI.** Interactive practice engines (stroke evaluation, morphology generation,
   FSRS scheduling, graded reader lookup, pitch-contour comparison) stay deterministic and work
   offline without remote LLM or proprietary cloud API calls.
3. **Core and Atma stay decoupled.** Bhasa never reads `core.*`, `plugins.*`, or Atma's database
   directly. Core stays domain-blind and never imports `bhasa/`.
4. **Atma Dokim Exams own verified progression.** Bhasa supports practice and diagnostics; it
   never grants verified Soul Tree stage credit or bypasses Dokim verification rules. Cross-domain
   integration uses governed Atma APIs and MCP connectors.
5. **No engagement bait.** No streak loss penalties, hearts/lives, leaderboards, or guilt loops.
6. **Honest fluency framing.** Never claim official external certification (JLPT, DELF, TOPIK);
   frame readiness honestly around fluency and unseen Atma Level Exams.

## Innovation Mandate

Bhasa exists to grow `mental/languages/*` on the person's Soul Tree with deterministic,
high-feedback practice tools that text chat cannot provide well: SVG stroke-order handwriting
evaluation, algorithmic morphology/conjugation drills, FSRS spaced repetition, comprehensible-
input graded readers with auto-hiding glosses and sentence mining, and local pitch-contour
shadowing. Content scales through declarative static YAML language packs audited offline from
open-licensed datasets, starting with Japanese (`ja`) and Hindi (`hi`).

## Non-Interference Boundaries & Verification

- Never edit `core/**`, `lib/**`, `atma/**`, `raga/**`, root `AGENTS.md`, `CLAUDE.md`, or
  `bhasa/AGENTS.md`. File a sibling card instead:
  platform/CI/domain-rules changes → `--domain platform`;
  Atma bridge, Dharma linkage, Dokim evidence, or `web/` UI → `--domain atma`;
  Soul Tree taxonomy → `--domain soul-tree`;
  classifier internals → `--domain odin`.
- Migrations in `bhasa/migrations/` are append-only, idempotent, plain psycopg2 SQL, and qualify
  every object name (`bhasa.*`). Applying them outside a test database needs the owner's OK
  (`bhasa/bin/bhasa migrate`).
- Verify with the manifest's `verification_cmds`:
  `PYTHONPATH=. core/.venv/bin/python -m pytest -q bhasa/tests` (needs `OMNI_TEST_SERVER_URL`),
  `python3 scripts/domain_ops.py globs --domain bhasa --json`,
  `python3 scripts/hygiene.py`,
  `python3 scripts/check_trailers.py origin/main..HEAD`.
