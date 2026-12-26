# Raga and the Music subtree

How listening telemetry may later meet Atma's Music nodes. This page is the binding contract.
It does not change the Soul Tree, Odin, or Atma.

## Three rules

1. **Music nodes have no domain contract.** A node such as `mental/music` describes a skill a
   person intends to practice. It does not name Spotify, Raga tables, play counts, or scene ids.
   Raga never writes node ids into `raga.*`. Atma never reads `raga.*`.
2. **Casual listening is excluded.** The Music root already abstains on background listening and
   concert attendance. A completed Spotify play is not practice. Rhythm jobs describe when and
   how someone listened; they do not award Music credit.
3. **Odin stays domain-blind.** Classifiers see task titles and Soul Tree rubrics. They do not
   import Raga, open `RAGA_DATABASE_URL`, or treat a play as a classified activity.

## What each side owns

| Side | Owns | Never does |
|---|---|---|
| Raga | Plays, sessions, library, rhythm ledgers, Visualize | Tag a Dharma task, call Odin, write Atma |
| Soul Tree | Music skill nodes, rubrics, examples | Name a provider or a Raga job |
| Odin | Route a task title onto a node or abstain | Read listening history |
| Atma / Dokim | Decide whether evidence counts, through governed interfaces | Treat every play as a check-in |

## Binding, when it exists

Raga may emit **opt-in hook candidates** (`raga.hook_candidates`) after a rhythm run. Default is
off (`RAGA_SOUL_TREE_HOOKS` unset). A candidate is a local JSON payload: kind, optional
`node_hint`, and evidence drawn from Raga's own tables.

Atma accepts governed evidence (`POST /api/mastery/evidence` / `atma mastery ingest`, OMNI-204)
and decides what counts:

- language-tagged long-form listening (`provider="raga"`, `lang:ja`) records participation on
  `mental/languages/japanese/listening` and never grants mastery;
- a Music skill check-in still needs the person's task and Dokim proof;
- casual listening produces no candidate.

Nothing polls `raga.hook_candidates` automatically; candidates stay inert in Raga unless
forwarded through that governed Atma endpoint. Enabling hooks does not classify, complete, or
score anything on its own.

## What does not bind

- Visualize scenes (local desktop art) never read Spotify or the Soul Tree.
- Core's Spotify handoff (`bin/raga ingest`) never runs a rhythm job or a scene.
- Changing a Music rubric is a `--domain soul-tree` card. Changing a classifier is `--domain odin`.
