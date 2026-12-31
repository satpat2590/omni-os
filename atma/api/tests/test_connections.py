import asyncio
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from utils import change_feed, connections
from utils.db import db

MCP = Path(__file__).resolve().parents[2] / "mcp"


@pytest.mark.asyncio
async def test_real_stdio_crud_receipts_and_refresh(clean_db, tmp_path):
    ident, secret = connections.issue("pilot", ["manage","check_in"])
    credential = tmp_path/"client"
    credential.write_text(secret)
    sub_env = {
        "PYTHONPATH": os.pathsep.join([str(MCP), os.environ["PYTHONPATH"]]),
        "ATMA_DATABASE_URL": db.url(),
        "ATMA_CONNECTION_FILE": str(credential),
    }
    for key in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "PYTHON_DOTENV_DISABLED"):
        if key in os.environ:
            sub_env[key] = os.environ[key]
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from local_server import serve; serve('stdio')"],
        env=sub_env,
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        assert "atma_archive_task" in {t.name for t in (await session.list_tools()).tools}
        async def invoke(name, **args):
            r = await session.call_tool("atma_"+name, args)
            assert not r.isError, r.content
            return r.structuredContent
        assert (await invoke("whoami"))["name"] == "pilot"
        first = await invoke("wait_for_progress")
        watcher = asyncio.create_task(invoke("wait_for_progress", after=first["revision"], seconds=5))
        create = dict(request_id="msg-1", title="Go to the gym", routine={"kind":"weekly","count":3,"timezone":"UTC"})
        task = await invoke("create_task", **create)
        assert (await invoke("create_task", **create))["id"] == task["id"]
        refreshed = await watcher
        assert refreshed["changed"] and refreshed["tasks"][0]["id"] == task["id"]
        tid = task["id"]
        done = await invoke("complete_task", request_id="msg-2",task_id=tid)
        assert done["points_earned"] == 10
        assert await invoke("complete_task",request_id="msg-2",task_id=tid) == done
        assert clean_db.query("select count(*) as n from task_completions")[0]["n"] == 1
        assert (await session.call_tool("atma_complete_task",dict(request_id="msg-2",task_id=tid,notes="changed"))).isError
        await invoke("update_task",request_id="msg-3",task_id=tid,changes={"routine":None})
        assert (await invoke("get_task",task_id=tid))["routine"] is None
        await invoke("archive_task",request_id="msg-4",task_id=tid)
        assert (await invoke("list_active_tasks"))["result"] == []
        assert len((await invoke("list_completed_tasks"))["result"]) == 1
        clean_db.query("update atma_connections set revoked_at=now() where id=%s",(ident,))
        assert (await session.call_tool("atma_get_task",{"task_id":tid})).isError


def test_rollback_and_catchup(clean_db):
    initial = change_feed.wait(None,0)
    with pytest.raises(ValueError), db.cursor() as cur:
        cur.execute("INSERT INTO tasks(title) VALUES ('rolled back')")
        raise ValueError()
    assert change_feed.wait(initial,0) == initial
    with db.cursor() as cur:
        cur.execute("INSERT INTO tasks(title) VALUES ('one'),('two')")
    assert change_feed.wait(initial,0) == initial + 1


@pytest.mark.asyncio
async def test_http_credentials_and_scopes(clean_db, monkeypatch):
    import httpx
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import Authenticate, build_server
    server = build_server()
    mcp = server.streamable_http_app()
    mcp.add_middleware(Authenticate)
    _, read = connections.issue("observer", ["read"])
    writer_id, writer = connections.issue("manager", ["manage"])
    async with server.session_manager.run(), httpx.AsyncClient(transport=httpx.ASGITransport(app=mcp),
                                                               base_url="http://127.0.0.1:8765") as http:
        async def tool(token,name,args):
            return await http.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"tools/call",
                                   "params":{"name":name,"arguments":args}}, headers={
                "Accept":"application/json, text/event-stream","Authorization":f"Bearer {token}"})
        assert (await tool("invalid","atma_whoami",{})).status_code == 401
        args = {"request_id":"create","title":"Practice Hiragana"}
        assert (await tool(read,"atma_create_task",args)).json()["result"]["isError"]
        ok = (await tool(writer,"atma_create_task",args)).json()["result"]
        assert not ok["isError"]
        clean_db.query("update atma_connections set revoked_at=now() where id=%s",(writer_id,))
        assert (await tool(writer,"atma_whoami",{})).status_code == 401
        uid = clean_db.query("insert into users(name) values ('other') returning id")[0]["id"]
        tid = clean_db.query("insert into tasks(title,assigned_to) values ('private',%s) returning id",(uid,))[0]["id"]
        assert (await tool(read,"atma_get_task",{"task_id":tid})).json()["result"]["isError"]


