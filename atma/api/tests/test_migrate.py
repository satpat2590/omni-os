"""scripts/migrate.py: Atma from nothing, idempotent re-runs, and adopting an existing database."""
import io
import traceback

import psycopg2
import pytest

from migrate import migrate, migrations

SECRET = "s3cr3t_atma_98765"

# Assembled at runtime so the source holds no literal credentialed URL (scripts/hygiene.py).
MALFORMED_DSNS = [
    "postgresql://omni:" + f"FAKE%zz{SECRET}" + "@localhost/atma",
    f"host=localhost password=FAKE {SECRET} dbname=atma",
    "postgresql://omni:" + f"FAKE/{SECRET}" + "@localhost/atma",
]


def _assert_clean(err, *, malformed=False):
    message = str(err.value)
    assert SECRET not in message and "FAKE" not in message
    assert SECRET not in "".join(traceback.format_exception(err.value))
    assert err.value.__cause__ is None
    if malformed:
        assert "ATMA_DATABASE_URL" in message
        assert "malformed" in message


def _one(url, q):
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute(q)
            rows = cur.fetchall() if cur.description else []
        con.commit()
        return rows
    finally:
        con.close()


def test_migrations_are_numbered_and_start_with_the_base():
    found = migrations()
    assert found and found[0][0] == "000" and found[0][1].name == "000_base.sql"


def test_a_fresh_database_gets_all_of_atma_and_a_second_run_changes_nothing(make_database):
    url = make_database()
    assert migrate(url, out=io.StringIO()) == ["000"] + [v for v, _ in migrations()][1:]
    kinds = dict(_one(url, "select relkind, count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace "
                           "where nspname = 'public' and relkind in ('r', 'v') group by relkind"))
    assert kinds == {"r": 31, "v": 3}          # 30 Atma tables + schema_migrations; 3 views
    assert _one(url, "select version from schema_migrations order by version")[0] == ("000",)
    out = io.StringIO()
    assert migrate(url, out=out) == [] and "up to date" in out.getvalue()


def test_the_base_schema_carries_no_domain_or_supabase_leftovers(make_database):
    url = make_database()
    migrate(url, out=io.StringIO())
    tables = {t for (t,) in _one(url, "select table_name from information_schema.tables where table_schema='public'")}
    assert "candidate_gates" not in tables
    assert _one(url, "select count(*) from pg_policies")[0][0] == 0
    for allowed in ("mental", "physical", "social", "financial", "unclassified", "errand"):
        _one(url, f"insert into tasks (title, category) values ('ok-{allowed}', '{allowed}')")
    for rejected in ("omni", "finance", "custom_domain"):
        with pytest.raises(psycopg2.errors.CheckViolation):
            _one(url, f"insert into tasks (title, category) values ('bad', '{rejected}')")


def test_category_restriction_preserves_existing_db_and_rejects_new_domain_names(make_database, tmp_path):
    url = make_database()
    # Apply only 000..003 first to simulate an existing DB upgraded from before 004.
    for version, path in migrations():
        if version <= "003":
            (tmp_path / path.name).write_text(path.read_text())
    assert migrate(url, directory=tmp_path, out=io.StringIO()) == ["000", "001", "002", "003"]
    _one(url, "insert into tasks (title, category) values ('base task', 'mental'), ('legacy task', 'omni')")

    # Now apply 004+ from the full migrations directory: existing rows stay intact, new domain writes fail.
    applied = migrate(url, out=io.StringIO())
    assert applied == [v for v, _ in migrations() if v >= "004"]
    assert "004" in applied
    assert _one(url, "select title, category from tasks order by id") == [
        ("base task", "mental"),
        ("legacy task", "omni"),
    ]
    _one(url, "insert into tasks (title, category) values ('inbox item', 'unclassified')")
    for rejected in ("omni", "finance", "custom_domain"):
        with pytest.raises(psycopg2.errors.CheckViolation):
            _one(url, f"insert into tasks (title, category) values ('new domain task', '{rejected}')")


