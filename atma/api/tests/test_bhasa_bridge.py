"""Tests for Bhasa bridge mounting, /api/bhasa/* REST, Dokim handoff, and guide MCP tools."""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

import httpx
import psycopg2
import pytest
from jsonschema import Draft202012Validator

from utils import connections

ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"
BHASA_MIGRATIONS = ROOT / "bhasa" / "migrations"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server

    return local_server


@pytest.fixture
def bhasa_dsn(make_database):
    """Create a disposable local Postgres DB with the Bhasa schema migrated."""
    dsn_url = make_database()
    conn = psycopg2.connect(dsn_url)
    try:
        for path in sorted(BHASA_MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")):
            with conn:
                with conn.cursor() as cur:
                    cur.execute(path.read_text(encoding="utf-8"))
                    cur.execute(
                        "insert into bhasa.schema_migrations (version) values (%s) on conflict do nothing",
                        (path.stem,),
                    )
    finally:
        conn.close()
    return dsn_url


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _conforms(doc: dict, name: str, value) -> None:
    schema = {"$ref": f"#/components/schemas/{name}", "components": doc["components"]}
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=str)
    assert not errors, (name, [e.message for e in errors[:3]])


def _isolated_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    base_dir = tmp_path / "workspace"
    base_dir.mkdir(parents=True, exist_ok=True)
    env = {
        "OMNI_DATABASE_URL": "",
        "RAGA_DATABASE_URL": "",
        "BHASA_DATABASE_URL": "",
        "OMNI_HOST_STATE_DIR": str(tmp_path / "state"),
        "OMNI_HOST_REGISTRY_PATH": str(tmp_path / "registry.yaml"),
        "OMNI_HOST_CLASSIFIER_CONFIG": str(tmp_path / "state" / "classifier.json"),
        "OMNI_HOST_DOMAINS_ROOT": str(base_dir),
    }
    env.update(extra)
    return env


@pytest.mark.asyncio
async def test_generic_domain_static_mount_and_redirect(bridge, tmp_path):
    dist = tmp_path / "bhasa-dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><body>Bhasa PWA</body></html>", encoding="utf-8")
    env = _isolated_env(tmp_path, BHASA_APP_DIR=str(dist))
    server = bridge.build_server()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, env)),
        base_url=BASE,
    ) as client:
        redir = await client.get("/domains/bhasa", follow_redirects=False)
        assert redir.status_code == 307
        assert redir.headers["location"] == "/domains/bhasa/"

        page = await client.get("/domains/bhasa/")
        assert page.status_code == 200
        assert "Bhasa PWA" in page.text
        assert page.headers.get("x-content-type-options") == "nosniff"
        assert page.headers.get("cache-control") == "no-cache"

        missing = await client.get("/domains/nonexistent/")
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_bhasa_host_summary_fallback_and_populated(bridge, clean_db, bhasa_dsn, tmp_path):
    _, token = connections.issue("owner-app", ["read", "manage", "confirm"])
    doc = bridge.openapi_document()

    # Unconfigured fallback.
    empty_env = _isolated_env(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(bridge.build_server(), empty_env)),
        base_url=BASE,
    ) as client:
        r = await client.get("/api/host/domains/bhasa/summary", headers=_auth(token))
        assert r.status_code == 200
        fallback = r.json()
        _conforms(doc, "BhasaSummary", fallback)
        assert fallback["available"] is False
        assert fallback["desktop_bundle_id"] == "org.omnios.bhasa"
        assert fallback["app_url"] == "/domains/bhasa/"
        assert fallback["app_mounted"] is False

    # Configured with registry + mounted dist + synced packs.
    reg_path = tmp_path / "registry.yaml"
    reg_path.write_text("domains:\n  atma: {workdir: atma}\n  bhasa: {workdir: bhasa}\n", encoding="utf-8")
    dist = tmp_path / "bhasa-dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>Bhasa</html>", encoding="utf-8")
    env = _isolated_env(tmp_path, BHASA_DATABASE_URL=bhasa_dsn, BHASA_APP_DIR=str(dist))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(bridge.build_server(), env)),
        base_url=BASE,
    ) as client:
        caps = (await client.get("/api/host/capabilities", headers=_auth(token))).json()
        assert "bhasa" in caps["capabilities"]
        bhasa_dom = next(d for d in caps["installed_domains"] if d["slug"] == "bhasa")
        assert bhasa_dom["app_url"] == "/domains/bhasa/"
        assert bhasa_dom["app_mounted"] is True
        assert bhasa_dom["desktop_bundle_id"] == "org.omnios.bhasa"

        sync = await client.post("/api/bhasa/packs/sync", headers=_auth(token), json={})
        assert sync.status_code == 200, sync.text
        assert {p["pack_id"] for p in sync.json()["synced"]} == {"hi", "ja"}

        summary = (await client.get("/api/host/domains/bhasa/summary", headers=_auth(token))).json()
        _conforms(doc, "BhasaSummary", summary)
        assert summary["available"] is True
        assert summary["packs_count"] == 2
        assert summary["app_mounted"] is True


