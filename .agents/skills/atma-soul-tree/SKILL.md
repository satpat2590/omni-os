---
name: atma-soul-tree
description: How to inspect, edit, validate, audit, diff, sync, refine at scale, and submit pull requests for Atma's decoupled open-source Soul Tree (`atma/soul_tree/omni_soul_tree.yaml`) using the CLI-first backend (`atma/bin/atma`).
---

# Editing & Refining Atma's Soul Tree

Atma's tag hierarchy is called the **Soul Tree**. Its canonical open-source catalog lives in
`atma/soul_tree/omni_soul_tree.yaml` (indexing per-L1 branch shards under `atma/soul_tree/tree/<root>/<l1>.yaml`) and is completely **decoupled from user tasks**
(`public.tasks` and `public.task_completions`). Contributors and agents evolve the Soul Tree via
CLI commands and pull requests, while users can swap to custom Soul Tree files without losing task
history.

Both `atma/bin/atma tree ...` and `atma/bin/atma soul-tree ...` are supported interchangeably.

## Schema Contract (v2 / v3, 100% Backwards-Compatible with v1)

Canonical Soul Tree YAML uses schema version `2` or `3` (loaders and validators accept `1`, `2`, and `3`, in either a single file with `nodes:` or a top-level manifest declaring `shards:`):

```yaml
version: 2
name: omni-soul-tree
roots:
  - physical
  - mental
  - financial
  - social
root_descriptions:
  mental:
    description: Intellectual growth, mathematics, computer science, languages, music, writing, science, reading, meta-learning, and mindful focus.
    outcome: I intend to learn, study, build cognitive or technical craft, or train my mind.
nodes:
  - id: mental/mathematics/linear-algebra
    name: Linear Algebra
    category: mental
    parent: mental/mathematics
    description: Vector spaces, matrices, determinants, eigenvalues, orthogonality, projections, and SVD.
    outcome: I intend to study or solve linear algebra problems.
    includes:
      - Gaussian elimination, rank-nullity theorem, basis, linear independence, and subspaces
      - Eigenvalues, eigenvectors, diagonalization, Gram-Schmidt, and singular value decomposition
    excludes:
      - Scalar high-school equations (use mental/mathematics/algebra)
      - Training neural network models in code (use mental/computer-science/machine-learning)
    examples:
      - Find the eigenvalues and eigenvectors of a 3x3 symmetric matrix
      - Apply Gram-Schmidt orthogonalization to a basis of three vectors
      - Prove the rank-nullity theorem for finite-dimensional linear maps
      - Compute the singular value decomposition and low-rank approximation
      - Row-reduce an augmented matrix to identify nullspace dimension
    governance: null
```

