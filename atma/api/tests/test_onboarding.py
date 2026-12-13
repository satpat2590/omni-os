"""Dynamic client onboarding (migration 013): pairing codes, discovery, CA pinning, client configs."""
import io
import json
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from utils import connections

ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    monkeypatch.setattr(local_server, "PAIRING", local_server.Throttle(per_client=3, total=5))
    return local_server


@pytest.fixture
def pair_cli(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import atma_pair
    return atma_pair


@pytest.fixture
def ca_pem(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from atma_agent import issue_tls
    ca, cert, _ = issue_tls(["localhost"], tmp_path / "tls")
    return ca


# ---------------------------------------------------------------- invite and redeem

def test_a_code_redeems_once_for_the_invited_permissions(clean_db):
    _, code, expires = connections.invite("phone", ["check_in"])
    assert len(code) == 11 and code[5] == "-"
    paired = connections.redeem(code.lower().replace("-", " "))   # forgiving about case and spacing
    assert paired["name"] == "phone" and paired["permissions"] == ["check_in", "read"]
    identity = connections.read_identity(paired["credential"])
    assert str(identity["id"]) == str(paired["connection_id"])
    with pytest.raises(PermissionError):
        connections.redeem(code)
    stored = clean_db.query("SELECT code_digest, redeemed_at, connection_id::text AS c FROM atma_connection_invites")[0]
    assert stored["redeemed_at"] and stored["c"] == str(paired["connection_id"])
    assert code.replace("-", "") not in stored["code_digest"]


def test_expired_and_wrong_codes_fail_alike(clean_db):
    _, code, _ = connections.invite("laptop", ["read"])
    clean_db.query("UPDATE atma_connection_invites SET created_at = now() - interval '2 hours', "
                   "expires_at = now() - interval '1 minute'")
    messages = set()
    for attempt in (code, "ABCDE-FGHJK", "short", ""):
        with pytest.raises(PermissionError) as refused:
            connections.redeem(attempt)
        messages.add(str(refused.value))
    assert messages == {connections.INVALID_CODE}


def test_invites_validate_like_grants(clean_db):
    with pytest.raises(ValueError):
        connections.invite("", ["read"])
    with pytest.raises(ValueError):
        connections.invite("x", ["admin"])
    with pytest.raises(ValueError):
        connections.invite("x", ["read"], minutes=0)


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


@pytest.mark.asyncio
async def test_passkey_cookie_is_scoped_to_app_and_uses_connection_revocation(clean_db, bridge):
    host = "https://atma.example.test"
    server = bridge.build_server(host + "/mcp")
    app = bridge.http_app(server, env={"ATMA_PASSKEY_ORIGIN": host})
    from browser_passkeys import COOKIE
    connection_id, _ = connections.issue("phone", ["read"])
    clean_db.query("INSERT INTO atma_passkeys VALUES (%s,%s,%s,%s,%s)",
                   (b"example id", connection_id, b"example public key", 0, b"user handle"))
    with pytest.raises(ValueError, match="enroll a new key"):
        connections.rotate_connection(connection_id)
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
        clean_db.query("UPDATE atma_browser_sessions SET expires_at=now() WHERE connection_id=%s", (connection_id,))
        assert (await http.get("/api/whoami", headers=headers)).status_code == 401
        clean_db.query("UPDATE atma_browser_sessions SET expires_at=now()+interval '1 hour' WHERE connection_id=%s",
                       (connection_id,))
        clean_db.query("UPDATE atma_connections SET revoked_at=now() WHERE id=%s", (connection_id,))
        assert (await http.get("/api/whoami", headers=headers)).status_code == 401


# ---------------------------------------------------------------- bridge routes

@pytest.mark.asyncio
async def test_pairing_over_rest(clean_db, bridge):
    _, code, _ = connections.invite("desk", ["manage"])
    server = bridge.build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(server)),
                               base_url="http://127.0.0.1:8765")
    async with server.session_manager.run(), client as http:
        found = await http.get("/.well-known/atma")
        assert found.status_code == 200
        discovery = found.json()
        assert discovery["service"] == "atma" and discovery["mcp_url"] == "http://127.0.0.1:8765/mcp"
        assert discovery["auth"]["pairing"]["url"] == "http://127.0.0.1:8765/api/pair"
        assert discovery["tls"] == {"private_ca": None}
        assert (await http.get("/api/tasks")).status_code == 401         # everything else still needs a credential
        assert (await http.get("/.well-known/atma/ca.pem")).status_code == 404
        paired = await http.post("/api/pair", json={"code": code})
        assert paired.status_code == 201, paired.text
        assert paired.headers["cache-control"] == "no-store"
        body = paired.json()
        assert body["permissions"] == ["manage", "read"] and body["rest_base"] == "http://127.0.0.1:8765/api"
        who = await http.get("/api/whoami", headers={"Authorization": f"Bearer {body['credential']}"})
        assert who.status_code == 200 and who.json()["name"] == "desk"
        again = await http.post("/api/pair", json={"code": code})
        assert again.status_code == 400 and "already used" in again.json()["error"]


