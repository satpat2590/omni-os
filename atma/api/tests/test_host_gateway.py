"""Comprehensive test suite for the Unified Omni Host Gateway (/api/host/*, OMNI-269)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import psycopg2
import pytest
from jsonschema import Draft202012Validator

from utils import connections, web_auth

ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"
CORE_MIGRATIONS = ROOT / "core" / "migrations"
RAGA_MIGRATIONS = ROOT / "raga" / "migrations"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server

    return local_server


def _connect(bridge, env=None):
    server = bridge.build_server()
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, env or {})),
        base_url=BASE,
    )
    return server, client


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _conforms(document: dict, name: str, value) -> None:
    schema = {"$ref": f"#/components/schemas/{name}", "components": document["components"]}
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=str)
    assert not errors, (name, [e.message for e in errors[:3]])


def _exec_sql(dsn_url: str, sql: str, args=None) -> None:
    conn = psycopg2.connect(dsn_url)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(sql, args)
    finally:
        conn.close()


def _migrate_core(dsn_url: str) -> None:
    # Apply every Core ledger migration. finish() writes reserved_usd (006).
    for path in sorted(CORE_MIGRATIONS.glob("*.sql")):
        _exec_sql(dsn_url, path.read_text(encoding="utf-8"))


def _migrate_raga(dsn_url: str) -> None:
    for name in ("001_raga.sql", "002_host.sql"):
        _exec_sql(dsn_url, (RAGA_MIGRATIONS / name).read_text(encoding="utf-8"))


def _isolated_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    base_dir = tmp_path / "workspace"
    base_dir.mkdir(parents=True, exist_ok=True)
    env = {
        "OMNI_DATABASE_URL": "",
        "RAGA_DATABASE_URL": "",
        "OMNI_AI_KEY": "",
        "OPENROUTER_API_KEY": "",
        "OMNI_HOST_STATE_DIR": str(tmp_path / "state"),
        "OMNI_HOST_REGISTRY_PATH": str(tmp_path / "registry.yaml"),
        "OMNI_HOST_CLASSIFIER_CONFIG": str(tmp_path / "state" / "classifier.json"),
        "OMNI_HOST_DOMAINS_ROOT": str(base_dir),
    }
    env.update(extra)
    return env


# ---------------------------------------------------------------- auth & permissions


@pytest.mark.asyncio
async def test_host_routes_require_auth_and_owner_permissions_for_mutations(clean_db, bridge, tmp_path):
    _, viewer = connections.issue("viewer", ["read"])
    _, manager_no_confirm = connections.issue("agent", ["read", "manage", "check_in"])
    _, owner = connections.issue("owner-app", ["read", "manage", "confirm"])

    env = _isolated_env(tmp_path)
    server, client = _connect(bridge, env)
    async with server.session_manager.run(), client as http:
        read_paths = (
            "/api/host/capabilities",
            "/api/host/overview",
            "/api/host/domains",
            "/api/host/jobs",
            "/api/host/ledger",
            "/api/host/classifier",
            "/api/host/domains/raga/summary",
        )
        # Unauthenticated gets 401 on every read and mutation.
        for path in read_paths:
            assert (await http.get(path)).status_code == 401
        assert (await http.post("/api/host/domains", json={"slug": "notes"})).status_code == 401
        assert (await http.delete("/api/host/domains/notes")).status_code == 401
        assert (await http.post("/api/host/jobs/demo/run")).status_code == 401
        assert (await http.patch("/api/host/classifier", json={"mode": "static"})).status_code == 401

        # Viewer can read all 7 GET endpoints.
        for path in read_paths:
            res = await http.get(path, headers=_auth(viewer))
            assert res.status_code == 200, (path, res.text)

        # Both viewer AND manage-without-confirm get 403 on EVERY mutation (even with empty body).
        for token in (viewer, manager_no_confirm):
            assert (await http.post("/api/host/domains", json={"slug": "notes"}, headers=_auth(token))).status_code == 403
            assert (await http.post("/api/host/domains", json={}, headers=_auth(token))).status_code == 403
            assert (await http.delete("/api/host/domains/notes", headers=_auth(token))).status_code == 403
            assert (await http.delete("/api/host/domains/atma", headers=_auth(token))).status_code == 403
            assert (await http.post("/api/host/jobs/demo/run", headers=_auth(token))).status_code == 403
            assert (await http.patch("/api/host/classifier", json={"mode": "static"}, headers=_auth(token))).status_code == 403
            assert (await http.patch("/api/host/classifier", json={}, headers=_auth(token))).status_code == 403

        # Owner succeeds on mutations (and web-login owner session also works).
        web_auth.upsert_web_user("owner@example.test", "owner-pass-1234", role="owner", display_name="Owner")
        login = await http.post(
            "/api/auth/login",
            json={"username": "owner@example.test", "password": "owner-pass-1234", "device": "studio"},
        )
        assert login.status_code == 200
        web_owner_token = login.json()["credential"]
        created = await http.post("/api/host/domains", json={"slug": "notes"}, headers=_auth(web_owner_token))
        assert created.status_code == 201, created.text
        removed = await http.delete("/api/host/domains/notes", headers=_auth(owner))
        assert removed.status_code == 200 and removed.json() == {"removed": True, "slug": "notes"}


# ---------------------------------------------------------------- graceful degradation & discovery


@pytest.mark.asyncio
async def test_graceful_degradation_when_core_and_raga_unconfigured(clean_db, bridge, tmp_path):
    _, viewer = connections.issue("viewer", ["read"])
    env = _isolated_env(tmp_path)
    doc = bridge.openapi_document()
    server, client = _connect(bridge, env)
    async with server.session_manager.run(), client as http:
        # Discovery remains backward-compatible with version 1.
        disc = await http.get("/.well-known/atma")
        assert disc.status_code == 200
        assert disc.json()["version"] == 1
        assert disc.json()["service"] == "atma"
        _conforms(doc, "Discovery", disc.json())

        caps = (await http.get("/api/host/capabilities", headers=_auth(viewer))).json()
        _conforms(doc, "HostCapabilities", caps)
        assert caps["api_version"] == 1
        assert caps["min_desktop_version"] == "0.0.12"
        assert caps["host_name"] == "Omni Host"
        assert caps["host_platform"] in ("macos", "linux", "windows", "unknown")
        assert "atma" in caps["capabilities"]
        assert [d["slug"] for d in caps["installed_domains"]] == ["atma"]
        assert caps["installed_domains"][0]["builtin"] is True
        assert caps["installed_domains"][0]["has_web_view"] is True

        ov = (await http.get("/api/host/overview", headers=_auth(viewer))).json()
        _conforms(doc, "HostOverview", ov)
        assert ov["database_ok"] is True
        assert ov["core_configured"] is False
        assert ov["domains_count"] == 1
        assert ov["jobs_count"] == 0
        assert ov["monthly_spend_usd"] == 0.0
        assert ov["recent_failures"] == 0

        domains = (await http.get("/api/host/domains", headers=_auth(viewer))).json()
        assert len(domains) == 1 and domains[0]["slug"] == "atma" and domains[0]["builtin"] is True
        _conforms(doc, "HostDomain", domains[0])

        assert (await http.get("/api/host/jobs", headers=_auth(viewer))).json() == []
        assert (await http.get("/api/host/ledger", headers=_auth(viewer))).json() == []

        clf = (await http.get("/api/host/classifier", headers=_auth(viewer))).json()
        _conforms(doc, "HostClassifierConfig", clf)
        assert clf["api_key_configured"] is False
        assert "key" not in clf

        raga = (await http.get("/api/host/domains/raga/summary", headers=_auth(viewer))).json()
        _conforms(doc, "RagaSummary", raga)
        assert raga == {
            "available": False,
            "configured": False,
            "tracks_count": 0,
            "recent_plays": [],
            "top_artists": [],
            "last_synced_at": None,
            "desktop_bundle_id": "org.omnios.raga",
        }


@pytest.mark.asyncio
async def test_host_capabilities_host_name_env_override_and_blank_default(clean_db, bridge, tmp_path):
    _, viewer = connections.issue("viewer", ["read"])
    doc = bridge.openapi_document()

    for raw_name, expected in (("", "Omni Host"), ("   ", "Omni Host"), ("Home Server", "Home Server")):
        env = _isolated_env(tmp_path, OMNI_HOST_NAME=raw_name)
        server, client = _connect(bridge, env)
        async with server.session_manager.run(), client as http:
            caps = (await http.get("/api/host/capabilities", headers=_auth(viewer))).json()
            _conforms(doc, "HostCapabilities", caps)
            assert caps["host_name"] == expected
            assert caps["host_platform"] and caps["host_platform"] == caps["host_platform"].lower()


@pytest.mark.asyncio
async def test_unreachable_core_and_raga_dbs_degrade_without_500(clean_db, bridge, tmp_path):
    _, viewer = connections.issue("viewer", ["read"])
    bad_dsn = "postgresql:///missing_db?host=/nonexistent/socket/dir&port=1"
    env = _isolated_env(tmp_path, OMNI_DATABASE_URL=bad_dsn, RAGA_DATABASE_URL=bad_dsn)
    server, client = _connect(bridge, env)
    async with server.session_manager.run(), client as http:
        for path in (
            "/api/host/capabilities",
            "/api/host/overview",
            "/api/host/domains",
            "/api/host/jobs",
            "/api/host/ledger",
            "/api/host/domains/raga/summary",
        ):
            res = await http.get(path, headers=_auth(viewer))
            assert res.status_code == 200, (path, res.text)
            assert "missing_db" not in res.text
            assert "/nonexistent" not in res.text
        assert (await http.get("/api/host/overview", headers=_auth(viewer))).json()["core_configured"] is False
        raga = (await http.get("/api/host/domains/raga/summary", headers=_auth(viewer))).json()
        assert raga["available"] is False and raga["configured"] is True


# ---------------------------------------------------------------- domains CRUD & security


@pytest.mark.asyncio
async def test_domains_crud_raga_mapping_and_traversal_blocking(clean_db, bridge, tmp_path):
    _, owner = connections.issue("owner", ["read", "manage", "confirm"])
    env = _isolated_env(tmp_path)
    workspace = Path(env["OMNI_HOST_DOMAINS_ROOT"])
    (workspace / "raga").mkdir(parents=True)
    outside = tmp_path / "outside-secret"
    outside.mkdir()
    escape_link = workspace / "sneaky-link"
    escape_link.symlink_to(outside)

    doc = bridge.openapi_document()
    server, client = _connect(bridge, env)
    async with server.session_manager.run(), client as http:
        # Register Raga -> gets org.omnios.raga bundle id and has_web_view=True.
        r_create = await http.post(
            "/api/host/domains",
            json={"slug": "raga", "path": "raga"},
            headers=_auth(owner),
        )
        assert r_create.status_code == 201, r_create.text
        raga_dom = r_create.json()
        _conforms(doc, "HostDomain", raga_dom)
        assert raga_dom["slug"] == "raga"
        assert raga_dom["desktop_bundle_id"] == "org.omnios.raga"
        assert raga_dom["builtin"] is False
        assert raga_dom["status"] == "active"

        caps = (await http.get("/api/host/capabilities", headers=_auth(owner))).json()
        _conforms(doc, "HostCapabilities", caps)
        by_slug = {d["slug"]: d for d in caps["installed_domains"]}
        assert by_slug["raga"]["desktop_bundle_id"] == "org.omnios.raga"
        assert by_slug["raga"]["has_web_view"] is True
        assert "raga" in caps["capabilities"]

        # Register custom domain with custom name & description.
        custom = await http.post(
            "/api/host/domains",
            json={"slug": "journal", "name": "Daily Journal", "path": "domains/journal", "description": "Notes"},
            headers=_auth(owner),
        )
        assert custom.status_code == 201, custom.text
        assert custom.json()["name"] == "Daily Journal"
        assert custom.json()["description"] == "Notes"
        assert custom.json()["path"] == "domains/journal"

        # Duplicate slug -> 409.
        dup = await http.post("/api/host/domains", json={"slug": "journal"}, headers=_auth(owner))
        assert dup.status_code == 409

        # Cannot overwrite or delete built-in atma.
        assert (await http.post("/api/host/domains", json={"slug": "atma"}, headers=_auth(owner))).status_code == 400
        assert (await http.delete("/api/host/domains/atma", headers=_auth(owner))).status_code == 400

        # Path traversal and root escape attempts are rejected.
        for bad_path in ("../outside", "domains/../../etc", "/etc/passwd", "~/../secret", "a\\b", "sneaky-link", "."):
            bad = await http.post(
                "/api/host/domains",
                json={"slug": "evil", "path": bad_path},
                headers=_auth(owner),
            )
            assert bad.status_code in (400, 422), (bad_path, bad.status_code, bad.text)

        # Invalid slugs rejected.
        for bad_slug in ("../evil", "foo/bar", "UPPER", "123start", "bad slug"):
            bad = await http.post("/api/host/domains", json={"slug": bad_slug}, headers=_auth(owner))
            assert bad.status_code in (400, 422), (bad_slug, bad.status_code, bad.text)

        # Unknown delete -> 404.
        assert (await http.delete("/api/host/domains/nonexistent", headers=_auth(owner))).status_code == 404

        # Valid delete removes domain cleanly.
        deleted = await http.delete("/api/host/domains/journal", headers=_auth(owner))
        assert deleted.status_code == 200
        _conforms(doc, "HostDomainRemoved", deleted.json())
        assert deleted.json() == {"removed": True, "slug": "journal"}
        remaining = [d["slug"] for d in (await http.get("/api/host/domains", headers=_auth(owner))).json()]
        assert remaining == ["atma", "raga"]

        # CORS allows DELETE preflight from loopback origin.
        preflight = await http.options(
            "/api/host/domains/raga",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "DELETE",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert preflight.status_code == 200
        assert "DELETE" in preflight.headers["access-control-allow-methods"]


@pytest.mark.asyncio
async def test_overview_counts_enabled_configs_only(clean_db, bridge, tmp_path):
    from utils import plugins

    _, viewer = connections.issue("viewer", ["read"])
    env = _isolated_env(tmp_path)
    Path(env["OMNI_HOST_REGISTRY_PATH"]).write_text(
        "version: 1\nplugins: {spotify: {enabled: true}}\n"
    )
    plugins.enable_plugin("whoop", owner_id=connections.owner_id())
    server, client = _connect(bridge, env)
    async with server.session_manager.run(), client as http:
        overview = await http.get("/api/host/overview", headers=_auth(viewer))
        assert overview.json()["plugins_enabled"] == 1


# ---------------------------------------------------------------- jobs & run ledger


@pytest.mark.asyncio
async def test_jobs_runner_and_ledger_with_core_db(clean_db, make_database, bridge, tmp_path):
    _, owner = connections.issue("owner", ["read", "manage", "confirm"])
    _, viewer = connections.issue("viewer", ["read"])

    core_db_url = make_database()
    _migrate_core(core_db_url)

    workdir = tmp_path / "workspace" / "atma"
    workdir.mkdir(parents=True)
    reg_path = tmp_path / "registry.yaml"
    reg_path.write_text(
        "\n".join(
            [
                "version: 1",
                "harnesses:",
                "  script: {kind: script}",
                "domains:",
                f"  atma: {{workdir: {workdir}}}",
                "jobs:",
                "  hello-script:",
                "    domain: atma",
                "    harness: script",
                '    schedule: "every 30m"',
                "    monthly_usd: 2.5",
                f"    command: [{json.dumps(sys.executable)}, '-c', 'print(\"ok\")']",
                "    enabled: true",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    doc = bridge.openapi_document()

    # First test without OMNI_DATABASE_URL: unknown job -> 404, known job -> 409 (core unavailable).
    env_no_db = _isolated_env(tmp_path, OMNI_HOST_REGISTRY_PATH=str(reg_path))
    server, client = _connect(bridge, env_no_db)
    async with server.session_manager.run(), client as http:
        assert (await http.post("/api/host/jobs/no-such-job/run", headers=_auth(owner))).status_code == 404
        conflict = await http.post("/api/host/jobs/hello-script/run", headers=_auth(owner))
        assert conflict.status_code == 409

    # Now with migrated OMNI_DATABASE_URL: trigger real manual run and inspect ledger & overview!
    env_live = _isolated_env(
        tmp_path,
        OMNI_DATABASE_URL=core_db_url,
        OMNI_HOST_REGISTRY_PATH=str(reg_path),
    )
    server, client = _connect(bridge, env_live)
    async with server.session_manager.run(), client as http:
        jobs_before = (await http.get("/api/host/jobs", headers=_auth(viewer))).json()
        assert len(jobs_before) == 1
        assert jobs_before[0]["name"] == "hello-script"
        assert jobs_before[0]["schedule"] == "every 30m"
        assert jobs_before[0]["monthly_usd"] == 2.5
        assert jobs_before[0]["last_status"] is None
        _conforms(doc, "HostJob", jobs_before[0])

        ran = await http.post("/api/host/jobs/hello-script/run", headers=_auth(owner))
        assert ran.status_code == 200, ran.text
        run_data = ran.json()
        _conforms(doc, "HostJobRunResult", run_data)
        assert run_data["name"] == "hello-script"
        assert run_data["status"] == "ok"
        assert isinstance(run_data["run_id"], int)

        # Seed a recent failed run with cost to verify overview spend/failure aggregation.
        _exec_sql(
            core_db_url,
            "INSERT INTO core.runs (job, domain, harness, status, reason, started_at, ended_at, cost_usd, registry_sha, host) "
            "VALUES ('hello-script', 'atma', 'script', 'failed', 'sample failure', now() - interval '10 minutes', "
            "now() - interval '9 minutes', 0.42, 'abc123', 'test-host')",
        )

        jobs_after = (await http.get("/api/host/jobs", headers=_auth(viewer))).json()
        assert jobs_after[0]["last_status"] in ("ok", "failed")
        assert jobs_after[0]["last_run_at"] is not None
        _conforms(doc, "HostJob", jobs_after[0])

        ledger = (await http.get("/api/host/ledger", params={"limit": 10}, headers=_auth(viewer))).json()
        assert len(ledger) == 2
        for entry in ledger:
            _conforms(doc, "HostLedgerEntry", entry)
            assert entry["duration_ms"] is not None and entry["duration_ms"] >= 0

        # Query validation on /api/host/ledger.
        for bad_q in ({"limit": 0}, {"limit": 101}, {"limit": "many"}, {"extra": "1"}):
            assert (await http.get("/api/host/ledger", params=bad_q, headers=_auth(viewer))).status_code == 422

        # Overview reflects live core metrics.
        ov = (await http.get("/api/host/overview", headers=_auth(viewer))).json()
        _conforms(doc, "HostOverview", ov)
        assert ov["core_configured"] is True
        assert ov["jobs_count"] == 1
        assert ov["recent_failures"] == 1
        assert ov["monthly_spend_usd"] == pytest.approx(0.42, rel=1e-4)

        # Gateway runs are not refused by Omni monthly_usd: the gateway keeps its own budget.
        _exec_sql(
            core_db_url,
            "INSERT INTO core.runs (job, domain, harness, status, started_at, ended_at, cost_usd, "
            "registry_sha, host) VALUES ('hello-script', 'atma', 'script', 'ok', now(), now(), "
            "9.99, 'abc123', 'test-host')",
        )
        over_cap = await http.post("/api/host/jobs/hello-script/run", headers=_auth(owner))
        assert over_cap.status_code == 200, over_cap.text
        over_data = over_cap.json()
        assert over_data["status"] == "ok"
        assert isinstance(over_data["run_id"], int)

        # Deleting a domain with attached jobs returns 409 (and atma is 400).
        reg_with_custom = tmp_path / "registry2.yaml"
        custom_dir = tmp_path / "workspace" / "custom"
        custom_dir.mkdir(parents=True)
        reg_with_custom.write_text(
            "\n".join(
                [
                    "version: 1",
                    "harnesses:",
                    "  script: {kind: script}",
                    "domains:",
                    f"  atma: {{workdir: {workdir}}}",
                    f"  custom: {{workdir: {custom_dir}}}",
                    "jobs:",
                    "  custom-job:",
                    "    domain: custom",
                    "    harness: script",
                    "    command: ['/bin/echo', 'hi']",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
    env_attached = _isolated_env(tmp_path, OMNI_HOST_REGISTRY_PATH=str(reg_with_custom))
    server, client = _connect(bridge, env_attached)
    async with server.session_manager.run(), client as http:
        refused = await http.delete("/api/host/domains/custom", headers=_auth(owner))
        assert refused.status_code == 409


# ---------------------------------------------------------------- classifier config & secret hygiene


@pytest.mark.asyncio
async def test_classifier_config_updates_and_never_exposes_api_key(clean_db, bridge, tmp_path):
    _, owner = connections.issue("owner", ["read", "manage", "confirm"])
    _, viewer = connections.issue("viewer", ["read"])

    env = _isolated_env(tmp_path)
    cfg_path = Path(env["OMNI_HOST_CLASSIFIER_CONFIG"])
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    secret_marker = "test-classifier-token-must-never-leak"
    cfg_path.write_text(
        json.dumps(
            {
                "mode": "offline",
                "endpoint": "https://openrouter.ai/api/v1",
                "limit": 15,
                "shareContext": False,
                "key": secret_marker,
            }
        ),
        encoding="utf-8",
    )

    doc = bridge.openapi_document()
    server, client = _connect(bridge, env)
    async with server.session_manager.run(), client as http:
        res = await http.get("/api/host/classifier", headers=_auth(viewer))
        assert res.status_code == 200
        assert secret_marker not in res.text
        data = res.json()
        _conforms(doc, "HostClassifierConfig", data)
        assert data["mode"] == "local"
        assert data["model"] == ""
        assert data["max_calls_per_pass"] == 15
        assert data["share_growth_context"] is False
        assert data["api_key_configured"] is True
        migrated = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert migrated["mode"] == "local"
        assert migrated["max_calls_per_pass"] == 15
        assert "limit" not in migrated
        assert "shareContext" not in migrated

        # Changing the destination clears the old key and growth-context consent, even if
        # the caller tries to enable sharing in the same request.
        patched = await http.patch(
            "/api/host/classifier",
            json={
                "mode": "hybrid",
                "provider": "openrouter",
                "endpoint": "https://api.example.test/v1/",
                "model": "example-model",
                "max_calls_per_pass": 25,
                "share_growth_context": True,
            },
            headers=_auth(owner),
        )
        assert patched.status_code == 200, patched.text
        assert secret_marker not in patched.text
        updated = patched.json()
        _conforms(doc, "HostClassifierConfig", updated)
        assert updated == {
            "mode": "hybrid",
            "provider": "openrouter",
            "endpoint": "https://api.example.test/v1",
            "model": "example-model",
            "max_calls_per_pass": 25,
            "share_growth_context": False,
            "api_key_configured": False,
        }
        on_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert "key" not in on_disk
        assert on_disk["mode"] == "hybrid"
        assert on_disk["model"] == "example-model"
        assert on_disk["max_calls_per_pass"] == 25
        assert on_disk["share_growth_context"] is False
        assert "limit" not in on_disk
        assert "shareContext" not in on_disk

        # Same destination: rotate the key and opt in without losing either.
        rotated_marker = "rotated-classifier-token-must-never-leak"
        patched = await http.patch(
            "/api/host/classifier",
            json={
                "provider": "openrouter",
                "endpoint": "https://api.example.test/v1",
                "share_growth_context": True,
                "api_key": f"  {rotated_marker}  ",
            },
            headers=_auth(owner),
        )
        assert patched.status_code == 200, patched.text
        assert rotated_marker not in patched.text
        updated = patched.json()
        _conforms(doc, "HostClassifierConfig", updated)
        assert updated["share_growth_context"] is True
        assert updated["api_key_configured"] is True
        on_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert on_disk["key"] == rotated_marker
        assert on_disk["share_growth_context"] is True
        assert "shareContext" not in on_disk

        # Same destination: unrelated updates preserve the key and consent.
        patched = await http.patch(
            "/api/host/classifier",
            json={"mode": "api", "model": "other-model", "max_calls_per_pass": 30},
            headers=_auth(owner),
        )
        assert patched.status_code == 200, patched.text
        updated = patched.json()
        assert updated["mode"] == "api"
        assert updated["model"] == "other-model"
        assert updated["share_growth_context"] is True
        assert updated["api_key_configured"] is True
        assert json.loads(cfg_path.read_text(encoding="utf-8"))["key"] == rotated_marker

        # Explicit removal works without changing the destination.
        patched = await http.patch(
            "/api/host/classifier",
            json={"clear_api_key": True, "share_growth_context": False},
            headers=_auth(owner),
        )
        assert patched.status_code == 200, patched.text
        updated = patched.json()
        assert updated["api_key_configured"] is False
        assert updated["share_growth_context"] is False
        assert "key" not in json.loads(cfg_path.read_text(encoding="utf-8"))

        # A provider change is also a destination change and clears the key and consent.
        assert (
            await http.patch(
                "/api/host/classifier",
                json={"api_key": "provider-bound-key", "share_growth_context": True},
                headers=_auth(owner),
            )
        ).status_code == 200
        patched = await http.patch(
            "/api/host/classifier",
            json={"provider": "openai", "share_growth_context": True},
            headers=_auth(owner),
        )
        assert patched.status_code == 200, patched.text
        updated = patched.json()
        assert updated["provider"] == "openai"
        assert updated["api_key_configured"] is False
        assert updated["share_growth_context"] is False

        # Switching back to local does not require a model, and loopback HTTP is allowed.
        local_ep = await http.patch(
            "/api/host/classifier",
            json={"mode": "local", "endpoint": "http://127.0.0.1:11434/v1"},
            headers=_auth(owner),
        )
        assert local_ep.status_code == 200, local_ep.text
        assert local_ep.json()["endpoint"] == "http://127.0.0.1:11434/v1"
        assert local_ep.json()["mode"] == "local"

        # Validation failures.
        assert (await http.patch("/api/host/classifier", json={}, headers=_auth(owner))).status_code == 400
        assert (await http.patch("/api/host/classifier", json={"mode": "invalid"}, headers=_auth(owner))).status_code == 422
        assert (await http.patch("/api/host/classifier", json={"max_calls_per_pass": 0}, headers=_auth(owner))).status_code == 422
        assert (await http.patch("/api/host/classifier", json={"max_calls_per_pass": 101}, headers=_auth(owner))).status_code == 422
        assert (await http.patch("/api/host/classifier", json={"forgetKey": True}, headers=_auth(owner))).status_code == 422
        assert (await http.patch("/api/host/classifier", json={"api_key": "   "}, headers=_auth(owner))).status_code == 400
        assert (
            await http.patch(
                "/api/host/classifier",
                json={"api_key": "new", "clear_api_key": True},
                headers=_auth(owner),
            )
        ).status_code == 400
        assert (
            await http.patch(
                "/api/host/classifier",
                json={"mode": "hybrid", "model": "   "},
                headers=_auth(owner),
            )
        ).status_code == 400
        assert (
            await http.patch(
                "/api/host/classifier",
                json={"provider": "   "},
                headers=_auth(owner),
            )
        ).status_code == 400
        assert (await http.patch("/api/host/classifier", json={"endpoint": "http://remote.example.test/v1"}, headers=_auth(owner))).status_code == 400


# ---------------------------------------------------------------- Raga domain summary


@pytest.mark.asyncio
async def test_raga_summary_reads_live_schema_and_degrades_when_unmigrated(clean_db, make_database, bridge, tmp_path):
    _, viewer = connections.issue("viewer", ["read"])
    doc = bridge.openapi_document()

    # 1. Database exists, but raga schema is not migrated yet -> available: False, no crash.
    empty_db_url = make_database()
    env_unmigrated = _isolated_env(tmp_path, RAGA_DATABASE_URL=empty_db_url)
    server, client = _connect(bridge, env_unmigrated)
    async with server.session_manager.run(), client as http:
        res = await http.get("/api/host/domains/raga/summary", headers=_auth(viewer))
        assert res.status_code == 200
        data = res.json()
        _conforms(doc, "RagaSummary", data)
        assert data["available"] is False
        assert data["configured"] is True
        assert data["tracks_count"] == 0

    # 2. Migrated & populated Raga database -> returns real tracks, recent plays, top artists, last_synced_at.
    raga_db_url = make_database()
    _migrate_raga(raga_db_url)
    now = datetime.now(timezone.utc)
    t1 = now - timedelta(minutes=30)
    t2 = now - timedelta(minutes=20)
    t3 = now - timedelta(minutes=10)
    sync_at = now - timedelta(minutes=5)

    _exec_sql(
        raga_db_url,
        "INSERT INTO raga.items (provider, item_type, item_id, name, artist_names) VALUES "
        "('spotify', 'track', 'trk1', 'Raga Yaman', ARRAY['Artist Alpha']), "
        "('spotify', 'track', 'trk2', 'Evening Alap', ARRAY['Artist Alpha', 'Artist Beta']), "
        "('spotify', 'episode', 'ep1', 'Podcast Ep', ARRAY['Host'])",
    )
    _exec_sql(
        raga_db_url,
        "INSERT INTO raga.plays (provider, item_type, item_id, played_at, source) VALUES "
        "('spotify', 'track', 'trk1', %s, 'recently_played'), "
        "('spotify', 'track', 'trk2', %s, 'recently_played'), "
        "('spotify', 'track', 'trk1', %s, 'recently_played')",
        (t1, t2, t3),
    )
    _exec_sql(
        raga_db_url,
        "INSERT INTO raga.ingest_runs (provider, started_at, finished_at, received, applied, ok) "
        "VALUES ('spotify', %s, %s, 3, 3, true)",
        (sync_at - timedelta(seconds=5), sync_at),
    )

    env_live = _isolated_env(tmp_path, RAGA_DATABASE_URL=raga_db_url)
    server, client = _connect(bridge, env_live)
    async with server.session_manager.run(), client as http:
        res = await http.get("/api/host/domains/raga/summary", headers=_auth(viewer))
        assert res.status_code == 200, res.text
        summary = res.json()
        _conforms(doc, "RagaSummary", summary)
        assert summary["available"] is True
        assert summary["configured"] is True
        assert summary["tracks_count"] == 2
        assert summary["desktop_bundle_id"] == "org.omnios.raga"
        assert summary["last_synced_at"] is not None
        assert len(summary["recent_plays"]) == 3
        assert summary["recent_plays"][0]["track_name"] == "Raga Yaman"
        assert summary["recent_plays"][0]["artist_name"] == "Artist Alpha"
        assert summary["recent_plays"][1]["track_name"] == "Evening Alap"
        assert summary["recent_plays"][1]["artist_name"] == "Artist Alpha, Artist Beta"
        assert summary["top_artists"] == [
            {"name": "Artist Alpha", "plays": 3},
            {"name": "Artist Beta", "plays": 1},
        ]
