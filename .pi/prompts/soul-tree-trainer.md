---
description: Soul Tree trainer (Tier 0/1/2 classifier refresh, calibration, retrain)
argument-hint: "[card id or drift tier]"
---
Read `.agents/agents/soul-tree/trainer.md`, `.agents/agents/soul-tree/manifest.yaml`, and `atma/soul_tree/AGENTS.md` first, and use the `soul-tree-retrain` skill.

Task: ${@:-Check `atma/bin/atma soul-tree drift --against v2-baseline --json` and execute the matching Tier 0/1/2 refresh or calibration without editing the Soul Tree.}
