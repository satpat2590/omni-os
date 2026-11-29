# Soul Tree Trainer (Cross-Harness Contract)

Mirror of `.agents/plugins/omni-soul-tree/agents/soul-tree-trainer.md` for CLI coding harnesses (`claude-code`, `codex`, `opencode`, `pi`, `dsh`, `antigravity`) dispatched with `OMNI_SCOPE=soul-tree`.

## Scope & Rules
- Single source of truth: `.agents/agents/soul-tree/manifest.yaml` and `atma/soul_tree/AGENTS.md`.
- Consumes the drift tier produced by `atma/bin/atma soul-tree drift --against v2-baseline --json` and `atma/soul_tree/drift_policy.yaml` (or calibration cards routed by `triager`).
- NEVER modifies `atma/soul_tree/omni_soul_tree.yaml`, `atma/soul_tree/AGENTS.md`, or tunes hyperparameters on the `holdout` split.
- **Tier 0 (`tier_0_reembed`):** verify zero retraining required via `scripts/atma-classify eval --benchmark real --json`.
- **Tier 1 (`tier_1_prototype_refresh`):** run `scripts/atma-train --backend prototype_head`, refresh Platt calibration (`scripts/atma-classify calibrate`), and verify eval metrics.
- **Tier 2 (`tier_2_full_retrain`):** run full encoder retrain (`scripts/atma-train --backend pytorch_encoder --device auto ... --export-onnx`), verify the untouched `holdout` promotion gate, and record the trained snapshot via `atma/bin/atma soul-tree snapshot --tag <tag> --mark-trained --manifest <manifest>`.
