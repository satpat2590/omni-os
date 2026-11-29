# Atma Soul Tree: Folder-Local Agent Rules

This file governs every coding agent working inside `atma/soul_tree/` (Codex, Claude Code, OpenCode, Pi, Antigravity, or any other harness). It extends root `AGENTS.md` with Soul Tree-specific governance.

- **Single source of truth for scope & invariants:** `.agents/agents/soul-tree/manifest.yaml`
- **Drift policy:** `atma/soul_tree/drift_policy.yaml`
- **Governance immutability:** `atma/soul_tree/AGENTS.md` is listed in `denied_globs` and blocked by `.agents/plugins/omni-soul-tree/hooks/guard_scope.py` and `scripts/hooks/pre-commit` under `OMNI_SCOPE=soul-tree`. A scoped Soul Tree agent may never edit this file or weaken its own guardrails.

## Skill Routing Table

Use the matching cross-harness skill (available in `.agents/skills/` and symlinked into `.claude/skills/`, with parity in `.agents/plugins/omni-soul-tree/skills/`):

| Task / Trigger | Skill | Primary Command(s) |
|---|---|---|
| Probe a sample task across live instant + Odin + semantic backends, diagnose a mis-tag, or file a triage card | `soul-tree-probe` | `atma/bin/atma soul-tree probe "<title>" [--description "..."] [--expected <node_id\|abstain>] [--create-card] [--json]` |
| Add, split, merge, move, rename, or sharpen Soul Tree nodes, rubrics, examples, and stratified benchmarks | `soul-tree-curate` | `atma/bin/atma soul-tree add\|move\|rename\|remove ...`, `atma/bin/atma soul-tree validate --json` |
| Run independent structural, lexical, dense semantic collision, drift tier, expand-check, and hygiene verification | `soul-tree-audit` | `atma/bin/atma soul-tree audit --strict --semantic --json`, `atma/bin/atma soul-tree drift --against v2-baseline --json`, `atma/bin/atma soul-tree expand-check --against v2-baseline --json` |
| Execute Tier 0/1/2 classifier refresh, Platt calibration, full encoder retrain, holdout gate, and trained snapshot | `soul-tree-retrain` | `atma/bin/atma soul-tree drift --against v2-baseline --json`, `scripts/atma-train`, `scripts/atma-classify`, `atma/bin/atma soul-tree snapshot --mark-trained` |
| General Soul Tree schema v2 reference, Soul Tree Packs (`ATMA_SOUL_TREE_PACK`), diff/sync, and CLI reference | `atma-soul-tree` | `atma/bin/atma soul-tree show\|diff\|sync ...` |
| Cross-domain Kanban board operations, dependencies, delegation, and PR linking | `omni-board` | `core/bin/omni-board list\|claim\|comment\|depend ...` |

## 4-Role Non-Self-Grading Split

Authorship, triage, independent audit, and model promotion are strictly separated. No role may self-approve its own edits or bypass an independent audit:

| Role | Mirror Contract | Plugin Subagent | Edit Tree | File Cards | Approve Audit | Promote Model |
|---|---|---|---|---|---|---|
| `triager` | `.agents/agents/soul-tree/triager.md` | `soul-tree-triager` | No | Yes | No | No |
| `curator` | `.agents/agents/soul-tree/curator.md` | `soul-tree-curator` | Yes | Yes | No | No |
| `auditor` | `.agents/agents/soul-tree/auditor.md` | `soul-tree-auditor` | No | Yes | Yes | No |
| `trainer` | `.agents/agents/soul-tree/trainer.md` | `soul-tree-trainer` | No | Yes | No | Yes |

## Live Probe & Triage Loop

Whenever a user reports a wrong tag, tests a new task phrasing, or wants to inspect how live capture and Odin backends classify a task:

1. Run the DB-free live probe across all available paths (instant capture, Odin classifiers, and optional ONNX semantic similarity):
   ```bash
   atma/bin/atma soul-tree probe "<title>" \
     [--description "..."] \
     [--hint <root>] \
     [--expected <node_id|abstain>] \
     [--backends instant,local,coarse_to_fine,dual_system,semantic] \
     [--create-card] [--ready] [--json]
   ```
   (`atma/bin/atma soul-tree triage` is an alias for `probe`.)
2. Classify the root cause and route cleanly:
   - `correct`: report per-backend scores, auto-tag gate status, matched path, and rubric alignment.
   - `missing_soul_tree_node`: topic is absent from `omni_soul_tree.yaml` -> file/claim a `soul-tree` card (`--kind missing-node`) and route to `curator`.
   - `rubric_or_example_overlap`: expected node exists, but a colliding node overlaps lexically/semantically or lacks contrastive `excludes` -> file/claim a `soul-tree` card (`--kind rubric-overlap`) and route to `curator`.
   - `classifier_issue`: expected node exists with clean rubrics and `>= 5` examples, yet instant or Odin misroutes, hijacks on generic action verbs, or fails OOD abstention -> file a card (`--kind classifier-bug`) targeting `atma/api/utils/classifiers/*.py` for an Odin classifier session. **NEVER edit classifier `.py` files under `OMNI_SCOPE=soul-tree`.**
   - `calibration_or_threshold`: right top-1 path, wrong auto-tag gate or confidence -> file a card (`--kind calibration`) and route to `trainer`.
