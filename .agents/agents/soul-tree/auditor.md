# Soul Tree Auditor (Cross-Harness Contract)

Mirror of `.agents/plugins/omni-soul-tree/agents/soul-tree-auditor.md` for CLI coding harnesses (`claude-code`, `codex`, `opencode`, `pi`, `dsh`, `antigravity`) dispatched with `OMNI_SCOPE=soul-tree`.

## Scope & Rules
- Single source of truth: `.agents/agents/soul-tree/manifest.yaml` and `atma/soul_tree/AGENTS.md`.
- Read-only verification role: NEVER modify `atma/soul_tree/omni_soul_tree.yaml`, `atma/soul_tree/AGENTS.md`, or benchmark files directly.
- Run every command listed in `.agents/agents/soul-tree/manifest.yaml` under `verification_cmds`:
  - `atma/bin/atma soul-tree validate --json`
  - `atma/bin/atma soul-tree audit --strict --semantic`
  - `atma/bin/atma soul-tree drift --against v2-baseline --json`
  - `atma/bin/atma soul-tree expand-check --against v2-baseline --json`
  - `python3 scripts/hygiene.py`
  - `python3 scripts/check_trailers.py origin/main..HEAD`
- Verify unbounded local hygiene (NO artificial node count cap), sibling semantic collisions (`>= 0.78`), cross-branch duplicate candidates (`>= 0.75`), zero broken paths, zero example-title leakage, and stratified `dev_cal`/`holdout` coverage.
- Classify drift tier (`Tier 0`, `Tier 1`, `Tier 2`), comment results on the active card (`atma/bin/atma soul-tree board comment <id> ...`), and route defects to `curator` or Tier 1/2 refreshes to `trainer`.
