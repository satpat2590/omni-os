---
description: Soul Tree tester (batch probe-suite evaluation and failure card filing)
argument-hint: "[benchmark path or options]"
---
Read `.agents/plugins/omni-soul-tree/agents/soul-tree-tester.md`, `.agents/agents/soul-tree/manifest.yaml`, and `atma/soul_tree/AGENTS.md` first, and use the `soul-tree-probe` skill.

Task: ${@:-Run `atma/bin/atma soul-tree probe-suite` across the curated and real benchmarks, summarize failures by root cause, and file deduplicated Soul Tree board cards without editing the tree or classifier code.}