@pytest.mark.asyncio
async def test_bhasa_rest_session_dokim_handoff_and_guide_mcp(bridge, clean_db, bhasa_dsn, tmp_path):
    _, owner_tok = connections.issue("owner", ["read", "manage", "confirm"])
    _, read_tok = connections.issue("reader", ["read"])
    _, guide_tok = connections.issue("guide", ["read", "manage"])

    env = _isolated_env(tmp_path, BHASA_DATABASE_URL=bhasa_dsn)
    server = bridge.build_server()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, env)),
        base_url=BASE,
    ) as client:
        # Sync packs (read-only refused).
        assert (await client.post("/api/bhasa/packs/sync", headers=_auth(read_tok), json={})).status_code == 403
        assert (await client.post("/api/bhasa/packs/sync", headers=_auth(owner_tok), json={})).status_code == 200

        # List packs and fetch drill queue.
        packs_resp = await client.get("/api/bhasa/packs", headers=_auth(read_tok))
        assert packs_resp.status_code == 200
        assert {p["pack_id"] for p in packs_resp.json()} == {"hi", "ja"}

        drill_resp = await client.get("/api/bhasa/drill?pack=ja&limit=5", headers=_auth(read_tok))
        assert drill_resp.status_code == 200
        assert drill_resp.json()["count"] == 5

        # Submit session: owner-only confirm permission required.
        payload = {
            "session_id": "test-bhasa-sess-1",
            "pack_id": "ja",
            "modality": "practice",
            "dharma_task_id": 101,
            "attempts": [
                {"item_id": "vocab.mizu", "response": "water"},
                {"item_id": "cloze.ni_vs_de", "response": "に"},
                {"item_id": "morph.taberu", "form_id": "polite", "response": "食べます"},
                {"item_id": "hira.shi", "user_strokes": ["M 36 16 L 34 68 C 34 86 64 88 78 66"]},
            ],
        }
        assert (await client.post("/api/bhasa/sessions", headers=_auth(guide_tok), json=payload)).status_code == 403
        sub = await client.post("/api/bhasa/sessions", headers=_auth(owner_tok), json=payload)
        assert sub.status_code == 201, sub.text
        data = sub.json()
        assert data["item_count"] == 4
        assert data["correct_count"] == 3
        assert data["results"][0]["correct"] is True
        assert data["results"][1]["correct"] is False
        assert data["results"][1]["confused_with"] == "cloze.destination_ni"
        assert data["results"][1]["error_tags"] == ["particle_ni_de"]
        assert data["results"][2]["correct"] is True
        assert data["results"][3]["correct"] is True
        assert data["results"][3]["stroke_evaluation"]["correct"] is True

        # Verify Dokim received participation-only evidence (never awards mastery).
        ev = data["dokim_evidence"]
        assert ev["accepted"] is True
        assert ev["participation"] is True
        assert ev["mastery"] is False
        with clean_db.cursor() as cur:
            cur.execute(
                "select record_type, normalized from public.plugin_records where plugin_id = 'bhasa' and external_id = %s",
                ("test-bhasa-sess-1",),
            )
            rec = cur.fetchone()
        assert rec is not None
        assert rec["record_type"] == "study_session"
        assert rec["normalized"]["mastery"] is False
        assert rec["normalized"]["participation"] is True

        # Unknown pack returns 404 rather than a foreign-key 500.
        unknown_pack = await client.post(
            "/api/bhasa/sessions",
            headers=_auth(owner_tok),
            json={
                "session_id": "test-bhasa-unknown-pack",
                "pack_id": "zz",
                "modality": "practice",
                "attempts": [{"item_id": "vocab.mizu", "response": "water"}],
            },
        )
        assert unknown_pack.status_code == 404

        # Duplicate session_id with identical payload returns durable receipt (lost-response retry).
        assert data["replayed"] is False
        assert data["refresh_due_items"]["path"] == "/api/bhasa/drill?pack=ja"
        dup = await client.post("/api/bhasa/sessions", headers=_auth(owner_tok), json=payload)
        assert dup.status_code == 201, dup.text
        dup_data = dup.json()
        assert dup_data["replayed"] is True
        assert dup_data["session_id"] == data["session_id"]
        assert dup_data["item_count"] == data["item_count"]
        assert dup_data["correct_count"] == data["correct_count"]
        assert dup_data["results"] == data["results"]
        assert dup_data["dokim_evidence"]["duplicate"] is True

        # Distinct device credential for the same owner also receives the durable receipt.
        _, ipad_tok = connections.issue("owner-ipad", ["read", "manage", "confirm"])
        ipad_retry = await client.post("/api/bhasa/sessions", headers=_auth(ipad_tok), json=payload)
        assert ipad_retry.status_code == 201, ipad_retry.text
        assert ipad_retry.json()["replayed"] is True
        assert ipad_retry.json()["results"] == data["results"]

        # Payload mismatch for the same owner is rejected with 409 without mutating attempts/FSRS.
        mismatch_payload = {
            **payload,
            "attempts": [{"item_id": "vocab.mizu", "response": "wrong"}],
        }
        mismatch = await client.post("/api/bhasa/sessions", headers=_auth(owner_tok), json=mismatch_payload)
        assert mismatch.status_code == 409

        # Wrong-owner collision returns generic 409 without leaking existing session data.
        c_check = psycopg2.connect(bhasa_dsn)
        try:
            with c_check:
                with c_check.cursor() as cur:
                    cur.execute(
                        """
                        insert into bhasa.sessions
                            (session_id, owner_id, pack_id, modality, item_count, correct_count, meta)
                        values (%s, '999999', 'ja', 'practice', 1, 1, '{}'::jsonb)
                        """,
                        ("other-owner-sess-1",),
                    )
        finally:
            c_check.close()
        wrong_owner = await client.post(
            "/api/bhasa/sessions",
            headers=_auth(owner_tok),
            json={**payload, "session_id": "other-owner-sess-1"},
        )
        assert wrong_owner.status_code == 409
        assert "999999" not in wrong_owner.text
        assert "vocab.mizu" not in wrong_owner.text

        # Concurrent submissions on two devices for the same session_id converge to one write.
        concurrent_payload = {
            "session_id": "test-bhasa-concurrent-1",
            "pack_id": "ja",
            "modality": "practice",
            "attempts": [{"item_id": "vocab.gakkou", "response": "school"}],
        }
        r1, r2 = await asyncio.gather(
            client.post("/api/bhasa/sessions", headers=_auth(owner_tok), json=concurrent_payload),
            client.post("/api/bhasa/sessions", headers=_auth(ipad_tok), json=concurrent_payload),
        )
        assert r1.status_code == 201 and r2.status_code == 201
        assert sorted([r1.json()["replayed"], r2.json()["replayed"]]) == [False, True]
        assert r1.json()["results"] == r2.json()["results"]

        # Verify DB invariants: exactly one set of attempts, one FSRS update, one Dokim record.
        c_verify = psycopg2.connect(bhasa_dsn)
        try:
            with c_verify.cursor() as cur:
                cur.execute(
                    "select count(*) from bhasa.attempts where session_id = %s",
                    ("test-bhasa-sess-1",),
                )
                assert cur.fetchone()[0] == 4
                cur.execute(
                    "select reps from bhasa.fsrs_state where pack_id = 'ja' and item_id = 'vocab.mizu' and modality = 'practice'",
                )
                assert cur.fetchone()[0] == 1
                cur.execute(
                    "select count(*) from bhasa.attempts where session_id = %s",
                    ("test-bhasa-concurrent-1",),
                )
                assert cur.fetchone()[0] == 1
                cur.execute(
                    "select reps from bhasa.fsrs_state where pack_id = 'ja' and item_id = 'vocab.gakkou' and modality = 'practice'",
                )
                assert cur.fetchone()[0] == 1
        finally:
            c_verify.close()
        with clean_db.cursor() as cur:
            cur.execute(
                "select count(*) as cnt from public.plugin_records where plugin_id = 'bhasa' and external_id in (%s, %s)",
                ("test-bhasa-sess-1", "test-bhasa-concurrent-1"),
            )
            assert cur.fetchone()["cnt"] == 2

        # Guiding agent reads diagnostics via REST and pins a focus item.
        diag_r = await client.get("/api/bhasa/diagnostics?pack=ja", headers=_auth(guide_tok))
        assert diag_r.status_code == 200
        diag = diag_r.json()
        assert diag["top_error_tags"] == [{"pack_id": "ja", "tag": "particle_ni_de", "count": 1}]
        assert diag["confused_pairs"] == [
            {"pack_id": "ja", "item_id": "cloze.ni_vs_de", "confused_with": "cloze.destination_ni", "count": 1}
        ]

        # read-only token cannot pin focus.
        pin_body = {
            "pack_id": "ja",
            "target_kind": "error_tag",
            "target_id": "particle_ni_de",
            "reason": "Drill に vs で contrast",
        }
        assert (await client.post("/api/bhasa/pins", headers=_auth(read_tok), json=pin_body)).status_code == 403
        pin_r = await client.post("/api/bhasa/pins", headers=_auth(guide_tok), json=pin_body)
        assert pin_r.status_code == 201, pin_r.text
        pin = pin_r.json()
        assert pin["source"] == "guide"
        assert pin["active"] is True

        # Resolve pin.
        res = await client.delete(f"/api/bhasa/pins/{pin['pin_id']}", headers=_auth(guide_tok))
        assert res.status_code == 200
        assert res.json()["active"] is False

    # Verify MCP tool registration for bhasa_error_profile and bhasa_pin_focus.
    tools = await server.list_tools()
    tool_names = {t.name for t in tools}
    assert "bhasa_error_profile" in tool_names
    assert "bhasa_pin_focus" in tool_names


