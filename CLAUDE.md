@AGENTS.md

## Claude Code specifics

- Your board identity is `OMNI_AGENT=claude-code`. Use it on every `core/bin/omni-board` write and
  in the `Agent:` commit trailer.
- The skills in `.agents/skills/` are linked into `.claude/skills/`, so `omni-board`,
  `omni-change`, `omni-test`, `omni-review`, `omni-architecture`, `omni-migrations`,
  `omni-release`, and `atma-soul-tree` are available by name.
- All base development, branch pushes, GitHub pull requests, reviews, and merges run as the
  dev account against the public GitHub repo. The instance account only pulls read-only updates
  from public `main`. Roles are in `AGENTS.md`. Host names and paths are in `host.env.example`.
- For an independent review, use the `omni-reviewer` subagent (`.claude/agents/omni-reviewer.md`).
  It reads and runs checks; it never edits.
