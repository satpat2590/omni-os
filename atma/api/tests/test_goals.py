"""Dharma goals on disposable local Postgres databases."""
import io
import json
from pathlib import Path

import psycopg2
import pytest

from migrate import migrate, migrations
from utils import goals


def test_upgrade_and_replay(make_database, tmp_path):
    url = make_database()
    files = dict(migrations())
    for version, path in files.items():
        if version < "036":
            (tmp_path / path.name).symlink_to(path.resolve())
    migrate(url, directory=tmp_path, out=io.StringIO())
    conn = psycopg2.connect(url)
    try:
        with conn, conn.cursor() as cur:
            cur.execute("INSERT INTO public.users (id, name, user_type) VALUES (710, 'Existing', 'human')")
        assert migrate(url, out=io.StringIO())[0] == "036"
        with conn, conn.cursor() as cur:
            cur.execute("INSERT INTO public.goals (owner_id, title) VALUES (710, 'Learn')")
            cur.execute("SET LOCAL search_path = ''")
            cur.execute(files["036"].read_text())
            cur.execute("SELECT title FROM public.goals")
            assert cur.fetchall() == [("Learn",)]
    finally:
        conn.close()


def test_tree_swap_and_isolation(clean_db):
    db = clean_db
    gid = goals.create_goal(1, " Learn ")["id"]
    db.query("INSERT INTO tags (name, category, tree_id, node_id) VALUES ('Test', 'mental', 'old', 'root/a')")
    goals.anchor_goal(1, gid, "old", "root/a")
    db.query("DELETE FROM tags WHERE tree_id = 'old'")
    goals.anchor_goal(1, gid, "new", "root/a")
    goals.anchor_goal(1, gid, "new", "root/a", "supporting", "agent")
    assert goals.list_goals(2) == []
    for fn, args, kwargs in [
        (goals.get_goal, (), {}), (goals.update_goal, (), {"title": "Other"}),
        (goals.delete_goal, (), {}), (goals.archive_goal, (), {}),
        (goals.anchor_goal, ("new", "root/a"), {}), (goals.unanchor_goal, ("old", "root/a"), {}),
    ]:
        with pytest.raises(LookupError):
            fn(2, gid, *args, **kwargs)
    goal = goals.get_goal(1, gid)
    assert goal["title"] == "Learn"
    assert [(n["tree_id"], n["role"], n["source"]) for n in goal["anchors"]] == [
        ("new", "supporting", "agent"), ("old", "target", "manual")]
    goals.delete_goal(1, gid)
    assert db.query("SELECT * FROM goal_nodes") == []
    assert db.query("SELECT * FROM tasks") == []


@pytest.mark.parametrize("fields", [{"title": "  "}, {"status": "other"}, {"priority": "urgent"}, {}])
def test_invalid_updates(clean_db, fields):
    gid = goals.create_goal(1, "Learn")["id"]
    with pytest.raises(ValueError):
        goals.update_goal(1, gid, **fields)


def test_cli(clean_db, capsys, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]))
    monkeypatch.setenv("ATMA_OWNER_ID", "1")
    from atma import cli

    def run(*args, code=0):
        assert cli.main(["goals", *args, "--json"]) == code
        return json.loads(capsys.readouterr().out)

    gid = str(run("add", "Learn", "--priority", "primary")["id"])
    assert run("update", gid, "--status", "paused", "--description", "Read")["description"] == "Read"
    coords = ("--tree-id", "custom", "--node-id", "root/a")
    node = run("anchor", gid, *coords, "--source", "search")
    assert run("show", gid)["anchors"] == [node]
    assert run("unanchor", gid, *coords) == node
    assert "error" in run("unanchor", gid, *coords, code=1)
    assert run("archive", gid)["status"] == "archived"
    assert run("list", "--status", "paused") == []
    assert run("list")[0]["priority"] == "primary"
    assert clean_db.query("SELECT * FROM tasks") == []


@pytest.mark.parametrize("create", [True, False])
def test_anchor_database_failure_rolls_back_entire_batch(clean_db, create):
    gid = goals.create_goal(1, "Existing")["id"]
    goals.anchor_goal(1, gid, "one", "original")
    before = goals.list_goals(1)
    clean_db.query("ALTER TABLE public.goal_nodes ADD CONSTRAINT reject_last CHECK (node_id <> 'last')")
    try:
        batch = [{"tree_id": "one", "node_id": n} for n in ("first", "last")]
        with pytest.raises(psycopg2.errors.CheckViolation):
            if create:
                goals.create_goal(1, "New", anchors=batch)
            else:
                goals.replace_goal_anchors(1, gid, "one", batch)
        assert goals.list_goals(1) == before
    finally:
        clean_db.query("ALTER TABLE public.goal_nodes DROP CONSTRAINT reject_last")


def test_clear_anchors_scoped_to_owner_and_tree(clean_db):
    gid = goals.create_goal(1, "Existing")["id"]
    goals.anchor_goal(1, gid, "one", "shared")
    other = goals.anchor_goal(1, gid, "two", "shared")
    with pytest.raises(LookupError):
        goals.replace_goal_anchors(2, gid, "one", [])
    assert len(goals.get_goal(1, gid)["anchors"]) == 2
    assert goals.replace_goal_anchors(1, gid, "one", [])["anchors"] == [other]
