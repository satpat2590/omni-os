"""Retention and rollback through the Atma task deletion API."""
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient
from psycopg2.extras import Json

from main import app
from utils.dharma import complete_task_record
from utils import auth, dokim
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


def test_delete_allows_an_in_flight_assessment_to_finish(clean_db, owner_client, completed_task):
    completion_id = clean_db.query("SELECT id FROM task_completions")[0]["id"]
    with ThreadPoolExecutor(max_workers=1) as executor:
        with clean_db.cursor() as cur:
            cur.execute("SELECT id FROM task_completions WHERE id=%s FOR UPDATE", (completion_id,))
            cur.execute("SELECT pg_backend_pid() AS pid")
            pid = cur.fetchone()["pid"]
            deletion = executor.submit(owner_client.delete, f"/api/tasks/{completed_task}")
            deadline = monotonic() + 5
            while monotonic() < deadline:
                blocked, = clean_db.query(
                    """SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                                      WHERE %s = ANY(pg_blocking_pids(pid))) AS waiting""",
                    (pid,),
                )
                if blocked["waiting"]:
                    break
                sleep(0.01)
            else:
                pytest.fail("Task deletion never waited for the in-flight completion")

            cur.execute("SET LOCAL lock_timeout = '1s'")
            dokim.assess(
                cur, completion_id=completion_id, task_id=completed_task, tier="dynamic", policy={},
                actor="verifier", verdict="accepted", credit_state="verified", rationale="Verified",
            )

        assert deletion.result(timeout=5).status_code == 200
    assert clean_db.query("SELECT id FROM tasks") == []
    assert clean_db.query("SELECT id FROM dokim_assessments") == []


def test_archive_keeps_completion_history(clean_db, owner_client, completed_task):
    before = _history(clean_db)

    response = owner_client.patch(f"/api/tasks/{completed_task}", json={"is_active": False})

    assert response.status_code == 200
    assert clean_db.query("SELECT is_active FROM tasks WHERE id=%s", (completed_task,)) == [{"is_active": False}]
    assert _history(clean_db) == before
