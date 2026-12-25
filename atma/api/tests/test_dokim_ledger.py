"""Dokim assessment ledger (migration 011): append-only, and the latest assessment wins."""
import io

import psycopg2
import pytest
from psycopg2.extras import Json

from utils.dharma import complete_task_record
from utils import dokim


def _completed_task(db, title="Practice scales"):
    tid = db.query("INSERT INTO tasks (title, category, priority, is_active) VALUES (%s, 'mental', 3, true) "
                   "RETURNING id", (title,))[0]["id"]
    complete_task_record(tid, None)
    return tid, db.query("SELECT id FROM task_completions WHERE task_id=%s", (tid,))[0]["id"]


def _assess(db, tid, cid, key, verdict, *, tier="agentic", created_at=None, **extra):
    row = dict(task_id=tid, completion_id=cid, tier=tier, policy=Json({"rule": "evidence-required", "v": 1}),
               actor="connection:grader", verdict=verdict, idempotency_key=key, **extra)
    if created_at:
        row["created_at"] = created_at
    names, marks = ", ".join(row), ", ".join(["%s"] * len(row))
    return db.query(f"INSERT INTO dokim_assessments ({names}) VALUES ({marks}) RETURNING id",
                    list(row.values()))[0]["id"]


def test_the_latest_assessment_supersedes_earlier_ones(clean_db):
    tid, cid = _completed_task(clean_db)
    assert dokim.latest_assessment(cid) is None
    first = _assess(clean_db, tid, cid, "grade-1", "verified", confidence=0.91, skill="video-check",
                    skill_version="1.0", rationale="form looks right", created_at="2026-12-01T10:00Z",
                    inputs=Json({"evidence": ["sha256:ab"]}), transcript=Json([{"role": "grader", "text": "ok"}]))
    revoked = _assess(clean_db, tid, cid, "grade-2", "unverified", tier="static", created_at="2026-12-01T11:00Z",
                      rationale="owner revoked the agent verdict")
    latest = dokim.latest_assessment(cid)
    assert latest["id"] == revoked and latest["verdict"] == "unverified" and latest["tier"] == "static"
    earlier = clean_db.query("SELECT verdict, confidence, skill, inputs FROM dokim_assessments WHERE id=%s", (first,))[0]
    assert earlier["verdict"] == "verified" and float(earlier["confidence"]) == 0.91   # history is kept
    assert earlier["inputs"] == {"evidence": ["sha256:ab"]}


def test_same_instant_assessments_order_by_id(clean_db):
    tid, cid = _completed_task(clean_db)
    with clean_db.cursor() as cur:   # one transaction: now() is the same for both rows
        cur.execute("""INSERT INTO dokim_assessments (task_id, completion_id, tier, policy, actor, verdict, idempotency_key)
                       VALUES (%s, %s, 'static', '{}', 'rules', 'unverified', 'a'),
                              (%s, %s, 'dynamic', '{}', 'checker', 'verified', 'b')""", (tid, cid, tid, cid))
        assert dokim.latest_assessment(cid, cursor=cur)["idempotency_key"] == "b"


def test_the_ledger_is_append_only_and_idempotent(clean_db):
    tid, cid = _completed_task(clean_db)
    aid = _assess(clean_db, tid, cid, "grade-1", "verified")
    with pytest.raises(psycopg2.errors.IntegrityConstraintViolation, match="append-only"):
        clean_db.query("UPDATE dokim_assessments SET verdict='unverified' WHERE id=%s", (aid,))
    with pytest.raises(psycopg2.errors.UniqueViolation):
        _assess(clean_db, tid, cid, "grade-1", "verified")
    with pytest.raises(psycopg2.errors.CheckViolation):
        _assess(clean_db, tid, cid, "grade-3", "verified", tier="vibes")
    with pytest.raises(psycopg2.errors.CheckViolation):
        _assess(clean_db, tid, cid, "grade-4", "verified", confidence=1.5)


def test_assessments_go_with_their_completion(clean_db):
    tid, cid = _completed_task(clean_db)
    _assess(clean_db, tid, cid, "grade-1", "verified")
    clean_db.query("DELETE FROM task_completions WHERE id=%s", (cid,))
    assert clean_db.query("SELECT count(*) AS n FROM dokim_assessments")[0]["n"] == 0


def test_ledger_migration_applies_to_an_existing_database(make_database, tmp_path):
    from migrate import migrate, migrations
    url = make_database()
    for version, path in migrations():
        if version <= "010":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute("INSERT INTO tasks (title, category) VALUES ('old', 'mental') RETURNING id")
            cur.execute("INSERT INTO task_completions (task_id, points) VALUES (%s, 5)", (cur.fetchone()[0],))
        con.commit()
        assert "011" in migrate(url, out=io.StringIO())
        with con.cursor() as cur:
            cur.execute("SELECT count(*) FROM task_completions")
            assert cur.fetchone()[0] == 1
            cur.execute("SET LOCAL search_path = '';\n" + dict(migrations())["011"].read_text())
        con.commit()
    finally:
        con.close()
