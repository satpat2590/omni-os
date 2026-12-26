"""Web sign-in, viewer accounts, connections management, and CLI support (OMNI-255)."""
import io
import json
import sys
from pathlib import Path

import httpx
import psycopg2
import pytest
from jsonschema import Draft202012Validator
from psycopg2.extras import Json

from migrate import migrate, migrations
from utils import connections, web_auth

ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"
SCRIPTS = ROOT / "scripts"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    monkeypatch.setattr(local_server, "LOGIN", local_server.Throttle(per_client=3, total=5))
    return local_server


def _connect(bridge):
    server = bridge.build_server()
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, {})),
        base_url=BASE,
    )
    return server, client


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _conforms(bridge, name, value):
    document = bridge.openapi_document()
    schema = {"$ref": f"#/components/schemas/{name}", "components": document["components"]}
    errors = [e.message for e in Draft202012Validator(schema).iter_errors(value)]
    assert not errors, (name, errors[:3])


def _one(url, sql):
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchall() if cur.description else []
        con.commit()
        return rows
    finally:
        con.close()


# ---------------------------------------------------------------- migration 026

def test_web_auth_migration_is_idempotent_and_enforces_constraints(make_database):
    url = make_database()
    applied = migrate(url, out=io.StringIO())
    assert "026" in applied
    by_version = dict(migrations())
    assert by_version["026"].name == "026_web_auth.sql"

    # Re-running 026 under empty search_path must be harmless.
    _one(url, "SET LOCAL search_path = '';\n" + by_version["026"].read_text())

    cols = {
        c for (c,) in _one(
            url,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='atma_web_users'",
        )
    }
    assert cols == {
        "id", "username", "display_name", "password_hash", "role",
        "permissions", "is_active", "created_at", "updated_at", "last_login_at",
    }

    indexes = {
        idx for (idx,) in _one(
            url,
            "SELECT indexname FROM pg_indexes WHERE schemaname='public' "
            "AND tablename IN ('atma_web_users', 'atma_connections')",
        )
    }
    assert "idx_atma_web_users_active" in indexes
    assert "idx_atma_connections_active_name" in indexes

    with pytest.raises(psycopg2.errors.CheckViolation):
        _one(
            url,
            "INSERT INTO public.atma_web_users(username, password_hash, role, permissions) "
            "VALUES ('validuser', 'scrypt$1$1$1$aa$bb', 'admin', ARRAY['read'])",
        )
    with pytest.raises(psycopg2.errors.CheckViolation):
        _one(
            url,
            "INSERT INTO public.atma_web_users(username, password_hash, role, permissions) "
            "VALUES ('UpperCase', 'scrypt$1$1$1$aa$bb', 'owner', ARRAY['read'])",
        )


# ---------------------------------------------------------------- password hashing & helpers

def test_password_hashing_and_verification():
    digest_a = web_auth.hash_password("correct-horse-battery")
    digest_b = web_auth.hash_password("correct-horse-battery")
    assert digest_a != digest_b
    parts = digest_a.split("$")
    assert len(parts) == 6 and parts[0] == "scrypt"
    assert int(parts[1]) == web_auth.SCRYPT_N
    assert web_auth.verify_password("correct-horse-battery", digest_a) is True
    assert web_auth.verify_password("correct-horse-battery", digest_b) is True
    assert web_auth.verify_password("wrong-password", digest_a) is False
    assert web_auth.verify_password("correct-horse-battery", "not-a-hash") is False
    assert web_auth.verify_password("correct-horse-battery", "pbkdf2$1$1$1$aa$bb") is False
    assert web_auth.verify_password("correct-horse-battery", digest_a[:-2] + "00") is False
    assert web_auth.verify_password(None, digest_a) is False

    for short in ("", "short", "1234567"):
        with pytest.raises(ValueError, match="at least 8"):
            web_auth.hash_password(short)


