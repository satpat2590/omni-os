"""Tests for Bhasa's database helper, migration schema constraints, and CLI."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import psycopg2
import pytest

from bhasa import db

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN = REPO_ROOT / "bhasa" / "bin" / "bhasa"


def _seed_sample_data(conn) -> None:
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into bhasa.packs (pack_id, locale, version, content_hash, title, manifest)
                values (%s, %s, %s, %s, %s, %s::jsonb)
                """,
                ("ja", "ja", "1.0.0", "sha256:abc123", "Japanese Starter", '{"scripts": ["hiragana", "kanji"]}'),
            )
            cur.execute(
                """
                insert into bhasa.items (pack_id, item_id, kind, level, soul_tree_node, payload)
                values
                    ('ja', 'kanji.matsu', 'script', 'n5', 'mental/languages/japanese/kanji', '{"char":"待"}'::jsonb),
                    ('ja', 'morph.causative', 'morphology', 'n4', 'mental/languages/japanese/grammar', '{"form":"causative"}'::jsonb)
                """
            )
            cur.execute(
                """
                insert into bhasa.fsrs_state
                    (owner_id, pack_id, item_id, modality, stability, difficulty, reps, lapses, state)
                values ('default', 'ja', 'kanji.matsu', 'writing', 2.5, 5.2, 1, 0, 'learning')
                """
            )
            cur.execute(
                """
                insert into bhasa.sessions
                    (session_id, owner_id, pack_id, dharma_task_id, modality, item_count, correct_count)
                values ('sess-1', 'default', 'ja', 42, 'writing', 3, 1)
                """
            )
            cur.execute(
                """
                insert into bhasa.attempts
                    (session_id, owner_id, pack_id, item_id, modality, expected, response,
                     correct, rating, hint_used, latency_ms, error_tags, confused_with)
                values
                    ('sess-1', 'default', 'ja', 'kanji.matsu', 'writing', '待', '待',
                     true, 3, false, 1200, '{}', null),
                    ('sess-1', 'default', 'ja', 'kanji.matsu', 'writing', '待', '持',
                     false, 1, false, 2400, '{stroke_order,radical}', 'kanji.motsu'),
                    ('sess-1', 'default', 'ja', 'morph.causative', 'writing', '食べさせる', '食べれる',
                     false, 1, true, 3100, '{radical,conjugation}', null)
                """
            )
            cur.execute(
                """
                insert into bhasa.focus_pins
                    (owner_id, pack_id, target_kind, target_id, reason, source, active)
                values ('default', 'ja', 'error_tag', 'radical', 'Practice hand vs step radical', 'guide', true)
                """
            )
            cur.execute(
                """
                insert into bhasa.mined_sentences
                    (owner_id, pack_id, source_ref, sentence, reading, translation, target_item_id)
                values ('default', 'ja', 'reader:1', '待ってください。', 'まってください。', 'Please wait.', 'kanji.matsu')
                """
            )


