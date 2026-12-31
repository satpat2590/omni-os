"""Atma MCP initialization: documented stdio launcher, credentials, and HTTP discovery."""
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from utils import connections
ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"
LAUNCHER = MCP / "run_atma_mcp.sh"
EXAMPLE = MCP / "client.example.json"
BASE = "http://127.0.0.1:8765"


def _launcher_env(**extra):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "PYTHON_DOTENV_DISABLED": "1",
    }
    database_url = extra.pop("ATMA_DATABASE_URL", None) or os.environ.get("ATMA_DATABASE_URL")
    if database_url:
        env["ATMA_DATABASE_URL"] = database_url
    for key in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD", "LANG", "LC_ALL", "PYTHONPATH"):
        if key in os.environ:
            env[key] = os.environ[key]
    env.update(extra)
    return env


def _run_launcher(env, timeout=15):
    return subprocess.run(
        [str(LAUNCHER)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _one_stderr_line(done):
    assert done.stdout == ""
    lines = [line for line in done.stderr.splitlines() if line.strip()]
    assert len(lines) == 1, done.stderr
    assert "Traceback" not in done.stderr
    return lines[0]


def test_documented_client_config_points_at_the_launcher():
    documented = json.loads(EXAMPLE.read_text())
    server = documented["mcpServers"]["atma"]
    assert server["command"].endswith("atma/mcp/run_atma_mcp.sh")
    assert "ATMA_CONNECTION_FILE" in server["env"]
    assert LAUNCHER.is_file() and os.access(LAUNCHER, os.X_OK)


@pytest.mark.asyncio
async def test_documented_stdio_config_initializes(clean_db, tmp_path):
    _, secret = connections.issue("stdio-client", ["read"])
    credential = tmp_path / "client"
    credential.write_text(secret)
    params = StdioServerParameters(
        command=str(LAUNCHER),
        env=_launcher_env(ATMA_CONNECTION_FILE=str(credential)),
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        init = await session.initialize()
        assert init.serverInfo.name == "Atma"
        who = await session.call_tool("atma_whoami", {})
        assert not who.isError, who.content
        assert who.structuredContent["name"] == "stdio-client"


def test_missing_credential_is_one_stderr_line(clean_db):
    done = _run_launcher(_launcher_env())
    assert done.returncode != 0
    line = _one_stderr_line(done)
    assert "ATMA_CONNECTION_FILE" in line
    assert "ATMA_TOKEN" in line


def test_missing_credential_file_is_one_stderr_line(clean_db, tmp_path):
    missing = tmp_path / "no-such-credential"
    done = _run_launcher(_launcher_env(ATMA_CONNECTION_FILE=str(missing)))
    assert done.returncode != 0
    line = _one_stderr_line(done)
    assert "not found" in line.lower() or "Credential file" in line


def test_unreachable_database_is_one_stderr_line(tmp_path):
    credential = tmp_path / "client"
    credential.write_text("not-a-real-token")
    env = _launcher_env(
        ATMA_CONNECTION_FILE=str(credential),
        ATMA_DATABASE_URL="postgresql://postgres@127.0.0.1:1/postgres",
    )
    done = _run_launcher(env)
    assert done.returncode != 0
    line = _one_stderr_line(done)
    assert "database" in line.lower()


def test_leftover_env_and_base_url_do_not_hijack_the_bridge(clean_db, tmp_path):
    leftover = MCP / ".env"
    existed = leftover.exists()
    previous = leftover.read_text() if existed else None
    leftover.write_text("ATMA_BASE_URL=http://127.0.0.1:8602\nATMA_BEARER_TOKEN=legacy-token\n")
    try:
        done = _run_launcher(_launcher_env(ATMA_BASE_URL="http://127.0.0.1:8602"))
    finally:
        if existed:
            leftover.write_text(previous)
        else:
            leftover.unlink(missing_ok=True)
    assert done.returncode != 0
    line = _one_stderr_line(done)
    assert "ATMA_CONNECTION_FILE" in line
    assert "ATMA_BASE_URL" not in line
    assert "ATMA_BEARER_TOKEN" not in line
    assert "atma_remote_server" not in done.stderr


def test_legacy_remote_opt_in_no_longer_starts_a_second_server(clean_db):
    done = _run_launcher(_launcher_env(ATMA_LEGACY_REMOTE_MCP="1"))
    assert done.returncode != 0
    line = _one_stderr_line(done)
    assert "ATMA_CONNECTION_FILE" in line
    assert "ATMA_BASE_URL must be set" not in done.stderr
    assert "atma_remote_server" not in done.stderr


@pytest.mark.asyncio
async def test_atma_token_only_stdio_config_initializes(clean_db):
    _, secret = connections.issue("env-token", ["read"])
    params = StdioServerParameters(
        command=str(LAUNCHER),
        env=_launcher_env(ATMA_TOKEN=secret),
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        who = await session.call_tool("atma_whoami", {})
        assert not who.isError, who.content
        assert who.structuredContent["name"] == "env-token"


def test_unsupported_sse_transport_is_one_stderr_line(clean_db):
    done = _run_launcher(_launcher_env(ATMA_TRANSPORT="sse"))
    assert done.returncode != 0
    line = _one_stderr_line(done)
    assert "sse" in line
    assert "streamable-http" in line


def test_python_fallback_without_omni_local(clean_db):
    assert not (ROOT / ".omni-local" / "api" / "bin" / "python").exists()
    done = _run_launcher(_launcher_env())
    assert done.returncode != 127
    assert "no Python interpreter found" not in done.stderr
    line = _one_stderr_line(done)
    assert "ATMA_CONNECTION_FILE" in line


def _bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    server = local_server.build_server()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=local_server.http_app(server)), base_url=BASE)
    return local_server, server, client


@pytest.mark.asyncio
async def test_http_mcp_initialize_and_oauth_discovery(clean_db, monkeypatch):
    _, secret = connections.issue("http-client", ["read"])
    _local, server, client = _bridge(monkeypatch)
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "init-test", "version": "0"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream"}
    async with server.session_manager.run(), client as http:
        denied = await http.post("/mcp", json=initialize, headers=headers)
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"].lower().startswith("bearer")
        assert denied.json() == {"error": "Valid Atma connection required"}

        assert "resource_metadata=" in denied.headers["www-authenticate"]

        prm = await http.get("/.well-known/oauth-protected-resource")
        assert prm.status_code == 200
        body = prm.json()
        assert body["resource"] == BASE + "/mcp"
        assert body["bearer_methods_supported"] == ["header"]
        assert body["resource_documentation"] == BASE + "/.well-known/atma"
        assert body["authorization_servers"] == [BASE]
        assert body["scopes_supported"] == ["read", "check_in", "manage"]

        prm_mcp = await http.get("/.well-known/oauth-protected-resource/mcp")
        assert prm_mcp.status_code == 200
        assert prm_mcp.json()["resource"] == BASE + "/mcp"

        for path in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
            metadata = await http.get(path)
            assert metadata.status_code == 200
            document = metadata.json()
            assert document["issuer"] == BASE
            assert document["authorization_endpoint"] == BASE + "/oauth/authorize"
            assert document["token_endpoint"] == BASE + "/oauth/token"
            assert document["registration_endpoint"] == BASE + "/oauth/register"
            assert document["code_challenge_methods_supported"] == ["S256"]
            assert "www-authenticate" not in metadata.headers

        discovery = await http.get("/.well-known/atma")
        assert discovery.status_code == 200
        assert discovery.json()["auth"]["scheme"] == "bearer"

        ok = await http.post(
            "/mcp",
            json=initialize,
            headers={**headers, "Authorization": f"Bearer {secret}"},
        )
        assert ok.status_code == 200, ok.text
        payload = ok.json()
        assert payload["result"]["serverInfo"]["name"] == "Atma"


def test_stdio_credential_prefers_the_file_over_atma_token(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(MCP))
    from local_server import stdio_credential
    credential = tmp_path / "client"
    credential.write_text("file-secret\n")
    monkeypatch.setenv("ATMA_CONNECTION_FILE", str(credential))
    monkeypatch.setenv("ATMA_TOKEN", "env-secret")
    assert stdio_credential() == "file-secret"
    monkeypatch.delenv("ATMA_CONNECTION_FILE")
    assert stdio_credential() == "env-secret"
