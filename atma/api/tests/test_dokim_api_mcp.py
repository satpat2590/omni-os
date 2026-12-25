"""Tests for Dokim FastAPI routes, MCP/REST bridge parity, CLI commands, plugin sync hook, and Gym+Whoop E2E."""
from __future__ import annotations

import io
import json
import sys
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

ROOT = Path(__file__).resolve().parents[3]
for _p in (str(ROOT), str(ROOT / "lib" / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import httpx
import pytest
from fastapi.testclient import TestClient

from atma import cli as atma_cli
from main import app as fastapi_app
from omnikit.plugins import (
    AtmaCompatSpec,
    AuthSpec,
    HealthResult,
    PluginConfig,
    PluginManifest,
    PluginRecord,
    StreamSpec,
    SyncResult,
    register_plugin,
    unregister_plugin,
)
from utils import connections, dokim, dokim_rules, plugins

MCP = ROOT / "atma" / "mcp"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.syspath_prepend(str(MCP))
    import local_server
    return local_server


def _connect(bridge):
    server = bridge.build_server()
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=bridge.http_app(server, {})),
        base_url=BASE,
    )
    return server, client


def _auth(token, key=None):
    headers = {"Authorization": f"Bearer {token}"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def _run_cli(argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = atma_cli.main(argv)
    return rc, buf.getvalue()


class _MockWhoopProvider:
    """Mock WHOOP provider emitting workouts or daily_hr+recovery on demand."""

    def __init__(self, plugin_id: str = "whoop_test_e2e") -> None:
        self._id = plugin_id
        self.records: list[PluginRecord] = []

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            id=self._id,
            version="1.0.0",
            display_name="Mock WHOOP E2E",
            description="Offline test WHOOP provider",
            auth=AuthSpec(kind="oauth2", env_vars=("OMNI_PLUGIN_WHOOP_TEST_TOKEN",)),
            streams=(
                StreamSpec("workouts", "workout"),
                StreamSpec("cycles", "daily_hr"),
                StreamSpec("recovery", "recovery"),
            ),
            default_schedule="every 30m",
            atma_compat=AtmaCompatSpec(
                compatible=True,
                dokim_sources=(self._id,),
                signal_types=("workout", "daily_hr", "recovery"),
                suggested_subtrees=("physical", "physical/movement"),
            ),
        )

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        return HealthResult(ok=True, status="ok", detail="healthy")

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        return SyncResult(
            plugin_id=self._id,
            ok=True,
            records=list(self.records),
            next_cursor={"last_sync_at": datetime.now(timezone.utc).isoformat()},
            counts={"total": len(self.records)},
        )


@pytest.fixture
def mock_whoop():
    p = _MockWhoopProvider()
    register_plugin(p, replace=True)
    yield p
    unregister_plugin(p._id)


# ---------------------------------------------------------------- FastAPI routes

def test_fastapi_dokim_routes_and_task_verification_crud(clean_db, monkeypatch):
    from utils import auth as auth_mod

    monkeypatch.setenv("ATMA_AGENT_TOKEN", "dokim-e2e-token")
    auth_mod.load_agent_registry.cache_clear()
    headers = {"Authorization": "Bearer dokim-e2e-token"}
    client = TestClient(fastapi_app)

    # Create task with validated verification spec
    created = client.post(
        "/api/tasks",
        headers=headers,
        json={
            "title": "Morning Lift",
            "category": "physical",
            "kind": "routine",
            "routine": {"kind": "weekly", "count": 3, "timezone": "UTC"},
            "verification": {"automated": dokim_rules.GYM_VERIFICATION_RULE},
        },
    )
    assert created.status_code == 200, created.text
    task = created.json()
    assert task["verification"]["automated"]["match"] == "any"

    # Reject invalid verification spec
    bad = client.put(
        f"/api/tasks/{task['id']}/verification",
        headers=headers,
        json={"verification": {"clauses": [{"signal": "workout", "predicates": [{"field": "x", "op": "BOGUS", "value": 1}]}]}},
    )
    assert bad.status_code == 422

    # Update verification via PUT
    updated = client.put(
        f"/api/tasks/{task['id']}/verification",
        headers=headers,
        json={"verification": {"verifier": "whoop_workout"}},
    )
    assert updated.status_code == 200
    assert updated.json()["verification"] == {"verifier": "whoop_workout"}

    # Subtree rule CRUD
    r_post = client.post(
        "/api/dokim/rules",
        headers=headers,
        json={
            "subtree_slug": "physical/movement",
            "name": "gym-default",
            "rule": dokim_rules.GYM_VERIFICATION_RULE,
            "priority": 50,
        },
    )
    assert r_post.status_code == 200, r_post.text
    rule_id = r_post.json()["id"]

    r_list = client.get("/api/dokim/rules", params={"subtree_slug": "physical/movement"}, headers=headers)
    assert r_list.status_code == 200 and len(r_list.json()) == 1

    # Providers endpoint
    provs = client.get("/api/dokim/providers")
    assert provs.status_code == 200
    assert any(p["provider_id"] == "whoop_workout" for p in provs.json())

    # Complete task -> check enqueued -> visible in /api/dokim/checks & assessments endpoint works
    done = client.post(f"/api/tasks/{task['id']}/complete", headers=headers, json={"notes": "done"})
    assert done.status_code == 200
    cid = done.json()["completion_id"]

    checks = client.get("/api/dokim/checks", params={"task_id": task["id"]})
    assert checks.status_code == 200 and len(checks.json()) == 1 and checks.json()[0]["status"] == "pending"

    assess = client.get(f"/api/completions/{cid}/assessments", headers=headers)
    assert assess.status_code == 200 and assess.json() == []
    assert client.get("/api/completions/999999/assessments", headers=headers).status_code == 404

    # Run endpoint
    ran = client.post("/api/dokim/run", headers=headers, json={"task_id": task["id"], "proactive": False})
    assert ran.status_code == 200 and ran.json()["ok"] is True

    # Delete subtree rule
    assert client.delete(f"/api/dokim/rules/{rule_id}", headers=headers).status_code == 200
    assert client.delete(f"/api/dokim/rules/{rule_id}", headers=headers).status_code == 404


# ---------------------------------------------------------------- MCP & REST bridge parity

@pytest.mark.asyncio
async def test_mcp_and_rest_dokim_tools_permissions_and_idempotency(clean_db, bridge):
    _, read_tok = connections.issue("observer", ["read"])
    _, manage_tok = connections.issue("manager", ["read", "manage", "check_in"])
    server, client = _connect(bridge)

    async with server.session_manager.run(), client as http:
        async def call_mcp(name, args, tok):
            r = await http.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                headers={"Accept": "application/json, text/event-stream", **_auth(tok)},
            )
            res = r.json()["result"]
            assert not res["isError"], res
            return res["structuredContent"]

        # Read-only token can list providers, cannot set verification or run checks
        provs_rest = await http.get("/api/dokim/providers", headers=_auth(read_tok))
        assert provs_rest.status_code == 200
        provs_mcp = await call_mcp("atma_list_dokim_providers", {}, read_tok)
        assert provs_mcp["result"] == provs_rest.json()

        task = (await http.post(
            "/api/tasks",
            json={"title": "Gym session", "kind": "routine", "routine": {"kind": "weekly", "count": 3, "timezone": "UTC"}},
            headers=_auth(manage_tok),
        )).json()

        # Forbidden for read-only token
        assert (await http.put(
            f"/api/tasks/{task['id']}/verification",
            json={"verification": {"verifier": "whoop_workout"}},
            headers=_auth(read_tok),
        )).status_code == 403
        assert (await http.post("/api/dokim/run", json={}, headers=_auth(read_tok))).status_code == 403

        # Set verification via MCP and retry via REST with same request_id -> identical receipt
        ver = {"automated": dokim_rules.GYM_VERIFICATION_RULE}
        by_mcp = await call_mcp(
            "atma_set_task_verification",
            {"request_id": "ver-1", "task_id": task["id"], "verification": ver},
            manage_tok,
        )
        assert by_mcp["verification"]["automated"]["match"] == "any"
        by_rest = await http.put(
            f"/api/tasks/{task['id']}/verification",
            json={"verification": ver},
            headers=_auth(manage_tok, "ver-1"),
        )
        assert by_rest.status_code == 200 and by_rest.json() == by_mcp

        # Complete and inspect assessments via MCP & REST
        done = (await http.post(f"/api/tasks/{task['id']}/complete", json={"notes": "lifted"}, headers=_auth(manage_tok))).json()
        a_rest = await http.get(f"/api/completions/{done['completion_id']}/assessments", headers=_auth(read_tok))
        a_mcp = await call_mcp("atma_list_assessments", {"completion_id": done["completion_id"]}, read_tok)
        assert a_rest.status_code == 200 and a_mcp["result"] == a_rest.json()

        # Run Dokim check via REST + idempotent MCP retry
        run_rest = await http.post(
            "/api/dokim/run",
            json={"task_id": task["id"], "proactive": False},
            headers=_auth(manage_tok, "run-1"),
        )
        assert run_rest.status_code == 200 and run_rest.json()["ok"] is True
        run_mcp = await call_mcp(
            "atma_run_dokim_check",
            {"request_id": "run-1", "task_id": task["id"], "proactive": False},
            manage_tok,
        )
        assert run_mcp == run_rest.json()