@pytest.mark.asyncio
async def test_bhasa_study_materials_assets_and_sentence_mining(bridge, clean_db, bhasa_dsn, tmp_path):
    _, owner_tok = connections.issue("owner", ["read", "manage", "confirm"])
    _, second_client_tok = connections.issue("owner-tablet", ["read"])
    _, read_tok = connections.issue("reader", ["read"])

    env = _isolated_env(tmp_path, BHASA_DATABASE_URL=bhasa_dsn)
    server = bridge.build_server()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, env)),
        base_url=BASE,
    ) as client:
        sync_resp = await client.post("/api/bhasa/packs/sync", headers=_auth(owner_tok), json={})
        assert sync_resp.status_code == 200

        # Unknown pack materials -> 404.
        assert (await client.get("/api/bhasa/packs/zz", headers=_auth(read_tok))).status_code == 404

        # Seed one stabilized item so passage annotation hides its gloss.
        owner_id = str(connections.owner_id())
        c_seed = psycopg2.connect(bhasa_dsn)
        try:
            with c_seed:
                with c_seed.cursor() as cur:
                    cur.execute(
                        """
                        insert into bhasa.fsrs_state
                            (owner_id, pack_id, item_id, modality, stability, difficulty, reps, lapses, state)
                        values
                            (%s, 'ja', 'vocab.mizu', 'practice', 14.0, 4.5, 4, 0, 'review')
                        on conflict do nothing
                        """,
                        (owner_id,),
                    )
        finally:
            c_seed.close()

        # Fetch full study materials bundle.
        mat_r = await client.get("/api/bhasa/packs/ja", headers=_auth(read_tok))
        assert mat_r.status_code == 200, mat_r.text
        mat = mat_r.json()
        assert mat["pack_id"] == "ja"
        assert mat["version"] == "1.1.0"
        assert mat["bundle_version"].startswith("1.1.0:sha256:")
        assert len(mat["manifest"]["lessons"]) >= 2
        assert "ja.verb.ichidan" in mat["manifest"]["morphology_rules"]
        items_by_id = {i["item_id"]: i for i in mat["items"]}
        assert items_by_id["audio.ohayou"]["asset_url"] == "/api/bhasa/packs/ja/assets/audio/ohayou.wav"
        passage_tokens = items_by_id["passage.asagohan"]["annotated"]["tokens"]
        mizu_tok = next(t for t in passage_tokens if t.get("item_id") == "vocab.mizu")
        assert mizu_tok["known"] is True
        assert mizu_tok["show_gloss"] is False

        # Fetch audio asset + reject traversal/pack.yaml/missing.
        wav_r = await client.get("/api/bhasa/packs/ja/assets/audio/ohayou.wav", headers=_auth(read_tok))
        assert wav_r.status_code == 200
        assert wav_r.content[:4] == b"RIFF"
        assert (await client.get("/api/bhasa/packs/ja/assets/pack.yaml", headers=_auth(read_tok))).status_code == 404
        assert (await client.get("/api/bhasa/packs/ja/assets/../hi/pack.yaml", headers=_auth(read_tok))).status_code == 404
        assert (await client.get("/api/bhasa/packs/ja/assets/audio/nope.wav", headers=_auth(read_tok))).status_code == 404

        # Sentence mining: read-only refused, invalid pack/item -> 404, valid save -> 201.
        mine_body = {
            "pack_id": "ja",
            "sentence": "水を飲みます。",
            "reading": "みずをのみます。",
            "translation": "I drink water.",
            "source_ref": "passage.asagohan",
            "target_item_id": "vocab.mizu",
        }
        assert (await client.post("/api/bhasa/mined-sentences", headers=_auth(read_tok), json=mine_body)).status_code == 403
        assert (
            await client.post(
                "/api/bhasa/mined-sentences",
                headers=_auth(owner_tok),
                json={**mine_body, "pack_id": "zz"},
            )
        ).status_code == 404
        assert (
            await client.post(
                "/api/bhasa/mined-sentences",
                headers=_auth(owner_tok),
                json={**mine_body, "target_item_id": "vocab.nope"},
            )
        ).status_code == 404

        saved_r = await client.post("/api/bhasa/mined-sentences", headers=_auth(owner_tok), json=mine_body)
        assert saved_r.status_code == 201, saved_r.text
        saved = saved_r.json()
        assert saved["duplicate"] is False
        assert saved["review_card"]["reviewable"] is True
        assert saved["review_card"]["prompt"] == "水を飲みます。"

        # Duplicate save returns existing row idempotently.
        dup_r = await client.post("/api/bhasa/mined-sentences", headers=_auth(owner_tok), json=mine_body)
        assert dup_r.status_code == 201
        assert dup_r.json()["duplicate"] is True
        assert dup_r.json()["id"] == saved["id"]

        # Shared pack data remains untouched.
        mat_after = (await client.get("/api/bhasa/packs/ja", headers=_auth(read_tok))).json()
        assert mat_after["item_count"] == mat["item_count"]
        assert mat_after["content_hash"] == mat["content_hash"]

        # Seed a mined sentence owned by another user to verify owner isolation.
        c_iso = psycopg2.connect(bhasa_dsn)
        try:
            with c_iso:
                with c_iso.cursor() as cur:
                    cur.execute(
                        """
                        insert into bhasa.mined_sentences
                            (owner_id, pack_id, source_ref, sentence, translation)
                        values ('999999', 'ja', 'other', '他人の文', 'Other owner sentence')
                        returning id
                        """
                    )
                    other_id = cur.fetchone()[0]
        finally:
            c_iso.close()

        # Second client for same owner retrieves saved sentence without seeing other owner's row.
        list_r = await client.get("/api/bhasa/mined-sentences?pack=ja", headers=_auth(second_client_tok))
        assert list_r.status_code == 200
        listed = list_r.json()
        assert listed["count"] == 1
        assert listed["items"][0]["id"] == saved["id"]
        assert listed["items"][0]["review_card"]["reviewable"] is True

        # Cannot delete another owner's sentence; can delete own sentence.
        assert (
            await client.delete(f"/api/bhasa/mined-sentences/{other_id}", headers=_auth(owner_tok))
        ).status_code == 404
        del_r = await client.delete(f"/api/bhasa/mined-sentences/{saved['id']}", headers=_auth(owner_tok))
        assert del_r.status_code == 200
        assert del_r.json()["deleted"] is True


