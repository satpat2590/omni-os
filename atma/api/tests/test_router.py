"""Soul Tree routing at capture and in the daily pass, two-tag links and correction feedback (OMNI-33)."""

import pytest

from utils import governance, router
from utils.classifiers import ClassificationResult, SoulTreeView
from utils.data import TaskCreate


@pytest.fixture
def owner(owner_app, monkeypatch):
    monkeypatch.setenv("OMNI_AI_PROVIDER", "offline")
    for name in ("ATMA_CLASSIFIER", "ATMA_CLASSIFIER_BACKEND", "ATMA_AUTOTAG_MIN_CONFIDENCE",
                 "ATMA_LEGACY_AUTOTAG", "ATMA_GOVERNANCE"):
        monkeypatch.delenv(name, raising=False)
    router.reset()
    yield owner_app
    router.reset()


class _Stub:
    """A classifier that answers every task with fixed paths."""

    name = "stub"

    def __init__(self, primary, confidence=0.9, secondary=None, secondary_confidence=None):
        self.primary, self.confidence, self.extra = primary, confidence, secondary
        self.secondary_confidence = (confidence - 0.1) if secondary_confidence is None else secondary_confidence

    def classify(self, *, title, description="", hint=None, tree=None):
        category, path = self.primary
        extra = ()
        if self.extra:
            extra = (ClassificationResult(category=self.extra[0], path=list(self.extra[1]), node_id="b",
                                          confidence=self.secondary_confidence, method="stub"),)
        return ClassificationResult(category=category, path=list(path), node_id="a",
                                    confidence=self.confidence, method="stub", secondary=extra)


def _use(monkeypatch, stub):
    tree = SoulTreeView.load_default()
    monkeypatch.setattr(router, "_load", lambda: (stub, tree))


def _paths(db, task_id):
    rows = db.query("""WITH RECURSIVE up AS (
        SELECT tt.tag_id AS leaf, t.id, t.name, t.category, t.parent_tag_id, 0 AS depth
        FROM task_tags tt JOIN tags t ON t.id=tt.tag_id WHERE tt.task_id=%s
        UNION ALL SELECT up.leaf, t.id, t.name, t.category, t.parent_tag_id, up.depth+1
        FROM tags t JOIN up ON t.id=up.parent_tag_id)
        SELECT leaf, category, array_agg(name ORDER BY depth DESC) AS path FROM up GROUP BY leaf, category""",
        (task_id,))
    return sorted((r["category"], list(r["path"])) for r in rows)


def test_clocked_errand_and_declined_activity_bypass_models_at_capture(owner, clean_db, monkeypatch):
    from utils.daily import run

    def unexpected(*args):
        pytest.fail("A deterministic title reached a model")

    monkeypatch.setattr(router, "_load", unexpected)
    title = "Pick up dry cleaning before 6pm"
    assert governance.preview(title)["kind"] == "errand"
    errand = governance.create(TaskCreate(title=title), 1, 1)
    assert errand["title"] == title and errand["category"] == "errand"
    assert errand["classification"]["method"] == "catalog"
    assert _paths(clean_db, errand["id"]) == []

    for title in ("no run today", "No leg day tonight!", "NO gym this morning"):
        preview = governance.preview(title)
        assert preview["abstain_reason"] == "negated_intent" and not preview["suggestions"]
        task = governance.create(TaskCreate(title=title), 1, 1)
        assert task["classification"]["method"] == "pending"
        assert not governance.suggested_paths(task["classification"])
        assert _paths(clean_db, task["id"]) == []
    assert run(complete=unexpected)["calls"] == 0
    assert not clean_db.query("SELECT * FROM task_tags")


@pytest.mark.parametrize("title", [
    "no phone before bed", "no phone in bedroom after 10pm", "no phone today",
    "no equipment workout today", "no-equipment workout today", "quit smoking today",
])
def test_restrictions_and_modifiers_still_reach_the_classifier(monkeypatch, title):
    _use(monkeypatch, _Stub(("mental", ["Mindfulness and Focus"])))
    assert router.route(title, errands=False).classifier == "stub"


def test_capture_routes_a_task_the_catalog_does_not_know(owner, clean_db):
    task = owner.post("/api/tasks", json={"title": "Outline an opinion piece on urban transit design"}).json()
    assert task["classification"]["method"] == "flat_fusion:example"
    assert task["category"] == "mental"
    assert _paths(clean_db, task["id"]) == [("mental", ["Writing", "Essays and Articles"])]
    # Tags from the governed Soul Tree are not "auto created".
    assert clean_db.query("select bool_or(auto_created) as any from tags")[0]["any"] is False