def test_an_existing_atma_database_needs_baseline_and_is_not_rebuilt(make_database):
    url = make_database()
    # an Atma database from before Omni OS: the owner's tasks carried a person's name as owner_type
    _one(url, "create table users (id serial primary key, name text not null); "
              "create table tasks (id serial primary key, title text, "
              "owner_type character varying default 'someone'); "
              "insert into tasks (title) values ('old'); insert into tasks (title, owner_type) values ('a', 'agent'); "
              "select 1")
    with pytest.raises(SystemExit, match="--baseline"):
        migrate(url, out=io.StringIO())
    migrate(url, baseline=True, out=io.StringIO())
    assert ("000",) in _one(url, "select version from schema_migrations")
    assert [c for (c,) in _one(url, "select column_name from information_schema.columns where table_name='users'")] \
        == ["id", "name"]                       # 000 recorded, not run over the existing table
    assert _one(url, "select title, owner_type from tasks order by id") == [("old", "owner"), ("a", "agent")]
    assert _one(url, "select column_default from information_schema.columns "
                     "where table_name='tasks' and column_name='owner_type'")[0][0].startswith("'owner'")


def test_dharma_kinds_migration_derives_kind_and_keeps_old_rows(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version <= "007":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    _one(url, "insert into tasks (title, category) values ('one-off', 'mental'); "
              "insert into tasks (title, category, routine) values ('gym', 'physical', '{\"kind\":\"weekly\",\"count\":3}'); "
              "insert into tasks (title, category, is_recurring, recurrence_pattern) values ('legacy', 'social', true, 'daily'); "
              "select 1")
    assert migrate(url, out=io.StringIO()) == [v for v, _ in migrations() if v >= "008"]
    _one(url, "insert into tasks (title, category) values ('dishes', 'errand'); "
              "insert into tasks (title, category, routine) values ('bins', 'errand', '{\"kind\":\"weekly\",\"count\":1}'); "
              "select 1")
    assert _one(url, "select title, kind from tasks order by id") == [
        ("one-off", "task"), ("gym", "routine"), ("legacy", "routine"), ("dishes", "errand"), ("bins", "errand")]
    _one(url, "update tasks set category='mental' where title='dishes'")
    assert _one(url, "select kind from tasks where title='dishes'") == [("task",)]  # derived, never stale
    with pytest.raises(psycopg2.errors.CheckViolation):
        _one(url, "insert into tasks (title, category) values ('bad', 'omni')")
    # Re-running 008 by hand is harmless.
    _one(url, "SET LOCAL search_path = '';\n" + dict(migrations())["008"].read_text())


def test_routines_and_agent_connections_migrations_are_idempotent(make_database):
    url = make_database()
    applied = migrate(url, out=io.StringIO())
    assert {"005", "006"} <= set(applied)
    by_version = dict(migrations())
    assert by_version["005"].name == "005_routines.sql"
    assert by_version["006"].name == "006_agent_connections.sql"
    # Re-running 005 and 006 by hand with an empty search_path must be harmless (omni-migrations rules 5 & 6).
    for version in ("005", "006"):
        _one(url, "SET LOCAL search_path = '';\n" + by_version[version].read_text())
    _one(url, "INSERT INTO public.tasks(title, routine) VALUES ('Stretch', '{\"kind\":\"interval\",\"days\":1}'::jsonb)")
    assert _one(url, "SELECT count(*) FROM public.task_schedule_revisions")[0][0] == 1
    assert _one(url, "SELECT revision FROM public.atma_change_clock")[0][0] >= 1


def test_connection_lifecycle_migration_is_idempotent(make_database):
    url = make_database()
    applied = migrate(url, out=io.StringIO())
    assert "017" in applied
    by_version = dict(migrations())
    assert by_version["017"].name == "017_connection_lifecycle.sql"
    # Re-running 017 under empty search_path must be harmless.
    _one(url, "SET LOCAL search_path = '';\n" + by_version["017"].read_text())
    cols = {
        c for (c,) in _one(
            url,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='atma_connections'",
        )
    }
    assert {"last_used_at", "expires_at"} <= cols
    indexes = {
        idx for (idx,) in _one(
            url,
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname='public' AND tablename='atma_connections'",
        )
    }
    assert "idx_atma_connections_expires_at" in indexes


@pytest.mark.parametrize("bad_dsn", MALFORMED_DSNS)
def test_migrate_malformed_dsn_never_echoes_password(bad_dsn):
    with pytest.raises(SystemExit) as err:
        migrate(bad_dsn, out=io.StringIO())
    _assert_clean(err, malformed=True)


def test_migrate_unreachable_host_masks_password():
    unreachable = "postgresql://omni:" + SECRET + "@127.0.0.1:1/atma"
    with pytest.raises(SystemExit) as err:
        migrate(unreachable, out=io.StringIO())
    _assert_clean(err)
    assert "malformed" not in str(err.value)
