"""scripts/migrate.py: Atma from nothing, idempotent re-runs, and adopting an existing database."""
import io

import psycopg2
import pytest

from migrate import migrate, migrations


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
    assert kinds == {"r": 54, "v": 3}          # 53 Atma tables + schema_migrations; 3 views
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


def test_oauth_clients_migration_is_idempotent(make_database):
    url = make_database()
    applied = migrate(url, out=io.StringIO())
    assert "030" in applied
    by_version = dict(migrations())
    assert by_version["030"].name == "030_oauth_clients.sql"
    _one(url, "SET LOCAL search_path = '';\n" + by_version["030"].read_text())
    tables = {
        name for (name,) in _one(
            url,
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_name LIKE 'atma_oauth_%'",
        )
    }
    assert tables == {"atma_oauth_clients", "atma_oauth_requests", "atma_oauth_codes"}


def test_classification_path_backfill_migration(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version <= "024":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    _one(url, """
        INSERT INTO public.tags(name, category) VALUES ('Languages', 'mental');
        INSERT INTO public.tags(name, category, parent_tag_id)
            SELECT 'Japanese', 'mental', id FROM public.tags WHERE name = 'Languages';
        INSERT INTO public.tasks(title, category, classification) VALUES
          ('Manual link', 'mental', jsonb_build_object(
              'method', 'manual', 'tag_id', (SELECT id FROM public.tags WHERE name = 'Japanese'),
              'path', '[]'::jsonb)),
          ('No tag', 'unclassified', '{"method":"pending","tag_id":null,"path":[]}'::jsonb),
          ('Path kept', 'mental', jsonb_build_object(
              'method', 'hierarchical', 'tag_id', (SELECT id FROM public.tags WHERE name = 'Japanese'),
              'path', '["Kept"]'::jsonb)),
          ('Missing tag', 'mental', '{"method":"manual","tag_id":999999,"path":[]}'::jsonb)
    """)

    applied = migrate(url, out=io.StringIO())
    assert "025" in applied
    paths = {title: path for title, path in _one(
        url, "SELECT title, classification->'path' FROM public.tasks ORDER BY title")}
    assert paths == {
        "Manual link": ["Languages", "Japanese"],
        "Missing tag": [],
        "No tag": [],
        "Path kept": ["Kept"],
    }
    # The backfill is safe to run by hand and makes no second change.
    _one(url, "SET LOCAL search_path = '';\n" + dict(migrations())["025"].read_text())
    assert _one(url, "SELECT classification->'path' FROM public.tasks WHERE title = 'Manual link'") == [
        (["Languages", "Japanese"],)
    ]


def test_calendar_upgrade_preserves_existing_deadlines(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version < "028":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    _one(url, "insert into tasks(title, category, due_date) values ('Read', 'mental', '2027-01-02 14:30Z')")
    migrate(url, out=io.StringIO())
    assert _one(url, "select scheduled_on, due_date = '2027-01-02 14:30Z' from tasks") == [(None, True)]
    _one(url, "SET LOCAL search_path = '';\n" + dict(migrations())["028"].read_text())


def test_mastery_migration_is_idempotent_and_upgrades_an_existing_db(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version < "032":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    _one(url, "insert into tasks (title, category) values ('Practice hiragana', 'mental')")
    applied = migrate(url, out=io.StringIO())
    assert "032" in applied and "033" in applied
    tables = {t for (t,) in _one(url, "select table_name from information_schema.tables where table_schema='public'")}
    assert {"mastery_attempts", "mastery_assessments", "mastery_projections", "curriculum_session_claims",
            "placement_opt_outs", "agent_quiz_sessions", "mastery_objective_projections"} <= tables
    assert _one(url, "select title from tasks") == [("Practice hiragana",)]
    _one(url, "SET LOCAL search_path = '';\n" + dict(migrations())["032"].read_text())
    _one(url, "SET LOCAL search_path = '';\n" + dict(migrations())["033"].read_text())


def test_passkey_migration_preserves_existing_invites(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version < "031":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    _one(url, "INSERT INTO public.atma_connection_invites(id,name,permissions,code_digest,expires_at) "
              "VALUES (gen_random_uuid(),'legacy',ARRAY['read'],'digest',now()+interval '15 minutes')")
    applied = migrate(url, out=io.StringIO())
    assert applied[0] == "031" and "032" in applied and "033" in applied and "034" in applied and "035" in applied
    _one(url, "SET LOCAL search_path = '';\n" + dict(migrations())["031"].read_text())
    assert _one(url, "SELECT name,passkey_only FROM public.atma_connection_invites") == [("legacy", False)]
    tables = {t for (t,) in _one(url, "select table_name from information_schema.tables where table_schema='public'")}
    assert {"atma_passkeys", "atma_browser_sessions"} <= tables


def test_verification_authorship_is_explicit_after_upgrade(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version < "034":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    old = _one(url, "INSERT INTO public.verifications DEFAULT VALUES RETURNING created_by")
    assert old[0][0]
    assert "034" in migrate(url, out=io.StringIO())
    _one(url, "SET LOCAL search_path = '';\n" + dict(migrations())["034"].read_text())
    _one(url, "INSERT INTO public.verifications DEFAULT VALUES")
    _one(url, "INSERT INTO public.verifications(created_by) VALUES ('Study guide')")
    assert _one(url, "SELECT created_by FROM public.verifications ORDER BY id") == old + [(None,), ("Study guide",)]


def test_recent_completions_index_upgrades_an_existing_db_and_serves_history_order(make_database, tmp_path):
    url = make_database()
    for version, path in migrations():
        if version < "037":
            (tmp_path / path.name).write_text(path.read_text())
    migrate(url, directory=tmp_path, out=io.StringIO())
    _one(url, "insert into tasks (title, category) values ('Practice hiragana', 'mental')")
    _one(url, "insert into task_completions (task_id, completed_at) select id, now() from tasks")
    assert "037" in migrate(url, out=io.StringIO())
    plan = _one(url, "SET LOCAL enable_seqscan = off; SET LOCAL enable_sort = off; "
                     "explain select id from task_completions order by completed_at desc, id desc limit 50")
    assert "task_completions_recent_idx" in " ".join(line for (line,) in plan)
    _one(url, "SET LOCAL search_path = '';\n" + dict(migrations())["037"].read_text())
    assert _one(url, "select count(*) from task_completions") == [(1,)]
