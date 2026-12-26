# Japanese learning and Dokim progression

Level exams and the `study_session` signal exist: see [Level exams](../atma/exams/README.md).
Daily practice, item recall and mastery are implemented in [Dokim mastery](DOKIM-MASTERY.md).

Runtime mastery, evidence adapters, placement and agent-asked fallback live in
[Dokim mastery](DOKIM-MASTERY.md) (OMNI-176 / OMNI-204 / OMNI-41 / OMNI-326).
This page remains the product contract; sections below preserve the pre-OMNI-176/204
design baseline and acceptance rules against which `atma/curricula/japanese.yaml`,
`atma/api/utils/mastery.py`, and migrations `032`–`033` are verified.

## What exists and what is missing

Atma already separates Dharma history, Soul Tree classification, and Dokim proof.
The new three-tier agent hierarchy puts this design in the Atma domain; tree curation
belongs to Soul Tree and classification changes to Odin.

- The activity catalog maps "Practice Hiragana Alphabet" to
  `mental/languages/japanese/hiragana`. Japanese already has nine children:
  grammar, hiragana, kanji, katakana, listening, reading, speaking, vocabulary, writing.
- Plugin sync normalizes provider observations into `public.plugin_records`.
  `dokim_signals.fetch_signals` exposes them to deterministic declarative rules.
  Rules resolve from a task override or its most-specific configured subtree rule.
- `dokim_runner.run_dokim_checks` can corroborate a check-in or proactively call
  `complete_task_record(..., source="verifier")`. Routines use local-day windows
  within the current period and enforce the schedule quota. Corroboration changes
  trust without awarding the completion's points again.
- `evidence`, `completion_evidence`, `dokim_assessments`, and rule versions
  provide provenance. They do not yet implement item recall, a curriculum, or mastery.
  Legacy `verifications` and `task_skill_requirements` are not a working progression engine.

This explains the WHOOP mechanism in source, not the configuration or success of any
particular live gym routine. Its schedule, provider health, and completion history
must be checked separately through the authorized production interface.

A correct classification is not proof of learning. OMNI-188 already tracks Japanese
multi-skill routing problems; the first quiz must use its explicit curriculum binding,
not infer an assessment's skill from a free-text task title.

## Product contract

The learner keeps one routine, such as "Practice hiragana", with their chosen schedule.
Opening it offers a short exercise with a visible stopping point. Finishing a qualifying
session produces evidence and completes the appropriate Dharma occurrence automatically.
Returning to Dharma to press Complete is unnecessary.

Show three independent facts: practice against the schedule, the evidence supporting
it, and demonstrated recall of a named item set. A failed recall answer still represents
practice. Time spent, a completed lesson, or a self-report never establishes mastery.

