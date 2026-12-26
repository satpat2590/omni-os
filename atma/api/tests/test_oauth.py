"""OAuth 2.1 + dynamic client registration for the MCP bridge (OMNI-112)."""
import base64
import hashlib
import secrets
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from utils import connections, oauth, web_auth

ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"
BASE = "http://127.0.0.1:8765"
REDIRECT = "http://127.0.0.1:9876/callback"


def _pkce():
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return verifier, challenge


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    monkeypatch.setattr(local_server, "CONSENT", local_server.Throttle(per_client=3, total=5))
    return local_server


def _client(bridge):
    server = bridge.build_server()
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, {})),
        base_url=BASE,
        follow_redirects=False,
    )
    return server, client


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------- unit: PKCE, redirects, scopes


def test_pkce_s256_accepts_the_matching_verifier_only():
    verifier, challenge = _pkce()
    assert oauth.verify_pkce(verifier, challenge)
    assert not oauth.verify_pkce(verifier + "x", challenge)
    assert not oauth.verify_pkce("short", challenge)
    assert oauth.s256_challenge(verifier) == challenge


def test_redirect_uri_validation():
    assert oauth.validate_redirect_uri(REDIRECT) == REDIRECT
    assert oauth.validate_redirect_uri("https://client.example.test/cb")
    assert oauth.validate_redirect_uri("com.example.app:/oauth/callback")
    for bad in (
        "http://evil.example.test/cb",
        "https://client.example.test/cb#frag",
        "javascript:alert(1)",
        "not-a-uri",
        "",
    ):
        with pytest.raises(oauth.OAuthError):
            oauth.validate_redirect_uri(bad)


def test_parse_scopes_always_includes_read():
    assert oauth.parse_scopes("manage") == ["read", "manage"]
    assert oauth.parse_scopes(None) == ["read", "check_in", "manage"]
    with pytest.raises(oauth.OAuthError):
        oauth.parse_scopes("admin")


def _form_action(csp: str) -> str:
    for part in csp.split(";"):
        directive = part.strip()
        if directive.startswith("form-action "):
            return directive
    raise AssertionError(f"no form-action in CSP: {csp}")


def test_consent_csp_form_action_allows_self_and_redirect_origin():
    cases = {
        "https://client.example.test/oauth/callback": "https://client.example.test",
        "https://client.example.test:8443/cb": "https://client.example.test:8443",
        "http://127.0.0.1:9876/callback": "http://127.0.0.1:9876",
        "http://localhost:3456/callback": "http://localhost:3456",
        "com.example.app:/oauth/callback": "com.example.app:",
    }
    for redirect_uri, source in cases.items():
        csp = oauth.consent_content_security_policy(redirect_uri)
        action = _form_action(csp)
        assert "'self'" in action
        assert source in action.split()
        assert ";" not in source
        assert " " not in source

    # A path may contain punctuation; CSP still gets only the parsed origin.
    weird = "https://client.example.test/cb;script-src *"
    assert oauth.csp_form_action_source(weird) == "https://client.example.test"
    assert "script-src" not in oauth.consent_content_security_policy(weird)


# ---------------------------------------------------------------- discovery and DCR


@pytest.mark.asyncio
async def test_metadata_discovery_is_public(clean_db, bridge):
    server, client = _client(bridge)
    async with server.session_manager.run(), client as http:
        prm = await http.get("/.well-known/oauth-protected-resource")
        assert prm.status_code == 200
        assert prm.json()["authorization_servers"] == [BASE]
        as_meta = await http.get("/.well-known/oauth-authorization-server")
        assert as_meta.json()["registration_endpoint"] == BASE + "/oauth/register"
        denied = await http.get("/api/whoami")
        assert denied.status_code == 401
        assert BASE + "/.well-known/oauth-protected-resource" in denied.headers["www-authenticate"]
        atma = await http.get("/.well-known/atma")
        assert atma.status_code == 200 and atma.json()["auth"]["scheme"] == "bearer"


@pytest.mark.asyncio
async def test_dynamic_client_registration_and_redirect_validation(clean_db, bridge):
    server, client = _client(bridge)
    async with server.session_manager.run(), client as http:
        created = await http.post("/oauth/register", json={
            "redirect_uris": [REDIRECT],
            "client_name": "hosted-connector",
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
        })
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["client_id"].startswith("atma_")
        assert body["redirect_uris"] == [REDIRECT]
        assert body["token_endpoint_auth_method"] == "none"

        refused = await http.post("/oauth/register", json={"redirect_uris": ["http://evil.example.test/cb"]})
        assert refused.status_code == 400
        assert refused.json()["error"] == "invalid_redirect_uri"

        missing = await http.post("/oauth/register", json={"client_name": "no-uris"})
        assert missing.status_code == 400


