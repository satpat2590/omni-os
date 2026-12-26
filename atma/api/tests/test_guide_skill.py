"""The exported guide runs without an Omni checkout, host profile or Python dependencies."""
import importlib.util
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest
import uvicorn
import yaml

from utils import connections

ATMA = Path(__file__).resolve().parents[2]
SKILL = ATMA / "guides" / "atma-guide"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(ATMA / "mcp"))
    import local_server
    return local_server


def test_guide_contract_matches_bridge(bridge):
    spec = importlib.util.spec_from_file_location("guide_client", SKILL / "scripts/atma.py")
    guide = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guide)
    _, header, body = (SKILL / "SKILL.md").read_text().split("---", 2)
    assert yaml.safe_load(header)["name"] == SKILL.name
    for link in re.findall(r"\]\(([^)]+)\)", body):
        assert (SKILL / link).is_file()
    docs = "\n".join(p.read_text() for p in SKILL.rglob("*.md"))
    assert set(re.findall(r"`(atma_[a-z_]+)`", docs)) == set(guide.TOOLS)
    registry = {op.tool: op for op in bridge.operations() if op.tool}
    for name, route in guide.TOOLS.items():
        op = registry[name]
        assert route == (op.method, op.document_path, op.permission)
        assert op.permission in {"read", "manage", "check_in"}


@pytest.fixture
def run_tool(tmp_path):
    # Like a host that only gets the skill folder. No site-packages, PYTHONPATH or host settings.
    installed = shutil.copytree(SKILL, tmp_path / "skills" / SKILL.name)
    credential = tmp_path / "Reader.credential"
    env = {"ATMA_CONNECTION_FILE": str(credential)}

    def run(name, **args):
        result = subprocess.run(
            [sys.executable, "-I", "-S", "scripts/atma.py", name, "--stdin"],
            input=json.dumps(args), capture_output=True, text=True, cwd=installed, env=env, timeout=15,
        )
        assert credential.read_text().strip() not in result.stdout + result.stderr
        if result.returncode:
            assert not result.stdout
            raise RuntimeError(result.stderr)
        return json.loads(result.stdout)

    return run, env, credential


@pytest.mark.parametrize("base", ["http://example.org/api", "https://user@example.org/api",
                                   "https://example.org/api?next=elsewhere", "file:///api", ""])
def test_guide_rejects_unsafe_or_missing_endpoint(run_tool, base):
    run, env, credential = run_tool
    env["ATMA_REST_BASE"] = base
    credential.write_text("test-credential")
    with pytest.raises(RuntimeError, match="HTTPS|ATMA_REST_BASE"):
        run("atma_whoami")


@pytest.fixture
def local_bridge(clean_db, bridge):
    app = bridge.http_app(bridge.build_server(), {})
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert worker.is_alive() and time.monotonic() < deadline
                time.sleep(0.01)
            yield f"http://127.0.0.1:{port}/api"
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            assert not worker.is_alive()


def test_portable_guide_on_real_bridge(local_bridge, run_tool):
    run, env, credential = run_tool
    env["ATMA_REST_BASE"] = local_bridge
    # The exported pairing utility supplies the exact environment consumed by the client.
    import atma_pair
    _, code, _ = connections.invite("Reader", ["read"])
    _, paired = atma_pair.pair(local_bridge.removesuffix("/api"), code)
    path, _ = atma_pair.save(credential.parent, paired["name"], paired["credential"])
    settings = atma_pair.config("env", paired["mcp_url"], paired["rest_base"], path)
    env.update(line.split("=", 1) for line in settings.splitlines())
    assert env["ATMA_REST_BASE"] == local_bridge
    assert credential == path
    assert run("atma_whoami")["permissions"] == ["read"]
    assert run("atma_list_active_tasks") == []
    assert run("atma_get_skill_tree") is not None
    subtree = "mental/languages/japanese"
    node = run("atma_list_mastery", subtree=subtree)["nodes"][0]
    assert run("atma_get_mastery_node", node_id=node["node_id"])["progress_mode"] == node["progress_mode"]
    assert run("atma_placement_status", subtree=subtree)["opted_out"] is False
    with pytest.raises(RuntimeError, match="requires manage"):
        run("atma_create_task", title="Study", request_id="first")

    connections.revoke_connection(paired["connection_id"])
    with pytest.raises(RuntimeError, match="HTTP 401"):
        run("atma_whoami")

    credential.write_text(connections.issue("Study guide", ["manage"])[1])
    draft = dict(title="Study statistics", request_id="first")
    task = run("atma_create_task", **draft)
    assert run("atma_create_task", **draft)["id"] == task["id"]
    assert len(run("atma_list_active_tasks")) == 1
    updated = run("atma_update_task", task_id=task["id"], request_id="link",
                  changes={"description": "Lesson on the median"})
    assert updated["description"] == "Lesson on the median"
    assert run("atma_get_task", task_id=task["id"])["description"] == updated["description"]
    with pytest.raises(RuntimeError, match="request_id"):
        run("atma_create_task", title="Study")
    with pytest.raises(RuntimeError, match="positive integer"):
        run("atma_get_task", task_id="../whoami")
    with pytest.raises(RuntimeError, match="requires check_in"):
        run("atma_complete_task", task_id=task["id"], request_id="check")
    with pytest.raises(RuntimeError, match="verification rules"):
        run("atma_create_task", verification={}, **draft)
    with pytest.raises(RuntimeError, match="description"):
        run("atma_update_task", task_id=task["id"], request_id="edit", changes={"verification": None})

    exam = run("atma_list_exams")[0]
    offer = run("atma_offer_exam", exam=exam["id"], kind="placement", request_id="offer")
    assert offer["from"] == "Study guide"
    assert run("atma_list_exam_offers")[0]["id"] == offer["id"]
    credential.write_text(connections.issue("Owner app", ["manage", "confirm"])[1])
    with pytest.raises(RuntimeError, match="without confirm"):
        run("atma_list_active_tasks")
