---
description: Soul Tree Pi tester and curation loop (UAT review, probe-suite, dedupe, curator handoff)
argument-hint: "[config path]"
---
Read `.pi/soul-tree-dev.yaml`, `.agents/plugins/omni-soul-tree/agents/soul-tree-tester.md`, `.agents/plugins/omni-soul-tree/agents/soul-tree-triager.md`, `.agents/agents/soul-tree/manifest.yaml`, and `atma/soul_tree/AGENTS.md` first.

Task: ${@:-Run `python3 scripts/soul_tree_pi_loop.py --json --probe`. Review unclassified and below-gate UAT tasks plus owner feedback, run probe-suite over the curated and real benchmarks, deduplicate board cards, and hand the new cards to the curator. Never edit the tree, classifier code, or Dharma tags.}