def test_weak_route_is_a_suggestion_and_the_task_stays_pending(owner, clean_db, monkeypatch):
    _use(monkeypatch, _Stub(("physical", ["Nutrition"]), confidence=0.4))
    task = owner.post("/api/tasks", json={"title": "cook massaman curry",
                                          "description": "from a recipe"}).json()
    cls = task["classification"]
    assert cls["method"] == "pending" and cls["tag_id"] is None
    assert cls["suggestion"][0]["path"] == ["Nutrition"]
    assert not clean_db.query("select tag_id from task_tags")


def test_question_titles_wait_for_the_owner(owner, clean_db):
    task = owner.post("/api/tasks", json={"title": "Pay rent?"}).json()
    assert task["classification"]["method"] == "pending"
    assert task["classification"]["abstain_reason"] == "question"


def test_two_tag_route_links_both_tags(owner, clean_db, monkeypatch):
    _use(monkeypatch, _Stub(("mental", ["Computer Science", "Software Engineering"]),
                            secondary=("financial", ["Income and Career", "Freelance and Consulting Admin"])))
    task = owner.post("/api/tasks", json={"title": "deliver api feature for consulting client"}).json()
    cls = task["classification"]
    assert len(cls["tag_ids"]) == 2 and cls["tag_id"] == cls["tag_ids"][0]
    assert _paths(clean_db, task["id"]) == [
        ("financial", ["Income and Career", "Freelance and Consulting Admin"]),
        ("mental", ["Computer Science", "Software Engineering"]),
    ]


def test_catalog_mode_keeps_the_old_behaviour(owner, clean_db, monkeypatch):
    monkeypatch.setenv("ATMA_CLASSIFIER", "catalog")
    task = owner.post("/api/tasks", json={"title": "Outline an opinion piece on urban transit design"}).json()
    assert task["classification"]["method"] == "pending"
    assert "classifier" not in task["classification"]


def test_daily_pass_classifies_tasks_captured_without_a_snapshot(owner, clean_db):
    from utils.daily import run
    # A task from the old capture path: a category, no classification, no tags.
    row = clean_db.query("""insert into tasks(title,category) values
        ('Outline an opinion piece on urban transit design','mental') returning id""")[0]
    stats = run(None, mode="static")
    assert stats["classified"] == 1
    cls = clean_db.query("select classification from tasks where id=%s", (row["id"],))[0]["classification"]
    assert cls["method"] == "flat_fusion:example" and cls["hint"] == "mental"
    assert _paths(clean_db, row["id"]) == [("mental", ["Writing", "Essays and Articles"])]
    assert run(None, mode="static")["classified"] == 0


def test_daily_pass_links_two_tags_and_replaces_its_own(owner, clean_db, monkeypatch):
    from utils.daily import run
    _use(monkeypatch, _Stub(("physical", ["Nutrition"]), confidence=0.4))
    task = owner.post("/api/tasks", json={"title": "ship it", "description": "for my app"}).json()
    assert task["classification"]["method"] == "pending"
    _use(monkeypatch, _Stub(("mental", ["Computer Science", "Software Engineering"]),
                            secondary=("financial", ["Income and Career", "Freelance and Consulting Admin"])))
    assert run(None, mode="static")["classified"] == 1
    assert len(_paths(clean_db, task["id"])) == 2


def test_manual_tag_records_a_correction_and_category_change_records_feedback(owner, clean_db):
    task = owner.post("/api/tasks", json={"title": "Outline an opinion piece on urban transit design"}).json()
    other = clean_db.query("insert into tags(name,category) values ('Learning','mental') returning id")[0]["id"]
    res = owner.patch(f"/api/tasks/{task['id']}", json={"tag_id": other})
    assert res.status_code == 200, res.text
    rows = clean_db.query("select kind,predicted,corrected_category,corrected_paths from classification_feedback")
    assert len(rows) == 1
    assert rows[0]["kind"] == "correction"
    assert rows[0]["predicted"]["method"] == "flat_fusion:example"
    assert rows[0]["corrected_paths"] == [{"tag_id": other, "category": "mental", "path": ["Learning"]}]

    second = owner.post("/api/tasks", json={"title": "Outline an opinion piece on urban transit design", "description": "for the company"}).json()
    governance.edit(second["id"], {"category": "financial", "classification": None}, reporter="test")
    kinds = [r["kind"] for r in clean_db.query("select kind from classification_feedback order by id")]
    assert kinds == ["correction", "category"]


def test_tag_chosen_at_capture_is_recorded_as_a_manual_label(owner, clean_db):
    tag = clean_db.query("insert into tags(name,category) values ('Bills','financial') returning id")[0]["id"]
    owner.post("/api/tasks", json={"title": "the electric thing", "tag_id": tag})
    row = clean_db.query("select kind,predicted,corrected_paths from classification_feedback")[0]
    assert row["kind"] == "manual" and row["predicted"] is None
    assert row["corrected_paths"][0]["path"] == ["Bills"]


