"""Postgres + CLI end-to-end tests for Bhasa pack sync, drill queue, and diagnostics."""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bhasa import db
from bhasa.engine import diagnostics, packs

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN = REPO_ROOT / "bhasa" / "bin" / "bhasa"


def _run_cli(args: list[str], env_dir: Path, dsn_url: str | None = None) -> subprocess.CompletedProcess[str]:
    # Start from os.environ so CI Postgres auth vars (e.g. PGPASSWORD) reach the subprocess.
    env = dict(os.environ)
    env.pop("BHASA_DATABASE_URL", None)
    env.pop("OMNI_DATABASE_URL", None)
    env.update({
        "HOME": str(env_dir),
        "OMNI_ENV_DIR": str(env_dir),
        "OMNI_SVC": str(REPO_ROOT / "core" / "bin" / "omni-svc"),
        "BHASA_PYTHON": os.environ.get("BHASA_PYTHON") or str(os.sys.executable),
    })
    if dsn_url is not None:
        env["BHASA_DATABASE_URL"] = dsn_url
    return subprocess.run([str(BIN), *args], capture_output=True, text=True, env=env, check=False)


def test_sync_packs_idempotent_and_preserves_learner_state(conn):
    first = packs.sync_packs_dir(conn)
    assert {r["pack_id"] for r in first} == {"hi", "ja"}

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into bhasa.fsrs_state
                    (owner_id, pack_id, item_id, modality, stability, difficulty, reps, lapses, state, last_review_at, due_at)
                values
                    ('default', 'ja', 'hira.a', 'writing', 14.0, 4.5, 4, 0, 'review', %s, %s),
                    ('default', 'ja', 'kanji.matsu', 'writing', 2.0, 6.0, 2, 1, 'relearning', %s, %s)
                """,
                (now - timedelta(days=5), now + timedelta(days=9), now - timedelta(days=2), now - timedelta(hours=1)),
            )
            cur.execute(
                """
                insert into bhasa.sessions (session_id, owner_id, pack_id, modality, item_count, correct_count)
                values ('sess-eng', 'default', 'ja', 'writing', 2, 1)
                """
            )
            cur.execute(
                """
                insert into bhasa.attempts
                    (session_id, owner_id, pack_id, item_id, modality, correct, error_tags, confused_with)
                values
                    ('sess-eng', 'default', 'ja', 'hira.a', 'writing', true, '{}', null),
                    ('sess-eng', 'default', 'ja', 'kanji.matsu', 'writing', false, '{radical,stroke_order}', 'kanji.motsu')
                """
            )

    # Re-syncing packs must not clobber learner state or attempts.
    second = packs.sync_packs_dir(conn)
    assert {r["pack_id"] for r in second} == {"hi", "ja"}

    profile = diagnostics.build_error_profile(conn, owner_id="default", pack_id="ja", now=now)
    assert profile["known_item_ids"] == ["hira.a"]
    assert profile["due_count"] == 1
    assert profile["confused_pairs"] == [
        {"pack_id": "ja", "item_id": "kanji.matsu", "confused_with": "kanji.motsu", "count": 1}
    ]
    assert profile["weak_items"][0]["item_id"] == "kanji.matsu"
    assert profile["weak_items"][0]["misses"] == 1
    levels = {h["level"]: h for h in profile["exam_readiness_hint"]}
    assert levels["n5"]["stable_items"] == 1
    assert levels["n5"]["ready_for_atma_exam"] is False
    assert "Atma Level Exam" in levels["n5"]["note"]


def test_pack_upgrade_preserves_item_ids_and_fsrs_schedules(conn):
    # Simulate an older v1.0.0 subset of the ja pack already synced with active FSRS state.
    ja_v11 = packs.load_pack(packs.PACKS_DIR / "ja" / "pack.yaml")
    ja_v10 = {
        k: v
        for k, v in ja_v11.items()
        if k not in ("lessons", "roadmap", "content_hash")
    }
    ja_v10["version"] = "1.0.0"
    ja_v10["items"] = [i for i in ja_v11["items"] if i["item_id"] in {"hira.a", "vocab.mizu", "audio.ohayou"}]
    packs.sync_pack_to_db(conn, ja_v10)

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    due = now + timedelta(days=12)
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into bhasa.fsrs_state
                    (owner_id, pack_id, item_id, modality, stability, difficulty, reps, lapses, state, last_review_at, due_at)
                values
                    ('default', 'ja', 'hira.a', 'writing', 18.5, 4.2, 5, 0, 'review', %s, %s),
                    ('default', 'ja', 'vocab.mizu', 'practice', 9.0, 5.1, 3, 0, 'review', %s, %s)
                """,
                (now - timedelta(days=3), due, now - timedelta(days=2), due),
            )
            cur.execute(
                """
                insert into bhasa.mined_sentences
                    (owner_id, pack_id, source_ref, sentence, reading, translation, target_item_id)
                values
                    ('default', 'ja', 'passage.asagohan', '水を飲みます。', 'みずをのみます。', 'I drink water.', 'vocab.mizu')
                """
            )

    # Upgrade to v1.1.0 shipped packs.
    packs.sync_packs_dir(conn)

    with conn.cursor() as cur:
        cur.execute("select version, manifest from bhasa.packs where pack_id = 'ja'")
        ver, manifest = cur.fetchone()
        assert ver == "1.1.0"
        assert manifest["language"]["name"] == "Japanese"
        assert len(manifest["roadmap"]) == 5
        cur.execute(
            "select item_id, stability, reps, due_at from bhasa.fsrs_state where owner_id = 'default' and pack_id = 'ja' order by item_id"
        )
        rows = cur.fetchall()
        assert [(r[0], float(r[1]), int(r[2])) for r in rows] == [
            ("hira.a", 18.5, 5),
            ("vocab.mizu", 9.0, 3),
        ]
        assert all(r[3] == due for r in rows)
        cur.execute("select count(*) from bhasa.mined_sentences where owner_id = 'default' and pack_id = 'ja'")
        assert cur.fetchone()[0] == 1

    profile = diagnostics.build_error_profile(conn, owner_id="default", pack_id="ja", now=now)
    assert profile["known_item_ids"] == ["hira.a", "vocab.mizu"]
    assert profile["due_count"] == 0


