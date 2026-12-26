# Atma Soul Tree: Folder-Local Agent Rules

This file governs every coding agent working inside `atma/soul_tree/` (Codex, Claude Code, OpenCode, Pi, Antigravity, or any other harness). It extends root `AGENTS.md` with Soul Tree-specific governance.

- **Single source of truth for scope & invariants:** `.agents/agents/soul-tree/manifest.yaml`
- **Drift policy:** `atma/soul_tree/drift_policy.yaml`
- **Governance immutability:** `atma/soul_tree/AGENTS.md` is listed in `denied_globs` and blocked by `.agents/plugins/omni-soul-tree/hooks/guard_scope.py` and `scripts/hooks/pre-commit` under `OMNI_SCOPE=soul-tree`. A scoped Soul Tree agent may never edit this file or weaken its own guardrails.

## Skill Routing Table

Use the matching cross-harness skill (available in `.agents/skills/` and symlinked into `.claude/skills/`, linked into `.agents/plugins/omni-soul-tree/skills/`):

| Task / Trigger | Skill | Primary Command(s) |
|---|---|---|
| Probe a sample task across live instant + Odin + semantic backends, diagnose a mis-tag, or file a triage card | `soul-tree-probe` | `atma/bin/atma soul-tree probe "<title>" [--description "..."] [--expected <node_id\|abstain>] [--create-card] [--json]` |
| Add, split, merge, move, rename, or sharpen Soul Tree nodes, rubrics, examples, and stratified benchmarks | `soul-tree-curate` | `atma/bin/atma soul-tree add\|move\|rename\|remove\|import ...`, `atma/bin/atma soul-tree validate --json` |
| Run independent structural, lexical, dense semantic collision, drift tier, expand-check, and hygiene verification | `soul-tree-audit` | `atma/bin/atma soul-tree audit --strict --semantic --json`, `atma/bin/atma soul-tree drift --against latest --json`, `atma/bin/atma soul-tree expand-check --against latest --json` |
| Execute Tier 0/1/2 classifier refresh, Platt calibration, full encoder retrain, holdout gate, and trained snapshot | `soul-tree-retrain` | `atma/bin/atma soul-tree drift --against latest --json`, `scripts/atma-train`, `scripts/atma-classify`, `atma/bin/atma soul-tree snapshot --mark-trained` |
| General Soul Tree schema v2/v3 reference (sharded L1 trees, `facets`, `depth_budgets`, `affinity`), Soul Tree Packs (`ATMA_SOUL_TREE_PACK`), diff/sync, and CLI reference | `atma-soul-tree` | `atma/bin/atma soul-tree show\|diff\|sync\|affinity ...` |
| Cross-domain Kanban board operations, dependencies, delegation, and PR linking | `omni-board` | `core/bin/omni-board list\|claim\|comment\|depend ...` |

## Non-Self-Grading Role Split

Authorship, triage, independent audit, and model promotion are strictly separated. No role may self-approve its own edits or bypass an independent audit:

| Role | Contract | Edit Tree | File Cards | Approve Audit | Promote Model |
|---|---|---|---|---|---|
| `triager` | `.agents/plugins/omni-soul-tree/agents/soul-tree-triager.md` | No | Yes | No | No |
| `curator` | `.agents/plugins/omni-soul-tree/agents/soul-tree-curator.md` | Yes | Yes | No | No |
| `auditor` | `.agents/plugins/omni-soul-tree/agents/soul-tree-auditor.md` | No | Yes | Yes | No |
| `trainer` | `.agents/plugins/omni-soul-tree/agents/soul-tree-trainer.md` | No | Yes | No | Yes |
| `tester` | `.agents/plugins/omni-soul-tree/agents/soul-tree-tester.md` | No | Yes | No | No |

## Live Probe & Triage Loop

Whenever a user reports a wrong tag, tests a new task phrasing, or wants to inspect how live capture and Odin backends classify a task:

1. Run the DB-free live probe across all available paths (instant capture, Odin classifiers, and optional ONNX semantic similarity):
   ```bash
   atma/bin/atma soul-tree probe "<title>" \
     [--description "..."] \
     [--hint <root>] \
     [--expected <node_id|abstain>] \
     [--backends instant,flat_fusion,local,semantic] \
     [--create-card] [--ready] [--json]
   ```
   (`atma/bin/atma soul-tree triage` is an alias for `probe`.)
2. Classify the root cause and route cleanly:
   - `correct`: report per-backend scores, auto-tag gate status, matched path, and rubric alignment.
   - `missing_soul_tree_node`: topic is absent from the Soul Tree (`omni_soul_tree.yaml` + `tree/<root>/<l1>.yaml`) -> file/claim a `soul-tree` card (`--kind missing-node`) and route to `curator`.
   - `rubric_or_example_overlap`: expected node exists, but a colliding node overlaps lexically/semantically or lacks contrastive `excludes` -> file/claim a `soul-tree` card (`--kind rubric-overlap`) and route to `curator`.
   - `classifier_issue`: expected node exists with clean rubrics and `>= 5` examples, yet instant or Odin misroutes, hijacks on generic action verbs, or fails OOD abstention -> file a card (`--domain odin`, `--kind classifier-bug`) targeting `atma/api/utils/classifiers/*.py` for an **Odin** classifier session (`.agents/agents/odin/manifest.yaml`). **NEVER edit classifier `.py` files under `OMNI_SCOPE=soul-tree`.**
   - `calibration_or_threshold`: right top-1 path, wrong auto-tag gate or confidence -> file a card (`--kind calibration`) and route to `trainer` (or `--domain odin` when code changes under `atma/api/utils/classifiers/*.py` are required).