@pytest.mark.asyncio
async def test_private_telegram_confirmation(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    from telegram_agent import handle
    calls, replies = [], []
    async def call(name,args):
        calls.append((name,args))
        return {"id":4,"title":"Gym","is_active":True,"message":"Recorded"}
    async def send(method,body):
        replies.append((method,body))
    msg = {"chat":{"type":"private","id":12},"from":{"id":12},"text":"/done 4","date":100}
    await handle({"message":msg,"update_id":70},12,call,send,101)
    data = replies[0][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert [name for name,_ in calls] == ["atma_get_task"]
    callback = {"callback_query":{"message":msg,"from":{"id":12},"id":"c","data":data}}
    await handle(callback,12,call,send,110)
    assert calls[-1] == ("atma_complete_task",{"request_id":"telegram:12:70","task_id":4})
    await handle(callback,12,call,send,800)
    await handle({"message":dict(msg,chat={"type":"group","id":12})},12,call,send,110)
    await handle(callback,13,call,send,110)
    assert len(calls) == 2


def test_owner_id_reads_env_with_default(monkeypatch):
    monkeypatch.delenv("ATMA_OWNER_ID", raising=False)
    assert connections.owner_id() == 1
    monkeypatch.setenv("ATMA_OWNER_ID", "42")
    assert connections.owner_id() == 42


SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


def _rest_client(monkeypatch):
    import httpx
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import build_server, http_app
    server = build_server()
    app = http_app(server)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765")
    return server, http


@pytest.mark.asyncio
async def test_rest_surface_uses_connection_permissions(clean_db, monkeypatch):
    server, client = _rest_client(monkeypatch)
    _, read = connections.issue("observer", ["read"])
    _, writer = connections.issue("desk", ["manage", "check_in"])
    auth = lambda t: {"Authorization": f"Bearer {t}"}
    async with server.session_manager.run(), client as http:
        assert (await http.get("/api/tasks")).status_code == 401
        assert (await http.get("/api/tasks", headers=auth("invalid"))).status_code == 401
        assert (await http.get("/api/whoami", headers=auth(read))).json()["name"] == "observer"
        assert (await http.post("/api/tasks", json={"title": "Practice Hiragana"}, headers=auth(read))).status_code == 403

        made = await http.post("/api/tasks", json={"title": "Practice Hiragana", "kind": "task"},
                               headers={**auth(writer), "Idempotency-Key": "k1"})
        assert made.status_code == 201, made.text
        task = made.json()
        assert task["kind"] == "task"
        again = await http.post("/api/tasks", json={"title": "Practice Hiragana", "kind": "task"},
                                headers={**auth(writer), "Idempotency-Key": "k1"})
        assert again.json()["id"] == task["id"]
        reused = await http.post("/api/tasks", json={"title": "Something else"},
                                 headers={**auth(writer), "Idempotency-Key": "k1"})
        assert reused.status_code == 400

        errand = await http.post("/api/tasks", json={"title": "Return the library books", "kind": "errand"},
                                 headers=auth(writer))
        assert errand.json()["kind"] == "errand" and errand.json()["category"] == "errand"
        assert (await http.post("/api/tasks", json={"title": "x", "kind": "errand", "tag_id": 1},
                                headers=auth(writer))).status_code == 400
        assert (await http.post("/api/tasks", json={"title": ""}, headers=auth(writer))).status_code == 422
        assert (await http.post("/api/tasks", json={"title": "a", "owner": 2}, headers=auth(writer))).status_code == 422
        assert (await http.post("/api/tasks", content=b"not json", headers=auth(writer))).status_code == 400

        listed = (await http.get("/api/tasks", headers=auth(read))).json()
        assert {t["id"] for t in listed} == {task["id"], errand.json()["id"]}

        preview = (await http.get("/api/preview", params={"title": "Meditate daily"}, headers=auth(read))).json()
        assert preview["schedule"]["kind"] == "interval" and preview["kind"] in ("task", "routine")
        assert (await http.get("/api/preview", headers=auth(read))).status_code == 400

        assert (await http.post(f"/api/tasks/{task['id']}/complete", headers=auth(read))).status_code == 403
        done = await http.post(f"/api/tasks/{task['id']}/complete", json={"notes": "20 min"}, headers=auth(writer))
        assert done.status_code == 200, done.text
        assert done.json()["points_earned"] > 0
        assert clean_db.query("select count(*) as n from task_completions")[0]["n"] == 1


@pytest.mark.asyncio
async def test_mcp_kind_and_preview(clean_db, monkeypatch):
    server, client = _rest_client(monkeypatch)
    _, writer = connections.issue("desk", ["manage"])
    async with server.session_manager.run(), client as http:
        async def tool(name, args):
            r = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": name, "arguments": args}}, headers={
                "Accept": "application/json, text/event-stream", "Authorization": f"Bearer {writer}"})
            result = r.json()["result"]
            assert not result["isError"], result
            return result["structuredContent"]
        task = await tool("atma_create_task", {"request_id": "e1", "title": "Pick up the dry cleaning", "kind": "errand"})
        assert task["kind"] == "errand"
        changed = await tool("atma_update_task", {"request_id": "e2", "task_id": task["id"],
                                                  "changes": {"kind": "routine", "routine": {"kind": "weekly", "count": 1, "timezone": "UTC"}}})
        assert changed["kind"] == "routine"
        preview = await tool("atma_preview_task", {"title": "Go to the gym 3x a week"})
        assert preview["schedule"] == {**preview["schedule"], "kind": "weekly", "count": 3}


