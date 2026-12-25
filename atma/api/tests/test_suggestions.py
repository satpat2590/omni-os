"""Previewing capture, accepting suggestions and the desktop bridge's task-entry actions (OMNI-47)."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from utils import governance, router
from utils.classifiers import ClassificationResult, SoulTreeView
from utils.data import TaskCreate


class _Stub:
    """A classifier that answers every task with fixed paths."""

    name = "stub"

    def __init__(self, primary, confidence, secondary=None, secondary_confidence=0.3):
        self.primary, self.confidence = primary, confidence
        self.secondary, self.secondary_confidence = secondary, secondary_confidence

    def classify(self, *, title, description="", hint=None, tree=None):
        extra = ()
        if self.secondary:
            extra = (ClassificationResult(category=self.secondary[0], path=list(self.secondary[1]), node_id="b",
                                          confidence=self.secondary_confidence, method="stub"),)
        return ClassificationResult(category=self.primary[0], path=list(self.primary[1]), node_id="a",
                                    confidence=self.confidence, method="stub", secondary=extra)


@pytest.fixture
def routing(clean_db, monkeypatch):
    for name in ("ATMA_CLASSIFIER", "ATMA_CLASSIFIER_BACKEND", "ATMA_AUTOTAG_MIN_CONFIDENCE",
                 "ATMA_CLASSIFIER_CALIBRATION", "ATMA_SOUL_TREE_PATH"):
        monkeypatch.delenv(name, raising=False)
    router.reset()
    tree = SoulTreeView.load_default()

    def use(stub):
        monkeypatch.setattr(router, "_load", lambda: (stub, tree))

    yield use
    router.reset()


def _counts(db):
    return {table: db.query(f"select count(*) as n from {table}")[0]["n"]
            for table in ("tasks", "tags", "task_tags", "classification_feedback")}


def _tag(db, category, *path):
    parent = None
    for name in path:
        parent = db.query("insert into tags(name,category,parent_tag_id) values (%s,%s,%s) returning id",
                          (name, category, parent))[0]["id"]
    return parent


def _linked(db, task_id):
    return [r["tag_id"] for r in db.query("select tag_id from task_tags where task_id=%s order by tag_id", (task_id,))]


def test_preview_reports_a_weak_route_without_writing(routing, clean_db):
    routing(_Stub(("physical", ["Strength Training", "Deadlifts"]), confidence=0.4))
    before = _counts(clean_db)
    result = governance.preview("Deadlift triples")
    assert _counts(clean_db) == before
    assert result["auto"] is False and result["gate"] == pytest.approx(0.65)
    [item] = result["suggestions"]
    assert item["label"] == "Physical → Strength Training → Deadlifts"
    assert item["confidence"] == pytest.approx(0.4) and item["tag_id"] is None

    tag = _tag(clean_db, "physical", "Strength Training", "Deadlifts")
    assert governance.preview("Deadlift triples")["suggestions"][0]["tag_id"] == tag


def test_preview_of_a_confident_route_says_it_will_tag_automatically(routing):
    routing(_Stub(("mental", ["Mathematics", "Linear Algebra"]), confidence=0.9))
    result = governance.preview("Read chapter 3 of the linear algebra book")
    assert result["auto"] is True
    assert result["suggestions"][0]["path"] == ["Mathematics", "Linear Algebra"]


def test_preview_lists_weak_secondary_paths_after_the_primary(routing):
    routing(_Stub(("mental", ["Mathematics", "Linear Algebra"]), confidence=0.56,
                  secondary=("mental", ["Computer Science", "Systems"])))
    labels = [item["label"] for item in governance.preview("Linear algebra for graphics")["suggestions"]]
    assert labels == ["Mental → Mathematics → Linear Algebra", "Mental → Computer Science → Systems"]


def test_preview_of_a_catalog_title_and_of_an_empty_title(routing):
    result = governance.preview("Call mom")
    assert result["method"] == "catalog" and result["auto"] is True
    assert result["suggestions"][0]["category"] == "social"
    assert governance.preview("   ") == dict(method="empty", auto=False, gate=pytest.approx(0.65), suggestions=[])


def test_accepting_a_suggestion_links_it_and_records_a_confirmation(routing, clean_db):
    routing(_Stub(("physical", ["Strength Training", "Deadlifts"]), confidence=0.4,
                  secondary=("physical", ["Endurance", "Running"])))
    task = governance.create(TaskCreate(title="Deadlift triples"), 1, 1)
    assert task["classification"]["method"] == "pending" and not _linked(clean_db, task["id"])

    row = governance.accept_suggestion(task["id"], 1, index=1)
    assert row["classification"]["method"] == "manual"
    assert row["classification"]["path"] == ["Endurance", "Running"]
    node = SoulTreeView.load_default().find_by_path("physical", ["Endurance", "Running"])
    assert node is not None and row["classification"]["node_id"] == node.id
    [tag] = _linked(clean_db, task["id"])
    with clean_db.cursor() as cur:
        assert router.tag_path(cur, tag) == ("physical", ["Endurance", "Running"])
    feedback = clean_db.query("select kind,predicted,corrected_paths from classification_feedback")
    assert [f["kind"] for f in feedback] == ["confirmation"]
    assert feedback[0]["predicted"]["method"] == "pending"
    assert feedback[0]["corrected_paths"][0]["path"] == ["Endurance", "Running"]

    with pytest.raises(ValueError, match="no suggestion"):
        governance.accept_suggestion(task["id"], 1)


def test_accept_rejects_a_missing_suggestion_and_someone_elses_task(routing, clean_db):
    routing(_Stub(("physical", ["Strength Training", "Deadlifts"]), confidence=0.4))
    task = governance.create(TaskCreate(title="Deadlift triples"), 1, 1)
    with pytest.raises(ValueError, match="no suggestion"):
        governance.accept_suggestion(task["id"], 1, index=3)
    clean_db.query("insert into users (id, name) values (9, 'Other')")
    assert governance.accept_suggestion(task["id"], 9) is None
    assert not _linked(clean_db, task["id"])


def test_choosing_a_suggested_tag_confirms_and_another_tag_corrects(routing, clean_db):
    routing(_Stub(("physical", ["Strength Training", "Deadlifts"]), confidence=0.4))
    suggested = _tag(clean_db, "physical", "Strength Training", "Deadlifts")
    other = _tag(clean_db, "physical", "Mobility")
    first = governance.create(TaskCreate(title="Deadlift triples"), 1, 1)
    second = governance.create(TaskCreate(title="Deadlift 3x3"), 1, 1)
    governance.edit(first["id"], {"tag_id": suggested}, owner=1)
    governance.edit(second["id"], {"tag_id": other}, owner=1)
    kinds = [r["kind"] for r in clean_db.query("select kind from classification_feedback order by id")]
    assert kinds == ["confirmation", "correction"]


@pytest.fixture
def desktop(clean_db, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    import desktop as module

    monkeypatch.delenv("ATMA_OWNER_ID", raising=False)
    monkeypatch.setattr(module, "SETTINGS", tmp_path / "desktop-settings.json")
    monkeypatch.setattr(module, "REGISTRY", tmp_path / "registry.json")
    monkeypatch.setattr(module, "preflight", lambda: (None, tmp_path))
    monkeypatch.setattr(module, "runtime_env", lambda: {})
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(module.classifier, "public", lambda: {"mode": "offline", "report": {"state": "idle"}})
    return module


def test_desktop_lists_suggestions_and_accepts_one(routing, desktop, clean_db):
    routing(_Stub(("physical", ["Strength Training", "Deadlifts"]), confidence=0.4))
    snapshot = desktop.operation("add", {"title": "Deadlift triples"})
    [task] = snapshot["tasks"]
    assert task["labels"] == [] and "classification" not in task
    assert task["suggestions"] == [{"label": "Physical → Strength Training → Deadlifts", "confidence": 0.4}]

    snapshot = desktop.operation("accept", {"id": task["id"], "index": 0})
    [task] = snapshot["tasks"]
    assert task["labels"] == ["Physical → Strength Training → Deadlifts"] and task["suggestions"] == []


def test_desktop_saves_a_picked_suggestion_by_path_and_rejects_unknown_paths(routing, desktop, clean_db):
    routing(_Stub(("physical", ["Strength Training", "Deadlifts"]), confidence=0.4))
    choice = {"category": "physical", "path": ["Strength Training", "Deadlifts"]}
    [task] = desktop.operation("add", {"title": "Deadlift triples", "tag_path": choice})["tasks"]
    assert task["labels"] == ["Physical → Strength Training → Deadlifts"]
    assert clean_db.query("select kind from classification_feedback")[0]["kind"] == "manual"

    for bad in ({"category": "physical", "path": ["Made Up Branch"]}, {"category": "physical", "path": "Deadlifts"},
                {"category": None, "path": []}):
        with pytest.raises(ValueError, match="no longer in the Soul Tree"):
            desktop.operation("add", {"title": "Deadlift 3x3", "tag_path": bad})
    assert clean_db.query("select count(*) as n from tasks")[0]["n"] == 1


def test_desktop_preview_is_read_only(routing, desktop, clean_db):
    routing(_Stub(("physical", ["Endurance", "Running"]), confidence=0.4))
    before = _counts(clean_db)
    result = desktop.preview({"title": "  Go for a 5k run ", "description": ""})
    assert result["suggestions"][0]["label"] == "Physical → Endurance → Running"
    assert _counts(clean_db) == before


def test_desktop_reclassifies_a_completed_task_without_reopening_it(routing, desktop, clean_db, monkeypatch):
    routing(_Stub(("physical", ["Strength Training", "Deadlifts"]), confidence=0.4,
                  secondary=("physical", ["Endurance", "Running"])))
    tag = _tag(clean_db, "mental", "Reading", "Fiction")
    [task] = desktop.operation("add", {"title": "Deadlift triples"})["tasks"]
    tid = task["id"]
    completed = desktop.operation("complete", {"id": tid, "notes": "Three sets"})
    assert not completed["tasks"][0]["is_active"]
    resets = []
    monkeypatch.setattr(desktop, "_reset_preview_daemon", lambda: resets.append(True))

    def change(action, **values):
        snapshot = desktop.operation("reclassify", {"id": tid, "action": action, **values})
        [closed] = snapshot["tasks"]
        assert not closed["is_active"] and closed["title"] == task["title"]
        assert snapshot["history"] == completed["history"]
        return closed

    assert change("set", tag_id=tag)["labels"] == ["Mental → Reading → Fiction"]
    assert change("clear")["labels"] == []
    assert change("resuggest")["suggestions"][1]["label"] == "Physical → Endurance → Running"
    [accepted] = desktop.operation("accept", {"id": tid, "index": 1})["tasks"]
    assert not accepted["is_active"] and accepted["labels"] == ["Physical → Endurance → Running"]
    assert len(resets) == 4
    with clean_db.cursor() as cur:
        changes = governance.history(cur, tid)
    assert [c["actor"] for c in changes] == ["desktop"] * 4
    assert [c["kind"] for c in changes] == ["correction", "cleared", "resuggest", "confirmation"]


def test_desktop_closed_tasks_only_allow_owner_scoped_classification(routing, desktop, clean_db, monkeypatch):
    routing(_Stub(("physical", ["Strength Training", "Deadlifts"]), confidence=0.4))
    [task] = desktop.operation("add", {"title": "Deadlift triples"})["tasks"]
    tid = task["id"]
    desktop.operation("archive", {"id": tid})
    before = _counts(clean_db)
    with pytest.raises(ValueError, match="no longer active"):
        desktop.operation("edit", {"id": tid, "title": "Changed", "tag_path": {
            "category": "physical", "path": ["Strength Training", "Deadlifts"]}})
    with pytest.raises(ValueError, match="classification"):
        desktop.operation("reclassify", {"id": tid, "action": "clear", "title": "Changed"})
    with pytest.raises(ValueError, match="no longer active"):
        desktop.operation("complete", {"id": tid})
    monkeypatch.setenv("ATMA_OWNER_ID", "7")
    for action, payload in (("reclassify", {"action": "clear"}), ("accept", {"index": 0})):
        with pytest.raises(ValueError, match="Unknown task"):
            desktop.operation(action, {"id": tid, **payload})
    assert _counts(clean_db) == before
    clean_db.query("update tasks set assigned_to=null where id=%s", (tid,))
    [closed] = desktop.operation("reclassify", {"id": tid, "action": "clear"})["tasks"]
    assert not closed["is_active"] and closed["category"] == "unclassified"
