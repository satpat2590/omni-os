"""Completion proof (sprint 7): one writer, evidence on check-ins, the acting connection, routines in
auto-verify, and the per-task trust policy."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import psycopg2
import pytest
from fastapi import HTTPException
from psycopg2.extras import Json

import scripts.auto_verify as auto_verify
from main import complete_task_record
from utils import connections, dokim, governance
from utils.data import CompletionData, CompletionEvidence, TaskCreate
from utils.routines import Routine
from utils.verifiers import VERIFIERS

MCP = Path(__file__).resolve().parents[2] / "mcp"
WORKOUT = dict(source="whoop", external_id="w-123", summary="Weightlifting 45 min, strain 9.1",
               meta={"duration_min": 45})
POLICY = {"verifier": "whoop_workout", "accept": ["owner", "verifier", "agent"],
          "agent": {"sources": ["whoop", "apple_health"], "min_duration": 20}, "confirm_above_quality": 4}


def _task(db, title="Go work out", verification=None, recurring=False, pattern=None):
    return db.query("""INSERT INTO tasks (title, category, priority, is_active, is_recurring, recurrence_pattern,
                                         verification)
                       VALUES (%s, 'physical', 3, true, %s, %s, %s) RETURNING id""",
                    (title, recurring, pattern, Json(verification) if verification is not None else None))[0]["id"]


def _rows(db, task_id):
    return db.query("""SELECT id, credit_state, source, connection_id::text AS connection_id, check_in, points
                       FROM task_completions WHERE task_id=%s ORDER BY id""", (task_id,))


def _assessments(db, completion_id):
    return db.query("SELECT tier, actor, skill, verdict, rationale FROM dokim_assessments WHERE completion_id=%s "
                    "ORDER BY id", (completion_id,))


def _whoop(external_id="w-123", minutes=45):
    found = dict(kind="telemetry", source="whoop", external_id=external_id,
                 summary=f"Weightlifting {minutes} min", meta={"duration_min": minutes})
    return lambda task, start, end: (True, 4, found["summary"], found)


def _bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import complete_task
    return complete_task


# ---------------------------------------------------------------- one writer (auto_verify)

def test_auto_verify_writes_through_the_one_writer(clean_db, monkeypatch):
    monkeypatch.setitem(VERIFIERS, "whoop_workout", _whoop())
    tid = _task(clean_db, verification={"verifier": "whoop_workout"}, recurring=True, pattern="daily")
    results = auto_verify.run(clean_db, date.today())
    assert [r["status"] for r in results] == ["completed"]
    row, = _rows(clean_db, tid)
    assert (row["source"], row["credit_state"], row["connection_id"]) == ("verifier", "verified", None)
    snapshot = row["check_in"]
    assert snapshot["actor"] == {"kind": "verifier", "verifier": "whoop_workout"}
    assert snapshot["evidence"] == {"kind": "telemetry", "source": "whoop", "external_id": "w-123",
                                    "summary": "Weightlifting 45 min"}
    assert {"title", "tag_paths", "kind", "source"} <= snapshot.keys()
    linked, = clean_db.query("""SELECT e.source, e.external_id, e.meta FROM evidence e
                                JOIN completion_evidence ce ON ce.evidence_id = e.id WHERE ce.completion_id=%s""",
                             (row["id"],))
    assert (linked["source"], linked["external_id"], linked["meta"]["duration_min"]) == ("whoop", "w-123", 45)
    assessment, = _assessments(clean_db, row["id"])
    assert (assessment["tier"], assessment["actor"], assessment["skill"], assessment["verdict"]) == \
        ("dynamic", "verifier:whoop_workout", "whoop_workout", "accepted")
    assert dokim.latest_assessment(row["id"])["tier"] == "dynamic"
    # a re-run finds the period done and adds nothing
    assert auto_verify.run(clean_db, date.today())[0]["status"] == "skipped"
    assert len(_rows(clean_db, tid)) == 1


def test_a_workout_an_agent_already_logged_is_not_verified_again(clean_db, monkeypatch):
    complete_task = _bridge(monkeypatch)
    _, secret = connections.issue("remote-bot", ["check_in"])
    tid = _task(clean_db, verification={"verifier": "whoop_workout"}, recurring=True, pattern="weekly")
    complete_task(secret, "r-1", tid, "lifted", evidence=CompletionEvidence(**WORKOUT))
    monkeypatch.setitem(VERIFIERS, "whoop_workout", _whoop("w-123"))
    clean_db.query("UPDATE task_completions SET completed_at = completed_at - interval '8 days'")
    result, = auto_verify.run(clean_db, date.today())
    assert result["status"] == "skipped" and "this evidence" in result["detail"]
    assert len(_rows(clean_db, tid)) == 1


# ---------------------------------------------------------------- evidence and the acting connection

def test_the_same_workout_completes_a_task_once(clean_db, monkeypatch):
    complete_task = _bridge(monkeypatch)
    bot, bot_secret = connections.issue("remote-bot", ["check_in"])
    _, phone_secret = connections.issue("phone", ["check_in"])
    tid = _task(clean_db, recurring=True, pattern="daily")
    workout = CompletionEvidence(**WORKOUT)
    first = complete_task(bot_secret, "r-1", tid, "lifted", evidence=workout)
    assert first["evidence_id"] and first["completion_id"]
    for again in (complete_task(bot_secret, "r-2", tid, "lifted", evidence=workout),   # new request ID
                  complete_task(phone_secret, "p-1", tid, "lifted", evidence=workout)):  # another client
        assert again["message"].startswith("Already recorded: this evidence")
        assert again["completion_id"] == first["completion_id"] and again["points_earned"] == 0
    row, = _rows(clean_db, tid)
    assert row["check_in"]["actor"] == {"kind": "connection", "connection_id": bot, "name": "remote-bot"}
    assert row["check_in"]["evidence"]["external_id"] == "w-123"
    # the same workout may still back a different task: one evidence row, two links
    other = _task(clean_db, title="Train legs")
    complete_task(phone_secret, "p-2", other, evidence=workout)
    assert clean_db.query("SELECT count(*) AS n FROM evidence")[0]["n"] == 1
    assert clean_db.query("SELECT count(*) AS n FROM completion_evidence")[0]["n"] == 2


def test_a_correction_appends_a_new_version_and_binds_each_verdict(clean_db, monkeypatch):
    complete_task = _bridge(monkeypatch)
    _, token = connections.issue("check-in relay", ["check_in"])
    first_task = _task(clean_db, verification=POLICY)
    other_task = _task(clean_db, verification=POLICY, recurring=True, pattern="daily")
    original = CompletionEvidence(**{**WORKOUT, "summary": "15 minutes", "meta": {"duration_min": 15}})
    corrected = CompletionEvidence(**{**WORKOUT, "summary": "25 minutes", "meta": {"duration_min": 25}})

    first = complete_task(token, "first", first_task, evidence=original)
    second = complete_task(token, "second", other_task, evidence=corrected)
    retry = complete_task(token, "second", other_task, evidence=corrected)
    repeated_event = complete_task(token, "third", other_task, evidence=corrected)

    # The first report stays unverified on its own version; the correction meets the 20-min rule and
    # is graded on a NEW version, not silently against the stale 15-minute one.
    assert first["credit_state"] == "unverified"
    assert second["credit_state"] == "verified"
    assert first["evidence_id"] != second["evidence_id"]
    assert retry == second                                      # identical replay: same request ID, same result
    assert repeated_event["completion_id"] == second["completion_id"]
    assert repeated_event["points_earned"] == 0

    versions = clean_db.query(
        """SELECT id::text AS id, version, supersedes::text AS supersedes, reporter
             FROM evidence WHERE source=%s AND external_id=%s ORDER BY version""",
        (WORKOUT["source"], WORKOUT["external_id"]),
    )
    assert [v["version"] for v in versions] == [1, 2]
    assert versions[1]["supersedes"] == versions[0]["id"]
    assert versions[0]["reporter"] == versions[1]["reporter"]   # same reporter → a correction

    # Each completion links the exact version it judged.
    first_link = clean_db.query(
        """SELECT e.id::text AS id, e.meta FROM evidence e JOIN completion_evidence ce ON ce.evidence_id=e.id
           WHERE ce.completion_id=%s""", (first["completion_id"],))[0]
    second_link = clean_db.query(
        """SELECT e.id::text AS id, e.meta FROM evidence e JOIN completion_evidence ce ON ce.evidence_id=e.id
           WHERE ce.completion_id=%s""", (second["completion_id"],))[0]
    assert first_link == {"id": first["evidence_id"], "meta": {"duration_min": 15, "summary": "15 minutes"}}
    assert second_link == {"id": second["evidence_id"], "meta": {"duration_min": 25, "summary": "25 minutes"}}

    # Each assessment names the version it used, so its verdict can be reproduced from stored inputs.
    first_assessment = dokim.latest_assessment(first["completion_id"])
    assert first_assessment["verdict"] == "needs_owner"
    assert "15.0" in first_assessment["rationale"]
    assert first_assessment["inputs"]["evidence"] == [first["evidence_id"]]
    assert first_assessment["inputs"]["evidence_versions"][0] == {
        "id": first["evidence_id"], "version": 1, "content_hash": None,
        "source": WORKOUT["source"], "external_id": WORKOUT["external_id"],
        "reporter": versions[0]["reporter"],
    }
    second_assessment = dokim.latest_assessment(second["completion_id"])
    assert second_assessment["verdict"] == "accepted"
    assert second_assessment["inputs"]["evidence"] == [second["evidence_id"]]
    assert second_assessment["inputs"]["evidence_versions"][0]["id"] == second["evidence_id"]
    assert second_assessment["inputs"]["evidence_versions"][0]["version"] == 2

    row, = _rows(clean_db, other_task)
    assert row["check_in"]["evidence"]["summary"] == second_link["meta"]["summary"]


def test_conflicting_reports_from_different_reporters_keep_both_versions(clean_db, monkeypatch):
    complete_task = _bridge(monkeypatch)
    _, first_token = connections.issue("relay one", ["check_in"])
    _, second_token = connections.issue("relay two", ["check_in"])
    first_task = _task(clean_db, verification=POLICY)
    other_task = _task(clean_db, verification=POLICY, recurring=True, pattern="daily")
    first_evidence = CompletionEvidence(**{**WORKOUT, "summary": "15 minutes", "meta": {"duration_min": 15}})
    second_evidence = CompletionEvidence(**{**WORKOUT, "summary": "25 minutes", "meta": {"duration_min": 25}})

    first = complete_task(first_token, "a", first_task, evidence=first_evidence)
    second = complete_task(second_token, "b", other_task, evidence=second_evidence)

    versions = clean_db.query(
        """SELECT id::text AS id, version, supersedes::text AS supersedes, reporter
             FROM evidence WHERE source=%s AND external_id=%s ORDER BY version""",
        (WORKOUT["source"], WORKOUT["external_id"]),
    )
    assert [v["version"] for v in versions] == [1, 2]
    assert versions[1]["supersedes"] == versions[0]["id"]
    assert versions[0]["reporter"] != versions[1]["reporter"]   # different reporters → a conflict

    # Each conflicting report is graded on, and linked to, its own version.
    assert first["credit_state"] == "unverified"
    assert second["credit_state"] == "verified"
    assert first["evidence_id"] != second["evidence_id"]
    second_link = clean_db.query(
        """SELECT e.id::text AS id, e.meta FROM evidence e JOIN completion_evidence ce ON ce.evidence_id=e.id
           WHERE ce.completion_id=%s""", (second["completion_id"],))[0]
    assert second_link == {"id": second["evidence_id"], "meta": {"duration_min": 25, "summary": "25 minutes"}}


@pytest.mark.parametrize("metadata", ["legacy", {"summary": 5}])
def test_static_verdict_handles_legacy_evidence_metadata(clean_db, monkeypatch, metadata):
    complete_task = _bridge(monkeypatch)
    _, token = connections.issue("check-in relay", ["check_in"])
    task_id = _task(clean_db, verification=POLICY)
    legacy, = clean_db.query(
        """INSERT INTO evidence (owner_id, kind, source, external_id, meta)
           VALUES (1, 'telemetry', %s, %s, %s) RETURNING id::text AS id""",
        (WORKOUT["source"], WORKOUT["external_id"], Json(metadata)),
    )

    result = complete_task(token, "legacy", task_id, evidence=CompletionEvidence(**WORKOUT))

    # The malformed legacy row is kept as version 1 and the proper report supersedes it as version 2;
    # the verdict is made on that new version, not the legacy metadata.
    assert result["evidence_id"] != legacy["id"]
    assert result["credit_state"] == "verified"
    versions = clean_db.query(
        """SELECT id::text AS id, version, supersedes::text AS supersedes
             FROM evidence WHERE source=%s AND external_id=%s ORDER BY version""",
        (WORKOUT["source"], WORKOUT["external_id"]),
    )
    assert [v["version"] for v in versions] == [1, 2]
    assert versions[1]["supersedes"] == versions[0]["id"]
    row, = _rows(clean_db, task_id)
    assert row["check_in"]["evidence"]["summary"] == WORKOUT["summary"]


def test_the_snapshot_keeps_the_name_a_connection_had(clean_db, monkeypatch):
    complete_task = _bridge(monkeypatch)
    ident, secret = connections.issue("old name", ["check_in"])
    tid = _task(clean_db)
    complete_task(secret, "m-1", tid)
    clean_db.query("UPDATE atma_connections SET name='new name' WHERE id=%s", (ident,))
    assert _rows(clean_db, tid)[0]["check_in"]["actor"]["name"] == "old name"
    owner_tid = _task(clean_db, title="Stretch")
    complete_task_record(owner_tid, None)
    assert _rows(clean_db, owner_tid)[0]["check_in"]["actor"] == {"kind": "owner"}


def test_external_ids_are_unique_per_source_and_immutable(clean_db):
    tid = _task(clean_db)
    insert = ("INSERT INTO evidence (task_id, owner_id, kind, source, external_id) "
              "VALUES (%s, 1, 'telemetry', %s, %s) RETURNING id::text AS id")
    eid = clean_db.query(insert, (tid, "whoop", "w-1"))[0]["id"]
    clean_db.query(insert, (tid, "strava", "w-1"))            # same ID from another source is another thing
    with pytest.raises(psycopg2.errors.UniqueViolation):
        clean_db.query(insert, (tid, "whoop", "w-1"))
    with pytest.raises(psycopg2.errors.IntegrityConstraintViolation):
        clean_db.query("UPDATE evidence SET external_id='w-2' WHERE id=%s", (eid,))


def test_evidence_must_name_a_plain_source():
    with pytest.raises(ValueError):
        CompletionEvidence(source="Whoop API")
    with pytest.raises(ValueError):
        CompletionEvidence(source="whoop", surprise=True)


# ---------------------------------------------------------------- routines in auto-verify

def _routine(db, count=3):
    task = governance.create(TaskCreate(title="Go to the gym", routine=Routine(kind="weekly", count=count)), 1, 1)
    db.query("UPDATE tasks SET verification=%s WHERE id=%s", (Json({"verifier": "whoop_workout"}), task["id"]))
    return task["id"]


def test_routines_are_verifiable(clean_db):
    tid = _routine(clean_db)
    assert [t["id"] for t in auto_verify.load_verifiable_tasks(clean_db)] == [tid]


def test_auto_verify_fills_a_routine_quota_one_day_at_a_time(clean_db):
    tid = _routine(clean_db, count=3)
    today = datetime.now(timezone.utc).date()
    monday = today + timedelta(days=7 - today.weekday())  # next week: all of it is after the task exists
    task = clean_db.query("SELECT * FROM tasks WHERE id=%s", (tid,))[0]

    def verify(day, workout):
        at = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=18)
        return auto_verify.record_verified_completion(task, "whoop_workout", 4, "lifted",
                                                      dict(source="whoop", external_id=workout,
                                                           meta={"duration_min": 40}), at)

    earned = [verify(monday + timedelta(days=i), f"w-{i}")["points_earned"] for i in range(3)]
    assert earned == [10, 10, 10]
    assert verify(monday, "w-extra")["message"] == "Already recorded"            # once a day
    assert verify(monday + timedelta(days=3), "w-3")["message"] == "Already recorded"  # quota met
    rows = _rows(clean_db, tid)
    assert len(rows) == 3 and {r["credit_state"] for r in rows} == {"verified"}
    assert all(r["check_in"]["target"] == 3 for r in rows)


def test_completion_time_back_dates_a_past_window():
    start, end = auto_verify.day_window(date(2026, 1, 5))
    now = datetime(2026, 1, 7, 3, tzinfo=timezone.utc)
    assert auto_verify.completion_time(start, end, now) == end.astimezone()
    current_start, current_end = auto_verify.day_window(now.astimezone().date())
    assert auto_verify.completion_time(current_start, current_end, now) == now


# ---------------------------------------------------------------- trust policy (Dokim static tier)

@pytest.mark.parametrize("source,quality,evidence,credit,verdict", [
    ("self_report", 3, None, "self_verified", "accepted"),
    ("verifier", 3, None, "verified", "accepted"),
    ("mcp", 3, WORKOUT, "verified", "accepted"),
    ("mcp", 3, None, "unverified", "needs_owner"),
    ("rest", 3, {**WORKOUT, "source": "manual_log"}, "unverified", "needs_owner"),
    ("mcp", 3, {**WORKOUT, "meta": {"duration_min": 10}}, "unverified", "needs_owner"),
    ("mcp", 5, WORKOUT, "unverified", "needs_owner"),
])
def test_judge(source, quality, evidence, credit, verdict):
    decision = dokim.judge(POLICY, source=source, quality=quality, evidence=evidence)
    assert (decision["credit_state"], decision["verdict"]) == (credit, verdict)


def test_policy_needs_policy_keys():
    assert dokim.policy_of({"verification": {"verifier": "whoop_workout"}}) is None
    assert dokim.policy_of({"verification": '{"accept": ["owner"]}'}) == {"accept": ["owner"]}
    with pytest.raises(dokim.Refused):
        dokim.admit({"accept": ["owner"]}, "mcp")
    dokim.admit(None, "mcp")


def test_an_agent_check_in_meeting_the_policy_is_verified(clean_db, monkeypatch):
    complete_task = _bridge(monkeypatch)
    ident, secret = connections.issue("remote-bot", ["check_in"])
    tid = _task(clean_db, verification=POLICY, recurring=True, pattern="daily")
    result = complete_task(secret, "r-1", tid, "lifted", evidence=CompletionEvidence(**WORKOUT))
    assert result["credit_state"] == "verified"
    row, = _rows(clean_db, tid)
    assert row["credit_state"] == "verified"
    assessment, = _assessments(clean_db, row["id"])
    assert (assessment["tier"], assessment["actor"]) == ("static", f"connection:{ident}")


def test_an_agent_check_in_without_evidence_waits_for_the_owner(clean_db, monkeypatch):
    complete_task = _bridge(monkeypatch)
    _, secret = connections.issue("remote-bot", ["check_in"])
    tid = _task(clean_db, verification=POLICY)
    assert complete_task(secret, "r-1", tid, "trust me")["credit_state"] == "unverified"
    row, = _rows(clean_db, tid)
    assert _assessments(clean_db, row["id"])[0]["verdict"] == "needs_owner"


def test_the_owner_attests_and_a_task_without_policy_stays_unverified(clean_db):
    with_policy = _task(clean_db, verification=POLICY)
    assert complete_task_record(with_policy, None)["credit_state"] == "self_verified"
    plain = _task(clean_db, title="Stretch")
    assert complete_task_record(plain, None)["credit_state"] == "unverified"
    assert _assessments(clean_db, _rows(clean_db, plain)[0]["id"]) == []


def test_a_policy_can_refuse_a_channel(clean_db, monkeypatch):
    complete_task = _bridge(monkeypatch)
    _, secret = connections.issue("remote-bot", ["check_in"])
    tid = _task(clean_db, verification={"accept": ["owner"]})
    with pytest.raises(HTTPException) as refused:
        complete_task(secret, "r-1", tid)
    assert refused.value.status_code == 403
    assert _rows(clean_db, tid) == []


@pytest.mark.asyncio
async def test_rest_check_in_carries_evidence_and_refusals(clean_db, monkeypatch):
    import httpx
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import build_server, http_app
    server = build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=http_app(server)), base_url="http://127.0.0.1:8765")
    _, secret = connections.issue("desk", ["check_in"])
    auth = {"Authorization": f"Bearer {secret}"}
    tid = _task(clean_db, verification=POLICY)
    closed = _task(clean_db, title="Owner only", verification={"accept": ["owner"]})
    async with server.session_manager.run(), client as http:
        done = await http.post(f"/api/tasks/{tid}/complete", headers=auth,
                               json={"notes": "45 min", "quality": 4, "evidence": WORKOUT})
        assert done.status_code == 200, done.text
        assert done.json()["credit_state"] == "verified"
        bad = await http.post(f"/api/tasks/{tid}/complete", headers=auth, json={"evidence": {"source": "Bad Source"}})
        assert bad.status_code == 422
        refused = await http.post(f"/api/tasks/{closed}/complete", headers=auth, json={})
        assert refused.status_code == 403 and "owner" in refused.json()["error"]