def test_web_user_lifecycle_helpers(clean_db):
    assert web_auth.has_active_web_users() is False

    owner = web_auth.upsert_web_user("  Owner@Example.Test ", "owner-pass-123", role="owner", display_name="Owner")
    assert owner["username"] == "owner@example.test"
    assert owner["role"] == "owner"
    assert owner["permissions"] == ["check_in", "confirm", "manage", "read"]
    assert owner["is_active"] is True
    assert "password_hash" not in owner
    assert web_auth.has_active_web_users() is True

    # Cannot demote the last active owner.
    with pytest.raises(ValueError, match="last active owner"):
        web_auth.upsert_web_user("owner@example.test", "owner-pass-123", role="viewer")

    viewer = web_auth.upsert_web_user("guest_1", "viewer-pass-123", role="viewer", display_name="Guest One")
    other_viewer = web_auth.upsert_web_user("guest21", "viewer-pass-456", role="viewer", display_name="Guest 21")
    assert viewer["permissions"] == ["read"]
    assert other_viewer["permissions"] == ["read"]

    # Login creates a scoped connection with sanitized name <= 64 chars.
    s1 = web_auth.authenticate_web_user("guest_1", "viewer-pass-123", device_label="My Laptop (Safari)!")
    s2 = web_auth.authenticate_web_user("guest21", "viewer-pass-456", device_label="Phone")
    assert s1 is not None and s2 is not None
    assert s1["name"] == "web:guest_1:my-laptop-safari"
    assert len(s1["name"]) <= 64
    assert s1["permissions"] == ["read"]
    assert connections.read_identity(s1["credential"])["id"] == s1["connection_id"]
    assert connections.read_identity(s2["credential"])["id"] == s2["connection_id"]

    # Long username stays <= 64 chars and revokes cleanly when disabled.
    long_user = "a" * 75 + "@example.test"
    web_auth.upsert_web_user(long_user, "long-pass-123", role="viewer")
    s_long = web_auth.authenticate_web_user(long_user, "long-pass-123", device_label="desktop-browser")
    assert s_long is not None and len(s_long["name"]) <= 64
    assert web_auth.disable_web_user(long_user) is True
    with pytest.raises(PermissionError):
        connections.read_identity(s_long["credential"])

    # Disabling guest_1 must NOT revoke guest21's connection (underscore LIKE escaping!).
    assert web_auth.disable_web_user("guest_1") is True
    with pytest.raises(PermissionError):
        connections.read_identity(s1["credential"])
    assert connections.read_identity(s2["credential"])["id"] == s2["connection_id"]

    # Unknown user and wrong password return None cleanly.
    assert web_auth.authenticate_web_user("nobody", "any-password-123") is None
    assert web_auth.authenticate_web_user("guest_1", "viewer-pass-123") is None
    assert web_auth.authenticate_web_user("guest21", "wrong-pass") is None

    listed = web_auth.list_web_users()
    assert all("password_hash" not in row for row in listed)
    assert any(row["username"] == "guest21" and row["last_login_at"] is not None for row in listed)

    summary = connections.list_connections_summary()
    assert all("token_digest" not in row for row in summary)
    by_id = {row["id"]: row for row in summary}
    assert by_id[s1["connection_id"]]["active"] is False
    assert by_id[s2["connection_id"]]["active"] is True


# ---------------------------------------------------------------- bridge HTTP endpoints

