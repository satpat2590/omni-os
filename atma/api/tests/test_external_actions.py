"""External-action log (OMNI-127, migration 014): schema, helpers, scoped permissions, MCP/REST parity, and CLI."""
import io
import json
from pathlib import Path

import httpx
import psycopg2
import pytest

from migrate import migrate, migrations
from utils import connections, external_actions
from utils.db import db

ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    return local_server


def _connect(bridge):
    server = bridge.build_server()
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, {})),
        base_url=BASE,
    )
    return server, client


def _auth(token, key=None):
    headers = {"Authorization": f"Bearer {token}"}
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


def _exec(url, statement, params=()):
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute(statement, params)
            rows = cur.fetchall() if cur.description else []
        con.commit()
        return rows
    finally:
        con.close()


# ---------------------------------------------------------------- migration 014

def test_migration_014_applies_to_existing_db_is_idempotent_and_enforces_constraints(make_database, tmp_path, monkeypatch):
    monkeypatch.setenv("ATMA_OWNER_ID", "1")
    url = make_database()
    # Apply 000..013 first to simulate upgrading an existing database.
    for version, path in migrations():
        if version <= "013":
            (tmp_path / path.name).write_text(path.read_text())
    assert migrate(url, directory=tmp_path, out=io.StringIO())[-1] == "013"

    applied = migrate(url, out=io.StringIO())
    assert "014" in applied

    # Re-running 014 by hand with an empty search_path must be harmless.
    sql_014 = dict(migrations())["014"].read_text()
    _exec(url, "SET LOCAL search_path = '';\n" + sql_014)

    # migrate() already seeds the owner; verify that contract before constraint checks.
    assert _exec(url, "SELECT id FROM public.users WHERE id = 1") == [(1,)]
    # Check constraints reject invalid review_status and blank required fields.
    with pytest.raises(psycopg2.errors.CheckViolation):
        _exec(
            url,
            "INSERT INTO public.atma_external_actions (connection_name, service, action, summary, review_status) "
            "VALUES ('bot', 'calendar', 'create_event', 'Dentist', 'invalid_status')",
        )
    with pytest.raises(psycopg2.errors.CheckViolation):
        _exec(
            url,
            "INSERT INTO public.atma_external_actions (connection_name, service, action, summary) "
            "VALUES ('bot', '   ', 'create_event', 'Dentist')",
        )


def test_foreign_keys_set_null_on_task_or_connection_delete(clean_db):
    conn_id, _ = connections.issue("assistant", ["log_external"])
    task_id = clean_db.query("INSERT INTO tasks (title, category) VALUES ('Book trip', 'mental') RETURNING id")[0]["id"]
    logged = external_actions.log_external_action(
        owner_id=1,
        connection_id=conn_id,
        connection_name="assistant",
        service="calendar",
        action="create_event",
        summary="Added flight reminder",
        task_id=task_id,
    )
    clean_db.query("DELETE FROM tasks WHERE id = %s", (task_id,))
    clean_db.query("DELETE FROM atma_connections WHERE id = %s", (conn_id,))
    row = clean_db.query("SELECT task_id, connection_id, connection_name FROM atma_external_actions WHERE id = %s",
                         (logged["id"],))[0]
    assert row["task_id"] is None
    assert row["connection_id"] is None
    assert row["connection_name"] == "assistant"


# ---------------------------------------------------------------- core helpers & validation