@pytest.mark.asyncio
async def test_consent_page_csp_form_action_allows_registered_redirect(clean_db, bridge):
    _, challenge = _pkce()
    cases = (
        ("https://client.example.test/oauth/callback", "https://client.example.test"),
        ("http://127.0.0.1:9876/callback", "http://127.0.0.1:9876"),
        ("http://localhost:3456/callback", "http://localhost:3456"),
        ("com.example.app:/oauth/callback", "com.example.app:"),
    )
    server, client = _client(bridge)
    async with server.session_manager.run(), client as http:
        for redirect_uri, source in cases:
            created = await http.post("/oauth/register", json={
                "redirect_uris": [redirect_uri], "client_name": "csp-client",
            })
            assert created.status_code == 201, created.text
            page = await http.get("/oauth/authorize", params={
                "response_type": "code",
                "client_id": created.json()["client_id"],
                "redirect_uri": redirect_uri,
                "scope": "read",
                "state": "xyz",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": BASE + "/mcp",
            })
            assert page.status_code == 200, page.text
            action = _form_action(page.headers["content-security-policy"])
            tokens = action.split()
            assert tokens[0] == "form-action"
            assert "'self'" in tokens
            assert source in tokens


# ---------------------------------------------------------------- authorization code + PKCE


async def _register(http, name="oauth-client"):
    created = await http.post("/oauth/register", json={"redirect_uris": [REDIRECT], "client_name": name})
    assert created.status_code == 201, created.text
    return created.json()["client_id"]


async def _authorize_page(http, client_id, challenge, scope="read check_in"):
    page = await http.get("/oauth/authorize", params={
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "scope": scope,
        "state": "xyz",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": BASE + "/mcp",
    })
    assert page.status_code == 200, page.text
    assert "Authorize Atma access" in page.text
    marker = 'name="request_id" value="'
    start = page.text.index(marker) + len(marker)
    return page.text[start:page.text.index('"', start)]


async def _approve(http, request_id, **proof):
    data = {"request_id": request_id, "decision": "approve", "scope": ["read", "check_in"], **proof}
    return await http.post("/oauth/authorize", data=data)


def _code_from(redirect):
    assert redirect.status_code == 302, redirect.text
    query = parse_qs(urlsplit(redirect.headers["location"]).query)
    assert query["state"] == ["xyz"]
    return query["code"][0]


@pytest.mark.asyncio
async def test_pairing_consent_issues_a_connection_token(clean_db, bridge):
    _, pairing, _ = connections.invite("oauth-pair", ["check_in"])
    server, client = _client(bridge)
    verifier, challenge = _pkce()
    async with server.session_manager.run(), client as http:
        client_id = await _register(http)
        request_id = await _authorize_page(http, client_id, challenge)
        approved = await _approve(http, request_id, pairing_code=pairing)
        code = _code_from(approved)

        token = await http.post("/oauth/token", data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": BASE + "/mcp",
        })
        assert token.status_code == 200, token.text
        issued = token.json()
        assert issued["token_type"] == "Bearer"
        assert "check_in" in issued["scope"] and "read" in issued["scope"]
        who = await http.get("/api/whoami", headers=_auth(issued["access_token"]))
        assert who.status_code == 200
        assert who.json()["name"].startswith("oauth:")
        listed = clean_db.query("SELECT name, permissions FROM atma_connections WHERE name LIKE %s", ("oauth:%",))
        assert listed and "check_in" in listed[0]["permissions"]

        reused = await http.post("/oauth/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": client_id, "code_verifier": verifier,
        })
        assert reused.status_code == 400 and reused.json()["error"] == "invalid_grant"


@pytest.mark.asyncio
async def test_pkce_plain_and_wrong_verifier_are_rejected(clean_db, bridge):
    _, pairing, _ = connections.invite("pkce", ["read"])
    server, client = _client(bridge)
    verifier, challenge = _pkce()
    async with server.session_manager.run(), client as http:
        client_id = await _register(http)
        plain = await http.get("/oauth/authorize", params={
            "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
            "code_challenge": challenge, "code_challenge_method": "plain", "state": "xyz",
        })
        assert plain.status_code == 302
        assert "error=invalid_request" in plain.headers["location"]

        request_id = await _authorize_page(http, client_id, challenge, scope="read")
        code = _code_from(await _approve(http, request_id, pairing_code=pairing))
        bad = await http.post("/oauth/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": client_id, "code_verifier": "A" * 43,
        })
        assert bad.status_code == 400 and bad.json()["error"] == "invalid_grant"

        missing = await http.get("/oauth/authorize", params={
            "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "state": "xyz",
        })
        assert missing.status_code == 302
        assert "error=invalid_request" in missing.headers["location"]