@pytest.mark.asyncio
async def test_pairing_is_throttled(clean_db, bridge):
    server = bridge.build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(server)),
                               base_url="http://127.0.0.1:8765")
    _, code, _ = connections.invite("desk", ["read"])
    async with server.session_manager.run(), client as http:
        statuses = [(await http.post("/api/pair", json={"code": "ZZZZZ-ZZZZZ"})).status_code for _ in range(3)]
        assert statuses == [400, 400, 400]
        blocked = await http.post("/api/pair", json={"code": code})   # even a good code waits
        assert blocked.status_code == 429 and blocked.headers["retry-after"] == "60"
        other = await http.post("/api/pair", json={"code": "ZZZZZ-ZZZZZ"}, headers={"X-Forwarded-For": "198.51.100.9"})
        assert other.status_code == 400
        await http.post("/api/pair", json={"code": "ZZZZZ-ZZZZZ"}, headers={"X-Forwarded-For": "198.51.100.8"})
        spoofed = await http.post("/api/pair", json={"code": code}, headers={"X-Forwarded-For": "198.51.100.7"})
        assert spoofed.status_code == 429                                # the total cap holds for everyone
        assert (await http.post("/api/pair", content=b"[]")).status_code == 429


@pytest.mark.asyncio
async def test_discovery_names_the_public_url_and_pins_the_ca(clean_db, bridge, ca_pem, monkeypatch):
    monkeypatch.setenv("ATMA_PUBLIC_URL", "https://atma.example.test/mcp")
    monkeypatch.setenv("ATMA_TLS_CA", str(ca_pem))
    server = bridge.build_server("https://atma.example.test/mcp")
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(server)),
                               base_url="https://atma.example.test")
    async with server.session_manager.run(), client as http:
        discovery = (await http.get("/.well-known/atma")).json()
        assert discovery["mcp_url"] == "https://atma.example.test/mcp"
        assert discovery["tls"]["fingerprint"] == bridge.fingerprint(ca_pem.read_text())
        served = await http.get("/.well-known/atma/ca.pem")
        assert served.status_code == 200 and served.text == ca_pem.read_text()


def test_the_ca_is_found_beside_the_certificate(bridge, ca_pem):
    assert bridge.ca_file({"ATMA_TLS_CERT": str(ca_pem.with_name("server.pem"))}) == ca_pem
    assert bridge.ca_file({}) is None
    assert bridge.ca_file({"ATMA_TLS_CA": "/nonexistent/ca.pem"}) is None


# ---------------------------------------------------------------- the client side (atma_pair.py)