def test_cli_packs_validate_sync_drill_and_diagnose(bhasa_dsn, no_machine_env):
    # Offline validation works with NO database URL configured.
    val = _run_cli(["packs", "validate", "--json"], no_machine_env, dsn_url=None)
    assert val.returncode == 0, val.stderr
    validated = json.loads(val.stdout)
    assert {p["pack_id"] for p in validated} == {"hi", "ja"}
    assert all(p["valid"] is True for p in validated)

    assert _run_cli(["migrate", "--json"], no_machine_env, bhasa_dsn).returncode == 0

    sync = _run_cli(["packs", "sync", "--json"], no_machine_env, bhasa_dsn)
    assert sync.returncode == 0, sync.stderr
    synced = json.loads(sync.stdout)
    assert {p["pack_id"] for p in synced} == {"hi", "ja"}

    listed = _run_cli(["packs", "--json"], no_machine_env, bhasa_dsn)
    assert listed.returncode == 0, listed.stderr
    assert {p["pack_id"] for p in json.loads(listed.stdout)} == {"hi", "ja"}

    drill_ja = _run_cli(["drill", "--pack", "ja", "--limit", "5", "--json"], no_machine_env, bhasa_dsn)
    assert drill_ja.returncode == 0, drill_ja.stderr
    ja_data = json.loads(drill_ja.stdout)
    assert ja_data["pack_id"] == "ja"
    assert ja_data["count"] == 5

    drill_hi = _run_cli(["drill", "--pack", "hi", "--limit", "5", "--json"], no_machine_env, bhasa_dsn)
    assert drill_hi.returncode == 0, drill_hi.stderr
    hi_data = json.loads(drill_hi.stdout)
    assert hi_data["pack_id"] == "hi"
    assert hi_data["count"] == 5

    # Verify morphology preview expansion when drilling morphology level.
    drill_morph = _run_cli(["drill", "--pack", "ja", "--level", "n5", "--limit", "500", "--max-new", "500", "--json"], no_machine_env, bhasa_dsn)
    assert drill_morph.returncode == 0, drill_morph.stderr
    morph_entries = [e for e in json.loads(drill_morph.stdout)["queue"] if e["item_id"] == "morph.taberu"]
    assert len(morph_entries) == 1
    assert morph_entries[0]["drill_preview"]["expected_surface"] == "食べます"

    c = db.connect(bhasa_dsn)
    try:
        with c:
            with c.cursor() as cur:
                cur.execute(
                    """
                    insert into bhasa.focus_pins (owner_id, pack_id, target_kind, target_id, reason, source, active)
                    values ('default', 'ja', 'item', 'kanji.matsu', 'Contrast with 持', 'guide', true)
                    """
                )
    finally:
        c.close()

    diag = _run_cli(["diagnose", "--pack", "ja", "--json"], no_machine_env, bhasa_dsn)
    assert diag.returncode == 0, diag.stderr
    profile = json.loads(diag.stdout)
    assert profile["pack_id"] == "ja"
    assert "known_item_ids" in profile
    assert "learned_item_ids" in profile
    assert "exam_readiness_hint" in profile
    assert len(profile["active_pins"]) == 1
    assert profile["active_pins"][0]["target_id"] == "kanji.matsu"


