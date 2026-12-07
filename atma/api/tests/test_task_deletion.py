"""Retention and rollback through the Atma task deletion API."""
import pytest
from fastapi.testclient import TestClient
from psycopg2.extras import Json

from main import app, complete_task_record
from utils import auth
from utils.data import CompletionData, CompletionEvidence


@pytest.fixture
def owner_client(monkeypatch):
    token = "task-delete-test"
    monkeypatch.setenv("ATMA_AGENT_TOKEN", token)
    auth.load_agent_registry.cache_clear()
    try:
        with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
            yield client
    finally:
        auth.load_agent_registry.cache_clear()


@pytest.fixture
def completed_task(clean_db):
    task_id = clean_db.query(
        """INSERT INTO tasks (title, category, assigned_to, is_recurring, recurrence_pattern, verification)
           VALUES ('Practice', 'mental', 1, true, 'daily', %s) RETURNING id""",
        (Json({"accept": ["owner"]}),),
    )[0]["id"]
    tag_id = clean_db.query("INSERT INTO tags (name, category) VALUES ('Practice', 'mental') RETURNING id")[0]["id"]
    clean_db.query("INSERT INTO task_tags (task_id, tag_id) VALUES (%s, %s)", (task_id, tag_id))
    clean_db.query("INSERT INTO notifications (task_id) VALUES (%s)", (task_id,))
    complete_task_record(task_id, CompletionData(evidence=CompletionEvidence(source="sample")))
    return task_id


def _history(db):
    return {
        "completions": db.query("SELECT * FROM task_completions"),
        "evidence": db.query("SELECT * FROM evidence"),
        "links": db.query("SELECT * FROM completion_evidence"),
        "assessments": db.query("SELECT * FROM dokim_assessments"),
        "notifications": db.query("SELECT * FROM notifications"),
        "tags": db.query("SELECT * FROM task_tags"),
    }


def test_rejected_delete_keeps_task_and_completion_history(clean_db, owner_client, completed_task):
    clean_db.query(
        "INSERT INTO self_assessments (task_id, decision, had_gap) VALUES (%s, 'practice', false)",
        (completed_task,),
    )
    before = _history(clean_db)

    response = owner_client.delete(f"/api/tasks/{completed_task}")

    assert response.status_code == 400
    assert clean_db.query("SELECT is_active FROM tasks WHERE id=%s", (completed_task,)) == [{"is_active": True}]
    assert clean_db.query("SELECT task_id FROM self_assessments") == [{"task_id": completed_task}]
    assert _history(clean_db) == before


def test_successful_delete_removes_dependents_and_keeps_evidence(clean_db, owner_client, completed_task):
    locked_evidence = _history(clean_db)["evidence"][0]

    response = owner_client.delete(f"/api/tasks/{completed_task}")

    assert response.status_code == 200
    assert clean_db.query("SELECT id FROM tasks WHERE id=%s", (completed_task,)) == []
    assert _history(clean_db) == {
        "completions": [],
        "evidence": [{**locked_evidence, "task_id": None}],
        "links": [],
        "assessments": [],
        "notifications": [],
        "tags": [],
    }
    assert owner_client.delete(f"/api/tasks/{completed_task}").status_code == 404


def test_archive_keeps_completion_history(clean_db, owner_client, completed_task):
    before = _history(clean_db)

    response = owner_client.patch(f"/api/tasks/{completed_task}", json={"is_active": False})

    assert response.status_code == 200
    assert clean_db.query("SELECT is_active FROM tasks WHERE id=%s", (completed_task,)) == [{"is_active": False}]
    assert _history(clean_db) == before
