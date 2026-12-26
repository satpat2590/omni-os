---
name: soul-tree-retrain
description: Execute Atma's 3-tier Soul Tree drift retraining workflow (Tier 0 zero-retrain re-embed, Tier 1 prototype/Platt refresh, Tier 2 full encoder retrain + holdout promotion gate + trained snapshot).
---

# Retraining & Snapshotting After Soul Tree Drift

> **Inside The Gardener (`OMNI_GARDENER=1` / `OMNI_SCOPE=gardener`):** Do **NOT** run manual `scripts/atma-train`, `atma soul-tree snapshot --mark-trained`, or `pip`/`uv pip` commands. Use the `gardener_sync_odin` tool (via an explicit `sync Odin` request) with the claimed board card — it runs independent review, drift tier selection, training, holdout gating, snapshot/pack versioning, and PR creation automatically using the preconfigured `$OMNI_GARDENER_PYTHON` / `$ATMA_PYTHON` environment.

1. **Evaluate drift tier against the latest trained baseline (see `atma/soul_tree/AGENTS.md` and `atma/soul_tree/drift_policy.yaml`):**
   ```bash
   atma/bin/atma soul-tree drift --against v2-baseline --json
   ```
2. **Execute the minimum safe tier from `atma/soul_tree/drift_policy.yaml`:**
   - **Tier 0 (`reembed_only`):** Zero retraining required. Confirm `validate`, `audit --strict --semantic`, and run `scripts/atma-classify eval --benchmark real --json`.
   - **Tier 1 (`prototype_refresh`):**
     ```bash
     atma/bin/atma soul-tree expand-check --against v2-baseline --json
     scripts/atma-train --backend prototype_head --dataset atma/api/utils/classifiers/benchmark_real.json --output-dir .omni-local/models/prototype-refresh
     scripts/atma-classify calibrate --benchmark real --out .omni-local/models/calibration.json
     scripts/atma-classify eval --benchmark real --json
     ```
   - **Tier 2 (`full_retrain`):**
     ```bash
     atma/bin/atma soul-tree expand-check --against v2-baseline --json
     scripts/atma-train --backend pytorch_encoder --device auto --dataset atma/api/utils/classifiers/benchmark_real.json --output-dir .omni-local/models/full-retrain --export-onnx
     scripts/atma-classify eval --benchmark real --json
     ```
3. **Record a trained baseline snapshot after the holdout promotion gate passes:**
   ```bash
   atma/bin/atma soul-tree snapshot --tag <new-tag> --mark-trained --manifest <path/to/manifest.json> --json
   ```
4. Record exact eval/promotion results on the card (`atma/bin/atma soul-tree board comment <id> ...`). Never tune parameters on `holdout` and never modify `omni_soul_tree.yaml` or `atma/soul_tree/AGENTS.md` inside the trainer role.

## Which quality gate applies when

- **During Soul Tree expansion (pre-retrain):** `test_live_backend_real_benchmark_coverage` in `atma/api/tests/test_classifier_gates.py` runs as a **trained-nodes regression gate only**. It partitions `benchmark_real.json` against the latest `--mark-trained` snapshot in `atma/soul_tree/snapshots/` (or the snapshot matching `ATMA_TEST_NLP_DIR/manifest.json` when present) and enforces the `<= 7%` wrong-answer rate and coverage gate only on expected abstain cases plus cases whose expected nodes existed in that trained snapshot. Cases targeting newly expanded, untrained nodes are reported separately (count, coverage, exact accuracy, wrong-answer rate) without failing expansion.
- **During Tier 2 retrain promotion:** the **absolute full-benchmark holdout gate** applies across the entire `holdout` split (including all newly expanded nodes) before promoting retrained artifacts and running `atma/bin/atma soul-tree snapshot --tag <new-tag> --mark-trained --manifest <path/to/manifest.json>`. Once the new trained snapshot is recorded, those newly trained nodes enter the trained-nodes regression gate for future expansions.
- **When expansion mode ends (`OMNI-226`):** Expansion-only gating is temporary during active taxonomy waves. Check `untrained_nodes` and `untrained_node_ratio` printed by `format_trained_split_summary()` (and optional `max_untrained_node_ratio` / `max_untrained_wrong_answer_rate` parameters on `check_expansion_regression_gate`). Once an expansion wave closes or before promoting a release to UAT, run the Tier 2 retrain and pass the absolute full-benchmark holdout gate; the Tier 2 gate is never relaxed.
- **When expansion mode ends (`OMNI-226`):** Expansion-only gating is temporary during active taxonomy waves. Check `untrained_nodes` and `untrained_node_ratio` printed by `format_trained_split_summary()` (and optional `max_untrained_node_ratio` / `max_untrained_wrong_answer_rate` parameters on `check_expansion_regression_gate`). Once an expansion wave closes or before promoting a release to UAT, run the Tier 2 retrain and pass the absolute full-benchmark holdout gate; the Tier 2 gate is never relaxed.
