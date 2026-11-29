---
name: soul-tree-retrain
description: Execute Atma's 3-tier Soul Tree drift retraining workflow (Tier 0 zero-retrain re-embed, Tier 1 prototype/Platt refresh, Tier 2 full encoder retrain + holdout promotion gate + trained snapshot).
---

# Retraining & Snapshotting After Soul Tree Drift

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
