"""Dispatch for scripts/atma_agent.py. `list` reads atma_connections; it must not call serve."""
import argparse
import sys
from pathlib import Path

import pytest

from utils import connections

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
MCP = Path(__file__).resolve().parents[2] / "mcp"


def _load(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.syspath_prepend(str(MCP))
    import atma_agent
    import local_server
    monkeypatch.setattr(atma_agent, "runtime_env", lambda: {})
    served = []
    monkeypatch.setattr(local_server, "serve", lambda transport: served.append(transport))
    return atma_agent, served


def _call(agent, argv):
    saved = sys.path.copy()
    try:
        agent.main(argv)
    finally:
        sys.path[:] = saved


def test_list_prints_connections_and_does_not_serve(clean_db, monkeypatch, capsys):
    import json
    from datetime import datetime, timedelta, timezone

    agent, served = _load(monkeypatch)
    _call(agent, ["list"])
    assert served == []
    assert capsys.readouterr().out == ""

    active, active_token = connections.issue("phone", ["check_in"])
    connections.read_identity(active_token)
    revoked, _ = connections.issue("old-laptop", ["manage"])
    clean_db.query("UPDATE atma_connections SET revoked_at=now() WHERE id=%s", (revoked,))
    expired, _ = connections.issue(
        "temp-bot",
        ["read"],
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )

    _call(agent, ["list"])
    assert served == []
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert lines[0].startswith(f"{active} phone check_in,read active last_used=")
    assert "last_used=never" not in lines[0]
    assert lines[0].endswith("expires=never")
    assert lines[1] == f"{revoked} old-laptop manage,read revoked last_used=never expires=never"
    assert lines[2].startswith(f"{expired} temp-bot read expired last_used=never expires=")

    _call(agent, ["list", "--json"])
    payload = json.loads(capsys.readouterr().out)
    by_id = {row["id"]: row for row in payload}
    assert by_id[active]["status"] == "active" and by_id[active]["last_used_at"] is not None
    assert by_id[revoked]["status"] == "revoked"
    assert by_id[expired]["status"] == "expired" and by_id[expired]["expires_at"] is not None


def test_export_formats_and_atomic_private_out(clean_db, monkeypatch, tmp_path, capsys):
    import json

    agent, served = _load(monkeypatch)
    bridge = "https://bridge.example.test/mcp"

    # remote-mcp to stdout
    _call(agent, [
        "export", "hosted-bot", "--allow", "read", "check_in",
        "--url", bridge, "--expires-in", "30d",
        "--ca-fingerprint", "SHA256:AA:BB", "--format", "remote-mcp",
    ])
    assert served == []
    remote = json.loads(capsys.readouterr().out)
    assert remote["name"] == "hosted-bot"
    assert remote["mcp_url"] == "https://bridge.example.test/mcp"
    assert remote["rest_base"] == "https://bridge.example.test/api"
    assert remote["permissions"] == ["check_in", "read"]
    assert remote["expires_at"] is not None
    assert remote["ca_fingerprint"] == "SHA256:AA:BB"
    token = remote["headers"]["Authorization"].removeprefix("Bearer ")
    assert connections.read_identity(token)["name"] == "hosted-bot"

    # mcp-json, env, curl, bundle
    _call(agent, ["export", "mcp-client", "--allow", "read", "--url", bridge, "--format", "mcp-json"])
    mcp_json = json.loads(capsys.readouterr().out)
    assert mcp_json["mcpServers"]["atma"]["url"] == "https://bridge.example.test/mcp"
    assert mcp_json["mcpServers"]["atma"]["headers"]["Authorization"].startswith("Bearer ")

    _call(agent, ["export", "env-client", "--allow", "read", "--url", bridge, "--format", "env"])
    env_out = capsys.readouterr().out
    assert "ATMA_MCP_URL=https://bridge.example.test/mcp" in env_out
    assert "ATMA_REST_BASE=https://bridge.example.test/api" in env_out
    assert "ATMA_TOKEN=" in env_out

    _call(agent, ["export", "curl-client", "--allow", "read", "--url", bridge, "--format", "curl"])
    curl_out = capsys.readouterr().out
    assert 'curl -H "Authorization: Bearer ' in curl_out
    assert "https://bridge.example.test/api/whoami" in curl_out

    _call(agent, ["export", "bundle-client", "--allow", "read", "--url", bridge, "--format", "bundle"])
    bundle = json.loads(capsys.readouterr().out)
    assert set(bundle) == {"remote-mcp", "mcp-json", "env", "curl"}

    # --out writes atomically with 0600 and prints ONLY the file path (never the token)
    out_file = tmp_path / "nested" / "hosted-bot.json"
    _call(agent, [
        "export", "file-bot", "--allow", "read", "manage",
        "--url", bridge, "--format", "remote-mcp", "--out", str(out_file),
    ])
    stdout = capsys.readouterr().out.strip()
    assert stdout == str(out_file)
    assert oct(out_file.stat().st_mode & 0o777) == "0o600"
    written = json.loads(out_file.read_text(encoding="utf-8"))
    file_token = written["headers"]["Authorization"].removeprefix("Bearer ")
    assert file_token not in stdout
    assert connections.read_identity(file_token)["name"] == "file-bot"


def test_rotate_cli_replaces_token_and_supports_out(clean_db, monkeypatch, tmp_path, capsys):
    import json

    agent, _ = _load(monkeypatch)
    conn_id, old_token = connections.issue("rotatable", ["read", "check_in"])
    out_file = tmp_path / "rotated.json"

    _call(agent, [
        "rotate", "rotatable", "--url", "https://bridge.example.test",
        "--expires-in", "12h", "--format", "remote-mcp", "--out", str(out_file),
    ])
    stdout = capsys.readouterr().out.strip()
    assert stdout == str(out_file)
    assert oct(out_file.stat().st_mode & 0o777) == "0o600"
    rotated = json.loads(out_file.read_text(encoding="utf-8"))
    new_token = rotated["headers"]["Authorization"].removeprefix("Bearer ")
    assert new_token not in stdout
    assert rotated["connection_id"] == conn_id
    assert rotated["expires_at"] is not None

    with pytest.raises(PermissionError):
        connections.read_identity(old_token)
    assert connections.read_identity(new_token)["id"] == conn_id

    # Rotating a revoked connection exits non-zero cleanly
    clean_db.query("UPDATE atma_connections SET revoked_at=now() WHERE id=%s", (conn_id,))
    with pytest.raises(SystemExit) as caught:
        _call(agent, ["rotate", conn_id])
    assert caught.value.code == 1
    assert "revoked" in capsys.readouterr().err


def test_invites_cli_lists_statuses_without_secrets(clean_db, monkeypatch, capsys):
    import json

    agent, served = _load(monkeypatch)
    pending_id, pending_code, _ = connections.invite("p1", ["read"])
    redeemed_id, redeemed_code, _ = connections.invite("r1", ["check_in"])
    connections.redeem(redeemed_code)

    _call(agent, ["invites"])
    assert served == []
    text = capsys.readouterr().out
    assert pending_id in text and "pending" in text
    assert redeemed_id in text and "redeemed" in text
    assert pending_code not in text and redeemed_code not in text

    _call(agent, ["invites", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert {row["id"]: row["status"] for row in rows} == {pending_id: "pending", redeemed_id: "redeemed"}
    assert all("code_digest" not in row for row in rows)


def test_serve_receives_its_transport(monkeypatch):
    agent, served = _load(monkeypatch)
    _call(agent, ["serve", "--transport", "streamable-http"])
    _call(agent, ["serve"])
    assert served == ["streamable-http", "stdio"]


def test_unknown_command_errors_without_serving(monkeypatch, capsys):
    agent, served = _load(monkeypatch)
    with pytest.raises(SystemExit):
        _call(agent, ["nope"])
    assert served == []
    assert "invalid choice" in capsys.readouterr().err


def test_unhandled_action_errors_without_serving(monkeypatch, capsys):
    agent, served = _load(monkeypatch)
    parser = agent.build_parser()
    with pytest.raises(SystemExit) as caught:
        agent.dispatch(argparse.Namespace(action="nope"), parser)
    assert caught.value.code != 0
    assert served == []
    assert "unhandled command" in capsys.readouterr().err
