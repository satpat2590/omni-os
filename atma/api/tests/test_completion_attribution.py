"""Completion attribution (migration 009): credit_state, source, and the acting connection."""
import io
from pathlib import Path

import psycopg2
import pytest

from utils.dharma import complete_task_record, fetch_completion_rows, transform_completion_rows
from utils import connections

MCP = Path(__file__).resolve().parents[2] / "mcp"


def _task(db, title="Read a chapter"):
    return db.query("INSERT INTO tasks (title, category, priority, is_active) VALUES (%s, 'mental', 3, true) "
                    "RETURNING id", (title,))[0]["id"]


def _completion(db, task_id):
    return db.query("SELECT credit_state, source, connection_id::text AS connection_id, check_in "
                    "FROM task_completions WHERE task_id=%s", (task_id,))[0]


def test_an_owner_check_in_is_an_unverified_self_report(clean_db):
    tid = _task(clean_db)
    complete_task_record(tid, None)
    row = _completion(clean_db, tid)
    assert (row["credit_state"], row["source"], row["connection_id"]) == ("unverified", "self_report", None)
    assert row["check_in"]["source"] == "self_report"
    listed = transform_completion_rows(fetch_completion_rows())[0]
    assert (listed["credit_state"], listed["source"], listed["connection_id"]) == ("unverified", "self_report", None)


def test_an_mcp_check_in_records_its_connection(clean_db, monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import complete_task
    ident, secret = connections.issue("pilot", ["check_in"])
    tid = _task(clean_db)
    complete_task(secret, "msg-1", tid, "done")
    row = _completion(clean_db, tid)
    assert (row["credit_state"], row["source"], row["connection_id"]) == ("unverified", "mcp", ident)
    assert row["check_in"]["source"] == "mcp"          # the snapshot and the column agree
    complete_task(secret, "msg-1", tid, "done")       # a retried receipt adds nothing
    assert clean_db.query("SELECT count(*) AS n FROM task_completions")[0]["n"] == 1


@pytest.mark.asyncio
async def test_a_rest_check_in_records_its_connection(clean_db, monkeypatch):
    import httpx
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import build_server, http_app
    server = build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=http_app(server)), base_url="http://127.0.0.1:8765")
    ident, secret = connections.issue("desk", ["check_in"])
    tid = _task(clean_db)
    async with server.session_manager.run(), client as http:
        done = await http.post(f"/api/tasks/{tid}/complete", json={"notes": "20 min"},
                               headers={"Authorization": f"Bearer {secret}"})
        assert done.status_code == 200, done.text
    row = _completion(clean_db, tid)
    assert (row["credit_state"], row["source"], row["connection_id"]) == ("unverified", "rest", ident)


def test_credit_state_rejects_unknown_values(clean_db):
    tid = _task(clean_db)
    complete_task_record(tid, None)
    clean_db.query("UPDATE task_completions SET credit_state='verified' WHERE task_id=%s", (tid,))
    with pytest.raises(psycopg2.errors.CheckViolation):
        clean_db.query("UPDATE task_completions SET credit_state='trusted' WHERE task_id=%s", (tid,))


def test_existing_completions_keep_their_history(make_database, tmp_path):
    from migrate import migrate, migrations
    url = make_database()
    for version, path in migrations():
        if version <= "008":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute("INSERT INTO tasks (title, category) VALUES ('old', 'mental') RETURNING id")
            cur.execute("INSERT INTO task_completions (task_id, points, notes) VALUES (%s, 7, 'before') RETURNING id",
                        (cur.fetchone()[0],))
        con.commit()
        assert "009" in migrate(url, out=io.StringIO())
        with con.cursor() as cur:
            cur.execute("SELECT points, notes, credit_state, source, connection_id FROM task_completions")
            assert cur.fetchall() == [(7, "before", "unverified", "self_report", None)]
            # Re-running 009 by hand with an empty search_path is harmless.
            cur.execute("SET LOCAL search_path = '';\n" + dict(migrations())["009"].read_text())
        con.commit()
    finally:
        con.close()
