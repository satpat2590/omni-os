@AGENTS.md

## Claude Code specifics

- Your board identity is `OMNI_AGENT=claude-code`. Use it on every `core/bin/omni-board` write and
  in the `Agent:` commit trailer.
- The skills in `.agents/skills/` are linked into `.claude/skills/`, so `omni-board`,
  `omni-change`, `omni-test`, `omni-review`, `omni-architecture`, `omni-migrations`,
  `omni-release`, `atma-soul-tree`, `soul-tree-probe`, `soul-tree-curate`, `soul-tree-audit`,
  and `soul-tree-retrain` are available by name.
- For work inside `atma/soul_tree/`, follow the folder-local contract in `atma/soul_tree/AGENTS.md`
  and `.agents/agents/soul-tree/manifest.yaml`.
- All base development, branch pushes, GitHub pull requests, reviews, and merges run exclusively as
  `omnidev` directly against the public GitHub repo (never via the personal `omni` account, which
  only pulls read-only updates from public `main`).
- For an independent review, use the `omni-reviewer` subagent (`.claude/agents/omni-reviewer.md`).
  It reads and runs checks; it never edits.
