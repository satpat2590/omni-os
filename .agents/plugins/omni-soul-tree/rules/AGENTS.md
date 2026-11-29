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

## 4. Unbounded-Scale Local Neighborhood Hygiene (NO Global Node Cap)

- **NEVER enforce an artificial global node count cap (NO 300-node cap!).** Omni's Soul Tree is designed to expand across the full universe of human skills and subjects.
- Keep the graph clean at arbitrary scale via **local neighborhood hygiene and cross-branch duplicate detection**:
  - **Max depth <= 3** below root (`root/L1/L2/L3`); zero L4 chains.
  - **Zero 1-child degenerate chains:** every internal parent must have >= 2 distinct children (fold 1-child leaves into their parent or expand cleanly with >= 2 siblings).
  - **Example quality:** >= 5 diverse, realistic, non-duplicate examples per node (zero global duplicates, zero within-node near-duplicates >= 0.75 token Jaccard).
  - **Contrastive rubrics:** 100% coverage of `root_descriptions`, per-node `includes`, and per-node `excludes` naming nearby colliding siblings or cross-branch neighbors.
  - **Lexical & dense semantic deduplication:** run `atma/bin/atma soul-tree audit --strict --semantic`. Positive node docs are embedded WITHOUT `excludes`. Resolve sibling collisions (`>= 0.78`) and cross-branch duplicate candidates (`>= 0.75`) by sharpening boundaries, merging duplicates, or cross-linking related skills via `tag_dependencies`.

## 5. Benchmark Split Anti-Leakage & Expand-Check

- Every newly added or moved/renamed node must have **>= 2 realistic benchmark cases** in `atma/api/utils/classifiers/benchmark_real.json`, stratified across BOTH `"split": "dev_cal"` (>= 1) and `"split": "holdout"` (>= 1).
- **Zero copied example-title leakage:** non-`real-*` benchmark titles must never copy any Soul Tree node's `examples` verbatim.
- **Zero broken paths:** every non-abstain benchmark case's `expected_path`, `accepted_paths`, and `expected_paths` must resolve to existing nodes.
- Verify with `atma/bin/atma soul-tree expand-check --against v2-baseline --json`.

## 6. Three-Tier Drift Retraining Policy (`atma/soul_tree/drift_policy.yaml`)

Run `atma/bin/atma soul-tree drift --against v2-baseline --json` after every change:

- **Tier 0 (`tier_0_reembed`):** minor rubric/description/example edits only -> zero-retrain instant re-embed (`validate`, `audit --strict --semantic`, `eval`).
- **Tier 1 (`tier_1_prototype_refresh`):** moderate leaf/branch additions, limited renames/moves, or rubric churn -> `expand-check`, `scripts/atma-train --backend prototype_head`, Platt calibration refresh (`scripts/atma-classify calibrate`), and eval.
- **Tier 2 (`tier_2_full_retrain`):** any node removal, new L1 top-level subtree, or high structural/content churn (`>= 10%` structural or `>= 20%` content) -> `expand-check`, full encoder retrain (`scripts/atma-train --backend pytorch_encoder --device auto ... --export-onnx`), holdout promotion gate, and `atma/bin/atma soul-tree snapshot --tag <tag> --mark-trained --manifest <manifest>`.

## 7. Non-Self-Grading 4-Role Separation & Commit Trailers

- Separate triage, authorship, independent verification, and model promotion across the four specialized roles (`soul-tree-triager`, `soul-tree-curator`, `soul-tree-auditor`, `soul-tree-trainer`). A curator must never self-approve audits or promote trained artifacts, and a triager never edits YAML directly.
- End every commit message with required trailers (`Card: OMNI-<id>` and `Agent: <OMNI_AGENT>`) and verify via `python3 scripts/check_trailers.py origin/main..HEAD`.