3. If the user asks for an immediate Soul Tree YAML fix, hand off to `curator`, amend YAML + stratified `benchmark_real.json`, re-run `atma/bin/atma soul-tree probe` to confirm the fix, and hand off to `auditor`.

## Granularity Balance Rubric

Every node addition, split, or merge must hit the right level of abstraction — neither bloated catch-all buckets nor fragile micro-tags:

| Signal | Too Coarse (Split) | Balanced (Keep) | Too Granular (Merge / Keep as Example) |
|---|---|---|---|
| **Scope breadth** | Mixes distinct domains or skill families with unrelated rubrics | Cohesive skill or subject with clear `includes` and contrastive `excludes` | Describes a single one-off errand, specific tool brand, or ephemeral task title |
| **Example diversity** | Examples cluster into 2+ separate sub-skills that users track separately | `>= 5` genuinely distinct, realistic tasks exercising the same skill | Hard to write 5 non-duplicate examples without repeating boilerplate |
| **Scale test (broad vs granular)** | Broad tasks ("study math") collide with too many unrelated leaves | Both broad tasks (route cleanly to parent/L1) and granular tasks (route cleanly to leaf) have an unambiguous home within `max_depth <= 3` | Adding the leaf creates sibling collisions (`>= 0.78`) or a 1-child chain |

When unsure, test 2 broad prompts and 3 granular prompts with `atma/bin/atma soul-tree probe` before committing to a split.

## UAT-to-Soul-Tree Feedback Loop

Real-world mis-tags discovered during owner UAT or live probing flow through a closed, auditable loop:

1. **Reproduce with probe:** `atma/bin/atma soul-tree probe "<task title>" [--description "..."] [--expected <node_id|abstain>] --json`.
2. **Deduplicate & file:** Check `atma/bin/atma soul-tree board list --json` first; file on `--domain soul-tree` for taxonomy/rubric defects (`missing-node`, `rubric-overlap`, `calibration`) or on `--domain odin` for classifier/routing defects (`classifier-bug`).
3. **Fix & verify:** `curator` updates the Soul Tree (`omni_soul_tree.yaml` / `tree/<root>/<l1>.yaml` via CLI or `save_tree()`) + stratified `benchmark_real.json` (`dev_cal` and `holdout`, zero leakage); `auditor` runs strict + semantic audit and `expand-check`; `trainer` executes the matching drift tier refresh (Tier 0/1/2).
4. **Re-probe to close:** Re-run the original probe command and paste exact output into the board card before moving to `review`/`done`.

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
- **Max depth <= 3** below root by default (`root/L1/L2/L3`), or per-root `depth_budgets` (`1..5`) when declared in `omni_soul_tree.yaml`.
- **Zero 1-child degenerate chains:** every internal parent must have `>= 2` distinct children.
- **Example quality:** every node must have `>= 5` diverse, realistic, non-duplicate `examples` (zero global duplicates, zero within-node near-duplicates `>= 0.75` token Jaccard).
- **Contrastive rubrics & Schema v3 facets:** 100% coverage of `root_descriptions`, per-node `includes`, and per-node `excludes` naming nearby colliding siblings or cross-branch neighbors; optional typed Schema v3 `facets` (`genre`, `subject`, `medium`, `value`, `relationship`) power person-affinity rollups (`atma soul-tree affinity`).
- **Dense semantic deduplication (`--semantic`):** embeds **positive node docs only** (`excludes` omitted). Resolve sibling collisions (`>= 0.78`) and cross-branch duplicate candidates (`>= 0.75`) by sharpening boundaries, merging duplicates, or cross-linking distinct concepts via `tag_dependencies`.
- **Second homes (`also_in`):** a node that truly develops two roots names the node in the other root (yoga is physical, and `also_in` mental mindfulness). Every task on it or under it is linked to both without asking, so use it only when nearly every such task belongs to both; at most one is used per task.
- **Stratified benchmark anti-leakage (`expand-check`):** every newly added or moved/renamed node requires `>= 2` realistic benchmark cases in `atma/api/utils/classifiers/benchmark_real.json`, stratified across `"split": "dev_cal"` (`>= 1`) and `"split": "holdout"` (`>= 1`), with **zero** copied example-title leakage (exempting `real-*` owner tasks) and zero broken paths.

## Scope Boundaries, Drift Tiers & Verification

- Under `OMNI_SCOPE=soul-tree` (or on `agent/*/omni-*-soul-tree*` branches), edits are restricted strictly to `allowed_globs` in `.agents/agents/soul-tree/manifest.yaml`. Never edit `atma/soul_tree/AGENTS.md`, root `AGENTS.md`, `CLAUDE.md`, `docs/**`, `scripts/**`, `core/**`, or `atma/api/utils/classifiers/*.py`.
- Evaluate drift against the latest trained baseline (`atma/bin/atma soul-tree drift --against latest --json`):
  - **Tier 0 (`reembed_only`):** minor rubric/example edits -> zero-retrain re-embed + eval.
  - **Tier 1 (`prototype_refresh`):** moderate leaf additions / limited moves -> `expand-check`, `prototype_head`, Platt calibration, eval.
  - **Tier 2 (`full_retrain`):** any node removal, new L1 subtree, or `>= 10%` structural / `>= 20%` content churn -> `expand-check`, full `pytorch_encoder` retrain, holdout promotion gate, and `snapshot --mark-trained`.
- Keep all Soul Tree files 100% public and neutral (`python3 scripts/hygiene.py`), never touch live owner checkouts or `~/.config/omni/*.env`, and end every commit with `Card: OMNI-<id>` and `Agent: <OMNI_AGENT>` (`python3 scripts/check_trailers.py origin/main..HEAD`).