### Schema Invariants (`atma soul-tree validate`)
- `version` is `1`, `2`, or `3` and `roots` are drawn from `physical`, `mental`, `financial`, `social`.
- Optional per-root `depth_budgets` (`1..5`, default `3`) and Schema v3 typed `facets` (`genre`, `subject`, `medium`, `value`, `relationship`), `also_in`, and `tag_dependencies` are validated when present; `atma/bin/atma soul-tree affinity` computes person-affinity profiles over facets.
- `root_descriptions` (when present) maps declared roots to either a non-empty string or `{description, outcome}`.
- Every node has a unique canonical slug `id` of the form `<category>/<slug>` (L1) or `<parent>/<slug>` (nested), lowercase hyphenated segments only.
- Every `parent` exists in the same `category` with no cycles.
- Sibling names under the same parent are unique (case-insensitive) and at most 50 characters.
- Every node has a non-empty `description`, first-person `outcome` hypothesis, valid `includes`/`excludes` string lists, and valid `examples`.
- **Content hygiene:** Content in `omni_soul_tree.yaml` and `atma/soul_tree/tree/**/*.yaml` must stay 100% neutral and public (no personal names, emails, machine paths, or private domains).
- The activity catalog shipped beside the tree (`activity_catalog.yaml`, or a pack manifest's `catalog_file`) is checked too: every entry's `nodes` must exist in the tree (an errand lists none), phrases and aliases must not repeat or collide on content words, and `cadence` hints must be schedules Atma can read. Renaming, moving or removing a node therefore fails `validate` until the catalog is updated (bump its `revision`). `--catalog PATH` checks another file; `--no-catalog` checks the tree alone.

### Structural & Semantic Hygiene (`atma soul-tree audit --strict [--semantic]`)
- **Unbounded scale (NO global node count cap):** Omni's Soul Tree has **no artificial global node cap** (never impose a 300-node ceiling). Instead, enforce local neighborhood hygiene and cross-branch duplicate detection so the graph stays crisp as it expands across the full universe of skills and subjects.
- **Max depth <= 3** below root (`root/L1/L2/L3`). Never create L4 chains.
- **Zero 1-child degenerate chains:** Every internal parent must have >= 2 distinct children (fold single-child leaves into their parent).
- **Example quality:** Every node has **>= 5 diverse, realistic, non-duplicate examples** (zero exact duplicates globally, zero within-node near-duplicates above 0.75 normalized token Jaccard).
- **Contrastive rubrics:** 100% coverage of `root_descriptions`, per-node `includes`, and per-node `excludes` that explicitly name colliding siblings or cross-branch neighbors.
- **Lexical separation:** Sibling and cross-branch TF-IDF cosine and token Jaccard stay below collision thresholds (`< 0.45`).
- **Dense semantic collision & cross-branch duplicate audit (`--semantic`):** Embeds **positive node docs only** (`name + description + outcome + includes + examples`, keeping `excludes` separate!) via `ONNXTextEncoder`, flagging sibling collisions (`>= 0.78`) and cross-branch duplicate candidates (`>= 0.75`) so you can sharpen boundaries, merge duplicates, or cross-link distinct concepts via `tag_dependencies`. Falls back gracefully to lexical-only when no ONNX encoder directory is configured.
- **Root balance (report-only):** The audit reports each root's share of nodes and adds an informational `NOTE` when a root falls under 8% or over 60%. Notes never fail `--strict`; subjects naturally concentrate in some roots (most of human knowledge is `mental`), so grow the tree where the subjects are rather than padding other roots.

## Hard-Isolated Soul Tree Agent Workflow (3-Layer Fence)

Soul Tree curation runs under a dedicated 3-layer isolation stack:

1. **Antigravity Plugin (`.agents/plugins/omni-soul-tree/`):**
   - Ships opt-in (`"disabled": true` in `plugin.json`) so general Omni OS sessions can edit `core/`, `docs/`, `scripts/`, etc. without lockout; enable it in Antigravity Customizations for dedicated Soul Tree sessions.
   - `hooks/guard_scope.py` (`PreToolUse`): enforces the allowlist/denylist in `.agents/agents/soul-tree/manifest.yaml` (including blocking edits to `atma/soul_tree/AGENTS.md`) and hard-blocks live owner home paths, `~/.config/omni/*.env`, `launchctl`, and direct commits to `main`.
   - `hooks/post_edit_validate.py` (`PostToolUse`): runs fast `atma soul-tree validate` after every Soul Tree YAML edit.
   - `hooks/stop_audit_gate.py` (`Stop`): blocks completion if any dirty Soul Tree YAML fails `validate` or `audit --strict`.
   - Non-self-grading 5-role subagents (`soul-tree-tester`, `soul-tree-triager`, `soul-tree-curator`, `soul-tree-auditor`, `soul-tree-trainer`) and focused skills (`soul-tree-probe`, `soul-tree-curate`, `soul-tree-audit`, `soul-tree-retrain`) linked from `.agents/skills/soul-tree-*`.
2. **Folder-Local Rules, Scope Manifest & Scoped Dispatch (`atma/soul_tree/AGENTS.md`, `.agents/agents/soul-tree/`):**
   - `atma/soul_tree/AGENTS.md` is auto-loaded by CLI harnesses working in `atma/soul_tree/` and embeds the Skill Routing Table, 5-role split, live probe loop, and Kanban-first triage contract.
   - `.agents/agents/soul-tree/manifest.yaml` is the single source of truth for `allowed_globs`, `denied_globs` (including `atma/soul_tree/AGENTS.md`), `verification_cmds`, and `drift_policy`.
   - Dispatch any supported harness (`antigravity`, `claude-code`, `codex`, `opencode`, `pi`, `dsh`) with `omni dispatch plan <card> --harness <harness>` (auto-activates `--profile soul-tree` and `OMNI_SCOPE=soul-tree` for cards with `domain=soul-tree`):
     ```bash
     omni dispatch plan <card> --harness <harness> --profile soul-tree
     ```
3. **Git Pre-Commit Scope Fence (`scripts/hooks/pre-commit`):**
   - When `OMNI_SCOPE=soul-tree` (or on `agent/*/omni-*-soul-tree*` branches unless `OMNI_ALLOW_OUT_OF_SCOPE=1`), staged files outside the allowlist are rejected and `atma soul-tree validate` + `atma soul-tree audit --strict` run automatically.

## Dual-Hash Snapshots, 3-Tier Drift Policy & Expand-Check

Track structural (`structure_hash`, byte-identical to `compute_tree_hash`) and canonical YAML (`content_hash`) drift against `atma/soul_tree/snapshots/latest.json` (`--against latest`) using `atma/soul_tree/drift_policy.yaml`:

- **Tier 0 (`tier_0_reembed`):** Minor rubric/example refinements only -> zero-retrain instant re-embed (`validate`, `audit --strict --semantic`, `eval`).
- **Tier 1 (`tier_1_prototype_refresh`):** Moderate additions, limited renames/moves, or rubric churn -> `expand-check`, `scripts/atma-train --backend prototype_head`, `scripts/atma-classify calibrate`, and `eval`.
- **Tier 2 (`tier_2_full_retrain`):** Node removals, new L1 top-level subtrees, or high churn (`>= 10%` structural or `>= 20%` content) -> `expand-check`, full encoder retrain (`scripts/atma-train --backend pytorch_encoder --device auto ... --export-onnx`), holdout promotion gate, and `snapshot --tag <tag> --mark-trained --manifest <manifest.json>`.

Verify benchmark expansion integrity before any Tier 1/2 refresh or PR merge:
- Every newly added or moved/renamed node must have **>= 2 realistic benchmark cases** in `benchmark_real.json` split across both `"split": "dev_cal"` and `"split": "holdout"`.
- Zero copied example-title leakage (exempting `real-*` owner tasks) and zero broken benchmark paths.

## Continuous Soul Tree Refinement & Scale-Testing Methodology

Use this repeatable loop whenever expanding domains, splitting overloaded nodes, or resolving classifier confusion:

1. **Diagnose before editing**
   - Inspect current tree health and closest lexical pairs:
     ```bash
     atma/bin/atma soul-tree audit --strict
     atma/bin/atma soul-tree audit --json
     ```
   - Review classifier confusion tables and per-case errors (`scripts/atma-classify eval --benchmark real --json`) to identify semantic collisions, missing domains, or overloaded catch-all nodes.
2. **Design clean, non-overlapping boundaries**
   - Decide whether to **expand** (add >= 2 sibling children so no 1-child chain is formed), **split** an overloaded node, or **fold** a narrow 1-child leaf into its parent.
   - Never add speculative or overlapping buckets that blur root boundaries (for example, keep business execution under `financial/entrepreneurship-and-business` distinct from analytical study under `mental/business-and-strategy`, and keep everyday chores out of growth roots).
   - Write crisp **contrastive rubrics**:
     - `includes`: 2–3 concrete scope statements naming representative activities, artifacts, or exam/problem patterns.
     - `excludes`: 2–3 explicit boundary statements pointing to the nearest colliding sibling or cross-branch node ID (e.g., `(use mental/computer-science/software-engineering/devops-and-tooling)`).
   - Author **>= 5 diverse examples** per node covering realistic phrasings (and exam/problem-style items for academic domains such as `mental/mathematics/*`). Avoid copying examples across nodes or paraphrasing the same sentence twice.
3. **Apply changes and audit strictly**
   - Use CLI mutations (`tree add`, `tree move`, `tree rename`, `tree remove`) or `save_tree()` so DFS-preorder YAML sorting stays deterministic.
   - Verify zero schema errors and zero audit errors/warnings:
     ```bash
     atma/bin/atma soul-tree validate
     atma/bin/atma soul-tree audit --strict
     atma/bin/atma soul-tree diff path/to/previous.yaml
     ```
4. **Update benchmarks & preserve clean splits**
   - Update `atma/api/utils/classifiers/benchmark.json` (smoke/regression) and `atma/api/utils/classifiers/benchmark_real.json` (realistic phrasing, multi-tag cases, abstentions, and domain coverage across new nodes).
   - Keep `benchmark_real.json` stratified across `"split": "dev_cal"` (calibration/development) and `"split": "holdout"` (untouched final evaluation), with zero titles copied from tree `examples` (except real captured owner tasks `real-*`).
   - Never fabricate manual review status—leave `review_status` honestly labeled until human review is completed.
5. **Check classifier confusion & tests before promoting**
   - Run the evaluation harness on `dev_cal` (and verify no regressions on `benchmark.json`) to inspect root confusion, exact-path accuracy, multi-tag set F1, and abstention accuracy.
   - Run full test suites, public hygiene, and commit trailer checks before opening a PR.

## CLI Quick Reference

### Probe, Triage & Soul Tree Kanban Board
```bash
atma/bin/atma soul-tree probe "<title>" [--description "..."] [--expected <node_id|abstain>] [--create-card] [--json]
atma/bin/atma soul-tree board list --json
atma/bin/atma soul-tree board add "<title>" --kind <missing-node|rubric-overlap|classifier-bug|calibration|expansion> [--ready]
atma/bin/atma soul-tree board next
atma/bin/atma soul-tree board claim <id>
atma/bin/atma soul-tree board comment <id> "<results>"
```

### Inspect, Validate, Audit, Snapshot, Drift & Expand-Check
```bash
atma/bin/atma soul-tree show
atma/bin/atma soul-tree show --category mental
atma/bin/atma soul-tree show --json
atma/bin/atma soul-tree validate --json
atma/bin/atma soul-tree audit --strict
atma/bin/atma soul-tree audit --strict --semantic --embed-threshold 0.78 --json
atma/bin/atma soul-tree snapshot --tag pack-baseline --json
atma/bin/atma soul-tree snapshot --tag pack-trained --mark-trained --manifest path/to/manifest.json --json
atma/bin/atma soul-tree drift --against latest --json
atma/bin/atma soul-tree expand-check --against latest --json
```

### Mutate Nodes
Add a new node (with contrastive rubrics and examples):
```bash
atma/bin/atma soul-tree add "Pitch Accent" \
  --category mental \
  --parent mental/languages/japanese \
  --description "Japanese pitch accent contours and spoken pronunciation drills." \
  --outcome "I intend to practice Japanese pitch accent." \
  --include "Mora pitch contours, minimal pairs, and shadowing pronunciation" \
  --exclude "Passive listening comprehension without pronunciation drills (use mental/languages/japanese/listening)" \
  --example "Drill Japanese pitch minimal pairs"
```

Move, rename, remove, diff, and preview DB sync:
```bash
atma/bin/atma soul-tree move mental/languages/japanese/pitch-accent --parent mental/languages/japanese/listening
atma/bin/atma soul-tree move mental/some/node --parent root
atma/bin/atma soul-tree rename mental/languages/japanese/listening --name "Listening Comprehension"
atma/bin/atma soul-tree remove mental/languages/japanese/pitch-accent
atma/bin/atma soul-tree remove mental/languages/japanese/old-branch --recursive
atma/bin/atma soul-tree diff path/to/proposed_soul_tree.yaml --json
atma/bin/atma soul-tree sync --dry-run --json
```

### Hygiene, Tests, and PR Checks
```bash
python3 scripts/hygiene.py
(cd atma/api && ATMA_TEST_SERVER_URL="postgresql:///postgres?host=$HOME/pgdata&port=5434" .venv/bin/python -m pytest -q tests/test_soul_tree_cli.py tests/test_classifier_eval.py tests/test_distill.py tests/test_hierarchical_classifier.py)
python3 scripts/check_trailers.py origin/main..HEAD
```

## Using a Custom Soul Tree File or Declarative Soul Tree Pack

Every `atma soul-tree` / `atma tree` subcommand accepts `--file <path/to/custom_tree.yaml>` (or a Soul Tree Pack directory). Resolution precedence is:

1. Explicit `--file <yaml-or-pack-dir>`
2. `ATMA_SOUL_TREE_PACK=/path/to/pack-dir` — a declarative **Soul Tree Pack** directory containing:
   - `soul-tree-pack.json` (e.g. `{"pack_version": 1, "name": "my-pack", "tree_file": "tree.yaml", "snapshots_dir": "snapshots", "drift_policy": "drift_policy.yaml"}`)
   - `tree.yaml` (or the relative path named in `tree_file`)
   - Optional `snapshots/` directory and `drift_policy.yaml`
3. `ATMA_SOUL_TREE_PATH=/path/to/custom_tree.yaml` (100% backwards-compatible)
4. Default canonical `atma/soul_tree/omni_soul_tree.yaml`

Because user tasks live in `public.tasks` independently of the YAML catalog, you can validate, audit, snapshot, diff, and sync an alternate Soul Tree file or Pack without mutating or deleting any task history.

### Installable packages (pack format 2) and the registry

A pack with `"pack_version": 2` also carries an identity: `tree_id`, semantic `version`, `owner`, `schema_version`, and optional `license` and `governance` (`forked_from`, `review`, `contact`). `atma/soul_tree/` itself is the reference package (`omni-soul-tree`). An instance installs packages into its registry (`ATMA_SOUL_TREE_REGISTRY`, default `<checkout>/.omni-local/soul-trees`):

```bash
atma/bin/atma soul-tree package check path/to/pack          # validate + catalog + audit --strict, nothing written
atma/bin/atma soul-tree package install path/to/pack        # same gates, then copies the named files; releases are immutable
atma/bin/atma soul-tree package list [--json]
atma/bin/atma soul-tree package show <tree_id> [<version>]
atma/bin/atma soul-tree package use omni-soul-tree          # only the reference tree until OMNI-214 and OMNI-216
atma/bin/atma soul-tree package remove <tree_id> <version>
```

The format, the gates, and what switching trees does to task links and history are in `atma/soul_tree/PACKAGES.md`.
