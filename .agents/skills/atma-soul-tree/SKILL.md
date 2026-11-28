---
name: atma-soul-tree
description: How to inspect, edit, validate, audit, diff, sync, refine at scale, and submit pull requests for Atma's decoupled open-source Soul Tree (`atma/soul_tree/omni_soul_tree.yaml`) using the CLI-first backend (`atma/bin/atma`).
---

# Editing & Refining Atma's Soul Tree

Atma's tag hierarchy is called the **Soul Tree**. Its canonical open-source catalog lives in
`atma/soul_tree/omni_soul_tree.yaml` and is completely **decoupled from user tasks**
(`public.tasks` and `public.task_completions`). Contributors and agents evolve the Soul Tree via
CLI commands and pull requests, while users can swap to custom Soul Tree files without losing task
history.

Both `atma/bin/atma tree ...` and `atma/bin/atma soul-tree ...` are supported interchangeably.

## Schema Contract (v2, 100% Backwards-Compatible with v1)

Canonical Soul Tree YAML uses schema version `2` (loaders and validators accept both `1` and `2`):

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
- `version` is `1` or `2` and `roots` are drawn from `physical`, `mental`, `financial`, `social`.
- `root_descriptions` (when present) maps declared roots to either a non-empty string or `{description, outcome}`.
- Every node has a unique canonical slug `id` of the form `<category>/<slug>` (L1) or `<parent>/<slug>` (nested), lowercase hyphenated segments only.
- Every `parent` exists in the same `category` with no cycles.
- Sibling names under the same parent are unique (case-insensitive) and at most 50 characters.
- Every node has a non-empty `description`, first-person `outcome` hypothesis, valid `includes`/`excludes` string lists, and valid `examples`.
- Content in `omni_soul_tree.yaml` must stay 100% neutral and public (no personal names, emails, machine paths, or private domains).

### Structural & Semantic Hygiene (`atma soul-tree audit --strict`)
- **Max depth <= 3** below root (`root/L1/L2/L3`). Never create L4 chains.
- **Zero 1-child degenerate chains:** Every internal parent must have >= 2 distinct children (fold single-child leaves into their parent).
- **Example quality:** Every node has **>= 5 diverse, realistic, non-duplicate examples** (zero exact duplicates globally, zero within-node near-duplicates above 0.75 normalized token Jaccard).
- **Contrastive rubrics:** 100% coverage of `root_descriptions`, per-node `includes`, and per-node `excludes` that explicitly name colliding siblings or cross-branch neighbors.
- **Lexical separation:** Sibling and cross-branch TF-IDF cosine and token Jaccard stay below collision thresholds (`< 0.45`).
- **Root balance:** No root should be starved (`< 8%`) or overwhelmingly dominant (`> 60%`).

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
   - Never add speculative or overlapping buckets that compete with core roots (for example, business/venture nodes do not belong under `financial`).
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

### Inspect, Validate, and Audit
```bash
atma/bin/atma soul-tree show
atma/bin/atma soul-tree show --category mental
atma/bin/atma soul-tree show --json
atma/bin/atma soul-tree validate --json
atma/bin/atma soul-tree audit --strict
atma/bin/atma soul-tree audit --json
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

## Using a Custom or Swapped Soul Tree

Every `atma soul-tree` / `atma tree` subcommand accepts `--file <path/to/custom_tree.yaml>`. Because user tasks live in `public.tasks` independently of the YAML catalog, you can validate, audit, diff, and sync an alternate Soul Tree file without mutating or deleting any task history.
