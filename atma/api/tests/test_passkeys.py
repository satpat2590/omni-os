"""Verified-device WebAuthn access: passkey invites, cookie sessions, CSRF, and revocation."""
from pathlib import Path

import httpx
import pytest

from utils import connections

MCP = Path(__file__).resolve().parents[2] / "mcp"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    monkeypatch.setattr(local_server, "PAIRING", local_server.Throttle(per_client=3, total=5))
    return local_server


def test_passkey_invite_cannot_issue_a_bearer(clean_db):
    _, code, _ = connections.invite("phone", ["check_in"], passkey_only=True)
    digest = clean_db.query("SELECT code_digest FROM atma_connection_invites")[0]["code_digest"]
    assert digest != connections.digest(connections.normalize_code(code))
    with pytest.raises(PermissionError, match="already used"):
        connections.redeem(code)
    _, ordinary, _ = connections.invite("legacy", ["read"])
    with pytest.raises(PermissionError, match="already used"):
        connections.redeem(ordinary, passkey_only=True)
    assert connections.redeem(ordinary)["name"] == "legacy"


def test_passkey_connection_cannot_rotate_its_bearer(clean_db):
    connection_id, _ = connections.issue("phone", ["read"])
    clean_db.query("INSERT INTO atma_passkeys VALUES (%s,%s,%s,%s,%s)",
                   (b"example id", connection_id, b"example public key", 0, b"user handle"))
    with pytest.raises(ValueError, match="enroll a new key"):
        connections.rotate_connection(connection_id)
    summary = {row["id"]: row for row in connections.list_connections_summary()}
    assert summary[connection_id]["passkey"] is True


@pytest.mark.asyncio
async def test_passkey_cookie_is_scoped_to_app_and_uses_connection_revocation(clean_db, bridge):
    host = "https://atma.example.test"
    server = bridge.build_server(host + "/mcp")
    app = bridge.http_app(server, env={"ATMA_PASSKEY_ORIGIN": host})
    from browser_passkeys import COOKIE
    connection_id, bearer = connections.issue("phone", ["read"])
    clean_db.query("INSERT INTO atma_passkeys VALUES (%s,%s,%s,%s,%s)",
                   (b"example id", connection_id, b"example public key", 0, b"user handle"))
    token = "fixture-browser-session"
    clean_db.query("INSERT INTO atma_browser_sessions VALUES (%s,%s,now()+interval '8 hours')",
                   (connections.digest(token), connection_id))
    headers = {"X-Atma-Connection": connection_id}
    async with server.session_manager.run(), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=host, cookies={COOKIE: token},
    ) as http:
        who = await http.get("/api/whoami", headers=headers)
        assert who.status_code == 200 and who.json()["name"] == "phone"
        assert who.headers["cache-control"] == "no-store"
        assert (await http.get("/api/whoami")).status_code == 401
        assert (await http.get("/api/whoami", headers={"Authorization": f"Bearer {token}"})).status_code == 401
        assert (await http.get("/mcp", headers=headers)).status_code == 401
        assert (await http.post("/api/tasks", headers={**headers, "Origin": "https://other.example.test"})).status_code == 403
        assert (await http.post("/api/passkeys/sign-in/options")).status_code == 403
        # REST bearer clients keep working beside the cookie session.
        bearer_who = await http.get("/api/whoami", headers={"Authorization": f"Bearer {bearer}"})
        assert bearer_who.status_code == 200
        clean_db.query("UPDATE atma_browser_sessions SET expires_at=now() WHERE connection_id=%s", (connection_id,))
        assert (await http.get("/api/whoami", headers=headers)).status_code == 401
        clean_db.query("UPDATE atma_browser_sessions SET expires_at=now()+interval '1 hour' WHERE connection_id=%s",
                       (connection_id,))
        clean_db.query("UPDATE atma_connections SET revoked_at=now() WHERE id=%s", (connection_id,))
        assert (await http.get("/api/whoami", headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_passkey_status_and_replayed_challenge_are_rejected(clean_db, bridge):
    host = "https://atma.example.test"
    server = bridge.build_server(host + "/mcp")
    app = bridge.http_app(server, env={"ATMA_PASSKEY_ORIGIN": host})
    async with server.session_manager.run(), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=host,
    ) as http:
        status = await http.get("/api/passkeys")
        assert status.status_code == 200 and status.json() == {"enabled": True}
        auth = await http.get("/api/auth/status")
        assert auth.json()["passkeys_enabled"] is True
        options = await http.post("/api/passkeys/sign-in/options", headers={"Origin": host})
        assert options.status_code == 200
        challenge_id = options.json()["challenge_id"]
        replay = await http.post("/api/passkeys/sign-in/finish", headers={"Origin": host}, json={
            "challenge_id": challenge_id,
            "credential": {"id": "x", "rawId": "x", "type": "public-key", "response": {}},
        })
        assert replay.status_code == 400
        again = await http.post("/api/passkeys/sign-in/finish", headers={"Origin": host}, json={
            "challenge_id": challenge_id,
            "credential": {"id": "x", "rawId": "x", "type": "public-key", "response": {}},
        })
        assert again.status_code == 400
        _, ordinary, _ = connections.invite("laptop", ["read"])
        refused = await http.post("/api/pair", json={"code": ordinary})
        assert refused.status_code == 201