@pytest.mark.asyncio
async def test_two_devices_review_same_new_card_and_mine_once(bridge, clean_db, bhasa_dsn, tmp_path):
    """Two independent writes must both survive, even when the card has no row yet."""
    import bhasa_routes as routes

    tokens = [connections.issue(name, ["read", "manage", "confirm"])[1] for name in ("first", "second")]
    context = routes.bhasa_env_var.set(_isolated_env(tmp_path, BHASA_DATABASE_URL=bhasa_dsn))
    verification = psycopg2.connect(bhasa_dsn)
    try:
        routes.sync_bhasa_packs(tokens[0], "ja")
        # Widen the read/insert race on this disposable database, including for the first review.
        with verification, verification.cursor() as cur:
            cur.execute("""
                create function delay_insert() returns trigger language plpgsql as $$
                begin perform pg_sleep(0.15); return new; end $$;
                create trigger slow_review before insert on bhasa.fsrs_state
                    for each row execute function delay_insert();
                create trigger slow_mine before insert on bhasa.mined_sentences
                    for each row execute function delay_insert();
            """)

        async def review(index):
            return await asyncio.to_thread(
                routes.submit_bhasa_session, tokens[index], "ja",
                [{"item_id": "vocab.mizu", "response": "water"}],
                session_id=f"device-{index}",
            )

        results = await asyncio.gather(review(0), review(1))
        assert all(not r["replayed"] for r in results)
        assert (await review(0))["replayed"]
        with verification.cursor() as cur:
            cur.execute("select count(*) from bhasa.attempts")
            assert cur.fetchone()[0] == 2
            cur.execute("select reps from bhasa.fsrs_state where item_id = 'vocab.mizu'")
            assert cur.fetchone()[0] == 2
        with clean_db.cursor() as cur:
            cur.execute("select count(*) as n from public.plugin_records where plugin_id = 'bhasa'")
            assert cur.fetchone()["n"] == 2
        notes = await asyncio.gather(*(
            asyncio.to_thread(routes.create_bhasa_mined_sentence, token, "ja", "水を飲みます。")
            for token in tokens
        ))
        assert notes[0]["id"] == notes[1]["id"]
        assert sorted(note["duplicate"] for note in notes) == [False, True]
    finally:
        routes.bhasa_env_var.reset(context)
        verification.close()