@pytest.mark.asyncio
async def test_consent_denial_and_unauthenticated_approval(clean_db, bridge):
    server, client = _client(bridge)
    _, challenge = _pkce()
    async with server.session_manager.run(), client as http:
        client_id = await _register(http)
        request_id = await _authorize_page(http, client_id, challenge)
        denied = await http.post("/oauth/authorize", data={"request_id": request_id, "decision": "deny"})
        assert denied.status_code == 302
        assert "error=access_denied" in denied.headers["location"]
        assert "state=xyz" in denied.headers["location"]

        request_id = await _authorize_page(http, client_id, challenge)
        stranger = await http.post("/oauth/authorize", data={"request_id": request_id, "decision": "approve"})
        assert stranger.status_code == 401
        assert "Owner pairing code" in stranger.text
        assert clean_db.query("SELECT count(*) AS n FROM atma_oauth_codes")[0]["n"] == 0


@pytest.mark.asyncio
async def test_owner_password_and_manage_session_can_approve(clean_db, bridge):
    web_auth.upsert_web_user("owner", "correct-horse", role="owner")
    _, owner_token = connections.issue("local-owner", ["manage", "check_in"])
    _, viewer = connections.issue("viewer", ["read"])
    server, client = _client(bridge)
    verifier, challenge = _pkce()
    async with server.session_manager.run(), client as http:
        client_id = await _register(http, "password-client")
        request_id = await _authorize_page(http, client_id, challenge, scope="read manage")
        approved = await http.post("/oauth/authorize", data={
            "request_id": request_id, "decision": "approve",
            "username": "owner", "password": "correct-horse", "scope": ["read", "manage"],
        })
        code = _code_from(approved)
        token = await http.post("/oauth/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": client_id, "code_verifier": verifier,
        })
        assert token.status_code == 200, token.text
        manage = token.json()["access_token"]
        created = await http.post("/api/tasks", json={"title": "From oauth"}, headers=_auth(manage))
        assert created.status_code in (200, 201), created.text

        request_id = await _authorize_page(http, client_id, challenge, scope="read")
        via_session = await http.post(
            "/oauth/authorize",
            data={"request_id": request_id, "decision": "approve", "scope": "read"},
            headers=_auth(owner_token),
        )
        assert via_session.status_code == 302

        request_id = await _authorize_page(http, client_id, challenge, scope="read")
        refused = await http.post(
            "/oauth/authorize",
            data={"request_id": request_id, "decision": "approve", "scope": "read"},
            headers=_auth(viewer),
        )
        assert refused.status_code == 401


@pytest.mark.asyncio
async def test_scope_enforcement_and_revocation(clean_db, bridge):
    _, pairing, _ = connections.invite("scoped", ["read"])
    server, client = _client(bridge)
    verifier, challenge = _pkce()
    async with server.session_manager.run(), client as http:
        client_id = await _register(http, "scoped-client")
        request_id = await _authorize_page(http, client_id, challenge, scope="read manage")
        # Pairing invite only holds read, so manage is dropped even if requested.
        approved = await http.post("/oauth/authorize", data={
            "request_id": request_id, "decision": "approve",
            "pairing_code": pairing, "scope": ["read", "manage"],
        })
        code = _code_from(approved)
        token = await http.post("/oauth/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": client_id, "code_verifier": verifier,
        })
        access = token.json()["access_token"]
        assert token.json()["scope"] == "read"
        who = await http.get("/api/whoami", headers=_auth(access))
        assert who.status_code == 200
        blocked = await http.post("/api/tasks", json={"title": "Nope"}, headers=_auth(access))
        assert blocked.status_code == 403

        row = clean_db.query("SELECT id FROM atma_connections WHERE token_digest=%s",
                             (connections.digest(access),))[0]
        connections.revoke_connection(row["id"])
        revoked = await http.get("/api/whoami", headers=_auth(access))
        assert revoked.status_code == 401


@pytest.mark.asyncio
async def test_pairing_and_bearer_still_work(clean_db, bridge):
    _, secret = connections.issue("legacy", ["read"])
    _, code, _ = connections.invite("still-pairs", ["read"])
    server, client = _client(bridge)
    async with server.session_manager.run(), client as http:
        who = await http.get("/api/whoami", headers=_auth(secret))
        assert who.status_code == 200 and who.json()["name"] == "legacy"
        paired = await http.post("/api/pair", json={"code": code})
        assert paired.status_code == 201
        assert (await http.get("/.well-known/atma")).json()["mcp_url"] == BASE + "/mcp"


@pytest.mark.asyncio
async def test_wrong_redirect_on_token_and_authorize(clean_db, bridge):
    _, pairing, _ = connections.invite("redir", ["read"])
    server, client = _client(bridge)
    verifier, challenge = _pkce()
    async with server.session_manager.run(), client as http:
        client_id = await _register(http)
        bad = await http.get("/oauth/authorize", params={
            "response_type": "code", "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:1/other",
            "code_challenge": challenge, "code_challenge_method": "S256",
        })
        assert bad.status_code == 400
        request_id = await _authorize_page(http, client_id, challenge, scope="read")
        code = _code_from(await _approve(http, request_id, pairing_code=pairing))
        mismatch = await http.post("/oauth/token", data={
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": "http://127.0.0.1:1/other",
            "client_id": client_id, "code_verifier": verifier,
        })
        assert mismatch.status_code == 400
