@AGENTS.md

## Claude Code specifics

- Your board identity is `OMNI_AGENT=claude-code`. The board is the one repository board
  ([The one board](docs/DEVELOPMENT.md#the-one-board)). Use it on every `core/bin/omni-board` write and
  in the `Agent:` commit trailer.
- The skills in `.agents/skills/` are linked into `.claude/skills/`, so `omni-board`,
  `omni-change`, `omni-test`, `omni-review`, `omni-architecture`, `omni-migrations`,
  `omni-release`, `atma-soul-tree`, `soul-tree-probe`, `soul-tree-curate`, `soul-tree-audit`,
  and `soul-tree-retrain` are available by name.
- For work inside `atma/soul_tree/`, follow the folder-local contract in `atma/soul_tree/AGENTS.md`
  and `.agents/agents/soul-tree/manifest.yaml`.
- For tiered scopes (`platform`/`omni`, `atma`, `soul-tree`, `odin`), follow the matching
  folder-local `AGENTS.md` (`core/AGENTS.md`, `atma/AGENTS.md`, `atma/soul_tree/AGENTS.md`) and
  manifest under `.agents/agents/<domain>/manifest.yaml`. New domain onboarding follows
  `docs/DOMAIN-AGENT-TEMPLATE.md`.
- All agent work (sessions, card worktrees, branch pushes, GitHub pull requests, reviews, and
  merges) runs on the production forgery against the public GitHub repo. Nothing agent-run may
  run, be scheduled, or read or write the owner's personal test instance. Roles are in
  `AGENTS.md`. Host names and paths are in `host.env.example`.
- For an independent review, use the `omni-reviewer` subagent (`.claude/agents/omni-reviewer.md`).
  It reads and runs checks; it never edits.
