"""Bhasa tests build a brand-new database on a local server (OMNI_TEST_SERVER_URL) and drop it."""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for extra in (REPO_ROOT, REPO_ROOT / "core", REPO_ROOT / "lib" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

SERVER = os.environ.get("OMNI_TEST_SERVER_URL")


@pytest.fixture()
def bhasa_dsn():
    if not SERVER:
        pytest.skip("OMNI_TEST_SERVER_URL is not set: no local Postgres to test against")
    import psycopg2
    from psycopg2.extensions import make_dsn, parse_dsn

    parts = parse_dsn(SERVER)
    host = parts.get("host", "")
    if host and not (host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")):
        raise pytest.UsageError("OMNI_TEST_SERVER_URL must be a local server")
    name = f"bhasa_test_{uuid.uuid4().hex[:10]}"
    admin = psycopg2.connect(SERVER)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'create database "{name}"')
    yield make_dsn(**{**parts, "dbname": name})
    with admin.cursor() as cur:
        cur.execute(f'drop database if exists "{name}" with (force)')
    admin.close()


@pytest.fixture()
def conn(bhasa_dsn):
    from bhasa import db

    c = db.connect(bhasa_dsn)
    assert db.migrate(c) == ["001_bhasa"]
    yield c
    c.close()


@pytest.fixture()
def no_machine_env(tmp_path, monkeypatch):
    """Keep this machine's omni-svc env files (and their secrets) out of any subprocess."""
    env_dir = tmp_path / "omni-env"
    env_dir.mkdir()
    monkeypatch.setenv("OMNI_ENV_DIR", str(env_dir))
    monkeypatch.setenv("OMNI_SVC", str(REPO_ROOT / "core" / "bin" / "omni-svc"))
    monkeypatch.setenv("BHASA_PYTHON", sys.executable)
    for key in ("BHASA_DATABASE_URL", "OMNI_DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    return env_dir
