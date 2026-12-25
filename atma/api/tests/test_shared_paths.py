"""The CLI reads and archives tasks the way the bridge does (OMNI-335)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "atma/mcp")]
from atma import cli as atma_cli  # noqa: E402
import local_server as bridge  # noqa: E402
from utils import connections, governance  # noqa: E402
from utils.data import TaskCreate  # noqa: E402
from utils.dharma import complete_task_record  # noqa: E402
from utils.routines import Routine  # noqa: E402


@pytest.fixture
def cli(clean_db, monkeypatch, capsys):
    monkeypatch.setenv("ATMA_OWNER_ID", "1")

    def run(*argv):
        code = atma_cli.main([*argv, "--json"])
        captured = capsys.readouterr()
        return code, json.loads(captured.out) if code == 0 else captured.out + captured.err
    return run


def _routine(title="Run 3x a week"):
    return governance.create(
        TaskCreate(title=title, routine=Routine(kind="weekly", count=3, timezone="UTC")), 1, 1)


def test_cli_list_is_the_bridge_list_plus_tags(clean_db, cli):
    clean_db.query("insert into users (id, name, user_type) values (2, 'Other', 'human')")
    run = _routine()
    theirs = governance.create(TaskCreate(title="Practice piano"), 2, 2)
    legacy = governance.create(TaskCreate(title="Stretch hips"), None, None)
    complete_task_record(run["id"], None)

    _, credential = connections.issue("reader", ["read"])
    code, listed = cli("task", "list")
    assert code == 0
    assert [t["id"] for t in listed] == [run["id"], legacy["id"]]
    assert theirs["id"] not in [t["id"] for t in listed]
    assert (listed[0]["progress"]["done"], listed[0]["progress"]["target"]) == (1, 3)
    for task in listed:
        assert isinstance(task.pop("tags"), list)
    assert listed == bridge.list_tasks(credential)


def test_cli_list_filters_and_all(clean_db, cli):
    run, one_off = _routine(), governance.create(TaskCreate(title="Practice piano", category="mental"), 1, 1)
    assert [t["id"] for t in cli("task", "list", "--kind", "routine")[1]] == [run["id"]]
    assert [t["id"] for t in cli("task", "list", "--category", "mental")[1]] == [one_off["id"]]
    governance.edit(one_off["id"], {"is_active": False})
    assert [t["id"] for t in cli("task", "list")[1]] == [run["id"]]
    assert [t["id"] for t in cli("task", "list", "--all")[1]] == [run["id"], one_off["id"]]


def test_cli_archive_goes_through_governance_and_can_be_repeated(clean_db, cli, monkeypatch):
    seen = []
    real = governance.edit
    monkeypatch.setattr(governance, "edit", lambda *a, **kw: seen.append((a, kw)) or real(*a, **kw))
    task = _routine()
    for _ in range(2):
        code, archived = cli("task", "archive", str(task["id"]))
        assert (code, archived["id"], archived["is_active"]) == (0, task["id"], False)
    assert seen[0] == ((task["id"], {"is_active": False}), {"owner": 1, "reporter": "cli"})


def test_cli_archive_leaves_another_owners_task_alone(clean_db, cli):
    clean_db.query("insert into users (id, name, user_type) values (2, 'Other', 'human')")
    theirs = governance.create(TaskCreate(title="Practice piano"), 2, 2)
    code, error = cli("task", "archive", str(theirs["id"]))
    assert code != 0 and "not found" in error
    assert clean_db.query("select is_active from tasks where id=%s", (theirs["id"],))[0]["is_active"] is True


def _seed_owners(clean_db):
    clean_db.query("insert into users (id, name, user_type) values (2, 'Other', 'human')")
    mine = governance.create(TaskCreate(title="Mine"), 1, 1)
    theirs = governance.create(TaskCreate(title="Theirs"), 2, 2)
    legacy = governance.create(TaskCreate(title="Legacy"), None, None)
    return mine, theirs, legacy


def test_cli_show_scopes_to_the_current_owner(clean_db, cli):
    mine, theirs, legacy = _seed_owners(clean_db)
    code, shown = cli("task", "show", str(mine["id"]))
    assert code == 0 and shown["id"] == mine["id"]
    code, error = cli("task", "show", str(theirs["id"]))
    assert code != 0 and "not found" in error
    code, shown = cli("task", "show", str(legacy["id"]))
    assert code == 0 and shown["id"] == legacy["id"]


def test_cli_edit_scopes_to_the_current_owner(clean_db, cli):
    mine, theirs, legacy = _seed_owners(clean_db)
    code, edited = cli("task", "edit", str(mine["id"]), "--title", "Mine updated")
    assert code == 0 and edited["title"] == "Mine updated"
    code, error = cli("task", "edit", str(theirs["id"]), "--title", "Stolen")
    assert code != 0 and "not found" in error
    assert clean_db.query("select title from tasks where id=%s", (theirs["id"],))[0]["title"] == "Theirs"
    code, edited = cli("task", "edit", str(legacy["id"]), "--title", "Legacy updated")
    assert code == 0 and edited["title"] == "Legacy updated"


def test_cli_complete_scopes_to_the_current_owner(clean_db, cli):
    mine, theirs, legacy = _seed_owners(clean_db)
    code, done = cli("task", "complete", str(mine["id"]))
    assert code == 0 and done["task_id"] == mine["id"]
    code, error = cli("task", "complete", str(theirs["id"]))
    assert code != 0 and "not found" in error.lower()
    assert clean_db.query("select is_active from tasks where id=%s", (theirs["id"],))[0]["is_active"] is True
    assert clean_db.query("select count(*) as n from task_completions where task_id=%s", (theirs["id"],))[0]["n"] == 0
    code, done = cli("task", "complete", str(legacy["id"]))
    assert code == 0 and done["task_id"] == legacy["id"]
