"""What is left of the legacy FastAPI app in ``main.py``, besides who may see what
(``test_legacy_auth_ownership.py``). Only these two files import it; both go when it goes."""
import json
import os
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import main as main_mod
import utils.tags as tags_mod
from utils import auth, router


@pytest.fixture
def api(clean_db, monkeypatch):
    monkeypatch.setenv("ATMA_AGENT_TOKEN", "owner-token")
    monkeypatch.setenv(
        "ATMA_AGENT_TOKENS_JSON",
        json.dumps({"alice": {"name": "alice", "token": "alice-token", "scopes": ["read", "write"]}}),
    )
    auth.load_agent_registry.cache_clear()
    yield TestClient(main_mod.app), {"Authorization": "Bearer owner-token"}
    auth.load_agent_registry.cache_clear()


def _two_completions(http, headers, clean_db):
    first = http.post("/api/tasks", json={"title": "Read a chapter", "category": "mental"}, headers=headers)
    assert first.status_code == 200, first.text
    second = http.post("/api/tasks", json={"title": "Walk outside", "category": "physical"}, headers=headers)
    assert second.status_code == 200, second.text
    for task in (first.json(), second.json()):
        done = http.post(f"/api/tasks/{task['id']}/complete", json={"notes": task["title"]}, headers=headers)
        assert done.status_code == 200, done.text
    return first.json()["id"], second.json()["id"]


def test_completed_honors_task_id_and_rejects_unknown_params(api, clean_db):
    http, headers = api
    first, second = _two_completions(http, headers, clean_db)

    only = http.get("/api/completed", params={"task_id": first}, headers=headers)
    assert only.status_code == 200, only.text
    assert [row["task_id"] for row in only.json()] == [first]

    missing = http.get("/api/completed", params={"task_id": 999999}, headers=headers)
    assert missing.status_code == 200 and missing.json() == []

    both = http.get("/api/completed", headers=headers)
    assert {row["task_id"] for row in both.json()} == {first, second}

    unknown = http.get("/api/completed", params={"task_id": first, "nope": "1"})
    assert unknown.status_code == 422
    body = unknown.json()
    assert body["detail"][0]["loc"] == ["query", "nope"]
    assert "nope" in body["detail"][0]["msg"]
    assert [e["loc"][-1] for e in body["detail"]] == ["nope"]

    several = http.get("/api/tasks", params={"nope": "1", "also": "2"}, headers=headers)
    assert several.status_code == 422
    assert [e["loc"][-1] for e in several.json()["detail"]] == ["nope", "also"]

    # Declared filters still apply.
    assert http.get("/api/tasks", params={"assigned_to": "Me"}, headers=headers).status_code == 200
    assert http.get("/api/summary/domains", params={"credit": "verified"}).status_code == 200
    assert http.get("/api/dokim/checks", params={"task_id": first}).status_code == 200
    assert http.get("/api/completed", params={"task_id": 0}, headers=headers).status_code == 422


def test_completed_task_id_stays_inside_ownership(api, clean_db):
    http, headers = api
    clean_db.query("insert into users (id, name, user_type) values (2, 'alice', 'agent')")
    owner_task, _other = _two_completions(http, headers, clean_db)
    alice_task = clean_db.query(
        "insert into tasks (title, category, assigned_to, created_by) "
        "values ('Alice task', 'mental', 2, 2) returning id"
    )[0]["id"]
    clean_db.query("insert into task_completions (task_id, notes) values (%s, 'alice notes')", (alice_task,))

    owner = http.get("/api/completed", params={"task_id": owner_task}, headers=headers)
    assert owner.status_code == 200
    assert [row["task_id"] for row in owner.json()] == [owner_task]

    alice = http.get("/api/completed", params={"task_id": owner_task}, headers={"Authorization": "Bearer alice-token"})
    assert alice.status_code == 200 and alice.json() == []

    own = http.get("/api/completed", params={"task_id": alice_task}, headers={"Authorization": "Bearer alice-token"})
    assert [row["task_id"] for row in own.json()] == [alice_task]

    refused = http.get("/api/completed", params={"stream": "cycles"}, headers=headers)
    assert refused.status_code == 422 and [e["loc"][-1] for e in refused.json()["detail"]] == ["stream"]


