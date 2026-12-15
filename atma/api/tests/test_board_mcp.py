"""Remote board access through the Atma connection model (OMNI-241).

An agent holding only a bridge credential can read and add board cards without SSH or the host's
instance env. The connection name is the board identity, writes are idempotent, closed cards are
visible, and a revoked connection stops working.
"""
import os
import sys
import uuid
from pathlib import Path

import httpx
import pytest

from utils import connections

ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"
SERVER = os.environ.get("OMNI_TEST_SERVER_URL") or os.environ.get("ATMA_TEST_SERVER_URL")
BASE = "http://127.0.0.1:8765"

if str(ROOT / "core") not in sys.path:
    sys.path.insert(0, str(ROOT / "core"))


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    return local_server


@pytest.fixture
def board_url(monkeypatch):
    """A brand-new board database on the local test server, and OMNI_BOARD_URL pointing at it."""
    if not SERVER:
        pytest.skip("OMNI_TEST_SERVER_URL is not set: no local Postgres to test against")
    import psycopg2
    from psycopg2.extensions import make_dsn, parse_dsn

    from omni_core.board import Board

    parts = parse_dsn(SERVER)
    host = parts.get("host", "")
    if host and not (host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")):
        raise pytest.UsageError("OMNI_TEST_SERVER_URL must be a local server")
    name = f"atma_bridge_board_{uuid.uuid4().hex[:10]}"
    admin = psycopg2.connect(SERVER)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'create database "{name}"')
    dsn = make_dsn(**{**parts, "dbname": name})
    Board(dsn, actor="host-agent").migrate()
    monkeypatch.setenv("OMNI_BOARD_URL", dsn)
    yield dsn
    with admin.cursor() as cur:
        cur.execute(f'drop database if exists "{name}" with (force)')
    admin.close()


def _connect(bridge):
    server = bridge.build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.http_app(server, {})),
                               base_url=BASE)
    return server, client


def _auth(credential, key=None):
    headers = {"Authorization": f"Bearer {credential}"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


async def _mcp(http, credential, name, arguments):
    response = await http.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": name, "arguments": arguments}},
        headers={"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {credential}"},
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result["isError"], result
    content = result["structuredContent"]
    return content["result"] if isinstance(content, dict) and set(content) == {"result"} else content


def _seed(board_url):
    from omni_core.board import Board

    return Board(board_url, actor="host-agent")


@pytest.mark.asyncio
async def test_remote_agent_reads_adds_and_comments_with_manage(clean_db, board_url, bridge):
    seed = _seed(board_url)
    seed.add("Existing board card", domain="platform", labels=["bug"], status="backlog")
    writer_id, writer = connections.issue("Remote-Agent", ["read", "manage"])
    _, reader = connections.issue("remote-reader", ["read"])
    server, client = _connect(bridge)
    async with server.session_manager.run(), client as http:
        # Every MCP board tool a remote agent needs is present; claiming and moving are not.
        tools = {tool.name for tool in await server.list_tools()}
        assert {"board_list", "board_show", "board_add", "board_comment"} <= tools
        assert not ({"board_claim", "board_move", "board_release"} & tools)

        listed = await http.get("/api/board", headers=_auth(reader))
        assert listed.status_code == 200
        assert [card["title"] for card in listed.json()] == ["Existing board card"]

        denied = await http.post("/api/board", json={"title": "Read-only agent finding"},
                                 headers=_auth(reader))
        assert denied.status_code == 403

        card = await http.post(
            "/api/board",
            json={"title": "Remote agent found a bug", "body": "Steps and evidence",
                  "domain": "platform", "labels": ["bug"], "priority": 1, "scope": "base"},
            headers=_auth(writer, "file-1"),
        )
        assert card.status_code == 201, card.text
        made = card.json()
        assert made["created_by"] == "remote-agent"      # the connection name, lowercased by the board
        assert made["status"] == "backlog" and made["domain"] == "platform"
        assert made["labels"] == ["bug"] and made["priority"] == 1

        retry = await http.post(
            "/api/board",
            json={"title": "Remote agent found a bug", "body": "Steps and evidence",
                  "domain": "platform", "labels": ["bug"], "priority": 1, "scope": "base"},
            headers=_auth(writer, "file-1"),
        )
        assert retry.status_code == 201 and retry.json()["id"] == made["id"]
        all_statuses = ("backlog", "ready", "in_progress", "review", "blocked", "done", "dropped")
        assert len(_seed(board_url).list(statuses=all_statuses)) == 2

        reused = await http.post(
            "/api/board", json={"title": "Different title for the same key"},
            headers=_auth(writer, "file-1"),
        )
        assert reused.status_code == 400 and "already used" in reused.json()["error"]

        shown = await http.get(f"/api/board/{made['id']}", headers=_auth(reader))
        assert shown.status_code == 200
        detail = shown.json()
        assert detail["depends_on"] == [] and detail["blocks"] == []
        created_event = detail["events"][0]
        assert created_event["kind"] == "created"
        assert created_event["actor"] == "remote-agent"
        assert created_event["account"] and created_event["os_user"]

        comment = await http.post(
            f"/api/board/{made['id']}/comments", json={"text": "Reproduced on UAT"},
            headers=_auth(writer, "comment-1"),
        )
        assert comment.status_code == 201 and comment.json() == {
            "id": made["id"], "comment": "Reproduced on UAT"}
        again = await http.post(
            f"/api/board/{made['id']}/comments", json={"text": "Reproduced on UAT"},
            headers=_auth(writer, "comment-1"),
        )
        assert again.json() == comment.json()
        commented = [event for event in (await http.get(f"/api/board/{made['id']}",
                                                        headers=_auth(reader))).json()["events"]
                     if event["kind"] == "commented"]
        assert len(commented) == 1 and commented[0]["actor"] == "remote-agent"

        # The same tools work over MCP, and default list includes closed cards.
        tools_card = await _mcp(http, writer, "board_add", {
            "request_id": "mcp-file-1", "title": "Filed over MCP", "domain": "platform",
            "labels": ["bug"], "priority": 3, "scope": "base",
        })
        assert tools_card["created_by"] == "remote-agent"
        _seed(board_url).move(made["id"], "done")
        all_cards = await _mcp(http, reader, "board_list", {})
        assert {card["id"] for card in all_cards} >= {made["id"], tools_card["id"]}
        assert {card["status"] for card in all_cards} >= {"done"}
        open_cards = await http.get("/api/board", params={"status": "open"}, headers=_auth(reader))
        assert made["id"] not in {card["id"] for card in open_cards.json()}

        missing = await http.get("/api/board/999999", headers=_auth(reader))
        assert missing.status_code == 404

        # Revoking the connection stops the next write.
        clean_db.query("update atma_connections set revoked_at=now() where id=%s", (writer_id,))
        revoked = await http.post("/api/board", json={"title": "After revoke"},
                                  headers=_auth(writer, "after-revoke"))
        assert revoked.status_code == 401


async def _assert_board_not_configured(http, reader):
    listed = await http.get("/api/board", headers=_auth(reader))
    assert listed.status_code == 400
    assert listed.json() == {"error": "board not configured"}

    response = await http.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "board_list", "arguments": {}}},
        headers={"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {reader}"},
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is True
    # FastMCP prefixes every tool exception. The message after the prefix is the REST error.
    text = " ".join(block.get("text", "") for block in result.get("content", []))
    assert text == "Error executing tool board_list: board not configured"


