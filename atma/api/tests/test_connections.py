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
        "PYTHONPATH": str(MCP),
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
