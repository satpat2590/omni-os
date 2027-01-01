"""Sprint 6: Dharma tells tasks, routines and errands apart.

task     growth, one-off: linked to the Soul Tree, earns points
routine  growth on a schedule: linked to the Soul Tree, fixed points per check-in
errand   upkeep with no growth: tracked and completable, never linked to the tree, no points

Growth vs errand is decided by Odin at capture (or by the owner); one-off vs routine by the
schedule, explicit or read from the title ("3x a week"). The unit tests run offline on the
hashing encoder. The ONNX test at the end gates the live classifier on benchmark_dharma.json.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sys
from pathlib import Path

import pytest

from utils import cadence, governance, router
from utils.classifiers import errand as errand_mod
from utils.classifiers.eval import REAL_BENCHMARK_PATH, load_benchmark
from utils.classifiers.eval_dharma import DHARMA_BENCHMARK_PATH, evaluate, load_cases, predicted_kind
from utils.classifiers.memory import HashingTextEncoder
from utils.data import TaskCreate

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def offline_router(monkeypatch):
    """The offline local backend with the hashing errand encoder, as CI runs it."""
    for key in ("ATMA_CLASSIFIER", "ATMA_CLASSIFIER_BACKEND", "ATMA_CLASSIFIER_CALIBRATION",
                "ATMA_AUTOTAG_MIN_CONFIDENCE", "ATMA_SOUL_TREE_PATH", "ATMA_ERRANDS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", "")
    monkeypatch.setenv("ATMA_TIMEZONE", "UTC")
    router.reset()
    yield
    router.reset()


# ---------------------------------------------------------------------------
# Cadence: one-off vs routine
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,kind,count", [
    ("Go to the gym 3 times a week", "weekly", 3),
    ("piano 4x a week", "weekly", 4),
    ("yoga twice a week", "weekly", 2),
    ("practice 5 days a week", "weekly", 5),
    ("lift on mondays and thursdays", "weekly", 2),
    ("swim every Tuesday", "weekly", 1),
    ("stretch on weekdays", "weekly", 5),
    ("water plants weekly", "weekly", 1),
    ("Go to the gym every day", "interval", 1),
    ("read 20 pages every morning", "interval", 1),
    ("meditate daily", "interval", 1),
    ("floss nightly before bed", "interval", 1),
    ("run every other day", "interval", 2),
    ("every 3 days call dad", "interval", 3),
])
def test_schedule_words_make_a_routine(text, kind, count):
    found = cadence.infer(text, timezone="UTC")
    assert found is not None, text
    assert (found.routine.kind, found.routine.count) == (kind, count)
    assert found.phrase.casefold() in text.casefold()


@pytest.mark.parametrize("text", [
    "call grandma on Sunday",            # a due day, not a repeat
    "set up the nightly job as a launch agent",  # adjective
    "daily gratitude and reflection",
    "weekly review of finances",
    "review the daily standup notes",
    "bench 5x5",                         # sets and reps
    "bench 3x8 at 135",
    "journal for 10 minutes",
    "pay rent monthly",                  # no structured routine can hold it: left one-off
    "go to the gym 8 times a week",      # over the weekly limit
])
def test_words_that_are_not_a_schedule(text):
    assert cadence.infer(text, timezone="UTC") is None


def test_strip_keeps_the_activity():
    found = cadence.infer("Go to the gym 3 times a week")
    assert cadence.strip("Go to the gym 3 times a week", found.phrase) == "Go to the gym"
    assert cadence.strip("daily", "daily") == "daily"  # never strip a title to nothing


# ---------------------------------------------------------------------------
# Errand detector pieces
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("title,parts", [
    ("Go out to get groceries and then cook dinner", ["Go out to get groceries", "cook dinner"]),
    ("Pick up the dry cleaning, then call grandma", ["Pick up the dry cleaning", "call grandma"]),
    ("Read and summarize a paper", []),           # one-word clause: one activity
    ("Practice rock and roll guitar", []),
    ("Go to the gym", []),
])
def test_compound_titles_split_into_activities(title, parts):
    assert errand_mod.clauses(title) == parts


@pytest.mark.parametrize("title,expected", [
    ("sort it out", True), ("prepare for tomorrow", True), ("handle that", True),
    ("wash the dishes", False), ("pick up the package", False),
])
def test_underspecified_titles_wait_for_context(title, expected):
    assert errand_mod.is_underspecified(title) is expected


def test_errand_prototypes_load_and_stay_out_of_benchmarks():
    bank = errand_mod.load_prototypes()
    assert len(bank) >= 60
    norm = lambda t: " ".join(re.findall(r"\w+", t.casefold()))  # noqa: E731
    bank_n = [norm(b) for b in bank]
    titles = [c["title"] for c in load_cases()] + [c["title"] for c in load_benchmark(REAL_BENCHMARK_PATH)]
    leaks = [(t, b) for t in titles for b in bank_n
             if difflib.SequenceMatcher(None, norm(t), b).ratio() > 0.8]
    assert not leaks, f"benchmark titles near-duplicate errands.yaml: {leaks[:5]}"


def test_detector_contrast_and_gates():
    det = errand_mod.ErrandDetector(HashingTextEncoder(), prototypes=["Wash the dishes", "Take out the trash",
                                                                      "Pick up the dry cleaning"],
                                    growth=["Barbell back squat", "Study calculus derivatives", "Practice guitar"])
    chore = det.score("wash the dishes")
    growth = det.score("study calculus derivatives")
    assert chore.margin > 0 > growth.margin
    assert det.is_errand(chore, abstain_reason="low_confidence", confident=False)
    assert not det.is_errand(growth, abstain_reason="low_confidence", confident=False)
    # "I haven't said what I mean yet" never becomes an errand, however chore-like.
    for reason in ("question", "negated_intent", "vague_task", "no_content_tokens"):
        assert not det.is_errand(chore, abstain_reason=reason, confident=False)
    # Owner corrections extend the bank at runtime.
    before = det.score("defrost the freezer").errand_similarity
    det.add_prototypes(["Defrost the freezer"])
    assert det.score("defrost the freezer").errand_similarity > before


# ---------------------------------------------------------------------------
# Routing and preview (offline, no database)
# ---------------------------------------------------------------------------

def test_router_files_a_chore_as_an_errand(offline_router):
    result = router.route("Wash the dishes")
    assert result.is_errand and result.kind == "errand"
    assert result.paths == [] and not result.confident
    snap = result.snapshot()
    assert snap["kind"] == "errand" and snap["errand"]["margin"] > 0


def test_owner_hint_or_growth_kind_or_kill_switch_keeps_growth(offline_router, monkeypatch):
    assert not router.route("Wash the dishes", hint="physical").is_errand
    assert not router.route("Wash the dishes", errands=False).is_errand
    monkeypatch.setenv("ATMA_ERRANDS", "0")
    assert not router.route("Wash the dishes").is_errand


@pytest.mark.parametrize("title", ["Pay rent?", "don't do the laundry today", "sort it out"])
def test_questions_negations_and_vague_titles_are_never_errands(offline_router, title):
    result = router.route(title)
    assert result is not None and not result.is_errand


def test_a_compound_title_with_growth_is_not_an_errand(offline_router):
    assert not router.route("Pick up the dry cleaning, then call grandma").is_errand


def test_preview_reports_kind_and_schedule(offline_router):
    chore = governance.preview("Take out the trash", resolve_tags=False)
    assert chore["kind"] == "errand" and chore["auto"] is False and chore["suggestions"] == []
    gym = governance.preview("Go to the gym 3 times a week", resolve_tags=False)
    assert gym["kind"] == "routine" and gym["auto"] is True
    assert gym["schedule"]["kind"] == "weekly" and gym["schedule"]["count"] == 3
    bins = governance.preview("Take out the trash every Tuesday", resolve_tags=False)
    assert bins["kind"] == "errand" and bins["schedule"]["count"] == 1  # a recurring errand
    assert predicted_kind(bins) == "errand"


# ---------------------------------------------------------------------------
# Capture, completion, correction and the daily pass (Postgres)
# ---------------------------------------------------------------------------

def _tags(db, task_id):
    return [r["tag_id"] for r in db.query("SELECT tag_id FROM task_tags WHERE task_id=%s", (task_id,))]


def test_an_errand_is_tracked_but_earns_nothing(clean_db, offline_router):
    from utils.dharma import complete_task_record

    row = governance.create(TaskCreate(title="Wash the dishes"), 1, 1)
    assert row["category"] == "errand" and row["kind"] == "errand"
    # An everyday chore is a catalog errand: filed with no model (OMNI-115).
    assert row["classification"]["method"] == "catalog" and row["classification"]["kind"] == "errand"
    assert _tags(clean_db, row["id"]) == []
    done = complete_task_record(row["id"], None)
    assert done["points_earned"] == 0 and "no Soul Tree points" in done["message"]
    completion = clean_db.query("SELECT points, check_in FROM task_completions WHERE task_id=%s", (row["id"],))[0]
    assert completion["points"] == 0 and completion["check_in"]["kind"] == "errand"


def test_growth_still_earns_points(clean_db, offline_router):
    from utils.dharma import complete_task_record

    row = governance.create(TaskCreate(title="Practice Hiragana Alphabet", priority=4), 1, 1)
    assert row["kind"] == "task" and row["category"] == "mental" and _tags(clean_db, row["id"])
    assert complete_task_record(row["id"], None)["points_earned"] > 0


def test_schedule_words_create_a_routine(clean_db, offline_router):
    row = governance.create(TaskCreate(title="Go to the gym 3 times a week"), 1, 1)
    assert row["kind"] == "routine"
    assert row["routine"]["kind"] == "weekly" and row["routine"]["count"] == 3
    assert row["classification"]["schedule_inferred"]["phrase"] == "3 times a week"
    assert row["category"] == "physical"  # classified as "Go to the gym"


def test_explicit_kinds(clean_db, offline_router):
    errand = governance.create(TaskCreate(title="Go to the gym", kind="errand"), 1, 1)
    assert errand["kind"] == "errand" and errand["classification"]["kind_source"] == "owner"
    feedback = clean_db.query("SELECT kind, corrected_category FROM classification_feedback WHERE task_id=%s",
                              (errand["id"],))
    assert feedback == [{"kind": "manual", "corrected_category": "errand"}]

    one_off = governance.create(TaskCreate(title="Go to the gym 3 times a week", kind="task"), 1, 1)
    assert one_off["kind"] == "task" and one_off["routine"] is None
    growth = governance.create(TaskCreate(title="Wash the dishes", kind="task"), 1, 1)
    assert growth["kind"] == "task"  # the owner said growth: never filed as an errand

    with pytest.raises(ValueError, match="needs a schedule"):
        governance.create(TaskCreate(title="Go to the gym", kind="routine"), 1, 1)
    with pytest.raises(ValueError, match="no Soul Tree tag"):
        governance.create(TaskCreate(title="Go to the gym", kind="errand", tag_id=1), 1, 1)


def test_errand_routine_rejects_verification(clean_db, offline_router, monkeypatch, capsys):
    from utils.routines import Routine
    from atma import cli as atma_cli

    rule = Routine(kind="weekly", count=3, timezone="UTC")
    policy = {"accept": ["owner"]}
    with pytest.raises(ValueError, match="errand routine"):
        governance.create(
            TaskCreate(title="Collect supplies", kind="errand", routine=rule, verification=policy), 1, 1,
        )
    errand = governance.create(TaskCreate(title="Collect supplies", kind="errand", routine=rule), 1, 1)
    with pytest.raises(ValueError, match="errand routine"):
        governance.edit(errand["id"], {"verification": policy})
    growth = governance.create(
        TaskCreate(title="Practice scales", kind="routine", routine=rule, verification=policy), 1, 1,
    )
    with pytest.raises(ValueError, match="errand routine"):
        governance.edit(growth["id"], {"kind": "errand"})

    monkeypatch.setenv("ATMA_OWNER_ID", "1")
    rc = atma_cli.main([
        "task", "add", "Collect parcels", "--kind", "errand", "--schedule", "every day",
        "--verification", '{"accept":["owner"]}', "--json",
    ])
    assert rc != 0
    err = capsys.readouterr()
    assert "errand routine" in (err.out + err.err)


def test_rest_rejects_errand_routine_verification(owner_app, offline_router):
    refused = owner_app.post("/api/tasks", json={
        "title": "Collect supplies",
        "kind": "errand",
        "routine": {"kind": "weekly", "count": 2, "timezone": "UTC"},
        "verification": {"accept": ["owner"]},
    })
    assert refused.status_code == 400, refused.text
    assert "errand routine" in refused.json()["error"]


def test_refiling_between_errand_and_growth(clean_db, offline_router):
    task = governance.create(TaskCreate(title="Practice Hiragana Alphabet"), 1, 1)
    assert _tags(clean_db, task["id"])
    as_errand = governance.edit(task["id"], {"kind": "errand"})
    assert as_errand["kind"] == "errand" and as_errand["category"] == "errand"
    assert _tags(clean_db, task["id"]) == []
    fb = clean_db.query("SELECT kind, corrected_category FROM classification_feedback WHERE task_id=%s ORDER BY id",
                        (task["id"],))
    assert fb[-1] == {"kind": "correction", "corrected_category": "errand"}

    back = governance.edit(task["id"], {"kind": "task"})
    assert back["kind"] == "task" and back["category"] == "mental" and _tags(clean_db, task["id"])

    chore = governance.create(TaskCreate(title="Wash the dishes"), 1, 1)
    routine = governance.edit(chore["id"], {"kind": "routine", "routine": cadence.infer("every day").routine})
    assert routine["kind"] == "routine" and routine["category"] != "errand"
    with pytest.raises(ValueError, match="needs a schedule"):
        governance.edit(task["id"], {"kind": "routine"})


def test_the_daily_pass_files_waiting_chores_as_errands(clean_db, offline_router, monkeypatch):
    from utils import daily

    # A chore captured before errands existed: it waited as needs_context.
    monkeypatch.setenv("ATMA_ERRANDS", "0")
    router.reset()
    row = governance.create(TaskCreate(title="Take out the trash"), 1, 1)
    assert row["kind"] == "task" and row["category"] == "unclassified"
    monkeypatch.setenv("ATMA_ERRANDS", "1")
    router.reset()
    stats = daily.run()
    assert stats["errands"] == 1
    after = clean_db.query("SELECT kind, category, classification FROM tasks WHERE id=%s", (row["id"],))[0]
    assert after["kind"] == "errand" and after["classification"]["method"] == "catalog"
    # Errands are settled: the next pass leaves them alone.
    assert daily.run()["errands"] == 0


def test_api_capture_and_listing_by_kind(owner_app, offline_router):
    http = owner_app
    made = {}
    for title, kind in (("Wash the dishes", None), ("Go to the gym", "task"), ("Run 5k every other day", None)):
        body = {"title": title, **({"kind": kind} if kind else {})}
        r = http.post("/api/tasks", json=body)
        assert r.status_code == 201, r.text
        made[title] = r.json()
    assert made["Wash the dishes"]["kind"] == "errand"
    assert made["Go to the gym"]["kind"] == "task"
    assert made["Run 5k every other day"]["kind"] == "routine"
    r = http.patch(f"/api/tasks/{made['Go to the gym']['id']}", json={"kind": "errand"})
    assert r.status_code == 200 and r.json()["kind"] == "errand"
    kinds = {t["title"]: t["kind"] for t in http.get("/api/tasks").json()}
    assert kinds == {"Wash the dishes": "errand", "Go to the gym": "errand", "Run 5k every other day": "routine"}


# ---------------------------------------------------------------------------
# The benchmark and the live (ONNX) gate
# ---------------------------------------------------------------------------

def test_dharma_benchmark_is_well_formed():
    data = json.loads(Path(DHARMA_BENCHMARK_PATH).read_text())
    ids = [c["id"] for c in data["cases"]]
    assert len(ids) == len(set(ids)) >= 60
    kinds = {c["expected_kind"] for c in data["cases"]}
    assert kinds == {"task", "routine", "errand", "needs_context"}
    for case in data["cases"]:
        assert case["split"] in ("dev_cal", "holdout")
        if case["expected_kind"] == "routine":
            assert case["expected_routine"]["kind"] in ("weekly", "interval")


def test_eval_scores_a_fake_preview():
    cases = [dict(id="a", title="x", expected_kind="errand"), dict(id="b", title="y", expected_kind="task")]
    fake = {"x": dict(kind="errand", auto=False, suggestions=[]),
            "y": dict(kind="errand", auto=False, suggestions=[])}
    report = evaluate(cases, preview=lambda t, d: fake[t])
    assert report["growth_as_errand"] == 1 and report["errand_precision"] == 0.5


def _nlp_dir():
    raw = os.environ.get("ATMA_TEST_NLP_DIR", "")
    return raw if raw and (Path(raw) / "encoder.onnx").is_file() else None


@pytest.mark.skipif(_nlp_dir() is None, reason="ATMA_TEST_NLP_DIR with the ONNX encoder is not set")
def test_live_classifier_meets_the_dharma_gate(monkeypatch, tmp_path):
    for key in ("ATMA_CLASSIFIER", "ATMA_CLASSIFIER_BACKEND", "ATMA_CLASSIFIER_CALIBRATION",
                "ATMA_AUTOTAG_MIN_CONFIDENCE", "ATMA_SOUL_TREE_PATH", "ATMA_ERRANDS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", _nlp_dir())
    monkeypatch.setenv("ATMA_CLASSIFIER_INDEX_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("ATMA_TIMEZONE", "UTC")
    router.reset()
    try:
        report = evaluate(load_cases())
    finally:
        router.reset()
    assert report["growth_as_errand"] == 0, [r for r in report["rows"] if r["expected"] != "errand" and r["kind"] == "errand"]
    assert report["waiting_as_errand"] == 0
    assert report["errand_precision"] >= 0.95
    assert report["errand_recall"] >= 0.75
    assert report["schedule_accuracy"] == 1.0


class _CountingEncoder(HashingTextEncoder):
    encoded = 0

    def encode(self, texts, **kwargs):
        self.encoded += len(texts)
        return super().encode(texts, **kwargs)


def test_detector_reuses_its_bank_vectors_from_the_disk_cache(tmp_path):
    bank = dict(prototypes=["Wash the dishes", "Take out the trash"], growth=["Barbell back squat", "Practice guitar"])
    first = errand_mod.ErrandDetector(_CountingEncoder(), cache_dir=tmp_path, **bank)
    warm = _CountingEncoder()
    second = errand_mod.ErrandDetector(warm, cache_dir=tmp_path, **bank)
    assert warm.encoded == 0, "a warm cache re-encoded the bank"
    plain = errand_mod.ErrandDetector(_CountingEncoder(), **bank)  # no cache directory
    for det in (first, second):
        assert det.score("wash the dishes").snapshot() == plain.score("wash the dishes").snapshot()
    # Titles being scored and owner corrections are never written to disk.
    files = sorted(tmp_path.iterdir())
    second.score("a private title")
    second.add_prototypes(["Defrost the freezer"])
    assert sorted(tmp_path.iterdir()) == files
    # A changed bank is re-encoded, not served stale.
    changed = _CountingEncoder()
    errand_mod.ErrandDetector(changed, cache_dir=tmp_path, prototypes=["Mow the lawn"], growth=bank["growth"])
    assert changed.encoded == 1


@pytest.mark.parametrize("damaged", [b"", b"not a numpy file", b"PK\x03\x04 not a zip"])
def test_detector_replaces_a_damaged_cache_file(tmp_path, damaged):
    bank = dict(prototypes=["Wash the dishes"], growth=["Practice guitar"])
    errand_mod.ErrandDetector(_CountingEncoder(), cache_dir=tmp_path, **bank)
    files = sorted(tmp_path.iterdir())
    for path in files:
        path.write_bytes(damaged)
    encoder = _CountingEncoder()
    detector = errand_mod.ErrandDetector(encoder, cache_dir=tmp_path, **bank)
    assert encoder.encoded == 2 and detector.score("wash the dishes").margin > 0
    assert sorted(tmp_path.iterdir()) == files and all(path.stat().st_size > 100 for path in files)


def test_router_keeps_the_errand_bank_in_the_index_cache(offline_router, monkeypatch, tmp_path):
    monkeypatch.setenv("ATMA_CLASSIFIER_INDEX_CACHE_DIR", str(tmp_path))
    router.reset()
    assert router.errand_detector() is not None
    assert len(list(tmp_path.glob("errand-*.npy"))) == 2


def test_cached_vectors_prunes_stale_entries_and_keeps_active_ones(tmp_path):
    import numpy as np
    from utils.classifiers.flat_fusion import cached_vectors

    encoder = _CountingEncoder()
    normalize = lambda rows: np.asarray(rows, dtype=np.float32)
    unrelated = tmp_path / "other-0123456789abcdef01234567.npy"
    unrelated.write_bytes(b"keep")

    def seed(text, order):
        # Rapid writes can share an mtime on Linux. Give the initial files a known
        # order in the past so the real cache hit must refresh entry 3 to retain it.
        existing = set(tmp_path.glob("flat-*.npy"))
        cached_vectors("flat", [text], encoder, tmp_path, normalize, max_entries=2)
        (created,) = set(tmp_path.glob("flat-*.npy")) - existing
        stamp = 1_600_000_000 + order * 10
        os.utime(created, (stamp, stamp))
        return created

    first_file = seed("bank zero", 0)
    # Open the oldest file as a second reader before pruning unlinks it.
    with first_file.open("rb") as reader:
        for i in range(1, 5):
            seed(f"bank {i}", i)
        # Re-touch entry 3 via cache hit, then write entry 5: entry 3 and 5 must survive, not 4.
        before_hits = encoder.encoded
        cached_vectors("flat", ["bank 3"], encoder, tmp_path, normalize, max_entries=2)
        assert encoder.encoded == before_hits
        cached_vectors("flat", ["bank 5"], encoder, tmp_path, normalize, max_entries=2)
        remaining = sorted(tmp_path.glob("flat-*.npy"))
        assert len(remaining) == 2
        assert not first_file.exists()
        # The already-open file descriptor stays readable on POSIX.
        assert np.load(reader, allow_pickle=False).shape[0] == 1
    assert unrelated.exists()
    # Entry 3 is still cached; entry 4 was pruned and re-encodes cleanly.
    hits_before = encoder.encoded
    cached_vectors("flat", ["bank 3"], encoder, tmp_path, normalize, max_entries=2)
    assert encoder.encoded == hits_before
    cached_vectors("flat", ["bank 4"], encoder, tmp_path, normalize, max_entries=2)
    assert encoder.encoded == hits_before + 1
