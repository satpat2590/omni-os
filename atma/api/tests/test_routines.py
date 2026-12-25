from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from main import app
from utils.dharma import complete_task_record
from utils import auth, governance
from utils.daily import run
from utils.data import TaskCreate
from utils.routines import Routine, progress, window


def test_boundaries_across_dst_and_anchor():
    zone = ZoneInfo("America/New_York")
    created = datetime(2026, 3, 6, 23, 30, tzinfo=zone)
    rule = dict(kind="interval", count=3, timezone=zone.key)
    start, end, target = window(rule, created, created + timedelta(days=2))
    assert (start.day, end.day, target) == (6, 9, 1)
    assert end.timestamp() - start.timestamp() == 71 * 3600
    assert progress(rule, created, end, [end - timedelta(seconds=1)])["can_check_in"]
    week = dict(kind="weekly", count=3, timezone=zone.key)
    assert not progress(week, created, created, [created])["can_check_in"]
    assert progress(week, created, created + timedelta(days=1), [created])["can_check_in"]
    assert window(week, created, end)[0] == end


@pytest.mark.parametrize("kind,count,zone", [("weekly",8,"UTC"), ("interval",0,"UTC"), ("weekly",1,"unknown")])
def test_invalid_rules(kind,count,zone):
    with pytest.raises(ValidationError):
        Routine(kind=kind,count=count,timezone=zone)


def test_concurrent_weekly_and_revision_history(clean_db):
    rule = Routine(kind="weekly",count=3,timezone="UTC")
    task = governance.create(TaskCreate(title="Go to the gym",routine=rule),1,1)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: complete_task_record(task["id"],None), range(2)))
    assert sorted(r["points_earned"] for r in results) == [0, 10]
    event, = clean_db.query("select * from task_completions")
    assert event["check_in"]["target"] == 3
    assert event["check_in"]["tag_ids"] == [task["classification"]["tag_id"]]
    governance.edit(task["id"],dict(title="Evening exercise", routine=Routine(kind="interval",count=2)))
    assert complete_task_record(task["id"],None)["points_earned"] == 0
    assert clean_db.query("select * from task_completions") == [event]
    revisions = clean_db.query("select routine from task_schedule_revisions order by id")
    assert [r["routine"]["count"] for r in revisions] == [3,2]


def test_full_weekly_target_mon_to_sun(clean_db, monkeypatch):
    from utils import dharma
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return clock
    monkeypatch.setattr(dharma, "datetime", Clock)
    clock = datetime(2027,1,4,12,tzinfo=timezone.utc)
    task = governance.create(TaskCreate(title="Practice guitar",routine=Routine(kind="weekly",count=3)),1,1)
    awards = []
    for offset in [0,1,3,5,7]:
        clock = datetime(2027,1,4+offset,12,tzinfo=timezone.utc)
        awards.append(complete_task_record(task["id"],None)["points_earned"])
    assert awards == [10,10,10,0,11]  # the kept week adds 10% to the next


def test_api_tag_and_schedule_edit_and_snapshot(clean_db, monkeypatch):
    monkeypatch.setenv("ATMA_AGENT_TOKEN","routine-owner")
    auth.load_agent_registry.cache_clear()
    client = TestClient(app,headers={"Authorization":"Bearer routine-owner"})
    tag = clean_db.query("insert into tags(name,category) values ('Climbing','physical') returning id")[0]["id"]
    rule = {"kind":"weekly","count":3,"timezone":"America/New_York"}
    result = client.post("/api/tasks",json=dict(title="Evening session",tag_id=tag,routine=rule))
    assert result.status_code == 200, result.text
    task = result.json()
    assert task["classification"]["tag_id"] == tag and task["routine"] == rule
    assert run()["classified"] == 0
    url = f"/api/tasks/{task['id']}"
    assert client.patch(url,json={"description":"Learn piano"}).status_code == 200
    report = run()
    assert report["classified"] == report["pending"] == 0
    assert client.post(url+"/complete",json={"notes":"Two routes"}).json()["points_earned"] == 10
    listed, = client.get("/api/tasks").json()
    assert listed["progress"]["done"] == 1 and listed["progress"]["target"] == 3
    changed = client.patch(url,json={"title":"Practice guitar","description":None,"tag_id":None,"routine":None}).json()
    assert changed["classification"]["path"] == ["Music","Guitar"] and not changed["is_recurring"]
    history = client.get("/api/completed").json()[0]
    assert history["check_in"]["title"] == "Evening session" and history["notes"] == "Two routes"
    assert history["task_title"] == "Evening session"
    assert history["check_in"]["tag_ids"] == [tag]
    assert history["check_in"]["tag_paths"] == [["Physical","Climbing"]]
    auth.load_agent_registry.cache_clear()


def test_native_task_edit_checkin_and_history(clean_db, monkeypatch, tmp_path):
    from pathlib import Path
    from types import SimpleNamespace
    import sys
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]/"scripts"))
    import desktop

    # Use the real native command handlers against this fixture's database.
    # Replace only installation settings and the pg_ctl availability probe.
    monkeypatch.setattr(desktop, "runtime_env", lambda: {})
    monkeypatch.setattr(desktop, "preflight", lambda: (None, tmp_path))
    monkeypatch.setattr(desktop.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(desktop, "REGISTRY", tmp_path/"registry")
    monkeypatch.setattr(desktop, "SETTINGS", tmp_path/"settings")
    monkeypatch.setattr(desktop.classifier, "public", lambda: {})
    rule = {"kind":"weekly","count":3,"timezone":"America/New_York"}
    snapshot = desktop.operation("add", {"title":"Go to the gym","routine":rule})
    task, = snapshot["tasks"]
    assert task["progress"]["target"] == 3 and task["labels"] == ["Physical → Movement"]
    snapshot = desktop.operation("complete", {"id":task["id"],"notes":"20 minutes"})
    assert snapshot["tasks"][0]["progress"]["done"] == 1
    assert not snapshot["tasks"][0]["progress"]["can_check_in"]
    assert snapshot["history"][0]["points"] == 10
    assert snapshot["history"][0]["notes"] == "20 minutes"
    tag = clean_db.query("insert into tags(name,category) values ('Recovery','physical') returning id")[0]["id"]
    snapshot = desktop.operation("edit", {"id":task["id"],"title":"Recovery session","tag_id":tag})
    assert snapshot["tasks"][0]["labels"] == ["Physical → Recovery"]
    assert snapshot["history"][0]["title"] == "Go to the gym"
    assert snapshot["history"][0]["check_in"]["tag_paths"] == [["Physical","Movement"]]
    assert snapshot["tasks"][0]["routine"] == rule
