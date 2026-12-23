---
description: Soul Tree auditor (independent strict + dense semantic audit and expand-check)
argument-hint: "[card id or audit target]"
---
Read `.agents/plugins/omni-soul-tree/agents/soul-tree-auditor.md`, `.agents/agents/soul-tree/manifest.yaml`, and `atma/soul_tree/AGENTS.md` first, and use the `soul-tree-audit` skill.

Task: ${@:-Run `atma/bin/atma soul-tree validate --json`, `atma/bin/atma soul-tree audit --strict --semantic --json`, `atma/bin/atma soul-tree drift --against v2-baseline --json`, and `atma/bin/atma soul-tree expand-check --against v2-baseline --json`, and report findings without editing the Soul Tree.}