def test_retired_agent_routes_are_gone(api):
    http, headers = api
    for method, path in (
        ("GET", "/api/agent/me"),
        ("GET", "/api/agent/tasks"),
        ("GET", "/api/agent/tasks/remainder"),
        ("POST", "/api/agent/tasks"),
        ("GET", "/api/agent/completed"),
        ("GET", "/api/agent/summary/domains"),
        ("GET", "/api/agent/skill-tree"),
    ):
        response = http.request(method, path, headers=headers, json={"title": "Nope"} if method == "POST" else None)
        assert response.status_code == 404, f"{method} {path} -> {response.status_code}"


def test_cors_origins_defaults_and_env(monkeypatch):
    monkeypatch.delenv("ATMA_CORS_ORIGINS", raising=False)
    assert main_mod.cors_origins() == ["http://localhost:3000", "http://localhost:5173"]

    monkeypatch.setenv("ATMA_CORS_ORIGINS", "https://app.example.com, http://localhost:3000 , https://ui.example.com")
    assert main_mod.cors_origins() == [
        "http://localhost:3000",
        "http://localhost:5173",
        "https://app.example.com",
        "https://ui.example.com",
    ]


def test_create_task_endpoint_survives_tagging_failure(monkeypatch):
    """All tagging providers raising must not fail task creation (fail-open)."""
    # The background LLM tagger only runs when explicitly re-enabled.
    monkeypatch.setenv("ATMA_LEGACY_AUTOTAG", "1")
    monkeypatch.delenv("ATMA_GOVERNANCE", raising=False)

    # fake supabase: tasks.insert works, task_tags insert irrelevant
    fake = MagicMock()
    table = MagicMock()
    full_row = {
        "id": 999, "title": "x", "category": "mental", "description": None,
        "priority": 3, "due_date": None, "is_recurring": False,
        "recurrence_pattern": None, "is_active": True,
        "created_at": "2026-07-24T00:00:00+00:00", "updated_at": "2026-07-24T00:00:00+00:00",
        "chain_group": None, "assigned_to": None, "created_by": None,
    }
    table.insert.return_value.execute.return_value = MagicMock(data=[full_row])
    fake.table.return_value = table

    # Public mutation routes now require a bearer token with write scope.
    os.environ["ATMA_AGENT_TOKEN"] = "test-token"
    from utils import auth as auth_mod
    auth_mod.load_agent_registry.cache_clear()

    boom = MagicMock(side_effect=RuntimeError("all providers down"))
    with patch.object(main_mod, "db", fake), \
         patch.object(tags_mod, "TAGGING_PROVIDERS", [("a", boom), ("b", boom), ("c", boom)]), \
         patch.object(main_mod, "_resolve_user_id", return_value=None), \
         patch.object(main_mod, "_resolve_user_name", return_value=None):
        client = TestClient(main_mod.app)
        r = client.post(
            "/api/tasks",
            json={"title": "fail-open check", "category": "mental"},
            headers={"Authorization": "Bearer test-token"},
        )
    assert r.status_code in (200, 201), f"endpoint failed: {r.status_code} {r.text[:200]}"


def test_legacy_autotag_is_opt_in(api, monkeypatch):
    monkeypatch.setenv("OMNI_AI_PROVIDER", "offline")
    router.reset()
    http, headers = api
    calls = []

    async def fake_auto_tag(task):
        calls.append(task)
        return []

    monkeypatch.setattr(main_mod, "auto_tag_task", fake_auto_tag)
    task = http.post("/api/tasks", json={"title": "Outline an opinion piece on urban transit design", "category": "mental"}, headers=headers).json()
    assert task["classification"]["method"] == "flat_fusion:example"
    assert calls == []


def test_refusals_keep_their_status(api, clean_db):
    """A DharmaError keeps its own status: archived is 409, and a delete the database refuses is 400."""
    http, headers = api
    archived, kept = (clean_db.query(
        "insert into tasks (title, category, assigned_to, is_active) values (%s, 'mental', 1, %s) returning id", row
    )[0]["id"] for row in (("Archived", False), ("Kept", True)))
    for method, path in (("POST", f"/api/tasks/{archived}/complete"), ("PATCH", f"/api/tasks/disable/{archived}")):
        assert http.request(method, path, headers=headers).status_code == 409
    clean_db.query("insert into self_assessments (task_id, decision, had_gap) values (%s, 'practice', false)", (kept,))
    refused = http.delete(f"/api/tasks/{kept}", headers=headers)
    assert refused.status_code == 400 and "Archive it instead" in refused.json()["detail"]
    assert clean_db.query("select id from tasks where id=%s", (kept,)) == [{"id": kept}]
