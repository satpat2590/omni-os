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
    agent, served = _load(monkeypatch)
    _call(agent, ["list"])
    assert served == []
    assert capsys.readouterr().out == ""

    active, _ = connections.issue("phone", ["check_in"])
    revoked, _ = connections.issue("old-laptop", ["manage"])
    clean_db.query("UPDATE atma_connections SET revoked_at=now() WHERE id=%s", (revoked,))
    _call(agent, ["list"])
    assert served == []
    assert capsys.readouterr().out.splitlines() == [
        f"{active} phone check_in,read active",
        f"{revoked} old-laptop manage,read revoked",
    ]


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
