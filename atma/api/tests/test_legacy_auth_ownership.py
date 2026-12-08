"""Legacy FastAPI authentication and ownership (OMNI-163).

The legacy FastAPI surface in ``main.py`` authenticates agent tokens (``utils/auth.py``): the
built-in owner principals (``atma-agent`` / ``atma-readonly``) act for ``ATMA_OWNER_ID``, and
named agents registered through ``ATMA_AGENT_TOKENS_JSON`` act as their own ``users`` row.

This is the route-level matrix CI asks for: unauthenticated, read-only, own-row and other-owner
requests across two owners (user 1, the built-in owner, and user 2, named agent ``alice``),
covering task reads and writes, completion history and notes, and Dokim assessment reads. It also
asserts that a denied notes mutation leaves the row unchanged, and that the owner principal's view
matches what the scoped bridge serves.
"""
import json

import pytest
from fastapi.testclient import TestClient

from main import app, fetch_completion_rows, fetch_tasks, transform_completion_rows
from utils import auth, connections, dokim

OWNER_TOKEN = "owner-token"
READONLY_TOKEN = "readonly-token"
ALICE_TOKEN = "alice-token"


@pytest.fixture
def registry(clean_db, monkeypatch):
    """Register the built-in owner principals and one named agent (a second owner)."""
    monkeypatch.setenv("ATMA_AGENT_TOKEN", OWNER_TOKEN)
    monkeypatch.setenv("ATMA_READONLY_AGENT_TOKEN", READONLY_TOKEN)
    monkeypatch.setenv(
        "ATMA_AGENT_TOKENS_JSON",
        json.dumps({"alice": {"name": "alice", "token": ALICE_TOKEN, "scopes": ["read", "write"]}}),
    )
    auth.load_agent_registry.cache_clear()
    yield
    auth.load_agent_registry.cache_clear()


@pytest.fixture
def two_owners(clean_db):
    """Two owners' rows plus one unassigned legacy row, each with a completion."""
    clean_db.query("insert into users (id, name, user_type) values (2, 'alice', 'agent')")
    owner_task = clean_db.query(
        "insert into tasks (title, category, assigned_to, created_by) "
        "values ('Owner task', 'mental', 1, 1) returning id"
    )[0]["id"]
    alice_task = clean_db.query(
        "insert into tasks (title, category, assigned_to, created_by) "
        "values ('Alice task', 'mental', 2, 2) returning id"
    )[0]["id"]
    legacy_task = clean_db.query(
        "insert into tasks (title, category, assigned_to, created_by) "
        "values ('Legacy task', 'mental', null, 1) returning id"
    )[0]["id"]
    owner_completion = clean_db.query(
        "insert into task_completions (task_id, notes) values (%s, 'owner notes') returning id",
        (owner_task,),
    )[0]["id"]
    alice_completion = clean_db.query(
        "insert into task_completions (task_id, notes) values (%s, 'alice notes') returning id",
        (alice_task,),
    )[0]["id"]
    legacy_completion = clean_db.query(
        "insert into task_completions (task_id, notes) values (%s, 'legacy notes') returning id",
        (legacy_task,),
    )[0]["id"]
    clean_db.query(
        "insert into dokim_assessments (task_id, completion_id, tier, policy, actor, verdict, idempotency_key) "
        "values (%s, %s, 'static', '{}'::jsonb, 'owner', 'accepted', 'assess-owner')",
        (owner_task, owner_completion),
    )
    return {
        "owner_task": owner_task,
        "alice_task": alice_task,
        "legacy_task": legacy_task,
        "owner_completion": owner_completion,
        "alice_completion": alice_completion,
        "legacy_completion": legacy_completion,
    }


def _headers(token):
    return {"Authorization": f"Bearer {token}"} if token else {}


# ---------------------------------------------------------------- task reads

def test_task_reads_require_authentication(registry, two_owners):
    client = TestClient(app)
    assert client.get("/api/tasks").status_code == 401


def test_task_reads_are_scoped_per_owner(registry, two_owners):
    client = TestClient(app)

    # The owner sees their own and unassigned legacy rows, never Alice's.
    owner_ids = {t["id"] for t in client.get("/api/tasks", headers=_headers(OWNER_TOKEN)).json()}
    assert owner_ids == {two_owners["owner_task"], two_owners["legacy_task"]}

    # A read-only owner principal has the same read scope.
    read_only_ids = {t["id"] for t in client.get("/api/tasks", headers=_headers(READONLY_TOKEN)).json()}
    assert read_only_ids == owner_ids

    # Alice sees only her own row; she cannot reach the owner's rows via assigned_to.
    alice_ids = {t["id"] for t in client.get("/api/tasks", headers=_headers(ALICE_TOKEN)).json()}
    assert alice_ids == {two_owners["alice_task"]}
    sneaky = client.get("/api/tasks", params={"assigned_to": "Me"}, headers=_headers(ALICE_TOKEN))
    assert {t["id"] for t in sneaky.json()} == {two_owners["alice_task"]}

    # The owner can still narrow by assigned_to.
    narrowed = client.get("/api/tasks", params={"assigned_to": "alice"}, headers=_headers(OWNER_TOKEN))
    assert [t["id"] for t in narrowed.json()] == [two_owners["alice_task"]]


def test_owner_task_read_matches_scoped_bridge(registry, two_owners):
    """The owner principal's listing is exactly what the scoped bridge serves."""
    client = TestClient(app)
    bridge_ids = {t["id"] for t in fetch_tasks(active_only=True, owner_id=connections.owner_id())}
    legacy_ids = {t["id"] for t in client.get("/api/tasks", headers=_headers(OWNER_TOKEN)).json()}
    assert legacy_ids == bridge_ids


# ---------------------------------------------------------------- task writes (auth only; no ownership regression)