@pytest.mark.asyncio
async def test_auth_status_login_logout_and_rate_limit(clean_db, bridge):
    server, client = _connect(bridge)
    async with server.session_manager.run(), client as http:
        # Public status before any user exists.
        status_off = await http.get("/api/auth/status")
        assert status_off.status_code == 200
        assert status_off.headers["cache-control"] == "no-store"
        assert status_off.json() == {"password_login_enabled": False, "pairing_enabled": True, "passkeys_enabled": False}
        _conforms(bridge, "AuthStatus", status_off.json())

        web_auth.upsert_web_user("owner", "strong-owner-pass", role="owner", display_name="Primary Owner")

        status_on = await http.get("/api/auth/status")
        assert status_on.status_code == 200
        assert status_on.json() == {"password_login_enabled": True, "pairing_enabled": True, "passkeys_enabled": False}

        # Login success.
        logged_in = await http.post(
            "/api/auth/login",
            json={"username": "OWNER", "password": "strong-owner-pass", "device": "Chrome Desktop"},
        )
        assert logged_in.status_code == 200, logged_in.text
        assert logged_in.headers["cache-control"] == "no-store"
        body = logged_in.json()
        _conforms(bridge, "WebLoginResult", body)
        assert body["username"] == "owner"
        assert body["display_name"] == "Primary Owner"
        assert body["role"] == "owner"
        assert body["name"] == "web:owner:chrome-desktop"
        assert body["permissions"] == ["check_in", "confirm", "manage", "read"]
        assert body["mcp_url"] == BASE + "/mcp"
        assert body["rest_base"] == BASE + "/api"

        cred = body["credential"]
        who = await http.get("/api/whoami", headers=_auth(cred))
        assert who.status_code == 200 and who.json()["id"] == body["connection_id"]

        # Logout immediately revokes caller's session token.
        logged_out = await http.post("/api/auth/logout", headers=_auth(cred))
        assert logged_out.status_code == 200
        assert logged_out.json() == {"revoked": True, "connection_id": body["connection_id"]}
        _conforms(bridge, "RevokedConnection", logged_out.json())
        assert (await http.get("/api/whoami", headers=_auth(cred))).status_code == 401

        # Bad credentials return generic 401 and trigger per-IP + global rate limit.
        for _ in range(3):
            bad = await http.post("/api/auth/login", json={"username": "owner", "password": "wrong-password"})
            assert bad.status_code == 401
            assert bad.json() == {"error": "Invalid username or password."}
            assert bad.headers["cache-control"] == "no-store"

        # 4th attempt from same IP is 429 even with the right password.
        throttled = await http.post("/api/auth/login", json={"username": "owner", "password": "strong-owner-pass"})
        assert throttled.status_code == 429
        assert throttled.headers["retry-after"] == "60"

        # Two failures from other IPs hit the global cap (total=5).
        r4 = await http.post(
            "/api/auth/login",
            json={"username": "unknown", "password": "wrong-password"},
            headers={"X-Forwarded-For": "198.51.100.10"},
        )
        assert r4.status_code == 401
        r5 = await http.post(
            "/api/auth/login",
            json={"username": "unknown", "password": "wrong-password"},
            headers={"X-Forwarded-For": "198.51.100.11"},
        )
        assert r5.status_code == 401
        r6 = await http.post(
            "/api/auth/login",
            json={"username": "owner", "password": "strong-owner-pass"},
            headers={"X-Forwarded-For": "198.51.100.12"},
        )
        assert r6.status_code == 429


@pytest.mark.asyncio
async def test_viewer_read_only_enforcement(clean_db, bridge):
    web_auth.upsert_web_user("owner", "owner-pass-123", role="owner")
    web_auth.upsert_web_user("viewer", "viewer-pass-123", role="viewer", display_name="Read Only")
    policy = {"accept": ["owner", "agent"], "agent": {"sources": ["whoop"], "min_duration": 20}}
    task_id = clean_db.query(
        "INSERT INTO tasks (title, category, priority, is_active, is_recurring, verification) "
        "VALUES ('Run 5k', 'physical', 3, true, false, %s) RETURNING id",
        (Json(policy),),
    )[0]["id"]

    server, client = _connect(bridge)
    async with server.session_manager.run(), client as http:
        owner_login = (await http.post(
            "/api/auth/login", json={"username": "owner", "password": "owner-pass-123"}
        )).json()
        viewer_login = (await http.post(
            "/api/auth/login", json={"username": "viewer", "password": "viewer-pass-123", "device": "tablet"}
        )).json()
        assert viewer_login["role"] == "viewer"
        assert viewer_login["permissions"] == ["read"]

        vh = _auth(viewer_login["credential"])
        oh = _auth(owner_login["credential"])

        # Owner logs a completion that needs confirmation.
        done = await http.post(f"/api/tasks/{task_id}/complete", json={"notes": "done"}, headers=oh)
        assert done.status_code == 200
        comp_id = done.json()["completion_id"]

        # Viewer can read tasks, whoami, and connections.
        assert (await http.get("/api/whoami", headers=vh)).status_code == 200
        assert (await http.get("/api/tasks", headers=vh)).status_code == 200
        assert (await http.get("/api/connections", headers=vh)).status_code == 200

        # Viewer is denied all write / check-in / confirm / admin routes.
        assert (await http.post("/api/tasks", json={"title": "Nope", "kind": "task"}, headers=vh)).status_code == 403
        assert (await http.patch(f"/api/tasks/{task_id}", json={"title": "Nope"}, headers=vh)).status_code == 403
        assert (await http.post(f"/api/tasks/{task_id}/archive", headers=vh)).status_code == 403
        assert (await http.post(f"/api/tasks/{task_id}/complete", json={"notes": "nope"}, headers=vh)).status_code == 403
        assert (await http.post(f"/api/completions/{comp_id}/confirm", headers=vh)).status_code == 403
        assert (await http.get("/api/auth/users", headers=vh)).status_code == 403
        assert (await http.post(
            "/api/auth/users",
            json={"username": "extra", "password": "extra-pass-123", "role": "viewer"},
            headers=vh,
        )).status_code == 403
        assert (await http.post("/api/auth/users/owner/disable", headers=vh)).status_code == 403
        assert (await http.post(f"/api/connections/{owner_login['connection_id']}/revoke", headers=vh)).status_code == 403

        # Viewer can sign out themselves.
        assert (await http.post("/api/auth/logout", headers=vh)).status_code == 200
        assert (await http.get("/api/tasks", headers=vh)).status_code == 401


