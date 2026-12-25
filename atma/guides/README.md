# Learning guides

A guide is a set of instructions for an agent the owner already uses, not another app. `gyani/` is the
guide for the mental side of the Soul Tree.

1. Connect the agent to Atma's MCP server with `read` and `manage`, plus `check_in` if it may log check-ins
   (see [Atma MCP setup](../mcp/README.md)). Never give a guide `confirm`: that permission answers exams.
   Name the connection Gyani, because that name appears on the offers.
2. Copy the `gyani` folder into the agent's skills folder. For an agent without skills, paste `SKILL.md` and
   `style.md` into its instructions and keep `WRITING-EXAMS.md` where it can read it.
3. Edit `style.md` to change the tone, pace, strictness or method.

## What happens in an exam

The guide offers an exam. The offer opens in the owner's Atma app, on any device paired with `confirm`, within
about ten seconds. No declines it for twelve hours. Yes opens the questions in the same window. Atma asks and
grades them; the guide sees only the scores. Every exam can also be taken from **Exams** without a guide.

| Exam | Who wrote it | What a pass can do for that day's check-in |
|---|---|---|
| Ships with Atma (`atma/exams`) | This project and its contributors | Verify it, through Dokim |
| Written by a guide | The guide, for one owner; unreviewed | Self-verify the one task it was offered for |

A guide's exam never counts for a workout, a money move, speaking, or anything Dokim already has a rule for.
To make one count for everybody, review it and add it to [`atma/exams`](../exams/README.md).
