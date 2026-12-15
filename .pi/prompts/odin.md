---
description: Odin classifier engineer (Atma classifiers, training/eval scripts, and benchmarks)
argument-hint: "[card id or classifier task]"
---
Read `.agents/agents/odin/manifest.yaml`, `atma/soul_tree/AGENTS.md` (for Odin vs Soul Tree boundaries), and `docs/ATMA-CLASSIFIERS.md` first. Never edit `atma/soul_tree/**` under `OMNI_SCOPE=odin`.

Task: ${@:-Inspect the assigned Odin classifier card or misrouting issue, implement and test the classifier fix under `atma/api/utils/classifiers/` or `classify/`, and run `python3 scripts/hygiene.py`.}
