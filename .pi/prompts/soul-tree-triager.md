---
description: Soul Tree triager (read-only live probe + Kanban triage)
argument-hint: "[task title or card]"
---
Read `.agents/plugins/omni-soul-tree/agents/soul-tree-triager.md`, `.agents/agents/soul-tree/manifest.yaml`, and `atma/soul_tree/AGENTS.md` first, and use the `soul-tree-probe` skill.

Task: ${@:-Review recent failing or unclassified Soul Tree tasks, probe them across backends, check `atma/bin/atma soul-tree board list --json` for duplicates, and file or update deduplicated triage cards.}