@pytest.mark.asyncio
async def test_owner_user_management_and_connections_api(clean_db, bridge):
    web_auth.upsert_web_user("owner1", "owner1-pass-123", role="owner", display_name="Owner One")
    bot_id, bot_token = connections.issue("external-guide", ["read", "manage", "check_in"])

    server, client = _connect(bridge)
    async with server.session_manager.run(), client as http:
        owner_login = (await http.post(
            "/api/auth/login", json={"username": "owner1", "password": "owner1-pass-123", "device": "laptop"}
        )).json()
        oh = _auth(owner_login["credential"])
        bh = _auth(bot_token)

        # A bot with manage+check_in but WITHOUT confirm is refused on owner-only auth & revoke endpoints.
        assert (await http.get("/api/auth/users", headers=bh)).status_code == 403
        assert (await http.post(
            "/api/auth/users",
            json={"username": "v1", "password": "viewer-pass-123", "role": "viewer"},
            headers=bh,
        )).status_code == 403
        assert (await http.post("/api/auth/users/owner1/disable", headers=bh)).status_code == 403
        assert (await http.post(f"/api/connections/{owner_login['connection_id']}/revoke", headers=bh)).status_code == 403

        # Owner lists users (never includes password_hash).
        users_resp = await http.get("/api/auth/users", headers=oh)
        assert users_resp.status_code == 200
        users = users_resp.json()
        assert len(users) == 1 and users[0]["username"] == "owner1"
        assert "password_hash" not in users[0]
        _conforms(bridge, "WebUser", users[0])

        # Owner cannot disable the last active owner.
        refused_last = await http.post("/api/auth/users/owner1/disable", headers=oh)
        assert refused_last.status_code == 400
        assert "last active owner" in refused_last.json()["error"].lower()

        # Owner creates a viewer (default role=viewer) and a second owner.
        created_viewer = await http.post(
            "/api/auth/users",
            json={"username": "guest", "password": "guest-pass-123", "display_name": "Guest"},
            headers=oh,
        )
        assert created_viewer.status_code == 201, created_viewer.text
        v_body = created_viewer.json()
        assert v_body["role"] == "viewer" and v_body["permissions"] == ["read"]
        assert "password_hash" not in v_body
        _conforms(bridge, "WebUser", v_body)

        created_owner2 = await http.post(
            "/api/auth/users",
            json={"username": "owner2", "password": "owner2-pass-123", "role": "owner"},
            headers=oh,
        )
        assert created_owner2.status_code == 201

        # Guest signs in, then owner disables guest -> guest session immediately revoked.
        guest_login = (await http.post(
            "/api/auth/login", json={"username": "guest", "password": "guest-pass-123"}
        )).json()
        assert (await http.get("/api/whoami", headers=_auth(guest_login["credential"]))).status_code == 200

        disabled = await http.post("/api/auth/users/guest/disable", headers=oh)
        assert disabled.status_code == 200
        assert disabled.json() == {"disabled": True, "username": "guest"}
        _conforms(bridge, "DisabledWebUser", disabled.json())
        assert (await http.get("/api/whoami", headers=_auth(guest_login["credential"]))).status_code == 401
        assert (await http.post(
            "/api/auth/login", json={"username": "guest", "password": "guest-pass-123"}
        )).status_code == 401

        # Disabling unknown user returns 404.
        assert (await http.post("/api/auth/users/no-such-user/disable", headers=oh)).status_code == 404

        # With owner2 active, owner1 CAN disable owner2.
        assert (await http.post("/api/auth/users/owner2/disable", headers=oh)).status_code == 200

        # GET /api/connections shows external bot + web sessions with is_current and no token hashes.
        conns_resp = await http.get("/api/connections", headers=oh)
        assert conns_resp.status_code == 200
        conns = conns_resp.json()
        assert all("token_digest" not in c for c in conns)
        for c in conns:
            _conforms(bridge, "ConnectionSummary", c)
        by_id = {c["id"]: c for c in conns}
        assert by_id[owner_login["connection_id"]]["is_current"] is True
        assert by_id[owner_login["connection_id"]]["active"] is True
        assert by_id[bot_id]["is_current"] is False
        assert by_id[bot_id]["name"] == "external-guide"
        assert by_id[bot_id]["active"] is True
        assert by_id[guest_login["connection_id"]]["active"] is False

        # Cannot revoke own connection via /api/connections/{id}/revoke.
        self_revoke = await http.post(f"/api/connections/{owner_login['connection_id']}/revoke", headers=oh)
        assert self_revoke.status_code == 400
        assert "logout" in self_revoke.json()["error"].lower()

        # Unknown / malformed connection IDs return 404 / 400.
        assert (await http.post("/api/connections/not-a-uuid/revoke", headers=oh)).status_code == 400
        assert (await http.post("/api/connections/00000000-0000-0000-0000-000000000000/revoke", headers=oh)).status_code == 404

        # Revoking external bot immediately invalidates its credential.
        revoked = await http.post(f"/api/connections/{bot_id}/revoke", headers=oh)
        assert revoked.status_code == 200
        assert revoked.json() == {"revoked": True, "connection_id": bot_id}
        _conforms(bridge, "RevokedConnection", revoked.json())
        assert (await http.get("/api/whoami", headers=bh)).status_code == 401


