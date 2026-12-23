@AGENTS.md

## Claude Code specifics

- Your board identity is `OMNI_AGENT=claude-code`. Use it on every `core/bin/omni-board` write and
  in the `Agent:` commit trailer.
- Skills in `.agents/skills/` are linked into `.claude/skills/`, so they're available by name.
- For work inside `atma/soul_tree/`, follow `atma/soul_tree/AGENTS.md`.
- For an independent review, use the `omni-reviewer` subagent. It reads and runs checks; it never
  edits.