def test_task_writes_still_enforce_scope(registry, two_owners, clean_db):
    client = TestClient(app)
    body = {"title": "Rewrite"}

    # Unauthenticated and read-only writes are refused.
    assert client.patch(f"/api/tasks/{two_owners['owner_task']}", json=body).status_code == 401
    assert client.patch(
        f"/api/tasks/{two_owners['owner_task']}", json=body, headers=_headers(READONLY_TOKEN)
    ).status_code == 403
    assert client.post(f"/api/tasks/{two_owners['owner_task']}/complete", headers=_headers(READONLY_TOKEN)).status_code == 403

    # A refused write leaves the row unchanged.
    assert clean_db.query("select title from tasks where id=%s", (two_owners["owner_task"],)) == [
        {"title": "Owner task"}
    ]

    # The owner's own write still succeeds.
    assert client.patch(
        f"/api/tasks/{two_owners['owner_task']}", json=body, headers=_headers(OWNER_TOKEN)
    ).status_code == 200


# ---------------------------------------------------------------- completion history

def test_completion_history_is_scoped(registry, two_owners):
    client = TestClient(app)

    owner = client.get("/api/agent/completed", headers=_headers(OWNER_TOKEN))
    assert owner.status_code == 200
    assert {c["id"] for c in owner.json()} == {
        two_owners["owner_completion"], two_owners["legacy_completion"]
    }

    alice = client.get("/api/agent/completed", headers=_headers(ALICE_TOKEN))
    assert alice.status_code == 200
    assert [c["id"] for c in alice.json()] == [two_owners["alice_completion"]]

    assert client.get("/api/agent/completed").status_code == 401


def test_owner_history_matches_scoped_bridge(registry, two_owners):
    client = TestClient(app)
    bridge = transform_completion_rows(
        fetch_completion_rows(owner_id=connections.owner_id())
    )
    legacy = client.get("/api/agent/completed", headers=_headers(OWNER_TOKEN)).json()
    assert {c["id"] for c in legacy} == {c["id"] for c in bridge}


# ---------------------------------------------------------------- completion notes

def test_notes_ownership_and_denied_mutation(registry, two_owners, clean_db):
    client = TestClient(app)
    path = f"/api/agent/completed/{two_owners['owner_completion']}"

    # Unauthenticated and read-only writes are refused.
    assert client.patch(path, json={"notes": "x"}).status_code == 401
    assert client.patch(path, json={"notes": "x"}, headers=_headers(READONLY_TOKEN)).status_code == 403

    # Alice cannot edit the owner's completion, nor the unassigned legacy completion.
    assert client.patch(path, json={"notes": "hacked"}, headers=_headers(ALICE_TOKEN)).status_code == 404
    assert client.patch(
        f"/api/agent/completed/{two_owners['legacy_completion']}",
        json={"notes": "hacked"},
        headers=_headers(ALICE_TOKEN),
    ).status_code == 404

    # The denied mutations left the rows unchanged.
    assert clean_db.query(
        "select notes from task_completions where id=%s", (two_owners["owner_completion"],)
    ) == [{"notes": "owner notes"}]
    assert clean_db.query(
        "select notes from task_completions where id=%s", (two_owners["legacy_completion"],)
    ) == [{"notes": "legacy notes"}]

    # The owner can edit their own completion and the unassigned legacy completion.
    assert client.patch(path, json={"notes": "updated"}, headers=_headers(OWNER_TOKEN)).status_code == 200
    assert client.patch(
        f"/api/agent/completed/{two_owners['legacy_completion']}",
        json={"notes": "updated legacy"},
        headers=_headers(OWNER_TOKEN),
    ).status_code == 200

    # The owner cannot edit Alice's completion.
    assert client.patch(
        f"/api/agent/completed/{two_owners['alice_completion']}",
        json={"notes": "hacked"},
        headers=_headers(OWNER_TOKEN),
    ).status_code == 404

    # A missing completion is a 404 for everyone.
    assert client.patch("/api/agent/completed/999999", json={"notes": "x"}, headers=_headers(OWNER_TOKEN)).status_code == 404


# ---------------------------------------------------------------- Dokim assessment reads

def test_assessment_reads_require_auth_and_scope(registry, two_owners):
    client = TestClient(app)

    # Unauthenticated reads are refused.
    assert client.get(f"/api/completions/{two_owners['owner_completion']}/assessments").status_code == 401

    # The owner can read their own completion's assessments (one static assessment).
    owner = client.get(
        f"/api/completions/{two_owners['owner_completion']}/assessments", headers=_headers(OWNER_TOKEN)
    )
    assert owner.status_code == 200 and [a["verdict"] for a in owner.json()] == ["accepted"]

    # Alice can read her own (empty) assessment list, but not the owner's.
    alice = client.get(
        f"/api/completions/{two_owners['alice_completion']}/assessments", headers=_headers(ALICE_TOKEN)
    )
    assert alice.status_code == 200 and alice.json() == []
    assert client.get(
        f"/api/completions/{two_owners['owner_completion']}/assessments", headers=_headers(ALICE_TOKEN)
    ).status_code == 404

    # The owner cannot read Alice's completion assessments.
    assert client.get(
        f"/api/completions/{two_owners['alice_completion']}/assessments", headers=_headers(OWNER_TOKEN)
    ).status_code == 404


def test_owner_assessment_read_matches_scoped_bridge(registry, two_owners):
    client = TestClient(app)
    legacy = client.get(
        f"/api/completions/{two_owners['owner_completion']}/assessments", headers=_headers(OWNER_TOKEN)
    ).json()
    bridge = dokim.list_assessments(two_owners["owner_completion"], owner_id=connections.owner_id())
    assert [a["id"] for a in legacy] == [a["id"] for a in bridge]
