"""Sprint #7 Capstone E2E: 'Go to the gym' + external bot check-in + WHOOP sync -> verified Soul Tree points (OMNI-133)."""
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

from atma import cli as atma_cli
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
from utils import connections, dokim, dokim_rules, governance, plugins
from utils.data import TaskCreate
from utils.routines import Routine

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


class _MockWhoopE2E:
    def __init__(self, plugin_id: str = "whoop_capstone_e2e") -> None:
        self._id = plugin_id
        self.records: list[PluginRecord] = []

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            id=self._id,
            version="1.0.0",
            display_name="Mock WHOOP Capstone",
            description="Offline WHOOP mock for Sprint #7 E2E",
            auth=AuthSpec(kind="oauth2", env_vars=("OMNI_PLUGIN_WHOOP_CAPSTONE_TOKEN",)),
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
def mock_whoop(monkeypatch):
    monkeypatch.setenv("OMNI_PLUGIN_WHOOP_CAPSTONE_TOKEN", "tok")
    p = _MockWhoopE2E()
    register_plugin(p, replace=True)
    yield p
    unregister_plugin(p._id)


FROZEN_NOW = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)  # noon UTC (Monday)


@pytest.fixture
def frozen_clock(monkeypatch):
    """Pin the app and test clock to a fixed noon UTC.

    ``dokim_runner.check_window_for_completion`` derives a UTC ``[00:00, 24:00)`` day window from
    the check-in's ``completed_at``. Emitting WHOOP evidence at ``now - 2h/3h`` crossed into the
    previous UTC day whenever the suite ran 00:00-03:00 UTC, leaving the signals outside the window
    and corroboration silently unverified. Freezing the app clock (``dharma.datetime`` sets
    ``completed_at``; ``dokim_runner.datetime`` is the runner's ``now_utc``) and the test's own
    ``now`` makes the offsets deterministic and same-day.
    """
    from utils import dharma
    from utils import dokim_runner

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return FROZEN_NOW

    monkeypatch.setattr(dharma, "datetime", Clock)
    monkeypatch.setattr(dokim_runner, "datetime", Clock)
    return FROZEN_NOW


def _create_verified_only_gym_routine(db, provider_id: str):
    rows = db.query("SELECT id FROM public.tags WHERE category='physical' AND name='Movement'")
    move_id = rows[0]["id"] if rows else db.query(
        "INSERT INTO public.tags (name, category) VALUES ('Movement', 'physical') RETURNING id"
    )[0]["id"]
    gym_rule = dokim_rules.gym_verification_rule(providers=(provider_id,))
    return governance.create(
        TaskCreate(
            title="Go to the gym",
            routine=Routine(kind="weekly", count=3, timezone="UTC"),
            tag_id=move_id,
            verification={"credit_mode": "verified_only", "automated": gym_rule},
        ),
        assigned=1,
        creator=1,
    )


def _physical_node(tree_payload: dict) -> dict:
    return next(c for c in tree_payload["children"] if c.get("category") == "physical")