@pytest.mark.asyncio
async def test_passage_comprehension_question_grading(bridge, clean_db, bhasa_dsn, tmp_path):
    """Passage comprehension questions grade against payload.questions[index].accepted."""
    _, token = connections.issue("reader-owner", ["read", "manage", "confirm"])
    env = _isolated_env(tmp_path, BHASA_DATABASE_URL=bhasa_dsn)
    verification = psycopg2.connect(bhasa_dsn)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=bridge.http_app(bridge.build_server(), env)),
            base_url=BASE,
        ) as client:
            sync = await client.post("/api/bhasa/packs/sync", headers=_auth(token), json={"pack_id": "ja"})
            assert sync.status_code == 200, sync.text

            resp = await client.post(
                "/api/bhasa/sessions",
                headers=_auth(token),
                json={
                    "session_id": "test-bhasa-reading-1",
                    "pack_id": "ja",
                    "modality": "reading",
                    "attempts": [
                        {"item_id": "passage.asagohan", "form_id": "0", "response": "water"},
                        {"item_id": "passage.asagohan", "form_id": "1", "response": "library"},
                    ],
                },
            )
            assert resp.status_code == 201, resp.text
            data = resp.json()
            assert data["modality"] == "reading"
            assert data["item_count"] == 2
            assert data["correct_count"] == 1
            assert data["results"][0]["correct"] is True
            assert data["results"][0]["expected"] == "water"
            assert data["results"][1]["correct"] is False
            assert data["results"][1]["expected"] == "school"
            assert data["results"][1]["error_tags"] == ["reading_comprehension"]

        with verification.cursor() as cur:
            cur.execute(
                """
                select state, modality, reps
                from bhasa.fsrs_state
                where pack_id = 'ja' and item_id = 'passage.asagohan' and modality = 'reading'
                """
            )
            row = cur.fetchone()
        assert row is not None
        assert row[1] == "reading"
        assert row[2] == 2
    finally:
        verification.close()


