"""Regression tests for OMNI-49: migrate.py seeds the owner user row for fresh databases."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys

import psycopg2
import pytest

from migrate import migrate, owner_id

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.cli import main as cli_main  # noqa: E402

ATMA_BIN = REPO_ROOT / "atma" / "bin" / "atma"


def _query(url: str, sql: str, params=()):
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if cur.description else []
        con.commit()
        return rows
    finally:
        con.close()


def _run_atma_bin(args: list[str], *, env_extra: dict[str, str]) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.pop("ATMA_OWNER_ID", None)
    env["ATMA_PYTHON"] = sys.executable
    env["OMNI_SVC"] = "/usr/bin/env"
    env.update(env_extra)
    return subprocess.run(
        [str(ATMA_BIN), *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_fresh_migrate_seeds_default_owner_and_advances_sequence(make_database, monkeypatch):
    monkeypatch.delenv("ATMA_OWNER_ID", raising=False)
    url = make_database()

    applied = migrate(url, out=io.StringIO())
    assert "000" in applied
    assert _query(url, "SELECT id, name, user_type FROM public.users ORDER BY id") == [
        (1, "Me", "human"),
    ]

    next_id = _query(url, "INSERT INTO public.users (name) VALUES ('Helper') RETURNING id")[0][0]
    assert next_id == 2


def test_fresh_migrate_respects_custom_atma_owner_id(make_database, monkeypatch):
    monkeypatch.setenv("ATMA_OWNER_ID", "7")
    url = make_database()

    migrate(url, out=io.StringIO())
    assert _query(url, "SELECT id, name, user_type FROM public.users ORDER BY id") == [
        (7, "Me", "human"),
    ]

    next_id = _query(url, "INSERT INTO public.users (name) VALUES ('Helper') RETURNING id")[0][0]
    assert next_id > 7


def test_migrate_rerun_is_idempotent_and_preserves_existing_owner_and_sequence(make_database, monkeypatch):
    monkeypatch.delenv("ATMA_OWNER_ID", raising=False)
    url = make_database()
    migrate(url, out=io.StringIO())

    _query(url, "UPDATE public.users SET name = 'Custom Owner' WHERE id = 1")
    _query(url, "SELECT pg_catalog.setval(pg_catalog.pg_get_serial_sequence('public.users', 'id'), 15, true)")

    out = io.StringIO()
    assert migrate(url, out=out) == []
    assert "up to date" in out.getvalue()
    assert _query(url, "SELECT id, name, user_type FROM public.users ORDER BY id") == [
        (1, "Custom Owner", "human"),
    ]

    next_id = _query(url, "INSERT INTO public.users (name) VALUES ('Helper') RETURNING id")[0][0]
    assert next_id == 16


def test_migrate_with_custom_owner_id_when_default_name_exists_avoids_name_collision(make_database, monkeypatch):
    monkeypatch.delenv("ATMA_OWNER_ID", raising=False)
    url = make_database()
    migrate(url, out=io.StringIO())

    monkeypatch.setenv("ATMA_OWNER_ID", "7")
    assert migrate(url, out=io.StringIO()) == []
    rows = _query(url, "SELECT id, name FROM public.users ORDER BY id")
    assert rows == [(1, "Me"), (7, "Owner 7")]

    next_id = _query(url, "INSERT INTO public.users (name) VALUES ('Helper') RETURNING id")[0][0]
    assert next_id > 7


def test_migrate_status_does_not_seed_owner(make_database, monkeypatch):
    monkeypatch.delenv("ATMA_OWNER_ID", raising=False)
    url = make_database()
    migrate(url, out=io.StringIO())
    _query(url, "DELETE FROM public.users")

    out = io.StringIO()
    assert migrate(url, status=True, out=out) == []
    assert _query(url, "SELECT id, name FROM public.users") == []

    # A real migrate run re-seeds the missing owner row.
    assert migrate(url, out=io.StringIO()) == []
    assert _query(url, "SELECT id, name FROM public.users") == [(1, "Me")]


@pytest.mark.parametrize("raw", ["0", "-3", "not-an-int", ""])
def test_owner_id_rejects_invalid_values(raw, monkeypatch):
    monkeypatch.setenv("ATMA_OWNER_ID", raw)
    with pytest.raises(ValueError, match="ATMA_OWNER_ID"):
        owner_id()


def test_fresh_migrated_db_supports_atma_add_task_default_owner(make_database, monkeypatch, capsys):
    from utils.db import db

    url = make_database()
    monkeypatch.setenv("ATMA_DATABASE_URL", url)
    monkeypatch.delenv("ATMA_OWNER_ID", raising=False)
    try:
        assert cli_main(["migrate", "--json"]) == 0
        migrated = json.loads(capsys.readouterr().out)
        assert "000" in migrated["applied"]

        assert cli_main(["add-task", "Practice scales", "--category", "mental", "--json"]) == 0
        created = json.loads(capsys.readouterr().out)
        assert created["title"] == "Practice scales"
        assert created["assigned_to"] == 1
        assert created["created_by"] == 1
        assert _query(url, "SELECT title, assigned_to, created_by FROM public.tasks WHERE id = %s", (created["id"],)) == [
            ("Practice scales", 1, 1),
        ]
    finally:
        db.close()


def test_fresh_migrated_db_supports_atma_bin_add_task_with_custom_owner(make_database):
    url = make_database()
    env = {"ATMA_DATABASE_URL": url, "ATMA_OWNER_ID": "7"}

    mig = _run_atma_bin(["migrate", "--json"], env_extra=env)
    assert mig.returncode == 0, mig.stderr
    assert "000" in json.loads(mig.stdout)["applied"]

    added = _run_atma_bin(
        ["add-task", "Review architecture notes", "--category", "mental", "--json"],
        env_extra=env,
    )
    assert added.returncode == 0, added.stderr
    task = json.loads(added.stdout)
    assert task["title"] == "Review architecture notes"
    assert task["assigned_to"] == 7
    assert task["created_by"] == 7
    assert _query(url, "SELECT id, name FROM public.users ORDER BY id") == [(7, "Me")]