def test_helper_log_list_summarize_and_review(clean_db):
    conn_id, _ = connections.issue("planner-bot", ["log_external"])
    task_id = clean_db.query("INSERT INTO tasks (title, category) VALUES ('Doctor visit', 'physical') RETURNING id")[0]["id"]

    first = external_actions.log_external_action(
        owner_id=1,
        connection_id=conn_id,
        connection_name="planner-bot",
        service="calendar",
        action="create_event",
        summary="Scheduled annual checkup",
        occurred_at="2026-12-01T10:00:00Z",
        task_id=task_id,
        external_ref="cal-evt-1",
        gap_category="scheduling",
        payload={"duration_min": 45},
    )
    second = external_actions.log_external_action(
        owner_id=1,
        connection_id=conn_id,
        connection_name="planner-bot",
        service="email",
        action="send_message",
        summary="Sent RSVP to host",
        occurred_at="2026-12-03T14:30:00Z",
        gap_category="communication",
        payload={"recipients": 1},
    )
    third = external_actions.log_external_action(
        owner_id=1,
        connection_id=conn_id,
        connection_name="planner-bot",
        service="calendar",
        action="create_event",
        summary="Blocked focus time",
        occurred_at="2026-12-05T09:00:00Z",
        gap_category=None,
    )

    assert first["review_status"] == "open"
    assert first["task_id"] == task_id
    assert first["external_ref"] == "cal-evt-1"
    assert first["payload"] == {"duration_min": 45}

    # Newest first ordering + filters.
    all_rows = external_actions.list_external_actions(owner_id=1)
    assert [r["id"] for r in all_rows] == [third["id"], second["id"], first["id"]]
    assert [r["id"] for r in external_actions.list_external_actions(owner_id=1, service="calendar")] == [
        third["id"], first["id"]
    ]
    assert [r["id"] for r in external_actions.list_external_actions(owner_id=1, gap_category="communication")] == [
        second["id"]
    ]
    assert [r["id"] for r in external_actions.list_external_actions(owner_id=1, since="2026-12-02T00:00:00Z")] == [
        third["id"], second["id"]
    ]
    assert len(external_actions.list_external_actions(owner_id=1, limit=2)) == 2

    # Review via db, cursor, and raw psycopg2 connection.
    reviewed = external_actions.review_external_action(db, 1, first["id"], "planned", note="Build native calendar sync")
    assert reviewed["review_status"] == "planned"
    assert reviewed["review_note"] == "Build native calendar sync"
    assert reviewed["reviewed_at"] is not None

    # Re-review without note preserves existing note.
    embedded = external_actions.review_external_action(db, 1, first["id"], "embedded")
    assert embedded["review_status"] == "embedded"
    assert embedded["review_note"] == "Build native calendar sync"

    # Raw psycopg2 connection works directly.
    raw_con = psycopg2.connect(db.url())
    try:
        with raw_con:
            dismissed = external_actions.review_external_action(raw_con, 1, second["id"], "dismissed", note="One-off")
        assert dismissed["review_status"] == "dismissed"
        assert dismissed["review_note"] == "One-off"
    finally:
        raw_con.close()

    # Summarize counts.
    summary = external_actions.summarize_external_actions(owner_id=1)
    assert summary["total"] == 3
    assert summary["by_service"] == {"calendar": 2, "email": 1}
    assert summary["by_action"] == {"create_event": 2, "send_message": 1}
    assert summary["by_gap_category"] == {"communication": 1, "scheduling": 1, "uncategorized": 1}
    assert summary["by_review_status"] == {"dismissed": 1, "embedded": 1, "open": 1}
    assert summary["by_service_action"] == [
        {"service": "calendar", "action": "create_event", "count": 2},
        {"service": "email", "action": "send_message", "count": 1},
    ]

    open_summary = external_actions.summarize_external_actions(owner_id=1, review_status="open")
    assert open_summary["total"] == 1
    assert open_summary["by_service"] == {"calendar": 1}

    # Owner isolation: another owner cannot review or see owner 1's entries.
    other = clean_db.query("INSERT INTO users (name) VALUES ('Other') RETURNING id")[0]["id"]
    assert external_actions.list_external_actions(owner_id=other) == []
    with pytest.raises(LookupError):
        external_actions.review_external_action(db, other, first["id"], "reviewed")
    with pytest.raises(LookupError):
        external_actions.review_external_action(db, 1, 999999, "reviewed")


def test_helper_validation_rejects_bad_inputs(clean_db):
    base = dict(owner_id=1, connection_name="bot", service="calendar", action="create_event", summary="Meeting")

    for field in ("service", "action", "summary", "connection_name"):
        with pytest.raises(ValueError):
            external_actions.log_external_action(**{**base, field: "   "})
        with pytest.raises(ValueError):
            external_actions.log_external_action(**{**base, field: ""})

    with pytest.raises(ValueError):
        external_actions.log_external_action(**base, payload=["not", "a", "dict"])
    with pytest.raises(ValueError):
        external_actions.log_external_action(**base, occurred_at="not-a-timestamp")
    with pytest.raises(ValueError):
        external_actions.log_external_action(**base, task_id=0)
    with pytest.raises(LookupError):
        external_actions.log_external_action(**base, task_id=999999)

    other = clean_db.query("INSERT INTO users (name) VALUES ('Other') RETURNING id")[0]["id"]
    other_task = clean_db.query("INSERT INTO tasks (title, assigned_to) VALUES ('Private', %s) RETURNING id",
                                (other,))[0]["id"]
    with pytest.raises(LookupError):
        external_actions.log_external_action(**base, task_id=other_task)

    for bad_limit in (0, -5, 501, True):
        with pytest.raises(ValueError):
            external_actions.list_external_actions(owner_id=1, limit=bad_limit)
    with pytest.raises(ValueError):
        external_actions.list_external_actions(owner_id=1, review_status="bogus")
    with pytest.raises(ValueError):
        external_actions.list_external_actions(owner_id=1, since="yesterday")
    with pytest.raises(ValueError):
        external_actions.review_external_action(db, 1, 1, "bogus")


