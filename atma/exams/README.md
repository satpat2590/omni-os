# Level exams

An exam answers one question: how good is the learner at this subject right now? Results come from
answers the bridge graded, never from a claim or from time spent.

| Kind | What it asks | What it changes |
|---|---|---|
| Placement test | Every level from the first, stopping at the first one failed | The learner's level |
| Level exam | One level | That level's result |
| Skill check | Ten questions on one skill, with the answer after each | No level; a pass is proof for that day |

**Passing** a level needs 80% overall and at least 60% in every skill it asks. The learner's level is the
highest one whose latest result is a pass, so failing it later lowers it. Questions the learner has seen least
come first. "I don't know" is marked wrong and costs nothing else.

**Dokim.** An ended session becomes one `study_session` record from the local provider `atma_exams`. The
language groups in `atma/soul_tree/dokim_groups.yaml` use it to confirm that day's check-ins, and only a pass
counts. A task on one skill needs 80% of the questions a level asked on that skill, all answered and at least
five of them. General study needs a passed level or skill check. After a failed exam the check-in stays
unverified; a retake passed the same day confirms it. An exam never checks a task in and never awards points
itself. One session can confirm check-ins on several tasks.

**Shipped packs.** `japanese.yaml` and `hindi.yaml` cover language levels and skills. `cfa.yaml` is CFA Level I: ten topics, 70% to pass; its groups cover the nodes people study.
`music-theory.yaml` is notation, harmony, and rhythm and form, at two levels; it proves no playing, singing or ear training.
Nodes about moving money (buying funds, trading options) are left out on purpose, as a quiz can't show that
something was done. A node with no pack has nothing to prove it yet and stays unverified.

**What it can't tell you.** Speaking and writing are listed as not tested; judging them needs a rubric and a
judge. Listening uses the device's own voice for the language, so the script does reach the device. Without a
voice, listening is left out and shown as not tested. A pack's levels are its author's: "about JLPT N5" is not
a JLPT result.

An optional [Atma Guiding Agent](../guides/README.md) can offer an exam and write one for a subject that has none.

Only a connection with the `confirm` permission, the owner's own app, can sit an exam. Any connection can read
the results (`GET /api/exams`, `atma_list_exams`). `ATMA_EXAMS_DIR` names another folder of packs.

## Add a language

Add `atma/exams/<language>.yaml`; no code changes. `japanese.yaml` and `hindi.yaml` are the examples.

- `skills` maps the language's skills onto shared strands (`script`, `vocabulary`, `grammar`, `reading`,
  `listening`, `speaking`, `writing`) and onto Soul Tree nodes. `tested: false` lists a skill without asking it.
- `levels` run from easiest to hardest. `draw` says how many questions each skill gets.
- `bank.<level>.<skill>` is a list of blocks:

| Block | Entry | Becomes |
|---|---|---|
| `symbols` | `し shi/si` | Type the reading; any spelling after the space is right |
| `words` | `written \| reading \| meaning` | Choices from the same list, one question per kind in `ask` (`meaning`, `recall`, `reading`) |
| `choices` | `{q, en, a}` | One question; `en` is the hint |
| `passages` | `{text, questions}` | Questions about a text |
| `audio` | `{say, q, a}` | Questions about a spoken line |

In every `a` list the right answer comes first and three wrong ones follow. Keep synonyms out of one `words`
list, or two choices could be right. Each skill needs twice as many separate questions as a level draws, and at
least ten. Write original questions, raise `revision` when you change them, and give the language a Dokim group.
`atma/api/tests/test_exams.py` checks all of this for every pack here.

## Add another subject

The same file, with these differences: every skill's `strand` is `knowledge`, there is no `speech`, and each
`choices` block sets `target: false`. Two optional keys on a question help the learner and the reviewer:

- `why`: a sentence shown with the answer, never before it.
- `calc`: the arithmetic behind a numeric answer. A test recomputes it and checks that only the right choice fits.