Borrow short exercises, corrective feedback, varied recall, and spaced review from
language-learning applications. Duolingo describes interleaving new material and review
in its [learning path](https://blog.duolingo.com/new-duolingo-home-screen-design/).
Use original or appropriately licensed content. No streak loss, lives, leaderboards,
mandatory notifications, or endless task generation. Everything in the first slice
works on the learner's own installation without a paid model or provider account.

## Curriculum identity and schema

Add a versioned curriculum package separate from Soul Tree YAML. These are proposed
fields, not accepted keys in today's task verification or tree schemas.

| Record | Required fields and meaning |
|---|---|
| Curriculum | `curriculum_id`, immutable `version` and content hash, locale, objective definitions, prerequisite DAG, rank policy, licensed content references |
| Objective | Stable `objective_id`, `progress_mode: accumulating\|mastery`, finite item-set version, required modalities, mastery policy version, optional Soul Tree binding |
| Binding | Curriculum/objective version to tree-pack identity, pack revision and node ID; a display/classification mapping, not the owner of task history |
| Prerequisite | Source objective and required content version, destination objective, minimum score, required coverage/modalities, freshness rule, `recommended\|required_for_milestone` |
| Attempt | Owner, installation-issued session/attempt IDs, item and prompt variant, objective/content version, modality, submitted answer, first-response grade, hint state, UTC timestamps |
| Mastery assessment | Owner, objective/version, source attempt/evidence IDs, policy version, score/coverage snapshot, verdict, reason, superseded assessment if correcting |
| Learner projection | Owner and objective/version, learned score, demonstrated score, freshness, due items, latest assessment IDs; rebuildable from the append-only ledger |

Constraints: unique IDs within a package, a finite nonempty item set for mastery,
scores bounded by the declared ceiling, valid bindings, and an acyclic prerequisite graph.
Reject missing references, incompatible modalities and empty passing policies.

Task history stays independent of all these records. Moving or removing a tree node
must not delete attempts, completions or mastery. An unresolved binding appears as
unmapped and awaits an explicit mapping; it never silently migrates evidence to another
skill. A content revision retains old assessments and requires an explicit item migration.
Adding items cannot retroactively make an old certificate cover the expanded set.

Accumulating objectives continue to describe effort. Mastery objectives have a ceiling
of 100 for their declared item set and modalities. A skill may display both accumulated
practice and bounded mastery; they are separate measurements, not mutually exclusive
Dharma task types. Physical skills can use mastery too.

## Deterministic mastery and maintenance

The following values are initial product policy, versioned and configurable. They are
not validated educational thresholds and are not claims of language proficiency.

For each required item/modality pair, keep a recall stage:
0 no qualifying success, 1 correct first response once, 2 correct again after at least 24 hours,
3 correct again after at least 7 days from the stage-2 response.
Only authenticated, unassisted, first responses from distinct eligible sessions advance
a stage. Only the first graded response for an item/modality in a session enters this
reducer; later repetitions are practice and cannot advance or reset it. Both delays use UTC elapsed
time; routine day boundaries use the routine's timezone.

An incorrect eligible response resets that pair to stage 1 if previously learned,
otherwise stage 0. A reset to stage 1 anchors its next 24-hour delay at the failure's
event time; a successful stage-2 response anchors the subsequent 7-day delay. A hint-assisted answer does not advance or establish a failure.
Corrections within the same prompt are teaching, not additional graded attempts.
Missing observations and abandoned sessions do not count as incorrect responses.

For N required pairs, `demonstrated_score = 100 * count(stage == 3) / N`.
The score never exceeds 100. `coverage = observed eligible pairs / N` is separate:
five perfect vowels do not imply mastery of all hiragana.
`learned_score` records the maximum previously demonstrated score under this same
policy/content version; corrections or invalid evidence trigger a replay that may lower it.
Never preserve an invalidated high-water mark.

Default rank per objective: unassessed when no eligible attempts exist; developing below
80; established from 80 to below 100; mastered at 100 with complete modality coverage.
Ranks name the tested objective, e.g. "basic hiragana visual recognition", never all of
Japanese. Recall by typing a reading does not prove handwriting, pronunciation or listening.

A stage-3 pair becomes due after 14 days without a qualifying recall. Passing due review
keeps stage 3 and resets its due date. No observation means freshness is stale, not
"forgotten": keep the historical score and label current mastery unconfirmed.
An observed mistake can reduce demonstrated score and offer targeted maintenance.
The UI shows the last assessment date. No negative points or deletion of earned history.

For a curriculum rank, use a versioned list of required objectives and normalized weights.
Unknown objectives contribute zero to the numeric coverage calculation and remain visibly
unassessed. The rank cannot be mastered unless every required objective is mastered and
fresh. A repeated easy objective cannot offset an untested required one. Never sum a
parent's mastery and its children or calculate rank from the number of tree descendants.
Only compute a Japanese-wide rank when its declared rubric covers all claimed skills;
the initial product exposes objective ranks and curriculum coverage instead.

## Japanese reference progression

All full node IDs below already exist. Objective IDs in the first column are proposed
curriculum records, not new deeper Soul Tree nodes. The graph is a suggested beginner
route; it does not prevent a learner from practicing another skill or taking placement tests.

| Proposed objective | Existing Soul Tree node | Default recommendation / milestone gate |
|---|---|---|
| `ja.hiragana.basic` | `mental/languages/japanese/hiragana` | Entry point; short groups of basic characters, then cumulative recall |
| `ja.hiragana.combinations` | `mental/languages/japanese/hiragana` | Basic hiragana score >=80; introduce voiced and combined forms |
| `ja.katakana.basic` | `mental/languages/japanese/katakana` | Basic hiragana score >=80 |
| `ja.vocabulary.beginner-1` | `mental/languages/japanese/vocabulary` | Basic hiragana score >=80; a finite, published word set |
| `ja.grammar.basic-1` | `mental/languages/japanese/grammar` | Beginner vocabulary score >=80 |
| `ja.kanji.first-100` | `mental/languages/japanese/kanji` | Beginner vocabulary score >=80; pack-defined characters, not an official exam list |
| `ja.listening.beginner-1` | `mental/languages/japanese/listening` | Available from the start; familiar-vocabulary prompts |
| `ja.reading.beginner-1` | `mental/languages/japanese/reading` | Basic grammar and beginner vocabulary score >=80 |
| `ja.speaking.introductions` | `mental/languages/japanese/speaking` | Optional parallel practice; needs a separate production rubric |
| `ja.writing.sentences` | `mental/languages/japanese/writing` | Basic grammar score >=80; separate composition rubric |
| `ja.milestone.n5-practice` | `mental/languages/japanese` | Fresh >=80 on basic hiragana, combinations, katakana, vocabulary, grammar, first-100 kanji, listening and reading; then a separate unseen assessment |

Recommendation thresholds require complete first-response coverage of the named item set;
a partial perfect sample cannot unlock a recommendation. Once recommended, material remains
available even when review is due. Milestone gates require fresh qualifying assessments at
attempt creation and are rechecked at grading. A placement assessment may satisfy prerequisites
without generating fictional historical practice completions.

"N5 practice" is an internal readiness milestone, not JLPT certification or a guarantee of
passing. The [official JLPT level description](https://www.jlpt.jp/e/about/levelsummary.html)
describes N5 reading and listening competence. Each milestone needs separately reviewed
content and a versioned coverage rubric; do not ship a passing label from the illustrative
objective list alone. Speaking and writing have their own outcomes.

## First deliverable: hiragana practice and recall

Start with the small proposed objective `ja.hiragana.vowels`, bound to the existing hiragana
node. It does not satisfy `ja.hiragana.basic` prerequisites: those require the complete
basic-character item set at the content version pinned by the curriculum. Add further
objectives or reviewed content versions with their own explicit coverage.
Present a kana prompt, accept a reading, give immediate corrective feedback, and mix in due
items before introducing new ones. Romanization aliases and Unicode normalization belong to
the content/grading specification. Do not rely on a Japanese IME conversion to prove writing.

The installation creates the prompt and hides its answer key until submission. The backend
grades the first submitted response against a versioned answer set. Record hints, skipped items,
and prompt modality. Do not accept a client-provided `correct=true`, score, owner identity,
or assertion of trusted provider identity. Scoped authentication binds the session to its owner.
Offline delivery can be retried when the installation is reachable; it is not a reason to
accept an unverifiable client score. A fully local installation is the offline baseline.

A default practice session qualifies after 10 submitted responses spanning at least five
distinct items from its named objective. Accuracy does not gate participation credit.
If the item set is smaller, the policy must explicitly declare a smaller distinct-item threshold;
it must not silently relax at runtime. Extra practice is allowed after the routine quota.
Elapsed time is diagnostic, not proof of recall and not a minimum-speed accessibility barrier.

Example: five new vowel items can earn today's practice completion. They remain at stage 1
until eligible delayed responses arrive. Repeating them immediately earns no mastery advance.
A retry of the session submission earns no second completion. A later failing recall
schedules review without taking away the fact that the learner practiced.

## Evidence and credit transaction

Introduce a local quiz adapter and `study_session` signal through the existing provider
registry, not a second provider catalog. Its proposed normalized payload includes:
`session_id`, `curriculum_id/version`, objective/item-set version, start/end UTC timestamps,
distinct attempted items, submitted-response count, server-computed first-response results,
modality and hint counts, assessment policy citation, and a canonical content hash.

External adapters can report participation. They may establish mastery only when their item
identities, response modality, provenance and grading semantics meet the same declared policy.
Spotify listening duration can support an immersion routine, never comprehension or kana mastery.
WaniKani, Anki or other providers are optional later adapters, not dependencies of the first slice.

1. Authenticate ingestion and resolve owner/provider server-side. Validate the payload against
   the installed content version. Never load credentials from curriculum data.
2. Deduplicate by owner/provider/external ID. A changed payload with the same ID is a conflict
   requiring an explicit correction, not an overwrite. Cross-provider mirrors need a declared
   canonical session identity; time proximity alone must not merge distinct study sessions.
3. Evaluate the immutable task/subtree rule version for participation. A new qualifier calls
   the existing completion writer; an existing self-report is corroborated with unchanged points.
   Link immutable evidence and append the deciding Dokim assessment.
4. Grade item attempts with the referenced mastery policy and append mastery assessments.
   Record the source evidence IDs and the participation assessment/completion link when one exists.
   Multiple objectives in one session have separate item attribution, not copied aggregate scores.
5. Commit evidence claims, completion links and mastery updates atomically, with uniqueness
   constraints for session claims and a lock on the owner/objective projection across all
   sessions. Retries return the committed receipt.

The current evidence claim guard is per task, not a global language-session budget. Add a
curriculum participation claim so two overlapping routines cannot both award the same session
by default. The learner selects a primary routine binding; ambiguous sessions wait for a binding.
A session may update multiple demonstrated skills without creating several participation awards.
This requires implementation in OMNI-176/204; declarative scalar predicates alone do not enforce it.

A qualifying session completed at time T is attributed to T's routine timezone/day, not sync time.
Split cross-midnight sessions by policy or assign the entire session to its finish day; v1 uses the
finish day. Late ingestion must respect the historical schedule and rule versions effective at T.
The existing proactive sweep examines the current period; old events therefore need an explicit
event-driven reconciliation path, not an assumption that another sweep will backfill them.
Use event time recorded by the grading backend, not a client-supplied clock. External
event timestamps require a validated adapter and its versioned clock-tolerance policy;
uncertain or future timestamps stay pending and cannot unlock mastery. The canonical
reducer order is (event time, provider ID, external session ID, attempt ID), all immutable.
Arrival order is never a grading input. Late arrivals, corrections and revocations replay
the affected objective from its valid event stream, including stage/due-time anchors,
inside the same projection lock/transaction. Re-evaluate dependent recommendation and
milestone eligibility after replay; preserve previously issued results with a superseding
invalidated/unconfirmed verdict when their qualifying proof no longer holds.
No backdated attendance before routine enrollment by default. Old attempts may inform placement
if explicitly imported, with provenance.

Past the daily/period quota, preserve attempts and mastery evidence without forcing a completion.
The existing `dokim_assessments` ledger is completion-bound; use a new append-only mastery ledger
for this case, with an optional completion link. Do not overload or rewrite old assessment rows.
A failed or revoked proof appends a correction and rebuilds affected projections. Preserve stored
participation points/history; effective verified views follow the deciding verdict. Revoking
mastery or correcting content cannot run the completion award path again.

## Micro-goal cycling

One routine owns a finite session queue, not one new Dharma task per character or answer.
For each session, select due failed items, then other due items, then at most five new items.
Stable item IDs break ties; a saved session seed varies prompt order reproducibly. Stop at ten
responses by default; the learner may extend the session or stop earlier without a penalty.
A shortened session retains its attempts even if it does not qualify for routine completion.

Once the declared item set is mastered, switch the recommendation to due maintenance or the
next unlocked objective. Never keep issuing easy mastery awards for already-mastered items.
No new items appear when the learner has opted for review only. Recommendations and any
routine replacement require an explicit learner action; the original task/history stays intact.
Missed days do not accumulate a punitive backlog. Limit the next session to its chosen budget.

## Implementation seams and acceptance scenarios

| Work | Owner / boundary |
|---|---|
| Curriculum validation, mastery reducer, immutable assessments and projections, scoped session ingestion | OMNI-176, Atma; append-only migrations with empty/existing database tests |
| Local quiz adapter and optional external evidence mappings | OMNI-204, Atma; local adapter can be built independently of Spotify availability |
| Raga/Spotify telemetry | Existing OMNI-200 and platform work; retain OMNI-204's existing dependency graph |
| Node rubric changes or new skill nodes discovered during content authoring | Separate Soul Tree card with independent audit; no YAML expansion required for this first slice |
| Ambiguous free-text Japanese routing | Existing OMNI-188, Odin; do not solve it by changing the quiz's trusted binding |
| Routine/session UI and transparent progress views | Atma follow-up scoped to the first working local quiz flow |

Before enabling live auto-completion, test duplicate and concurrent ingestion, two owners with the
same external ID, mismatched/replayed content hashes, overlapping routine claims, and a forged
client score. Test first-run/empty state, an existing self-report, quota exhaustion with continued
mastery updates, daylight-saving transitions, midnight boundaries, late delivery across periods,
rule/schedule edits, enrollment boundaries, and missing provider data.

For mastery, test partial coverage, early repetition, hints, delayed promotion, observed forgetting,
stale-but-not-failed state, a content revision, revocation/replay, a cycle in prerequisites, placement
without attendance, and a tree swap with an unresolved binding. Test that replay leaves exactly one
participation award and the same mastery projection. Test the first flow end to end without network
access, a model, or a provider account. These are required implementation tests, not tests added here.

Open decisions before implementation: content author/reviewer and licensing; exact first item set;
accepted romanization variants; accessibility variants and modality equivalences; a rubric for
handwriting/speech; external-provider trust levels; and empirically calibrated review intervals.
Keep defaults explicit in a versioned local curriculum so another language can reuse the engine
without copying Japanese-specific branches into Dharma or Dokim code.

## Executable review samples

See [Japanese Dokim review](DOKIM-JAPANESE-REVIEW.md) for synthetic sample tasks,
actual disposable-database completions, a test-only retention model, and observed
production gaps. The examples do not enable a live learning verifier.