@pytest.mark.asyncio
async def test_unset_board_url_is_not_configured(clean_db, monkeypatch, bridge):
    """OMNI_BOARD_URL unset or blank must not fall back to OMNI_DATABASE_URL."""
    monkeypatch.delenv("OMNI_BOARD_URL", raising=False)
    monkeypatch.setenv("OMNI_DATABASE_URL", "postgresql://127.0.0.1:1/omni_board_fallback")
    _, reader = connections.issue("remote-reader", ["read"])
    server, client = _connect(bridge)
    async with server.session_manager.run(), client as http:
        await _assert_board_not_configured(http, reader)
        monkeypatch.setenv("OMNI_BOARD_URL", "  ")
        await _assert_board_not_configured(http, reader)


@pytest.mark.asyncio
async def test_remote_add_keeps_board_vocabulary_honest(clean_db, board_url, bridge):
    seed = _seed(board_url)
    seed.add("Vocabulary seed", domain="platform", labels=["bug"], status="backlog")
    _, writer = connections.issue("remote-agent", ["read", "manage"])
    server, client = _connect(bridge)
    async with server.session_manager.run(), client as http:
        bad_domain = await http.post(
            "/api/board", json={"title": "Unknown domain", "domain": "invented-domain"},
            headers=_auth(writer, "bad-domain"),
        )
        assert bad_domain.status_code == 400
        assert "not in use on the board" in bad_domain.json()["error"]

        bad_label = await http.post(
            "/api/board", json={"title": "Unknown label", "labels": ["invented-label"]},
            headers=_auth(writer, "bad-label"),
        )
        assert bad_label.status_code == 400
        assert "invented-label" in bad_label.json()["error"]

        # Existing values still work, and omitting labels is allowed.
        assert (await http.post(
            "/api/board", json={"title": "Known vocabulary", "domain": "platform", "labels": ["bug"]},
            headers=_auth(writer, "known-vocab"),
        )).status_code == 201
        assert (await http.post(
            "/api/board", json={"title": "No labels"},
            headers=_auth(writer, "no-labels"),
        )).status_code == 201