# ---------------------------------------------------------------- permissions + MCP & REST parity

def test_log_external_is_a_supported_permission():
    assert "log_external" in connections.PERMISSIONS
    assert {"read", "manage", "check_in", "confirm", "log_external"} <= connections.PERMISSIONS
    connections._validate("remote-bot", ["log_external"])


@pytest.mark.asyncio
async def test_mcp_and_rest_permissions_idempotency_and_parity(clean_db, bridge):
    _, reader = connections.issue("observer", ["read"])
    _, manager = connections.issue("manager", ["manage", "check_in"])
    ext_id, logger_token = connections.issue("external-bot", ["log_external"])
    server, client = _connect(bridge)

    async with server.session_manager.run(), client as http:
        async def mcp_call(tok, name, args):
            r = await http.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                headers={"Accept": "application/json, text/event-stream", **_auth(tok)},
            )
            return r

        body = {
            "service": "reminders",
            "action": "create_reminder",
            "summary": "Remind me to renew passport",
            "gap_category": "tracking",
            "external_ref": "rem-42",
            "payload": {"due": "2026-12-10"},
        }

        # Unauthenticated is 401; connections without log_external get 403 / MCP error.
        assert (await http.post("/api/external-actions", json=body)).status_code == 401
        assert (await http.post("/api/external-actions", json=body, headers=_auth(reader))).status_code == 403
        assert (await http.post("/api/external-actions", json=body, headers=_auth(manager))).status_code == 403
        denied_mcp = (await mcp_call(reader, "atma_log_external_action", {"request_id": "deny-1", **body})).json()
        assert denied_mcp["result"]["isError"] is True

        # Connection with only log_external cannot create tasks, but can log & read external actions.
        assert (await http.post("/api/tasks", json={"title": "Nope"}, headers=_auth(logger_token))).status_code == 403

        # REST log + idempotent retry via Idempotency-Key + shared receipt with MCP!
        created = await http.post("/api/external-actions", json=body, headers=_auth(logger_token, "ext-1"))
        assert created.status_code == 201, created.text
        row = created.json()
        assert row["service"] == "reminders"
        assert row["connection_name"] == "external-bot"
        assert row["connection_id"] == ext_id
        assert row["review_status"] == "open"

        retry_rest = await http.post("/api/external-actions", json=body, headers=_auth(logger_token, "ext-1"))
        assert retry_rest.status_code == 201
        assert retry_rest.json() == row

        retry_mcp = (await mcp_call(logger_token, "atma_log_external_action", {"request_id": "ext-1", **body})).json()
        assert not retry_mcp["result"]["isError"], retry_mcp
        assert retry_mcp["result"]["structuredContent"] == row

        # Reusing the same request_id for a different payload fails with 400.
        conflict = await http.post(
            "/api/external-actions",
            json={**body, "summary": "Different action"},
            headers=_auth(logger_token, "ext-1"),
        )
        assert conflict.status_code == 400 and "already used" in conflict.json()["error"]

        # Log a second item via MCP and verify REST + MCP listing parity.
        second_mcp = (await mcp_call(logger_token, "atma_log_external_action", {
            "request_id": "ext-2",
            "service": "notes",
            "action": "append_note",
            "summary": "Captured book recommendation",
            "gap_category": "tracking",
        })).json()
        assert not second_mcp["result"]["isError"], second_mcp
        second = second_mcp["result"]["structuredContent"]
        assert second["id"] != row["id"]

        # Only 2 rows persisted despite retries.
        assert clean_db.query("SELECT count(*) AS n FROM atma_external_actions")[0]["n"] == 2

        # Read-only connection can list via REST and MCP with filters.
        rest_all = await http.get("/api/external-actions", headers=_auth(reader))
        assert rest_all.status_code == 200
        assert [r["id"] for r in rest_all.json()] == [second["id"], row["id"]]

        rest_filtered = await http.get(
            "/api/external-actions",
            params={"service": "notes", "review_status": "open", "limit": 5},
            headers=_auth(reader),
        )
        assert rest_filtered.status_code == 200
        assert [r["id"] for r in rest_filtered.json()] == [second["id"]]

        mcp_listed = (await mcp_call(reader, "atma_list_external_actions", {
            "service": "notes", "review_status": "open", "limit": 5,
        })).json()
        assert not mcp_listed["result"]["isError"], mcp_listed
        assert mcp_listed["result"]["structuredContent"]["result"] == rest_filtered.json()

        # Validation errors on REST.
        assert (await http.post("/api/external-actions", json={**body, "service": ""}, headers=_auth(logger_token))).status_code == 422
        assert (await http.post("/api/external-actions", json={**body, "service": "   "}, headers=_auth(logger_token))).status_code == 400
        assert (await http.post("/api/external-actions", json={**body, "unknown": 1}, headers=_auth(logger_token))).status_code == 422
        assert (await http.post("/api/external-actions", json={**body, "task_id": 999999}, headers=_auth(logger_token))).status_code == 404
        assert (await http.get("/api/external-actions", params={"review_status": "bad"}, headers=_auth(reader))).status_code == 422
        assert (await http.get("/api/external-actions", params={"limit": 0}, headers=_auth(reader))).status_code == 422

        # Revocation blocks subsequent calls.
        clean_db.query("UPDATE atma_connections SET revoked_at = now() WHERE id = %s", (ext_id,))
        assert (await http.post("/api/external-actions", json=body, headers=_auth(logger_token, "ext-3"))).status_code == 401