def test_base_url(pair_cli):
    assert pair_cli.base_url("https://my-mac.local:8766/mcp") == "https://my-mac.local:8766"
    assert pair_cli.base_url("https://atma.example.test/") == "https://atma.example.test"
    assert pair_cli.base_url("http://localhost:8765") == "http://localhost:8765"
    for bad in ("http://192.0.2.20:8766", "ftp://x", "https://user@host", "not a url"):
        with pytest.raises(ValueError):
            pair_cli.base_url(bad)


def test_fingerprints_agree(pair_cli, bridge, ca_pem):
    pem = ca_pem.read_text()
    printed = bridge.fingerprint(pem)
    assert pair_cli.fingerprint(pem) == printed and printed.startswith("SHA256:")
    assert pair_cli.same_fingerprint(printed.lower(), printed.replace("SHA256:", "").replace(":", ""))


class Fake:
    """urlopen double: answers by path, records the TLS context each call used."""

    def __init__(self, routes):
        self.routes, self.contexts = routes, []

    def __call__(self, request, context=None, timeout=None):
        self.contexts.append(context)
        status, body = self.routes[request.full_url.split("://", 1)[1].split("/", 1)[1]]
        if status >= 400:
            import urllib.error
            raise urllib.error.HTTPError(request.full_url, status, "error", {}, io.BytesIO(body.encode()))

        @contextmanager
        def response():
            yield type("R", (), {"status": status, "read": lambda self: body.encode()})()
        return response()


def test_pinning_refuses_a_different_ca(pair_cli, ca_pem, tmp_path, monkeypatch):
    pem = ca_pem.read_text()
    fake = Fake({".well-known/atma/ca.pem": (200, pem)})
    assert pair_cli.pin_ca("https://h", pair_cli.fingerprint(pem), opener=fake) == pem
    assert fake.contexts[0].verify_mode.name == "CERT_NONE"   # downloaded blind, then checked
    with pytest.raises(RuntimeError, match="does not match"):
        pair_cli.pin_ca("https://h", "SHA256:" + "00:" * 31 + "00", opener=fake)


def test_pair_redeems_over_the_pinned_context(pair_cli, ca_pem):
    discovery = {"auth": {"pairing": {"url": "https://h/api/pair"}}}
    paired = {"name": "phone", "permissions": ["read"], "credential": "s3cret", "mcp_url": "https://h/mcp",
              "rest_base": "https://h/api"}
    fake = Fake({".well-known/atma": (200, json.dumps(discovery)), "api/pair": (201, json.dumps(paired))})
    assert pair_cli.pair("https://h", "ABCDE-FGHJK", ca_pem=ca_pem.read_text(), opener=fake) == (discovery, paired)
    assert all(c.verify_mode.name == "CERT_REQUIRED" for c in fake.contexts)
    fake.routes["api/pair"] = (400, json.dumps({"error": connections.INVALID_CODE}))
    with pytest.raises(RuntimeError, match="wrong, expired"):
        pair_cli.pair("https://h", "ABCDE-FGHJK", opener=fake)


def test_save_keeps_the_credential_private(pair_cli, tmp_path):
    path, ca = pair_cli.save(tmp_path / "atma", "my phone", "s3cret", "PEM")
    assert path.name == "my-phone.credential" and path.read_text() == "s3cret\n"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert ca.read_text() == "PEM"
    with pytest.raises(FileExistsError):
        pair_cli.save(tmp_path / "atma", "my phone", "other")
    pair_cli.save(tmp_path / "atma", "my phone", "other", force=True)
    assert path.read_text() == "other\n"


@pytest.mark.parametrize("client", ["claude-code", "claude-desktop", "curl", "env"])
def test_configs_never_contain_the_credential(pair_cli, client, tmp_path):
    cred = tmp_path / "phone.credential"
    cred.write_text("s3cret\n")
    text = pair_cli.config(client, "https://h/mcp", "https://h/api", cred, tmp_path / "atma-ca.pem")
    assert "s3cret" not in text and ("https://h/mcp" in text or "https://h/api" in text)
    assert "atma-ca.pem" in text