3. If the user asks for an immediate Soul Tree YAML fix, hand off to `curator`, amend YAML + stratified `benchmark_real.json`, re-run `atma/bin/atma soul-tree probe` to confirm the fix, and hand off to `auditor`.

## Kanban-First Triage (`atma soul-tree board`)

Every Soul Tree expansion, rubric fix, classifier bug, or retraining task is tracked on the unified Omni Kanban board under `--domain soul-tree` via the secret-free facade:

```bash
atma/bin/atma soul-tree board list --json
atma/bin/atma soul-tree board next
atma/bin/atma soul-tree board show <id>
atma/bin/atma soul-tree board add "<title>" --kind <missing-node|rubric-overlap|classifier-bug|calibration|expansion> [--ready]
atma/bin/atma soul-tree board claim <id>
atma/bin/atma soul-tree board comment <id> "<exact command & output>"
atma/bin/atma soul-tree board move <id> <status>
atma/bin/atma soul-tree board release <id> --note "<reason>"
```

- Always check `atma/bin/atma soul-tree board list --json` before filing a new card so duplicate defects are consolidated onto the existing card.
- `omni dispatch plan <card> --harness <harness>` automatically selects `--profile soul-tree` and `OMNI_SCOPE=soul-tree` when a card has `domain=soul-tree`.

## Unbounded-Scale Hygiene Invariants (NO Global Node Cap)

- **NO artificial global node cap (NO 300-node cap; `global_node_cap: null`).** Omni's Soul Tree is designed to scale cleanly across the full universe of human skills and subjects via local neighborhood hygiene.
- **Max depth <= 3** below root (`root/L1/L2/L3`); zero L4 chains.
- **Zero 1-child degenerate chains:** every internal parent must have `>= 2` distinct children.
- **Example quality:** every node must have `>= 5` diverse, realistic, non-duplicate `examples` (zero global duplicates, zero within-node near-duplicates `>= 0.75` token Jaccard).
- **Contrastive rubrics:** 100% coverage of `root_descriptions`, per-node `includes`, and per-node `excludes` naming nearby colliding siblings or cross-branch neighbors.
- **Dense semantic deduplication (`--semantic`):** embeds **positive node docs only** (`excludes` omitted). Resolve sibling collisions (`>= 0.78`) and cross-branch duplicate candidates (`>= 0.75`) by sharpening boundaries, merging duplicates, or cross-linking distinct concepts via `tag_dependencies`.
- **Stratified benchmark anti-leakage (`expand-check`):** every newly added or moved/renamed node requires `>= 2` realistic benchmark cases in `atma/api/utils/classifiers/benchmark_real.json`, stratified across `"split": "dev_cal"` (`>= 1`) and `"split": "holdout"` (`>= 1`), with **zero** copied example-title leakage (exempting `real-*` owner tasks) and zero broken paths.

## Scope Boundaries, Drift Tiers & Verification

- Under `OMNI_SCOPE=soul-tree` (or on `agent/*/omni-*-soul-tree*` branches), edits are restricted strictly to `allowed_globs` in `.agents/agents/soul-tree/manifest.yaml`. Never edit `atma/soul_tree/AGENTS.md`, root `AGENTS.md`, `CLAUDE.md`, `docs/**`, `scripts/**`, `core/**`, or `atma/api/utils/classifiers/*.py`.
- Evaluate drift against the baseline (`atma/bin/atma soul-tree drift --against v2-baseline --json`):
  - **Tier 0 (`reembed_only`):** minor rubric/example edits -> zero-retrain re-embed + eval.
  - **Tier 1 (`prototype_refresh`):** moderate leaf additions / limited moves -> `expand-check`, `prototype_head`, Platt calibration, eval.
  - **Tier 2 (`full_retrain`):** any node removal, new L1 subtree, or `>= 10%` structural / `>= 20%` content churn -> `expand-check`, full `pytorch_encoder` retrain, holdout promotion gate, and `snapshot --mark-trained`.
- Keep all Soul Tree files 100% public and neutral (`python3 scripts/hygiene.py`), never touch live owner checkouts or `~/.config/omni/*.env`, and end every commit with `Card: OMNI-<id>` and `Agent: <OMNI_AGENT>` (`python3 scripts/check_trailers.py origin/main..HEAD`).