@pytest.mark.asyncio
async def test_empty_answer_key_returns_422_without_recording_failure(bridge, clean_db, bhasa_dsn, tmp_path):
    """Missing accepted answers on a passage or item must return 422, not grade as a learner failure."""
    _, token = connections.issue("empty-key-owner", ["read", "manage", "confirm"])
    env = _isolated_env(tmp_path, BHASA_DATABASE_URL=bhasa_dsn)
    verification = psycopg2.connect(bhasa_dsn)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=bridge.http_app(bridge.build_server(), env)),
            base_url=BASE,
        ) as client:
            sync = await client.post("/api/bhasa/packs/sync", headers=_auth(token), json={"pack_id": "ja"})
            assert sync.status_code == 200, sync.text

            with verification, verification.cursor() as cur:
                cur.execute(
                    """
                    update bhasa.items
                    set payload = jsonb_set(payload, '{questions}', '[{"prompt":"Blank?","accepted":[]}]'::jsonb)
                    where pack_id = 'ja' and item_id = 'passage.asagohan'
                    """
                )

            resp = await client.post(
                "/api/bhasa/sessions",
                headers=_auth(token),
                json={
                    "session_id": "test-bhasa-empty-key",
                    "pack_id": "ja",
                    "modality": "reading",
                    "attempts": [{"item_id": "passage.asagohan", "form_id": "0", "response": "water"}],
                },
            )
            assert resp.status_code == 422, resp.text

        with verification.cursor() as cur:
            cur.execute("select count(*) from bhasa.attempts where session_id = 'test-bhasa-empty-key'")
            assert cur.fetchone()[0] == 0
    finally:
        verification.close()