# ---------------------------------------------------------------- CLI & full Gym + Whoop E2E

def test_gym_whoop_e2e_cli_and_plugin_sync_post_hook(clean_db, mock_whoop, monkeypatch):
    monkeypatch.setenv("OMNI_PLUGIN_WHOOP_TEST_TOKEN", "test-tok")
    # The routine's home zone decides which local day corroborates a check-in. Pin it, and keep
    # the workout on the check-in's day, so the test passes at any hour (it used to fail between
    # 00:00 and 01:00 in the machine's zone, when "an hour ago" was yesterday).
    monkeypatch.setenv("ATMA_TIMEZONE", "UTC")
    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    workout_start = max(now - timedelta(hours=1), day_start)
    workout_end = max(now - timedelta(minutes=15), workout_start)

    # 1. Enable mock WHOOP provider -> automatically registered with Dokim
    plugins.enable_plugin(mock_whoop._id, owner_id=1)

    rc, out = _run_cli(["dokim", "providers", "--json"])
    assert rc == 0
    provs = json.loads(out)
    assert any(p["provider_id"] == mock_whoop._id and p["kind"] == "plugin" for p in provs)

    # 2. Configure gym subtree rule via CLI on physical/movement
    rule_json = json.dumps(dokim_rules.gym_verification_rule(providers=(mock_whoop._id,)))
    rc, out = _run_cli(["dokim", "rules", "set", "physical/movement", "gym-e2e", "--rule", rule_json, "--json"])
    assert rc == 0
    saved_rule = json.loads(out)
    assert saved_rule["subtree_slug"] == "physical/movement"

    rc, out = _run_cli(["dokim", "rules", "list", "--subtree", "physical/movement", "--json"])
    assert rc == 0 and len(json.loads(out)) == 1

    # 3. Create "Go to the gym" routine via CLI (catalog automatically files under Physical -> Movement!)
    rc, out = _run_cli(["dharma", "add", "Go to the gym", "--schedule", "3x a week", "--json"])
    assert rc == 0
    task = json.loads(out)
    assert task["kind"] == "routine"

    # Also test --verification on dharma edit
    rc, out = _run_cli(["dharma", "edit", str(task["id"]), "--verification", '{"accept":["owner","agent","verifier"]}', "--json"])
    assert rc == 0 and json.loads(out)["verification"] == {"accept": ["owner", "agent", "verifier"]}

    # 4. Agent logs an unverified check-in (without telemetry proof)
    from utils.dharma import complete_task_record
    from utils.data import CompletionData

    checkin = complete_task_record(task["id"], CompletionData(notes="squats and deadlifts"), source="mcp", at=now)
    cid = checkin["completion_id"]
    assert checkin["credit_state"] == "unverified"
    assert checkin["points_earned"] == 10

    rc, out = _run_cli(["dokim", "checks", "--status", "pending", "--json"])
    assert rc == 0
    pending = json.loads(out)
    assert len(pending) == 1 and pending[0]["completion_id"] == cid

    # 5. Mock WHOOP workout arrives; `atma plugin sync` automatically triggers post-sync Dokim hook!
    mock_whoop.records = [
        PluginRecord(
            plugin_id=mock_whoop._id,
            stream="workouts",
            external_id="whoop:e2e-workout-1",
            record_type="workout",
            observed_at=workout_start,
            ended_at=workout_end,
            normalized={"duration_min": 45.0, "strain": 11.8, "sport": "weightlifting", "sport_id": 45},
            raw={"id": "e2e-workout-1"},
        )
    ]
    rc, out = _run_cli(["plugin", "sync", mock_whoop._id, "--json"])
    assert rc == 0
    sync_results = json.loads(out)
    assert sync_results[0]["ok"] is True
    assert sync_results[0]["dokim"]["verified"] == 1

    # 6. Verify final DB state: credit_state='verified', points=10 (unchanged!), dynamic assessment + evidence linked
    comp = clean_db.query("SELECT credit_state, points FROM public.task_completions WHERE id = %s", (cid,))[0]
    assert comp["credit_state"] == "verified"
    assert comp["points"] == 10

    assessments = dokim.list_assessments(cid, owner_id=1)
    assert assessments[0]["tier"] == "dynamic" and assessments[0]["actor"] == f"dokim:{mock_whoop._id}"

    # 7. Verify `atma dokim run --provider <id>` (what Omni Core invokes!) & `atma dokim status`
    rc, out = _run_cli(["dokim", "run", "--provider", mock_whoop._id, "--no-proactive", "--json"])
    assert rc == 0 and json.loads(out)["ok"] is True

    rc, out = _run_cli(["dokim", "status", "--json"])
    assert rc == 0
    status = json.loads(out)
    assert status["pending_checks"] == 0
    assert mock_whoop._id in status["plugin_providers"]

    # 8. Test `--no-dokim` on plugin sync omits post-sync Dokim payload
    rc, out = _run_cli(["plugin", "sync", mock_whoop._id, "--no-dokim", "--json"])
    assert rc == 0
    assert "dokim" not in json.loads(out)[0]

    # 9. Delete rule via CLI
    rc, out = _run_cli(["dokim", "rules", "delete", str(saved_rule["id"]), "--json"])
    assert rc == 0 and json.loads(out)["deleted"] is True
