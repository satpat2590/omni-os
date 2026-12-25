"""Evidence store (migration 010): hashed, append-only proof linked to completions."""
import io

import psycopg2
import pytest
from psycopg2.extras import Json

from utils.dharma import complete_task_record
from utils import evidence


def _completed_task(db, title="Morning run"):
    tid = db.query("INSERT INTO tasks (title, category, priority, is_active) VALUES (%s, 'physical', 3, true) "
                   "RETURNING id", (title,))[0]["id"]
    complete_task_record(tid, None)
    cid = db.query("SELECT id FROM task_completions WHERE task_id=%s", (tid,))[0]["id"]
    return tid, cid


def _evidence(db, task_id, kind, **fields):
    columns = {"task_id": task_id, "owner_id": 1, "kind": kind, "source": "upload", **fields}
    if "meta" in columns:
        columns["meta"] = Json(columns["meta"])
    names = ", ".join(columns)
    marks = ", ".join(["%s"] * len(columns))
    return db.query(f"INSERT INTO evidence ({names}) VALUES ({marks}) RETURNING id::text AS id",
                    list(columns.values()))[0]["id"]


def _link(db, completion_id, evidence_id):
    db.query("INSERT INTO completion_evidence (completion_id, evidence_id) VALUES (%s, %s)",
             (completion_id, evidence_id))


def test_media_and_telemetry_evidence_link_to_a_completion(clean_db):
    tid, cid = _completed_task(clean_db)
    video = _evidence(clean_db, tid, "video", mime="video/mp4", size_bytes=1_048_576,
                      content_hash="sha256:" + "ab" * 32, uri="s3://proof/run.mp4")
    heart = _evidence(clean_db, tid, "telemetry", source="device-sync",
                      meta={"metric": "heart_rate_avg", "value": 152, "duration": 1860,
                            "device": "wearable", "window": ["2026-12-01T06:00Z", "2026-12-01T06:31Z"],
                            "external_id": "workout-123"})
    _link(clean_db, cid, video)
    _link(clean_db, cid, heart)

    rows = clean_db.query("""SELECT e.kind, e.mime, e.size_bytes, e.content_hash, e.uri, e.meta, e.source, e.state
                               FROM completion_evidence l JOIN evidence e ON e.id = l.evidence_id
                              WHERE l.completion_id = %s ORDER BY e.kind""", (cid,))
    assert [r["kind"] for r in rows] == ["telemetry", "video"]
    telemetry, media = rows
    assert telemetry["uri"] is None and telemetry["meta"]["value"] == 152 and telemetry["source"] == "device-sync"
    assert media["uri"] == "s3://proof/run.mp4" and media["meta"] == {} and media["state"] == "accepted"
    assert media["size_bytes"] == 1_048_576 and media["content_hash"].startswith("sha256:")


def test_deletes_cascade_to_links_and_keep_evidence_for_a_deleted_task(clean_db):
    tid, cid = _completed_task(clean_db)
    kept = _evidence(clean_db, tid, "image", uri="s3://proof/a.jpg", content_hash="sha256:00")
    _link(clean_db, cid, kept)
    clean_db.query("DELETE FROM task_completions WHERE id=%s", (cid,))
    assert clean_db.query("SELECT count(*) AS n FROM completion_evidence")[0]["n"] == 0
    assert clean_db.query("SELECT count(*) AS n FROM evidence")[0]["n"] == 1

    clean_db.query("DELETE FROM tasks WHERE id=%s", (tid,))
    assert clean_db.query("SELECT task_id FROM evidence WHERE id=%s", (kept,))[0]["task_id"] is None

    tid, cid = _completed_task(clean_db, "Evening run")
    dropped = _evidence(clean_db, tid, "audio", uri="s3://proof/b.m4a")
    _link(clean_db, cid, dropped)
    clean_db.query("DELETE FROM evidence WHERE id=%s", (dropped,))
    assert clean_db.query("SELECT count(*) AS n FROM completion_evidence")[0]["n"] == 0
    assert clean_db.query("SELECT count(*) AS n FROM task_completions WHERE id=%s", (cid,))[0]["n"] == 1


def test_evidence_is_append_only_except_its_state(clean_db):
    tid, _ = _completed_task(clean_db)
    eid = _evidence(clean_db, tid, "file", uri="s3://proof/c.pdf", content_hash="sha256:11")
    clean_db.query("UPDATE evidence SET state='rejected' WHERE id=%s", (eid,))
    for change in ("content_hash='sha256:22'", "uri='s3://elsewhere'", "meta='{\"value\":1}'", "kind='text'"):
        with pytest.raises(psycopg2.errors.IntegrityConstraintViolation, match="append-only"):
            clean_db.query(f"UPDATE evidence SET {change} WHERE id=%s", (eid,))
    with pytest.raises(psycopg2.errors.CheckViolation):
        _evidence(clean_db, tid, "hologram")


def test_evidence_migration_applies_to_an_existing_database(make_database, tmp_path):
    from migrate import migrate, migrations
    url = make_database()
    for version, path in migrations():
        if version <= "009":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute("INSERT INTO tasks (title, category) VALUES ('old', 'mental') RETURNING id")
            cur.execute("INSERT INTO task_completions (task_id, points) VALUES (%s, 5)", (cur.fetchone()[0],))
        con.commit()
        assert "010" in migrate(url, out=io.StringIO())
        with con.cursor() as cur:
            cur.execute("SELECT count(*) FROM task_completions")
            assert cur.fetchone()[0] == 1
            cur.execute("SET LOCAL search_path = '';\n" + dict(migrations())["010"].read_text())
        con.commit()
    finally:
        con.close()


def test_identical_replay_reuses_the_version_and_dedup_holds(clean_db):
    tid, _ = _completed_task(clean_db)
    item = {"kind": "telemetry", "source": "whoop", "external_id": "w-replay",
            "meta": {"duration_min": 30}}
    with clean_db.cursor() as cur:
        first = evidence.record(cur, 1, tid, item, reporter="verifier:whoop")
        again = evidence.record(cur, 1, tid, item, reporter="verifier:whoop")
    assert first["id"] == again["id"]
    assert first["version"] == again["version"] == 1
    assert clean_db.query("SELECT count(*) AS n FROM evidence WHERE external_id='w-replay'")[0]["n"] == 1


def test_a_correction_appends_a_version_that_supersedes_and_keeps_provenance(clean_db):
    tid, _ = _completed_task(clean_db)
    base = {"kind": "telemetry", "source": "whoop", "external_id": "w-correct",
            "meta": {"duration_min": 15}}
    corrected = {"kind": "telemetry", "source": "whoop", "external_id": "w-correct",
                 "meta": {"duration_min": 25}}
    with clean_db.cursor() as cur:
        v1 = evidence.record(cur, 1, tid, base, reporter="verifier:whoop")
        v2 = evidence.record(cur, 1, tid, corrected, reporter="verifier:whoop")
    assert v1["id"] != v2["id"]
    assert (v1["version"], v2["version"]) == (1, 2)
    assert v2["supersedes"] == v1["id"]
    assert v1["reporter"] == v2["reporter"] == "verifier:whoop"
    with clean_db.cursor() as cur:
        assert evidence.find(cur, 1, corrected)["id"] == v2["id"]