@pytest.mark.asyncio
async def test_gym_bot_checkin_corroborated_by_whoop_workout_increments_verified_soul_tree_points(
    clean_db, bridge, mock_whoop, frozen_clock
):
    plugins.enable_plugin(mock_whoop._id, owner_id=1)
    task = _create_verified_only_gym_routine(clean_db, mock_whoop._id)
    _, bot_tok = connections.issue("remote-bot", ["read", "check_in"])
    server, client = _connect(bridge)

    async with server.session_manager.run(), client as http:
        # 1. External bot checks in without evidence -> unverified, pending Dokim check
        done = (await http.post(
            f"/api/tasks/{task['id']}/complete",
            json={"notes": "worked out today"},
            headers=_auth(bot_tok, "gym-workout-1"),
        )).json()
        cid = done["completion_id"]
        assert done["credit_state"] == "unverified"
        assert done["points_earned"] == 10
        assert len(dokim.list_checks(owner_id=1, status="pending")) == 1

        # Physical Soul Tree: verified_points == 0, effective points == 0 (verified_only), unverified_points == 10
        before = (await http.get("/api/skill-tree", headers=_auth(bot_tok))).json()
        phys_before = _physical_node(before)
        assert phys_before["points"] == 0
        assert phys_before["verified_points"] == 0
        assert phys_before["unverified_points"] == 10
        assert phys_before["verified_completions"] == 0

        # 2. Mocked WHOOP syncs a 45-min workout via `atma plugin sync` -> post-sync Dokim runs
        now = FROZEN_NOW
        mock_whoop.records = [
            PluginRecord(
                plugin_id=mock_whoop._id,
                stream="workouts",
                external_id="whoop:cap-workout-1",
                record_type="workout",
                observed_at=now - timedelta(hours=1),
                ended_at=now - timedelta(minutes=15),
                normalized={"duration_min": 45.0, "strain": 11.6, "sport": "weightlifting", "sport_id": 45},
                raw={"id": "cap-workout-1"},
            )
        ]
        rc, out = _run_cli(["plugin", "sync", mock_whoop._id, "--json"])
        assert rc == 0
        assert json.loads(out)[0]["dokim"]["verified"] == 1

        # 3. Single completion row upgraded to verified (no double points!) & Soul Tree verified_points == 10!
        rows = clean_db.query("SELECT id, credit_state, points FROM public.task_completions WHERE task_id = %s", (task["id"],))
        assert len(rows) == 1
        assert rows[0]["id"] == cid and rows[0]["credit_state"] == "verified" and rows[0]["points"] == 10

        after = (await http.get("/api/skill-tree", headers=_auth(bot_tok))).json()
        phys_after = _physical_node(after)
        assert phys_after["points"] == 10
        assert phys_after["verified_points"] == 10
        assert phys_after["unverified_points"] == 0
        assert phys_after["verified_completions"] == 1


@pytest.mark.asyncio
async def test_gym_bot_checkin_corroborated_by_whoop_daily_hr_spike_without_logged_workout(
    clean_db, bridge, mock_whoop, frozen_clock
):
    plugins.enable_plugin(mock_whoop._id, owner_id=1)
    task = _create_verified_only_gym_routine(clean_db, mock_whoop._id)
    _, bot_tok = connections.issue("remote-bot", ["read", "check_in"])
    server, client = _connect(bridge)

    async with server.session_manager.run(), client as http:
        # 1. External bot checks in -> unverified, verified_points == 0, unverified_points == 10
        done = (await http.post(
            f"/api/tasks/{task['id']}/complete",
            json={"notes": "lifted, forgot to start workout"},
            headers=_auth(bot_tok, "gym-hr-1"),
        )).json()
        cid = done["completion_id"]
        assert done["credit_state"] == "unverified"

        phys_before = _physical_node((await http.get("/api/skill-tree", headers=_auth(bot_tok))).json())
        assert phys_before["verified_points"] == 0 and phys_before["unverified_points"] == 10

        # 2. WHOOP syncs daily_hr (max_hr=170, strain=10.4, no hr_delta_bpm) + recovery (resting_hr=54 -> delta=116 >= 35)
        now = FROZEN_NOW
        mock_whoop.records = [
            PluginRecord(
                plugin_id=mock_whoop._id,
                stream="cycles",
                external_id="whoop:cap-cycle-1",
                record_type="daily_hr",
                observed_at=now - timedelta(hours=2),
                normalized={"cycle_id": 888, "max_hr_bpm": 170.0, "strain": 10.4},
                raw={"id": 888},
            ),
            PluginRecord(
                plugin_id=mock_whoop._id,
                stream="recovery",
                external_id="whoop:cap-rec-1",
                record_type="recovery",
                observed_at=now - timedelta(hours=3),
                normalized={"cycle_id": 888, "resting_hr_bpm": 54.0, "recovery_score": 82.0},
                raw={"cycle_id": 888},
            ),
        ]
        rc, out = _run_cli(["plugin", "sync", mock_whoop._id, "--json"])
        assert rc == 0
        assert json.loads(out)[0]["dokim"]["verified"] == 1

        # 3. Same single completion row upgraded to verified; Physical Soul Tree verified_points == 10, unverified == 0!
        rows = clean_db.query("SELECT id, credit_state, points FROM public.task_completions WHERE task_id = %s", (task["id"],))
        assert len(rows) == 1
        assert rows[0]["id"] == cid and rows[0]["credit_state"] == "verified" and rows[0]["points"] == 10

        after = (await http.get("/api/skill-tree", headers=_auth(bot_tok))).json()
        phys_after = _physical_node(after)
        assert phys_after["points"] == 10
        assert phys_after["verified_points"] == 10
        assert phys_after["unverified_points"] == 0
        assert phys_after["verified_completions"] == 1