def _run_cli(args: list[str], env_dir: Path, dsn_url: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("BHASA_DATABASE_URL", None)
    env.pop("OMNI_DATABASE_URL", None)
    env.update({
        "HOME": str(env_dir),
        "OMNI_ENV_DIR": str(env_dir),
        "OMNI_SVC": str(REPO_ROOT / "core" / "bin" / "omni-svc"),
        "BHASA_PYTHON": os.environ.get("BHASA_PYTHON") or str(Path(os.sys.executable)),
    })
    if dsn_url is not None:
        env["BHASA_DATABASE_URL"] = dsn_url
    return subprocess.run([str(BIN), *args], capture_output=True, text=True, env=env, check=False)


def test_dsn_resolution_and_password_redaction():
    assert db.dsn({"BHASA_DATABASE_URL": "postgres://a", "OMNI_DATABASE_URL": "postgres://b"}) == "postgres://a"
    assert db.dsn({"OMNI_DATABASE_URL": "postgres://b"}) == "postgres://b"
    with pytest.raises(db.BhasaDBError):
        db.dsn({})

    secret = "s3cr3t-pass-value"
    url = f"postgresql://user:{secret}@127.0.0.1:5432/db"
    redacted = db._safe_reason(psycopg2.OperationalError(f"failed with {secret}"), url)
    assert secret not in redacted
    assert "***" in redacted

    malformed = db._safe_reason(psycopg2.ProgrammingError(f"invalid dsn {secret}"), url)
    assert secret not in malformed
    assert "malformed" in malformed


def test_migrations_apply_and_are_idempotent(bhasa_dsn):
    c = db.connect(bhasa_dsn)
    try:
        assert db.applied(c) == set()
        assert db.migrate(c, dry_run=True) == ["001_bhasa"]
        with pytest.raises(db.BhasaDBError):
            db.require_current(c)

        assert db.migrate(c) == ["001_bhasa"]
        assert db.applied(c) == {"001_bhasa"}
        assert db.migrate(c) == []
        db.require_current(c)
    finally:
        c.close()


def test_schema_constraints_and_diagnostics_view(conn):
    _seed_sample_data(conn)

    with conn.cursor() as cur:
        cur.execute(
            """
            select total_attempts, correct_attempts, hint_attempts, accuracy
            from bhasa.error_diagnostics
            where owner_id = 'default' and pack_id = 'ja' and modality = 'writing'
            """
        )
        total, correct, hints, accuracy = cur.fetchone()
    conn.rollback()
    assert (total, correct, hints) == (3, 1, 1)
    assert float(accuracy) == 33.3

    with pytest.raises(psycopg2.errors.CheckViolation):
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "insert into bhasa.items (pack_id, item_id, kind) values ('ja', 'bad.item', 'invalid_kind')"
                )

    with pytest.raises(psycopg2.errors.CheckViolation):
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into bhasa.fsrs_state (owner_id, pack_id, item_id, modality, state)
                    values ('default', 'ja', 'kanji.matsu', 'reading', 'bogus_state')
                    """
                )

    with pytest.raises(psycopg2.errors.CheckViolation):
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into bhasa.attempts
                        (session_id, owner_id, pack_id, item_id, modality, correct, rating)
                    values ('sess-1', 'default', 'ja', 'kanji.matsu', 'writing', true, 5)
                    """
                )


def test_cli_end_to_end_json(bhasa_dsn, no_machine_env):
    r = _run_cli(["status", "--json"], no_machine_env, bhasa_dsn)
    assert r.returncode == 1, r.stderr
    assert json.loads(r.stdout)["schema"] == "missing"

    r = _run_cli(["migrate", "--dry-run", "--json"], no_machine_env, bhasa_dsn)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"pending": ["001_bhasa"]}

    r = _run_cli(["migrate", "--json"], no_machine_env, bhasa_dsn)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"applied": ["001_bhasa"]}

    r = _run_cli(["status", "--json"], no_machine_env, bhasa_dsn)
    assert r.returncode == 0, r.stderr
    status = json.loads(r.stdout)
    assert status["schema"] == "current"
    assert status["counts"]["packs"] == 0

    c = db.connect(bhasa_dsn)
    try:
        _seed_sample_data(c)
    finally:
        c.close()

    r = _run_cli(["status", "--json"], no_machine_env, bhasa_dsn)
    assert r.returncode == 0, r.stderr
    counts = json.loads(r.stdout)["counts"]
    assert counts == {
        "packs": 1,
        "items": 2,
        "fsrs_cards": 1,
        "sessions": 1,
        "attempts": 3,
        "active_pins": 1,
        "mined_sentences": 1,
    }

    r = _run_cli(["packs", "--json"], no_machine_env, bhasa_dsn)
    assert r.returncode == 0, r.stderr
    packs = json.loads(r.stdout)
    assert len(packs) == 1
    assert packs[0]["pack_id"] == "ja"
    assert packs[0]["item_count"] == 2

    r = _run_cli(["sessions", "--json"], no_machine_env, bhasa_dsn)
    assert r.returncode == 0, r.stderr
    sessions = json.loads(r.stdout)
    assert len(sessions) == 1
    assert sessions[0]["session_id"] == "sess-1"
    assert sessions[0]["dharma_task_id"] == 42

    r = _run_cli(["diagnostics", "--pack", "ja", "--json"], no_machine_env, bhasa_dsn)
    assert r.returncode == 0, r.stderr
    diag = json.loads(r.stdout)
    assert len(diag["modalities"]) == 1
    assert diag["modalities"][0]["total_attempts"] == 3
    assert diag["modalities"][0]["correct_attempts"] == 1
    assert diag["top_error_tags"][0] == {"pack_id": "ja", "tag": "radical", "count": 2}
    assert diag["confused_pairs"] == [
        {"pack_id": "ja", "item_id": "kanji.matsu", "confused_with": "kanji.motsu", "count": 1}
    ]
    assert len(diag["active_pins"]) == 1
    assert diag["active_pins"][0]["target_id"] == "radical"