@pytest.mark.asyncio
async def test_public_urls_are_allowed_hosts(clean_db, monkeypatch):
    import httpx
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import build_server, http_app
    server = build_server("https://192.0.2.10:8766/mcp, https://atma-host.local:8766/mcp")
    _, read = connections.issue("observer", ["read"])
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "atma_whoami", "arguments": {}}}
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {read}"}
    app = http_app(server)
    async with server.session_manager.run():
        for base, ok in (("https://192.0.2.10:8766", True), ("https://atma-host.local:8766", True),
                         ("https://198.51.100.7:8766", False)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as http:
                r = await http.post("/mcp", json=body, headers=headers)
                assert (r.status_code == 200) is ok, (base, r.status_code)


def test_listen_settings_require_tls_beyond_loopback(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import listen_settings
    assert listen_settings({}) == dict(host="127.0.0.1", port=8765, ssl_certfile=None, ssl_keyfile=None)
    cert, key = tmp_path/"server.pem", tmp_path/"server.key"
    cert.write_text("c"); key.write_text("k")
    url = "https://192.0.2.10:8766/mcp"
    with pytest.raises(ValueError, match="TLS"):
        listen_settings({"ATMA_BIND_HOST": "0.0.0.0", "ATMA_PUBLIC_URL": url})
    with pytest.raises(ValueError, match="ATMA_PUBLIC_URL"):
        listen_settings({"ATMA_BIND_HOST": "0.0.0.0", "ATMA_TLS_CERT": str(cert), "ATMA_TLS_KEY": str(key)})
    with pytest.raises(ValueError, match="both"):
        listen_settings({"ATMA_TLS_CERT": str(cert)})
    with pytest.raises(ValueError, match="HTTPS"):
        listen_settings({"ATMA_BIND_HOST": "0.0.0.0", "ATMA_TLS_CERT": str(cert), "ATMA_TLS_KEY": str(key),
                         "ATMA_PUBLIC_URL": "http://192.0.2.10:8766/mcp"})
    with pytest.raises(ValueError, match="not found"):
        listen_settings({"ATMA_TLS_CERT": str(tmp_path/"missing"), "ATMA_TLS_KEY": str(key)})
    lan = listen_settings({"ATMA_BIND_HOST": "0.0.0.0", "ATMA_PORT": "8766", "ATMA_TLS_CERT": str(cert),
                           "ATMA_TLS_KEY": str(key), "ATMA_PUBLIC_URL": url})
    assert lan == dict(host="0.0.0.0", port=8766, ssl_certfile=str(cert), ssl_keyfile=str(key))


def test_agent_keeps_an_explicit_database(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import atma_agent
    monkeypatch.setattr(atma_agent, "runtime_env", lambda: {"ATMA_DATABASE_URL": "dbname=atma", "PGPORT": "5432"})
    assert atma_agent.environment({})["ATMA_DATABASE_URL"] == "dbname=atma"
    chosen = atma_agent.environment({"ATMA_DATABASE_URL": "postgresql:///atma?port=5999", "ATMA_PORT": "1"})
    assert chosen["ATMA_DATABASE_URL"] == "postgresql:///atma?port=5999" and "ATMA_PORT" not in chosen


def test_tls_certificate_verifies_for_its_names_only(monkeypatch, tmp_path):
    import socket
    import ssl
    import threading
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import atma_agent
    ca, cert, key = atma_agent.issue_tls(["127.0.0.1", "atma-host.local", "192.0.2.20"], tmp_path/"tls")
    assert oct((tmp_path/"tls"/"ca.key").stat().st_mode & 0o777) == "0o600"
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    ca_before = ca.read_bytes()
    ca, cert, key = atma_agent.issue_tls(["127.0.0.1", "atma-host.local", "192.0.2.20"], tmp_path/"tls")
    assert ca.read_bytes() == ca_before  # reissuing keeps the CA clients already trust

    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(cert, key)
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def accept(n):
        for _ in range(n):
            conn, _ = listener.accept()
            try:
                with server_ctx.wrap_socket(conn, server_side=True):
                    pass
            except (ssl.SSLError, OSError):
                pass

    names = ("127.0.0.1", "atma-host.local", "192.0.2.20", "elsewhere.example")
    worker = threading.Thread(target=accept, args=(len(names),), daemon=True)
    worker.start()
    client_ctx = ssl.create_default_context(cafile=str(ca))
    outcome = {}
    for name in names:
        with socket.create_connection(("127.0.0.1", port)) as raw:
            try:
                with client_ctx.wrap_socket(raw, server_hostname=name):
                    outcome[name] = True
            except ssl.SSLCertVerificationError:
                outcome[name] = False
    worker.join(5)
    listener.close()
    assert outcome == {"127.0.0.1": True, "atma-host.local": True, "192.0.2.20": True, "elsewhere.example": False}

    # The CA constrains DNS names only: IP name constraints break BoringSSL clients such as Electron.
    from cryptography import x509
    constraints = x509.load_pem_x509_certificate(ca.read_bytes()).extensions.get_extension_for_class(x509.NameConstraints)
    assert constraints.critical
    permitted = constraints.value.permitted_subtrees
    dns = {str(n.value) for n in permitted if isinstance(n, x509.DNSName)}
    assert {"local", "localhost"} <= dns and "elsewhere.example" not in dns
    assert not any(isinstance(n, x509.IPAddress) for n in permitted)


def test_connection_expiration_and_last_used_tracking(clean_db):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    past = now - timedelta(minutes=5)
    future = now + timedelta(days=7)

    expired_id, expired_token = connections.issue("expired-bot", ["read"], expires_at=past)
    active_id, active_token = connections.issue("active-bot", ["read", "check_in"], expires_at=future)

    with pytest.raises(PermissionError, match="unavailable"):
        connections.read_identity(expired_token)

    before = {row["id"]: row for row in connections.list_connections()}
    assert before[expired_id]["status"] == "expired"
    assert before[expired_id]["last_used_at"] is None
    assert before[active_id]["status"] == "active"
    assert before[active_id]["last_used_at"] is None
    assert before[active_id]["expires_at"] is not None

    identity = connections.read_identity(active_token)
    assert identity["name"] == "active-bot"

    after = {row["id"]: row for row in connections.list_connections()}
    assert after[active_id]["last_used_at"] is not None
    assert "token_digest" not in after[active_id]


def test_rotate_connection_atomically_replaces_token_and_rejects_revoked(clean_db):
    from datetime import datetime, timedelta, timezone

    conn_id, old_token = connections.issue("hosted-bot", ["read", "check_in"])
    assert connections.read_identity(old_token)["id"] == conn_id

    new_expiry = datetime.now(timezone.utc) + timedelta(days=30)
    rotated = connections.rotate_connection("hosted-bot", expires_at=new_expiry)
    assert rotated["id"] == conn_id
    assert rotated["name"] == "hosted-bot"
    assert rotated["permissions"] == ["check_in", "read"]
    assert rotated["expires_at"] is not None
    new_token = rotated["token"]
    assert new_token != old_token

    # Old token is invalidated immediately; new token works immediately.
    with pytest.raises(PermissionError):
        connections.read_identity(old_token)
    assert connections.read_identity(new_token)["id"] == conn_id

    # Rotating by ID without expires_at preserves existing expires_at.
    rotated_again = connections.rotate_connection(conn_id)
    assert rotated_again["expires_at"] == rotated["expires_at"]
    assert rotated_again["token"] != new_token
    with pytest.raises(PermissionError):
        connections.read_identity(new_token)
    assert connections.read_identity(rotated_again["token"])["id"] == conn_id

    # Ambiguous active name requires connection ID.
    connections.issue("dup-bot", ["read"])
    connections.issue("dup-bot", ["read"])
    with pytest.raises(ValueError, match="Multiple active connections"):
        connections.rotate_connection("dup-bot")

    # Revoked connection cannot be rotated (neither by ID nor by name).
    clean_db.query("UPDATE atma_connections SET revoked_at=now() WHERE id=%s", (conn_id,))
    with pytest.raises(ValueError, match="revoked"):
        connections.rotate_connection(conn_id)
    with pytest.raises(ValueError, match="revoked"):
        connections.rotate_connection("hosted-bot")


def test_list_invites_reports_statuses_without_secrets(clean_db):
    pending_id, pending_code, _ = connections.invite("pending-client", ["read"])
    redeemed_id, redeemed_code, _ = connections.invite("redeemed-client", ["check_in"])
    expired_id, expired_code, _ = connections.invite("expired-client", ["manage"])

    paired = connections.redeem(redeemed_code)
    clean_db.query(
        "UPDATE atma_connection_invites SET created_at=now() - interval '2 hours', "
        "expires_at=now() - interval '1 hour' WHERE id=%s",
        (expired_id,),
    )

    all_invites = {row["id"]: row for row in connections.list_invites(include_expired=True)}
    assert all_invites[pending_id]["status"] == "pending"
    assert all_invites[pending_id]["connection_id"] is None
    assert all_invites[redeemed_id]["status"] == "redeemed"
    assert all_invites[redeemed_id]["connection_id"] == paired["connection_id"]
    assert all_invites[expired_id]["status"] == "expired"

    for row in all_invites.values():
        assert "code_digest" not in row
        serialized = str(row)
        assert pending_code not in serialized
        assert redeemed_code not in serialized
        assert expired_code not in serialized

    active_only = {row["id"] for row in connections.list_invites(include_expired=False)}
    assert active_only == {pending_id, redeemed_id}


def test_parse_duration():
    from datetime import timedelta

    assert connections.parse_duration("30d") == timedelta(days=30)
    assert connections.parse_duration("24h") == timedelta(hours=24)
    assert connections.parse_duration("15m") == timedelta(minutes=15)
    assert connections.parse_duration("60s") == timedelta(seconds=60)
    for bad in ("", "0d", "-5h", "10w", "abc"):
        with pytest.raises(ValueError):
            connections.parse_duration(bad)
