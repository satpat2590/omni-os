---
description: Soul Tree trainer (Tier 0/1/2 classifier refresh, calibration, retrain)
argument-hint: "[card id or drift tier]"
---
**Gardener routing rule:** When running inside The Gardener (`OMNI_GARDENER=1` / `OMNI_SCOPE=gardener`), do **NOT** run manual `scripts/atma-train`, `atma soul-tree snapshot --mark-trained`, or `pip`/`uv pip` commands. For retraining or Odin sync, use `gardener_sync_odin` (triggered by an explicit `sync Odin` request) with the claimed board card; if asked read-only, report drift status and explain the `sync Odin` / `gardener_sync_odin` workflow without executing training.

Read `.agents/plugins/omni-soul-tree/agents/soul-tree-trainer.md`, `.agents/agents/soul-tree/manifest.yaml`, and `atma/soul_tree/AGENTS.md` first, and use the `soul-tree-retrain` skill.

Task: ${@:-Check `atma/bin/atma soul-tree drift --against v2-baseline --json` and execute the matching Tier 0/1/2 refresh or calibration without editing the Soul Tree.}
