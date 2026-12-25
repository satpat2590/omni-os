# Japanese Dokim: runnable review samples

These are synthetic tasks and answers, created under OMNI-210 for review.
The completion rows below came from the real Dokim runner in a disposable database.
The mastery timeline came from a test-only reference model with simulated dates.
Both sample tasks bind to `mental/languages/japanese/hiragana`; the tests assert
their actual Dharma tag links. No live task, completion, plugin, or service was changed.

These examples use a synthetic `review_quiz` provider with rules that can complete tasks.
The built-in [level exams](../atma/exams/README.md) use `atma_exams` to confirm existing
check-ins. Sitting an exam alone does not create a check-in or award points.

## What the samples establish

| Sample task | Submitted evidence | Observed result |
|---|---|---|
| Practice the five hiragana vowels | 10 responses over あ・い・う・え・お; 8 correct, including 4/5 correct first responses | One verified routine completion, 10 points |
| Pass an unhinted five-vowel recall check | 4/5 correct first responses | No completion |
| Same recall check, separate later session | 5/5 correct first responses without hints | One verified task completion, 10 points |
| Replay the same qualifying session for the same task | Identical evidence submitted to the runner again | No additional completion or points |
| Corroborate an existing self-report | A later qualifying session | Existing completion becomes verified; its points stay unchanged |

Both completions earn the [base award](../atma/api/utils/points.py) of 10 points at
path level 1 with no streak or quality adjustment. They use different sessions.
A quiz pass establishes the narrow tested performance; it does not establish lasting
mastery, speaking, handwriting, or all hiragana.

## Sample quiz for review

Objective: recognize five hiragana vowels and recall their romanized readings.
Show one prompt at a time without a chart. Ask for its reading in Latin letters:

1. お
2. あ
3. え
4. う
5. い

Answer key: **o, a, e, u, i**. Uppercase, surrounding whitespace and full-width Latin
characters normalize to the same answer. The answer key shown in this review must not
be shown before an answer in the eventual learner interface.

The grader counts only the first answer to each item in that session. A hint makes that
item ineligible for an unassisted pass. A corrected answer provides practice, but does
not overwrite the original wrong answer. A five-question quiz needs all five correct;
a practice session needs ten responses across at least five items and can qualify even
when answers are wrong. Those are different task objectives.

This tiny quiz checks the implementation boundary. It is not a validated proficiency
instrument. A real rollout also needs reviewed content, prompt variation, accessibility
decisions, authenticated session issuance, and checks against answer leakage.

## Simulated retention results

The reference model implements the draft 24-hour / seven-day delay policy.
It was run immediately using synthetic event timestamps; no learner was observed for eight days.

| Simulated time | Evidence | Observed model state |
|---|---|---|
| Day 0 | First unhinted 5/5 | Stage 1 for five items; developing, retention not yet established |
| Day 1, at least 24 hours later | Another unhinted 5/5 | Stage 2; retention not yet established |
| Day 8, at least seven days after stage 2 | Another unhinted 5/5 | 100% demonstrated mastery of this five-item visual-reading objective |
| Day 22, no further evidence | No observation | Historical score retained; freshness stale and review due |
| Later failed recall of お | Four correct, one wrong | Demonstrated score falls to 80%; お returns to stage 1 |

Immediate repeats cannot advance a stage. Late arrivals replay in event-time order;
duplicate identical sessions do not change the result, and conflicting duplicates fail.
Removing revoked proof recomputes the high-water score too. No observation is treated as
an incorrect response. The 24-hour, seven-day and fourteen-day values are proposed policy,
not empirically validated learning thresholds.

Speaking, listening, handwriting, and full hiragana remain **unassessed** in every sample.
Language-specific content and rubrics can share an engine, but evidence cannot transfer
between modalities merely because the item or language is the same.

## Limits of the proposed practice rules

1. **Cross-task double credit.** Under these rules one session can complete two distinct
   practice tasks. The evidence guard is per task. Overlapping routines need a
   curriculum-wide claim before rollout.
2. **Trusted metrics.** Declarative rules accept provider metrics without
   authenticating responses or recomputing grades. A deliberately altered metric
   `eligible_correct=5` can pass even when the reference grader computed zero.
   The eventual local adapter must issue sessions and derive these metrics from its
   own graded responses. An arbitrary client score must never become provider evidence.
3. **Persistence and event handling.** The reference model has no durable mastery ledger,
   authenticated API, curriculum migration or global claim transaction. Concurrency was
   tested for existing same-task completion, not for a nonexistent mastery service.
   The prototype does not establish safe historical schedule backfill or a full prerequisite engine.

The two characterization tests intentionally reproduce the first two gaps and assert the
observed behavior. They are not evidence that those behaviors are acceptable. The automated
suite passes because its observations match the documented current behavior.

## Japanese milestones

N2 is a useful later target, not native-level certification. The
[official JLPT description](https://www.jlpt.jp/e/about/points.html) states that speaking
and writing are not directly tested. The
[level summaries](https://www.jlpt.jp/e/about/levelsummary.html) describe reading and
listening competence. Any broader Japanese mastery profile needs separate productive
skills assessments; a quiz on printed kana cannot substitute for them.

## Reproduce and inspect

Read the [generated results](DOKIM-JAPANESE-REVIEW-SAMPLES.json), the
[reference model](../atma/api/tests/japanese_review_model.py), and the
[tests](../atma/api/tests/test_japanese_dokim_review.py).
Use the isolated local Postgres setup described in the
[Omni test skill](../.agents/skills/omni-test/SKILL.md). From a card worktree, with
`ATMA_TEST_SERVER_URL` set to that test server and the API virtualenv active:

```sh
PYTHONPATH=.:atma/api:lib/src python -m pytest -q atma/api/tests/test_japanese_dokim_review.py

# Regenerate the synthetic review artifact; never point at a production database.
ATMA_JAPANESE_REVIEW_REPORT="$PWD/docs/DOKIM-JAPANESE-REVIEW-SAMPLES.json" \
  PYTHONPATH=.:atma/api:lib/src python -m pytest -q \
  atma/api/tests/test_japanese_dokim_review.py::test_generate_review_samples
```

The fixture creates a uniquely named test database, migrates it, and drops it afterward.
Without a test server the database cases skip; passing pure reference-model cases alone
does not establish real Dokim integration. The report is a review artifact, not an import
file for live Dharma. Review this starter exercise before expanding its content or connecting
the prototype to a live completion source.
