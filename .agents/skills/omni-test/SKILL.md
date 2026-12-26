---
name: omni-test
description: Which Omni OS test suites exist, what each needs (local Postgres, models, interpreters), and how to run them in a card worktree on the production forgery, in an installed checkout, or the way CI does. Use before committing, before review, and when a test fails.
---

# Testing Omni OS

Every suite runs offline, without secrets. Suites that need a database create a brand-new one on a
**local** server you name, and drop it afterwards. The fixtures refuse any non-local host, so a
test can never reach production.

## The quick way, in an installed checkout

```bash
./install.sh test        # Atma API, core, classify, lib, root tests and both SDLC suites
```

This uses the checkout's own private cluster (`.omni-local/`) and venvs. It needs a prior
`./install.sh`.

## Suite by suite

From the repository root. `PY` is core's interpreter: `core/.venv/bin/python`, created with
`uv venv --python 3.12 core/.venv && uv pip install --python core/.venv/bin/python -e "core[dev]" -e lib numpy scikit-learn`.

| Suite | Command | Needs |
|---|---|---|
| core (registry, runner, ledger, launchd, **board**) | `(cd core && OMNI_TEST_SERVER_URL=... .venv/bin/python -m pytest -q)` | Postgres for the board tests (skip without it) |
| Atma API | `(cd atma/api && ATMA_TEST_SERVER_URL=... .venv/bin/python -m pytest -q)` | its own venv (`-r requirements-dev.txt -e ../../lib`); Postgres; `ATMA_TEST_NLP_DIR` for the NLP tests (skip without); add `-n auto --dist loadfile` to run on every core, as CI does |
| classify, lib, root tests | `PYTHONPATH=.:lib/src $PY -m pytest -q classify/tests lib/tests tests` | nothing |
| Raga domain | `PYTHONPATH=. OMNI_TEST_SERVER_URL=... $PY -m pytest -q raga/tests` | Postgres (skips without it) |
| Web app | `(cd web && npm run check && npm run typecheck && npm test && npm run build)` (+ `npm run e2e` with local Postgres) | Node 22+, Playwright for `e2e` |
| Raga desktop & engine | `(cd raga/desktop && npm test && npm run build) && (cd raga/desktop/src-tauri && cargo test) && (cd raga/engine && cargo test --locked)` | Node 22+, Rust toolchain |
| SDLC tools | `OMNI_PYTHON=$PY bash omni-sdlc/tests/test_omni_branch.sh && OMNI_PYTHON=$PY bash omni-sdlc/tests/test_omni_merge_lane.sh` | git |
| Public hygiene & layout | `python3 scripts/hygiene.py && python3 scripts/version_sync.py --check && $PY scripts/check_test_layout.py` | nothing (`$PY` for 3.10+ type syntax) |
| Commit trailers | `python3 scripts/check_trailers.py origin/main..HEAD` | the branch's history |

**Server URLs.** On the production forgery, a local test cluster that is never production:

```bash
export ATMA_TEST_SERVER_URL="postgresql:///postgres?host=$HOME/pgdata&port=5434"
export OMNI_TEST_SERVER_URL="$ATMA_TEST_SERVER_URL"
```

In an installed checkout, `dbname=postgres` with `PGHOST=$PWD/.omni-local/socket`. In CI, the
Postgres service at `postgresql://postgres@localhost:5432/postgres`, with the password in
`PGPASSWORD`.

Run with a clean environment so nothing from the shell leaks in, for example
`env -i HOME=$HOME PATH=/usr/bin:/bin ATMA_TEST_SERVER_URL=... .venv/bin/python -m pytest -q`.

## What CI runs

`.github/workflows/ci.yml` runs every suite above on Ubuntu with Postgres 16, on every pull request
and every push to `main`. Third-party actions are pinned to commit SHAs. `uv` caches wheels from
the requirements and lockfiles; npm caches `web/package-lock.json`. `scripts/check_test_layout.py`
fails the hygiene job when a new test file is not in one of those suites.

`.github/workflows/soul-tree-ci.yml` runs on the same events. It does not need Postgres:
`atma soul-tree validate`, `audit --strict`, `drift --against latest`, `expand-check --against latest`,
and a pytest slice of the Soul Tree CLI tests. That slice also runs inside the Atma API suite.

Tests that need the local NLP encoder still skip unless `ATMA_TEST_NLP_DIR` points at the
checksummed model files. That is a model download, not a service container. The classify test that
calls a hosted model skips unless `TYPESAFE_API_KEY` is set. `atma/mcp/test_mcp_client.py` is a
manual smoke script and is exempt from the layout check.

### Real-benchmark quality gate: expansion vs. retrain

- **During Soul Tree expansion (pre-retrain):** `test_live_backend_real_benchmark_coverage`
  (`atma/api/tests/test_classifier_gates.py`) enforces a **regression gate on trained nodes
  only**. It partitions `benchmark_real.json` against the latest trained snapshot in
  `atma/soul_tree/snapshots/` (or the snapshot matching `ATMA_TEST_NLP_DIR/manifest.json` when
  present) and enforces the `<= 7%` wrong-answer rate and coverage thresholds only on expected
  abstain cases plus cases whose expected nodes existed in that trained snapshot. Cases for newly
  expanded (untrained) nodes are evaluated and reported separately (count, coverage, exact
  accuracy, wrong-answer rate) without failing the expansion gate.
- **During Tier 2 retrain promotion (`soul-tree-retrain`):** the **absolute full-benchmark holdout
  gate** applies across every node in `benchmark_real.json` (including newly trained nodes) before
  promoting the retrained artifacts and recording a new `--mark-trained` snapshot.
- **When expansion mode ends (`OMNI-226`):** `evaluate_trained_split` reports
  `untrained_nodes=X/Y (Z%)` alongside `untrained.wrong_answer_rate`. Expansion mode ends and a
  Tier 2 retrain + absolute holdout gate is required once the expansion wave completes (e.g. before
  cutting a release / UAT sign-off), or if `max_untrained_node_ratio` /
  `max_untrained_wrong_answer_rate` guardrails are exceeded.

The host installers (`install.sh`, `install.ps1`, `scripts/local.py`, `scripts/host_service.py`,
`scripts/autostart.py`, `scripts/bundles.py`) and macOS SwiftUI apps (`mac/`) aren't covered end-to-end
by Ubuntu CI beyond unit tests in `tests/`: changes to them need `./install.sh` (or `.\install.ps1`) plus a manual
check in a throwaway install on the forgery (never the production checkout or the owner's
personal test instance), recorded on the card.

## When a test fails

- Reproduce it alone: `pytest -q path/to/test_file.py::test_name -x`.
- A failure you didn't cause (it also fails on `main`): don't fix it in your branch. Add a card
  with the failing command and its output, and say so on your own card.
- Never skip, delete or loosen a test to get green. If a test is wrong, say why in the commit that
  changes it.