# ---------------------------------------------------------------- CLI commands

def _load_cli(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.syspath_prepend(str(MCP))
    import atma_agent
    import local_server
    monkeypatch.setattr(atma_agent, "runtime_env", lambda: {})
    served = []
    monkeypatch.setattr(local_server, "serve", lambda transport: served.append(transport))
    return atma_agent, served


def _call_cli(agent, argv):
    saved = sys.path.copy()
    try:
        agent.main(argv)
    finally:
        sys.path[:] = saved


def test_atma_agent_web_user_cli_commands(clean_db, monkeypatch, capsys):
    agent, served = _load_cli(monkeypatch)

    # set-password with --password-stdin
    monkeypatch.setattr(sys, "stdin", io.StringIO("cli-owner-pass-123\n"))
    _call_cli(agent, ["set-password", "cli_owner", "--role", "owner", "--display-name", "CLI Owner", "--password-stdin"])
    out = capsys.readouterr().out
    assert "cli_owner" in out and "cli-owner-pass-123" not in out
    assert served == []

    # set-password interactive via getpass
    prompts = iter(["cli-viewer-pass-123", "cli-viewer-pass-123"])
    monkeypatch.setattr(agent.getpass, "getpass", lambda _prompt="": next(prompts))
    _call_cli(agent, ["set-password", "cli_viewer", "--role", "viewer"])
    out = capsys.readouterr().out
    assert "cli_viewer" in out and "viewer" in out and "cli-viewer-pass-123" not in out

    # Mismatched interactive passwords exit 1 cleanly.
    mismatch = iter(["pass-one-123", "pass-two-123"])
    monkeypatch.setattr(agent.getpass, "getpass", lambda _prompt="": next(mismatch))
    with pytest.raises(SystemExit) as caught:
        _call_cli(agent, ["set-password", "cli_viewer", "--role", "viewer"])
    assert caught.value.code == 1
    assert "do not match" in capsys.readouterr().err

    # Sign in as viewer to create an active session.
    session = web_auth.authenticate_web_user("cli_viewer", "cli-viewer-pass-123", device_label="cli-test")
    assert session is not None

    # users (text & json) never leak password hashes.
    _call_cli(agent, ["users"])
    text = capsys.readouterr().out
    assert "cli_owner owner active" in text
    assert "cli_viewer viewer active" in text
    assert "scrypt$" not in text

    _call_cli(agent, ["users", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 2
    assert all("password_hash" not in r for r in rows)

    # disable-user disables account & revokes active web session.
    _call_cli(agent, ["disable-user", "cli_viewer"])
    assert "Disabled cli_viewer" in capsys.readouterr().out
    with pytest.raises(PermissionError):
        connections.read_identity(session["credential"])
    assert web_auth.authenticate_web_user("cli_viewer", "cli-viewer-pass-123") is None
