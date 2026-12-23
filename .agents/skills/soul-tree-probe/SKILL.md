---
name: soul-tree-probe
description: Probe a sample task across live instant capture, Odin classifiers, and optional ONNX semantic similarity, inspect matched Soul Tree rubrics/neighbors, diagnose mis-tags, and file deduplicated Kanban cards via `atma soul-tree board`.
---

# Probing & Triaging Atma Soul Tree Classification

Follow this DB-free, read-only triage loop whenever a user submits a sample task to test tagging or reports a mis-tag (see `atma/soul_tree/AGENTS.md` and `.agents/plugins/omni-soul-tree/agents/soul-tree-triager.md`):

1. **Run the live multi-backend probe (`probe` / `triage`):**
   ```bash
   atma/bin/atma soul-tree probe "<title>" \
     [--description "..."] \
     [--hint <root>] \
     [--expected <node_id|abstain>] \
     [--backends instant,flat_fusion,local,coarse_to_fine,dual_system,semantic] \
     [--file <path/to/tree_or_pack>] \
     [--nlp-dir <path/to/onnx_dir>] \
     [--create-card] [--ready] [--json]
   ```
   (`atma/bin/atma soul-tree triage` is an alias for `probe`.)
   - Read-only and DB-free: inspects live instant capture (`taxonomy.lookup` + `router.route` with `min_confidence()` gate), registered Odin backends (`local`, `coarse_to_fine`, `dual_system`, `onnx_flat`), and optional ONNX semantic similarity against positive node docs without mutating Postgres or caches.
   - Reports matched node rubrics (`description`, `outcome`, `includes`, `excludes`, `examples`), overlapping tokens, top competing lexical/semantic neighbors, and granularity/closeness rating (`rating`, `closeness_score`, `granularity_bucket`).

   For batch runs, ad-hoc sample task lists (`{"title", "expected"}` or unlabeled `{"title"}`), or curated benchmarks (session-cached tree, NLP dir, catalog, and classifiers):
   ```bash
   atma/bin/atma soul-tree probe-suite <benchmark_or_tasks.json> \
     [--backends instant,flat_fusion,local,coarse_to_fine,dual_system,semantic] \
     [--bucket <broad_l1|mid_l2|granular_l3|ood_abstain|unlabeled|case_bucket>] \
     [--min-closeness <0.0..1.0>] \
     [--format text|markdown|json] [--json] \
     [--create-card] [--ready]
   ```
   - Emits `mean_closeness`, `by_rating`, `by_failure_mode`, `by_granularity_bucket`, and per-case `rating`/`closeness_score`/`backend_agreement`.
   - `--min-closeness` exits non-zero when aggregate `mean_closeness` falls below the threshold.

2. **Check the root-cause verdict and route to the right owner:**
   - **`correct`:** Matched path agrees with `--expected` (or user confirms). Present a concise diagnostic table (per-backend scores, auto-tag gate status, predicted path, rubric alignment).
   - **`missing_soul_tree_node`:** Expected topic/domain is absent from `omni_soul_tree.yaml` -> route to `soul-tree-curator` (`--kind missing-node`).
   - **`rubric_or_example_overlap`:** Expected node exists, but a colliding node overlaps lexically/semantically or lacks contrastive `excludes` -> route to `soul-tree-curator` (`--kind rubric-overlap`).
   - **`classifier_issue`:** Expected node exists with clean rubrics and `>= 5` examples, yet instant or Odin misroutes, hijacks on generic action verbs, or fails OOD abstention -> file a card (`--kind classifier-bug`) targeting `atma/api/utils/classifiers/*.py` for a separate Odin classifier session. **NEVER edit classifier `.py` files under `OMNI_SCOPE=soul-tree`.**
   - **`calibration_or_threshold`:** Right top-1 path, wrong auto-tag gate or confidence threshold -> route to `soul-tree-trainer` (`--kind calibration`).

3. **File or update a deduplicated Kanban card before making edits:**
   ```bash
   atma/bin/atma soul-tree board list --json
   atma/bin/atma soul-tree board add "<concise title>" --kind <missing-node|rubric-overlap|classifier-bug|calibration|expansion> [--ready]
   ```
   Or pass `--create-card` directly to `atma/bin/atma soul-tree probe` to attach the structured diagnostic payload (repro command, per-backend traces, matched rubric, verdict, suggested role) and deduplicate automatically.

4. **Close the loop on immediate Soul Tree YAML fixes:**
   - Hand off to `soul-tree-curator` (never edit YAML inside the `triager` role).
   - After `soul-tree-curator` amends YAML and stratified `benchmark_real.json`, re-run `atma/bin/atma soul-tree probe "<title>" --expected <node_id|abstain> --json` to confirm the fix.
   - Hand off to `soul-tree-auditor` for strict validation, `--semantic` audit, drift tiering, `expand-check`, and `hygiene.py`.