# ---------------------------------------------------------------- CLI

def test_cli_external_actions_list_summary_and_review(clean_db, capsys):
    from atma.cli import main as cli_main

    # Empty state text output.
    assert cli_main(["external-actions", "list"]) == 0
    assert "No external actions found." in capsys.readouterr().out
    assert cli_main(["external-actions", "summary"]) == 0
    assert "No external actions found." in capsys.readouterr().out

    conn_id, _ = connections.issue("remote-agent", ["log_external"])
    a1 = external_actions.log_external_action(
        owner_id=1,
        connection_id=conn_id,
        connection_name="remote-agent",
        service="calendar",
        action="create_event",
        summary="Booked team lunch",
        gap_category="scheduling",
    )
    a2 = external_actions.log_external_action(
        owner_id=1,
        connection_id=conn_id,
        connection_name="remote-agent",
        service="email",
        action="send_message",
        summary="Replied to travel inquiry",
        gap_category="communication",
    )

    # list --json and filtered list
    assert cli_main(["external-actions", "list", "--service", "calendar", "--status", "open", "--limit", "10", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in listed] == [a1["id"]]

    # list human-readable
    assert cli_main(["external-actions", "list"]) == 0
    text = capsys.readouterr().out
    assert "calendar/create_event" in text and "Booked team lunch" in text
    assert "email/send_message" in text

    # review
    assert cli_main([
        "external-actions", "review", str(a1["id"]),
        "--status", "planned", "--note", "Add calendar plugin", "--json",
    ]) == 0
    reviewed = json.loads(capsys.readouterr().out)
    assert reviewed["id"] == a1["id"]
    assert reviewed["review_status"] == "planned"
    assert reviewed["review_note"] == "Add calendar plugin"

    assert cli_main([
        "external-actions", "review", str(a2["id"]),
        "--status", "reviewed", "--note", "Keep in email for now",
    ]) == 0
    rev_out = capsys.readouterr().out
    assert f"#{a2['id']}" in rev_out and "reviewed" in rev_out

    # summary --json and human-readable
    assert cli_main(["external-actions", "summary", "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["total"] == 2
    assert summary["by_service"] == {"calendar": 1, "email": 1}
    assert summary["by_review_status"] == {"planned": 1, "reviewed": 1}

    assert cli_main(["external-actions", "summary", "--status", "planned"]) == 0
    sum_text = capsys.readouterr().out
    assert "External actions: 1" in sum_text and "calendar: 1" in sum_text

    # Unknown ID returns nonzero exit code.
    assert cli_main(["external-actions", "review", "999999", "--status", "dismissed"]) == 1
    assert "not found" in capsys.readouterr().err
