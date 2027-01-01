---
name: soul-tree-curate
description: Expand, split, merge, or refine Atma Soul Tree nodes with contrastive rubrics, >=5 diverse examples, cross-branch deduplication, and stratified dev_cal/holdout benchmark cases.
---

# Curating Atma's Soul Tree

Follow this procedure when adding or refining Soul Tree domains without imposing any global node count cap (see `atma/soul_tree/AGENTS.md` and `.agents/agents/soul-tree/manifest.yaml`):

1. **Check the Soul Tree board and inspect existing neighborhood & cross-branch overlaps first:**
   ```bash
   atma/bin/atma soul-tree board list --json
   atma/bin/atma soul-tree show --category <root>
   atma/bin/atma soul-tree audit --strict --semantic
   ```
2. **Design clean local structure (NO global node cap):**
   - Keep `max_depth <= 3` below root (`root/L1/L2/L3`).
   - Never create a 1-child degenerate chain: add `>= 2` sibling children or fold single children into their parent.
   - If a concept overlaps an existing branch across roots/subtrees, decide whether to sharpen boundaries, merge, or keep distinct and cross-link via `tag_dependencies`.
   - One activity gets one node. If nearly every task on it develops two roots (at least four of five ordinary ones), give it a second home with `also_in: [<node id in another root>]`; tasks are then linked to both. See [Activities that belong to two roots](../../../docs/GARDENER.md#activities-that-belong-to-two-roots).
3. **Author high-signal node metadata:**
   - Clear `description` and first-person `outcome` hypothesis.
   - Contrastive `includes` (2–3 concrete scope items) and `excludes` (2–3 boundary statements naming nearest sibling or cross-branch node IDs).
   - `>= 5` diverse, realistic, non-duplicate `examples` (zero global duplicates; zero within-node near-duplicates >= 0.75 Jaccard).
4. **Apply deterministic edits via CLI or `save_tree()`:**
   ```bash
   atma/bin/atma soul-tree add "<Name>" --category <root> --parent <parent_id> ...
   atma/bin/atma soul-tree validate --json
   # Many nodes with their benchmark cases, whole or not at all:
   atma/bin/atma soul-tree import batch.yaml --dry-run
   ```
   - Never edit `atma/soul_tree/AGENTS.md`, root `AGENTS.md`, `CLAUDE.md`, or `atma/api/utils/classifiers/*.py` under `OMNI_SCOPE=soul-tree`.
5. **Update stratified benchmarks without leakage & re-probe triaged tasks:**
   - Add `>= 2` realistic cases per new/renamed node in `atma/api/utils/classifiers/benchmark_real.json`, split across `"split": "dev_cal"` and `"split": "holdout"`.
   - Never copy any Soul Tree `examples` text into non-`real-*` benchmark titles.
   - If fixing a triaged mis-tag, re-run `atma/bin/atma soul-tree probe "<title>" --expected <node_id|abstain> --json` to confirm the improvement.
6. **Hand off to `soul-tree-auditor`** for strict verification (`audit --strict --semantic`, `drift`, `expand-check`, `hygiene.py`).
