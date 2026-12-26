# Atma Guiding Agent

An Atma Guiding Agent is an agent you already use, set up to help you grow the mental side of your Dharma.
It teaches and plans from what Atma holds (your tasks, levels and exam results), and Atma does the testing.

You can name yours anything. It is a plugin, not an app or a harness: instruction files plus Atma's MCP tools,
made to work in whichever harness you choose. Omni maintains no harness for it and requires none. Where you run
it, and how you reach it, is your own setup and is not part of Omni or Atma.

## Where to change it

Start here when asked to change the Atma Guiding Agent.

| To change | Look in |
|---|---|
| What the agent does | [`gyani/SKILL.md`](gyani/SKILL.md) |
| Its name, tone, pace and method | [`gyani/style.md`](gyani/style.md) |
| How it writes an exam | [`gyani/WRITING-EXAMS.md`](gyani/WRITING-EXAMS.md) |
| The exam tools it calls | [`../mcp/exam_routes.py`](../mcp/exam_routes.py) |
| What Atma allows it to offer and write | [`../api/utils/guide_exams.py`](../api/utils/guide_exams.py) |
| How exams are asked and graded | [`../api/utils/exams.py`](../api/utils/exams.py) and [the exam packs](../exams/README.md) |

The folder and the skill are named `gyani` after the first Atma Guiding Agent. Code and some docs also call it
a guide or a learning guide.

These files are the source. A harness holds a copy, so a change here reaches an installed agent only when
someone updates that copy. Before updating one:

1. Find where it runs today. Ask its owner; don't go by an old note.
2. Compare its files with these. Keep any change made to the installed copy, or bring it back here.

Keep the files free of anything tied to one harness, machine or person. Packaging for a harness, hostnames and
tokens belong in your own repository or notes.

## Set one up

1. Connect the agent to Atma's MCP server with `read` and `manage`, plus `check_in` if it may log check-ins
   (see [Atma MCP setup](../mcp/README.md)). Never give it `confirm`: that permission answers exams.
   Give the connection your agent's name, because that name appears on its exam offers.
2. Copy the `gyani` folder into the agent's skills folder. For a harness without skills, paste `SKILL.md` and
   `style.md` into its instructions and keep `WRITING-EXAMS.md` where it can read it.
3. To call yours something else, change the name in `SKILL.md` and `style.md`, and rename the copied folder to
   match. Edit `style.md` to change the tone, pace, strictness or method.

## What happens in an exam

The agent offers an exam. The offer opens in the owner's Atma app, on any device paired with `confirm`, within
about ten seconds. It waits as a button instead while they are filling in a form or sitting an exam, or after they
close it with Escape. No stops offers in that subject for twelve hours. Yes opens the questions in the same window. Atma asks and
grades them; the agent sees only the scores. Every exam can also be taken from **Exams** without an agent.

| Exam | Who wrote it | What a pass can do for that day's check-in |
|---|---|---|
| Ships with Atma (`atma/exams`) | This project and its contributors | Verify it, through Dokim |
| Written by your agent | The agent, for one owner; unreviewed | Self-verify the one mental task it was offered for, retakes within a day included |

An exam your agent wrote counts only for a task filed under a study subject the exam is about, never for a workout, a bill,
meditation or a craft, and never for speaking or anything Dokim already has a
rule for. It can't be written for a subject Atma ships an exam for.
To make one count for everybody, review it and add it to [`atma/exams`](../exams/README.md).
