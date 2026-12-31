# Dokim mastery

Mastery is demonstrated recall. Practice, time spent, immersion and a self-report stay participation.

## Progress modes

Read from Soul Tree `governance.progress_mode` (nodes without governance accumulate):

| Mode | Practice count | Bounded 0–100 score |
|---|---|---|
| `accumulating` | yes | no |
| `mastery` | no | yes, assessment required |
| `dual` | yes | yes, assessment required |

Japanese nodes are `dual` with `mastery_requires_assessment: true`.

## Engine

- Attempts are append-only. Replay order is `(event_at, provider_id, session_id, attempt_id)`.
- Stages: 0 → 1 on a correct first response; 2 after 24h; 3 after 7 more days. Hints do not advance or fail. An incorrect eligible response resets the pair.
- `demonstrated_score = 100 * stage-3 pairs / required pairs`. Coverage is separate and counts every pair with an eligible response, right or wrong.
- `learned_score` is the highest `demonstrated_score` reached during the replay. A later failed recall does not lower it; replaying without revoked evidence does.
- A node shared by several objectives shows one that meets the unlock gate if any does, else the highest `demonstrated_score` (ties: coverage, then curriculum order), with the highest `learned_score` among them. Starting the next objective does not lower it.
- After 14 days without a qualifying recall, freshness is `stale` and `current_score` decays. History is kept.
- Assessment history gets a row only when a node's result changes. Reading mastery, or a stale score decaying, adds none.
- Prerequisites use governance edges and an 80 / full-coverage unlock. Milestone gates also require freshness.
- Subtree rank uses the curriculum's required objectives. Parent and child scores are never summed. A subtree no curriculum covers is `unassessed`, with no milestone.

Curriculum: `atma/curricula/japanese.yaml`. Migrations `032_mastery.sql` and `033_mastery_objectives.sql`.

## Credit and grading

- One `study_session` awards participation to at most one task (`curriculum_session_claims`).
- Declarative rules read server-graded metrics. A client-supplied score is ignored unless the provider is a trusted grader (`atma_exams`, `atma_quiz`) or the record carries graded responses.

## Evidence (OMNI-204)

| Source | Node | Mastery |
|---|---|---|
| Spotify / Raga `listening_event` tagged Japanese | listening | never |
| WaniKani / AnkiConnect / Bunpro with item responses | kanji / vocabulary / grammar | only with answer keys |
| Timed local quiz (`atma_quiz`) | curriculum objective | yes, server-graded |

Same `(owner, provider, external_id)` is book-credit-once. A changed payload is a conflict.

## Placement (OMNI-41)

`POST /api/mastery/placement/opt-out` skips placement. A finished placement exam maps questions to skill nodes and writes mastery without inventing practice completions.

## Agent-asked quizzes (OMNI-326)

Used only when the node has no fixed exam pack. Japanese nodes always use `atma/exams/japanese.yaml`. Results use marking tier `agent_asked`, need `authorized: true`, and can be promoted after review.

## Surfaces

- REST/MCP: `/api/mastery`, `/api/mastery/node`, `/api/mastery/evidence`, `/api/mastery/placement`, and `/api/mastery/agent-quizzes/promotions/{id}` (read/ingest/promote have MCP tools; interactive quiz-taking and placement-mutation endpoints under `/api/mastery/quizzes*`, `/api/mastery/placement/opt-out|allocate`, and `/api/mastery/agent-quizzes*` are owner-only `confirm` REST routes)
- CLI: `atma mastery show|placement|ingest`
