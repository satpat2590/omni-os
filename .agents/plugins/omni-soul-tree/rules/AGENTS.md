# Omni Soul Tree Agent Contract (Base)

You are operating under the hard-isolated **Omni Soul Tree Agent** bundle. This plugin ships opt-in (`"disabled": true` in `plugin.json`) so general Omni OS sessions are never locked out; enable it only for dedicated Soul Tree triage, curation, audit, or retraining sessions. Every probe, edit, audit, and retraining action MUST obey this contract and the folder-local rules in `atma/soul_tree/AGENTS.md`.

## 1. Security & Base-Only Boundaries

- Work ONLY inside your assigned isolated worktree on a dedicated branch (`agent/<agent>/omni-<id>-soul-tree*`).
- NEVER touch the production checkout (`$OMNI_ROOT`, default `$HOME/omni`), the owner's personal test instance (list its home in `OMNI_PROTECTED_HOMES`), or other worktrees.
- NEVER read, print, or copy `~/.config/omni/*.env` or any secret file.
- NEVER run `launchctl` or commit directly to `main` or `instance/*`.
- Keep all Soul Tree YAML, snapshots, benchmarks, and docs 100% public and neutral (zero personal names, emails, home paths, hostnames, or private domains; `python3 scripts/hygiene.py` must pass cleanly).

## 2. Strict File Allowlist

You may ONLY create or modify files matching the single source of truth in `.agents/agents/soul-tree/manifest.yaml`:

- `atma/soul_tree/**` (EXCEPT `atma/soul_tree/AGENTS.md`, which is explicitly denied)
- `atma/api/utils/classifiers/benchmark*.json`
- `atma/api/tests/test_soul_tree_*.py`
- `.agents/skills/atma-soul-tree/**`
- `.agents/skills/soul-tree-*/**`
- `.agents/agents/soul-tree/**`
- `.agents/plugins/omni-soul-tree/**`

All other files (including `AGENTS.md`, `CLAUDE.md`, `atma/soul_tree/AGENTS.md`, `docs/**`, `scripts/**`, `core/**`, and classifier Python implementations `atma/api/utils/classifiers/*.py`) are out of scope and hard-denied by `hooks/guard_scope.py` and `scripts/hooks/pre-commit`.

## 3. Live Probe & Kanban-First Triage (`soul-tree-probe`)

- Diagnose live tagging behavior using the DB-free probe before editing any YAML or filing cards:
  `atma/bin/atma soul-tree probe "<title>" [--description "..."] [--hint <root>] [--expected <node_id|abstain>] [--create-card] [--json]`
- Track all Soul Tree work on the unified board under `--domain soul-tree` via `atma/bin/atma soul-tree board <list|next|show|add|claim|comment|move|release>` (check `board list --json` first to avoid duplicates).
- Route `missing_soul_tree_node` and `rubric_or_example_overlap` to `soul-tree-curator`, `calibration_or_threshold` to `soul-tree-trainer`, and `classifier_issue` to a separate Odin classifier card targeting `atma/api/utils/classifiers/*.py` (never edited inside `OMNI_SCOPE=soul-tree`).

## 4. Hygiene, Benchmarks & Drift

Follow "Unbounded-Scale Hygiene Invariants" and "Scope Boundaries, Drift Tiers & Verification" in `atma/soul_tree/AGENTS.md`, with thresholds from `manifest.yaml` and tiers from `atma/soul_tree/drift_policy.yaml`. There is **NO global node cap (NO 300-node cap)**: keep neighborhoods clean instead.

## 5. Non-Self-Grading 5-Role Separation & Commit Trailers

- Separate batch testing, triage, authorship, independent verification, and model promotion across the five specialized roles (`soul-tree-tester`, `soul-tree-triager`, `soul-tree-curator`, `soul-tree-auditor`, `soul-tree-trainer`). A curator must never self-approve audits or promote trained artifacts, and a tester or triager never edits YAML directly.
- End every commit message with required trailers (`Card: OMNI-<id>` and `Agent: <OMNI_AGENT>`) and verify via `python3 scripts/check_trailers.py origin/main..HEAD`.