@pytest.mark.parametrize(
    "pack_id, first_ids",
    [
        ("ja", ["hira.a", "hira.i", "hira.u", "hira.e", "hira.o"]),
        ("hi", ["deva.a", "deva.aa", "deva.i", "deva.ii", "deva.u"]),
    ],
)
def test_new_learner_drill_follows_the_roadmap(conn, pack_id, first_ids):
    packs.sync_packs_dir(conn)
    q = diagnostics.build_drill_queue_from_db(
        conn,
        pack_id=pack_id,
        modality="practice",
        limit=5,
        max_new=5,
        now=datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc),
    )
    assert [entry["item_id"] for entry in q["queue"]] == first_ids


def test_day1_learned_progress_and_modality_isolation(conn):
    packs.sync_packs_dir(conn)
    now = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    with conn, conn.cursor() as cur:
        cur.execute(
            """
            insert into bhasa.fsrs_state
                (owner_id, pack_id, item_id, modality, stability, difficulty, reps, lapses, state, last_review_at, due_at)
            values
                ('default', 'ja', 'hira.a', 'writing', 3.17, 5.0, 1, 0, 'review', %s, %s),
                ('default', 'ja', 'hira.i', 'practice', 3.17, 5.0, 1, 0, 'review', %s, %s)
            """,
            (now, now + timedelta(days=3), now, now + timedelta(days=3)),
        )

    profile = diagnostics.build_error_profile(conn, owner_id="default", pack_id="ja", now=now)
    assert profile["known_item_ids"] == []
    assert profile["learned_item_ids"] == ["hira.a", "hira.i"]
    n5 = next(h for h in profile["exam_readiness_hint"] if h["level"] == "n5")
    assert n5["stable_items"] == 0
    assert n5["learned_items"] == 2
    assert n5["ready_for_atma_exam"] is False

    # Writing review on hira.a must not hide hira.a from modality='practice' drill queue.
    q = diagnostics.build_drill_queue_from_db(
        conn, pack_id="ja", owner_id="default", modality="practice", level="n5", limit=50, max_new=50, now=now
    )
    queued_ids = {entry["item_id"] for entry in q["queue"]}
    assert "hira.a" in queued_ids
    assert "hira.i" not in queued_ids