def test_a_category_hint_is_a_constraint_not_evidence(owner, clean_db, monkeypatch):
    seen = []

    class Recording(_Stub):
        def classify(self, *, title, description="", hint=None, tree=None):
            seen.append(hint)
            return super().classify(title=title, description=description, hint=hint, tree=tree)

    _use(monkeypatch, Recording(("physical", ["Nutrition"]), confidence=0.95))
    task = governance.create(TaskCreate(title="write blog on uncertainty", category="mental"), 1, 1)
    assert seen == [None]  # the hint must not inflate the root score
    cls = task["classification"]
    assert cls["method"] == "pending" and cls["hint_conflict"] is True
    assert task["category"] == "mental"
    assert not clean_db.query("select tag_id from task_tags")


def test_secondary_tag_is_gated_independently_against_threshold(owner, clean_db, monkeypatch):
    # Primary clears 0.65 (0.92), but secondary is weak (0.45) -> MUST NOT ride along blindly!
    _use(monkeypatch, _Stub(
        ("mental", ["Computer Science", "Software Engineering"]),
        confidence=0.92,
        secondary=("financial", ["Income and Career", "Career and Interviews"]),
        secondary_confidence=0.45,
    ))
    task = owner.post("/api/tasks", json={"title": "fix parser bug"}).json()
    cls = task["classification"]
    assert cls["method"] == "stub"
    assert _paths(clean_db, task["id"]) == [("mental", ["Computer Science", "Software Engineering"])]
    assert "tag_ids" not in cls
    assert len(cls["paths"]) == 1
    assert cls["secondary_suggestions"][0]["path"] == ["Income and Career", "Career and Interviews"]
    assert cls["secondary_suggestions"][0]["confidence"] == 0.45

    # Respects stricter calibrated threshold too (0.86 blocks a 0.75 secondary, allows 0.89).
    monkeypatch.setenv("ATMA_AUTOTAG_MIN_CONFIDENCE", "0.86")
    _use(monkeypatch, _Stub(
        ("mental", ["Computer Science", "Software Engineering"]),
        confidence=0.93,
        secondary=("financial", ["Income and Career", "Career and Interviews"]),
        secondary_confidence=0.75,
    ))
    blocked = owner.post("/api/tasks", json={"title": "refactor db pool"}).json()
    assert _paths(clean_db, blocked["id"]) == [("mental", ["Computer Science", "Software Engineering"])]
    assert len(blocked["classification"]["secondary_suggestions"]) == 1

    _use(monkeypatch, _Stub(
        ("mental", ["Computer Science", "Software Engineering"]),
        confidence=0.93,
        secondary=("financial", ["Income and Career", "Career and Interviews"]),
        secondary_confidence=0.89,
    ))
    both = owner.post("/api/tasks", json={"title": "prep coding interview for backend role"}).json()
    assert len(_paths(clean_db, both["id"])) == 2
    assert "secondary_suggestions" not in both["classification"]


def test_odin_cannot_create_an_unknown_primary_or_promote_the_secondary(owner, clean_db, monkeypatch):
    _use(monkeypatch, _Stub(("mental", ["Imaginary branch"]), secondary=("physical", ["Nutrition"])))
    task = governance.create(TaskCreate(title="Outline the next experiment", kind="task"), 1, 1)
    decision = task["classification"]
    assert decision["abstain_reason"] == "unknown_tree_path"
    assert not governance.suggested_paths(decision)
    assert not _paths(clean_db, task["id"])
    assert not clean_db.query("SELECT id FROM tags WHERE name='Imaginary branch'")


def test_unknown_secondary_is_neither_tagged_nor_suggested(owner, monkeypatch):
    _use(monkeypatch, _Stub(("physical", ["Nutrition"]), secondary=("mental", ["Imaginary branch"])))
    result = router.route("Outline the next experiment", errands=False)
    assert result.confident and len(result.paths) == 1
    assert result.paths[0]["node_id"] == "physical/nutrition"
    assert not result.suggested_secondary


def test_stale_suggestion_cannot_recreate_a_removed_path(owner, clean_db):
    from psycopg2.extras import Json

    task = governance.create(TaskCreate(title="Outline the next experiment"), 1, 1)
    old = {"suggestion": [{"category": "mental", "path": ["Removed branch"]}]}
    clean_db.query("UPDATE tasks SET classification=%s WHERE id=%s RETURNING id", (Json(old), task["id"]))
    with pytest.raises(ValueError, match="no longer in the Soul Tree"):
        governance.accept_suggestion(task["id"])
    assert not clean_db.query("SELECT id FROM tags WHERE name='Removed branch'")
