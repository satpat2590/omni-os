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
