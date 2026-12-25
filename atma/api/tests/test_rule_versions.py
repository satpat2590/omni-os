"""Dokim verification rules keep an immutable version history (OMNI-184).

An edit appends a version. An identical replay reuses it. Assessments and checks cite the
version they were evaluated against, and that citation stays put after the rules change.
"""
import io
import json
import sys
from pathlib import Path

import psycopg2
import pytest
from psycopg2.extras import Json

ROOT = Path(__file__).resolve().parents[3]
for _p in (str(ROOT), str(ROOT / "lib" / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from utils import dokim, rule_versions
from utils.data import TaskCreate
from utils.governance import create, edit


SPEC = {"accept": ["owner", "agent"], "agent": {"sources": ["whoop"], "min_duration": 20}}
SPEC_TIGHTER = {"accept": ["owner", "agent"], "agent": {"sources": ["whoop"], "min_duration": 30}}
AUTO = {
    "match": "any",
    "clauses": [{
        "signal": "workout",
        "provider": "whoop",
        "predicates": [{"field": "duration_min", "op": ">=", "value": 20}],
    }],
}
AUTO_TIGHTER = {
    "match": "any",
    "clauses": [{
        "signal": "workout",
        "provider": "whoop",
        "predicates": [{"field": "duration_min", "op": ">=", "value": 45}],
    }],
}


def _versions(db, task_id):
    return db.query(
        """SELECT version, supersedes::text AS supersedes, reporter, spec, content_hash
             FROM dokim_rule_versions
            WHERE scope = 'task' AND task_id = %s
            ORDER BY version""",
        (task_id,),
    )


def test_an_edit_appends_a_version_and_a_replay_reuses_it(clean_db):
    row = create(TaskCreate(title="Lift", category="physical", verification=SPEC), 1, 1, reporter="cli")
    assert row["verification_version"] == 1
    again = edit(row["id"], {"verification": {"agent": {"min_duration": 20.0, "sources": ["whoop"]},
                                              "accept": ["owner", "agent"]}}, reporter="cli")
    edited = edit(row["id"], {"verification": SPEC_TIGHTER}, reporter="cli")
    replay = edit(row["id"], {"verification": dict(SPEC_TIGHTER)}, reporter="cli")

    versions = _versions(clean_db, row["id"])
    assert [item["version"] for item in versions] == [1, 2]
    assert again["verification_version"] == 1
    assert edited["verification_version"] == replay["verification_version"] == 2
    assert versions[1]["supersedes"] == clean_db.query(
        "SELECT id::text AS id FROM dokim_rule_versions WHERE task_id=%s AND version=1",
        (row["id"],),
    )[0]["id"]
    assert versions[0]["reporter"] == versions[1]["reporter"] == "cli"
    assert versions[0]["content_hash"].startswith("sha256:")
    live = clean_db.query("SELECT verification_version FROM tasks WHERE id=%s", (row["id"],))[0]
    assert live["verification_version"] == 2


def test_clearing_a_spec_keeps_history_and_drops_the_live_pointer(clean_db):
    row = create(TaskCreate(title="Lift", category="physical", verification=SPEC), 1, 1)
    cleared = edit(row["id"], {"verification": None})

    assert cleared["verification"] is None
    assert cleared["verification_version"] is None
    versions = _versions(clean_db, row["id"])
    assert [item["version"] for item in versions] == [1, 2]
    assert versions[1]["spec"] is None
    assert rule_versions.history_for_task(row["id"])[1]["spec"] is None


def test_versions_are_append_only(clean_db):
    row = create(TaskCreate(title="Lift", category="physical", verification=SPEC), 1, 1)
    with pytest.raises(psycopg2.errors.IntegrityConstraintViolation, match="append-only"):
        clean_db.query(
            "UPDATE dokim_rule_versions SET reporter='rewritten' WHERE task_id=%s",
            (row["id"],),
        )


def test_assessments_cite_the_version_they_used_and_keep_it_after_an_edit(clean_db):
    from utils.dharma import complete_task_record
    from utils.data import CompletionData

    row = create(TaskCreate(title="Lift", category="physical", verification=SPEC), 1, 1, reporter="cli")
    first = complete_task_record(row["id"], CompletionData(notes="done", quality=3))
    edit(row["id"], {"verification": SPEC_TIGHTER}, reporter="cli")

    # A one-off is archived by the first check-in. The second verdict is a later assessment
    # of a new completion, evaluated under the edited spec.
    second_id = clean_db.query(
        """INSERT INTO task_completions (task_id, points, source)
           VALUES (%s, 0, 'self_report') RETURNING id""",
        (row["id"],),
    )[0]["id"]
    with clean_db.cursor() as cur:
        dokim.assess(
            cur, completion_id=second_id, task_id=row["id"], tier="static", policy=SPEC_TIGHTER,
            actor="owner", verdict="accepted", credit_state="self_verified",
            rationale="the owner attested it", idempotency_key="second-spec",
        )
        dokim.assess(
            cur, completion_id=second_id, task_id=row["id"], tier="static", policy=SPEC,
            actor="owner", verdict="accepted", credit_state="self_verified",
            rationale="replay", idempotency_key="second-spec",
        )

    first_assessment = dokim.latest_assessment(first["completion_id"])
    assert first_assessment["inputs"]["rule_version"]["version"] == 1
    assert first_assessment["inputs"]["rule_version"]["scope"] == "task"
    assert first_assessment["inputs"]["rule_version"]["task_id"] == row["id"]
    cited = clean_db.query(
        "SELECT spec FROM dokim_rule_versions WHERE id=%s::uuid",
        (first_assessment["inputs"]["rule_version"]["id"],),
    )[0]["spec"]
    assert cited["agent"]["min_duration"] == 20

    second = dokim.latest_assessment(second_id)
    assert second["inputs"]["rule_version"]["version"] == 2
    assert second["idempotency_key"] == "second-spec"
    assert clean_db.query(
        "SELECT count(*) AS n FROM dokim_assessments WHERE completion_id=%s",
        (second_id,),
    )[0]["n"] == 1
    # The replay did not retarget the first verdict.
    assert dokim.latest_assessment(first["completion_id"])["inputs"]["rule_version"]["version"] == 1


def test_a_check_keeps_the_rule_version_it_was_queued_with(clean_db):
    from utils.dharma import complete_task_record
    from utils.data import CompletionData

    row = create(
        TaskCreate(title="Lift", category="physical", verification={"automated": AUTO}),
        1, 1,
    )
    done = complete_task_record(row["id"], CompletionData(notes="done"))
    edit(row["id"], {"verification": {"automated": AUTO_TIGHTER}})

    snap = clean_db.query(
        "SELECT rule_snapshot FROM dokim_checks WHERE completion_id=%s",
        (done["completion_id"],),
    )[0]["rule_snapshot"]
    assert snap["rule_version"]["version"] == 1
    assert snap["source"] == "task"
    # The queued check still names v1 after the live spec moved to v2.
    assert clean_db.query("SELECT verification_version FROM tasks WHERE id=%s", (row["id"],))[0][
        "verification_version"
    ] == 2

    with clean_db.cursor() as cur:
        dokim.assess(
            cur, completion_id=done["completion_id"], task_id=row["id"], tier="dynamic",
            policy=snap, actor="dokim:whoop", verdict="accepted", credit_state="verified",
            rationale="matched the queued rule", skill="dokim_rule",
            idempotency_key=f"dynamic:queued:{done['completion_id']}",
        )
    assessment = dokim.latest_assessment(done["completion_id"])
    assert assessment["inputs"]["rule_version"]["version"] == 1
    assert assessment["inputs"]["rule_version"]["id"] == snap["rule_version"]["id"]
    assert "rule_version" not in assessment["policy"]


def test_subtree_rule_edits_are_versioned_and_replays_reuse_v1(clean_db):
    first = dokim.upsert_subtree_rule(
        1, subtree_slug="physical/movement", name="gym", rule=AUTO, reporter="cli",
    )
    replay = dokim.upsert_subtree_rule(
        1, subtree_slug="physical/movement", name="gym", rule=dict(AUTO), priority=40, reporter="cli",
    )
    edited = dokim.upsert_subtree_rule(
        1, subtree_slug="physical/movement", name="gym", rule=AUTO_TIGHTER, reporter="cli",
    )

    assert first["version"] == replay["version"] == 1
    assert edited["version"] == 2
    rows = clean_db.query(
        """SELECT version, supersedes::text AS supersedes, reporter
             FROM dokim_rule_versions WHERE scope='subtree' AND subtree_rule_id=%s
            ORDER BY version""",
        (first["id"],),
    )
    assert [item["version"] for item in rows] == [1, 2]
    assert rows[1]["supersedes"]
    assert rows[0]["reporter"] == "cli"
    listed = dokim.list_subtree_rules(1, subtree_slug="physical/movement")
    assert listed[0]["version"] == 2


def test_backfill_is_v1_and_a_rerun_does_not_rewind_or_duplicate(make_database, tmp_path):
    from migrate import migrate, migrations

    url = make_database()
    for version, path in migrations():
        if version <= "021":
            (tmp_path / path.name).write_text(path.read_text())
    assert "021" in migrate(url, directory=tmp_path, out=io.StringIO())

    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute(
                "INSERT INTO tasks (title, category, verification) VALUES ('old', 'physical', %s) RETURNING id",
                (Json({"verifier": "whoop_workout"}),),
            )
            task_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO tasks (title, category) VALUES ('plain', 'mental') RETURNING id",
            )
            plain_id = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO dokim_subtree_rules (owner_id, subtree_slug, name, rule)
                   VALUES (1, 'physical', 'gym', %s)""",
                (Json(AUTO),),
            )
        con.commit()

        applied = migrate(url, out=io.StringIO())
        assert "022" in applied
        with con.cursor() as cur:
            cur.execute(
                "SELECT version, reporter FROM dokim_rule_versions WHERE scope='task' AND task_id=%s",
                (task_id,),
            )
            assert cur.fetchone() == (1, "backfill")
            cur.execute(
                "SELECT verification_version FROM tasks WHERE id=%s",
                (plain_id,),
            )
            assert cur.fetchone()[0] is None
            cur.execute("SELECT verification_version FROM tasks WHERE id=%s", (task_id,))
            assert cur.fetchone()[0] == 1
            cur.execute(
                """SELECT v.version FROM dokim_rule_versions v
                     JOIN dokim_subtree_rules r ON r.id = v.subtree_rule_id
                    WHERE v.scope='subtree' AND r.name='gym'""",
            )
            assert cur.fetchone()[0] == 1
            # A newer version must survive a hand re-run of the file.
            cur.execute(
                "UPDATE tasks SET verification_version=2 WHERE id=%s",
                (task_id,),
            )
            cur.execute("SET LOCAL search_path = '';\n" + dict(migrations())["022"].read_text())
            cur.execute("SET LOCAL search_path = public")
            cur.execute("SELECT verification_version FROM tasks WHERE id=%s", (task_id,))
            assert cur.fetchone()[0] == 2
            cur.execute(
                "SELECT count(*) FROM dokim_rule_versions WHERE scope='task' AND task_id=%s",
                (task_id,),
            )
            assert cur.fetchone()[0] == 1
        con.commit()
    finally:
        con.close()


@pytest.mark.asyncio
async def test_cli_fastapi_and_bridge_writes_all_version(clean_db, monkeypatch):
    """REST, the agent CLI, and the bridge share governance's versioned write."""
    import io
    from contextlib import redirect_stdout

    import httpx
    from fastapi.testclient import TestClient

    from atma import cli as atma_cli
    from main import app as fastapi_app
    from utils import auth as auth_mod
    from utils import connections

    monkeypatch.setenv("ATMA_AGENT_TOKEN", "rule-version-token")
    auth_mod.load_agent_registry.cache_clear()
    client = TestClient(fastapi_app)
    headers = {"Authorization": "Bearer rule-version-token"}
    created = client.post(
        "/api/tasks",
        headers=headers,
        json={"title": "Morning lift", "category": "physical", "verification": SPEC},
    )
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]
    assert created.json()["verification_version"] == 1

    updated = client.put(
        f"/api/tasks/{task_id}/verification",
        headers=headers,
        json={"verification": SPEC_TIGHTER},
    )
    assert updated.status_code == 200
    assert updated.json()["verification_version"] == 2
    assert updated.json()["verification"]["agent"]["min_duration"] == 30

    same = client.put(
        f"/api/tasks/{task_id}/verification",
        headers=headers,
        json={"verification": SPEC_TIGHTER},
    )
    assert same.json()["verification_version"] == 2
    assert len(_versions(clean_db, task_id)) == 2

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = atma_cli.main([
            "dharma", "edit", str(task_id),
            "--verification", json.dumps({"verifier": "whoop_workout"}),
            "--json",
        ])
    assert rc == 0
    assert json.loads(buf.getvalue())["verification_version"] == 3

    monkeypatch.syspath_prepend(str(ROOT / "atma" / "mcp"))
    import local_server

    _, token = connections.issue("rule editor", ["manage"])
    server = local_server.build_server()
    transport = httpx.ASGITransport(app=local_server.http_app(server, {}))
    async with server.session_manager.run(), httpx.AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8765",
    ) as http:
        response = await http.put(
            f"/api/tasks/{task_id}/verification",
            json={"verification": SPEC},
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "ver-replay"},
        )
        assert response.status_code == 200, response.text
        first = response.json()
        again = await http.put(
            f"/api/tasks/{task_id}/verification",
            json={"verification": SPEC},
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "ver-replay"},
        )
    assert first["verification_version"] == 4
    assert again.json() == first
    assert first["verification"]["agent"]["min_duration"] == 20
    reporters = clean_db.query(
        "SELECT version, reporter FROM dokim_rule_versions WHERE task_id=%s ORDER BY version",
        (task_id,),
    )
    assert [item["version"] for item in reporters] == [1, 2, 3, 4]
    assert reporters[2]["reporter"] == "cli"
    assert reporters[3]["reporter"].startswith("connection:")
