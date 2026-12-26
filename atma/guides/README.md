# Learning guides

A guide is a set of instructions for an agent the owner already uses, not another app. `gyani/` is the
guide for the mental side of the Soul Tree.

1. Connect the agent to Atma's MCP server with `read` and `manage`, plus `check_in` if it may log check-ins
   (see [Atma MCP setup](../mcp/README.md)). Never give a guide `confirm`: that permission answers exams.
   Name the connection Gyani, because that name appears on the offers.
2. Copy the `gyani` folder into the agent's skills folder. For an agent without skills, paste `SKILL.md` and
   `style.md` into its instructions and keep `WRITING-EXAMS.md` where it can read it.
3. Edit `style.md` to change the tone, pace, strictness or method.

## Quizzes

Ask the guide to quiz you for a short check in chat. The guide writes and marks it, so it counts for nothing:
no points, no proof, no level. With an agent that reads images, you can draw characters and send the picture.

## What happens in an exam

The guide offers an exam. The offer opens in the owner's Atma app, on any device paired with `confirm`, within
about ten seconds. It waits as a button instead while they are filling in a form or sitting an exam, or after they
close it with Escape. No stops offers in that subject for twelve hours. Yes opens the questions in the same window. Atma asks and
grades them; the guide sees only the scores. Every exam can also be taken from **Exams** without a guide.

| Exam | Who wrote it | What a pass can do for that day's check-in |
|---|---|---|
| Ships with Atma (`atma/exams`) | This project and its contributors | Verify it, through Dokim |
| Written by a guide | The guide, for one owner; unreviewed | Self-verify the one mental task it was offered for, retakes within a day included |

A guide's exam counts only for a task filed under a study subject the exam is about, never for a workout, a bill,
meditation or a craft, and never for speaking or anything Dokim already has a
rule for. It can't be written for a subject Atma ships an exam for.
To make one count for everybody, review it and add it to [`atma/exams`](../exams/README.md).
