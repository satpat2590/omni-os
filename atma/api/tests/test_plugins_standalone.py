"""Standalone Atma plugin runtime, migration 015, CLI handoff, verifier bridge, and MCP/REST tests (OMNI-128)."""
from __future__ import annotations

import io
import json
import sqlite3
import threading
from contextlib import redirect_stdout
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

import httpx
import psycopg2
import pytest
from jsonschema import Draft202012Validator

from atma import cli as atma_cli
from migrate import migrate, migrations
from omnikit.plugins import (
    AtmaCompatSpec,
    AuthSpec,
    HealthResult,
    PluginConfig,
    PluginManifest,
    PluginRecord,
    StreamSpec,
    SyncResult,
    records_to_jsonl,
    register_plugin,
    unregister_plugin,
)
from utils import connections, plugins, verifiers

ROOT = Path(__file__).resolve().parents[3]
MCP = ROOT / "atma" / "mcp"
BASE = "http://127.0.0.1:8765"


@pytest.fixture
def clean_plugins(clean_db):
    """Wrap clean_db and also wipe plugin tables on teardown so non-DB tests never see leftover rows."""
    yield clean_db
    clean_db.query("TRUNCATE TABLE public.plugin_records, public.plugin_sync_runs, public.plugin_configs RESTART IDENTITY")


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


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _exec(url, statement, params=()):
    con = psycopg2.connect(url)
    try:
        with con.cursor() as cur:
            cur.execute(statement, params)
            rows = cur.fetchall() if cur.description else []
        con.commit()
        return rows
    finally:
        con.close()


class _MockAtmaWearable:
    """Offline mock wearable for standalone Atma plugin runtime tests."""

    def __init__(self, plugin_id: str = "mock_whoop") -> None:
        self._id = plugin_id
        self.strain = 12.4
        self.empty_pull = False
        self.raise_on_pull = False

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            id=self._id,
            version="1.0.0",
            display_name="Mock Wearable",
            description="Offline test wearable",
            auth=AuthSpec(kind="oauth2", env_vars=("OMNI_PLUGIN_MOCK_ATMA_TOKEN",)),
            streams=(
                StreamSpec("workouts", "workout"),
                StreamSpec("cycles", "daily_hr"),
            ),
            default_schedule="every 30m",
            atma_compat=AtmaCompatSpec(
                compatible=True,
                dokim_sources=(self._id,),
                signal_types=("workout", "daily_hr"),
                suggested_subtrees=("physical", "physical/movement"),
            ),
        )

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        if not env.get("OMNI_PLUGIN_MOCK_ATMA_TOKEN"):
            return HealthResult(ok=False, status="auth_missing", detail="missing token")
        return HealthResult(ok=True, status="ok", latency_ms=8, detail="healthy", account_hint="user:99")

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        if self.raise_on_pull:
            raise RuntimeError("upstream socket reset")
        if self.empty_pull:
            # Deliberately return a bad cursor trying to jump to now() to verify runtime also guards it
            return SyncResult(
                plugin_id=self._id,
                ok=True,
                records=[],
                next_cursor={"last_sync_at": "2099-01-01T00:00:00Z", "streams": {"workouts": 0}},
                counts={"workouts": 0},
            )
        recs = [
            PluginRecord(
                plugin_id=self._id,
                stream="workouts",
                external_id="workout:501",
                record_type="workout",
                observed_at=datetime(2026, 7, 29, 14, 0, tzinfo=timezone.utc),
                ended_at=datetime(2026, 7, 29, 14, 45, tzinfo=timezone.utc),
                normalized={
                    "duration_min": 45.0,
                    "strain": self.strain,
                    "sport_id": 45,
                    "sport": "weightlifting",
                    "avg_hr_bpm": 142.0,
                    "max_hr_bpm": 174.0,
                    "kilojoules": 1550.0,
                    "zone_duration_ms": {},
                    "elevated_minutes": 32.0,
                },
                raw={"id": 501},
            ),
            PluginRecord(
                plugin_id=self._id,
                stream="cycles",
                external_id="cycle:501",
                record_type="daily_hr",
                observed_at=datetime(2026, 7, 29, 5, 0, tzinfo=timezone.utc),
                ended_at=datetime(2026, 7, 30, 5, 0, tzinfo=timezone.utc),
                normalized={
                    "avg_hr_bpm": 74.0,
                    "max_hr_bpm": 174.0,
                    "resting_hr_bpm": 52.0,
                    "hr_delta_bpm": 122.0,
                    "strain": self.strain,
                    "kilojoules": 11500.0,
                    "elevated_minutes": None,
                },
                raw={"id": 501},
            ),
        ]
        return SyncResult(
            plugin_id=self._id,
            ok=True,
            records=recs,
            next_cursor={"last_sync_at": "2026-07-29T14:00:00Z", "streams": {"workouts": 1, "cycles": 1}},
            counts={"workouts": 1, "cycles": 1},
        )


@pytest.fixture()
def mock_wearable():
    p = _MockAtmaWearable()
    register_plugin(p, replace=True)
    yield p
    unregister_plugin("mock_whoop")


# ---------------------------------------------------------------- migration 015

def test_migration_015_applies_to_existing_db_is_idempotent_and_enforces_constraints(make_database, tmp_path):
    url = make_database()
    # Apply 000..014 first to simulate upgrading an existing database.
    for version, path in migrations():
        if version <= "014":
            (tmp_path / path.name).write_text(path.read_text())
    assert migrate(url, directory=tmp_path, out=io.StringIO())[-1] == "014"

    applied = migrate(url, out=io.StringIO())
    assert "015" in applied

    # Re-running 015 by hand with an empty search_path must be harmless.
    sql_015 = dict(migrations())["015"].read_text()
    _exec(url, "SET LOCAL search_path = '';\n" + sql_015)

    # Check constraints enforce managed_by and sync run status.
    with pytest.raises(psycopg2.errors.CheckViolation):
        _exec(
            url,
            "INSERT INTO public.plugin_configs (owner_id, plugin_id, managed_by) VALUES (1, 'whoop', 'invalid')",
        )
    with pytest.raises(psycopg2.errors.CheckViolation):
        _exec(
            url,
            "INSERT INTO public.plugin_sync_runs (owner_id, plugin_id, status) VALUES (1, 'whoop', 'bogus')",
        )


# ---------------------------------------------------------------- standalone runtime

def test_enable_config_disable_non_secret_guard_and_health(clean_plugins, mock_wearable):
    secret = "super-secret-atma-token-xyz"
    env = {"OMNI_PLUGIN_MOCK_ATMA_TOKEN": secret}

    listed = plugins.list_plugin_configs(owner_id=1, env=env)
    by_id = {p["plugin_id"]: p for p in listed}
    assert "whoop" in by_id and "apple_health" in by_id and "mock_whoop" in by_id
    assert by_id["mock_whoop"]["auth"]["configured"] is True
    assert secret not in json.dumps(listed)

    enabled = plugins.enable_plugin("mock_whoop", owner_id=1, streams=["workouts", "cycles"], poll_schedule="every 15m")
    assert enabled["enabled"] is True
    assert enabled["managed_by"] == "atma"
    assert enabled["dokim_registered"] is True
    assert enabled["atma_compat"]["dokim_sources"] == ["mock_whoop"]

    # Reject secret-looking option keys
    for bad_key in ("access_token", "client_secret", "api_key", "password"):
        with pytest.raises(ValueError, match="secrets must not be stored"):
            plugins.configure_plugin("mock_whoop", owner_id=1, options={bad_key: "nope"})

    updated = plugins.configure_plugin("mock_whoop", owner_id=1, options={"lookback_days": 14})
    assert updated["options"] == {"lookback_days": 14}

    health = plugins.check_plugin_health("mock_whoop", owner_id=1, env=env)
    assert health["ok"] is True and health["status"] == "ok" and health["account_hint"] == "user:99"
    cfg = plugins.get_plugin_config("mock_whoop", owner_id=1)
    assert cfg["last_health_status"] == "ok"

    disabled = plugins.disable_plugin("mock_whoop", owner_id=1)
    assert disabled["enabled"] is False


def test_sync_dedupe_empty_poll_cursor_raising_provider_and_omni_skip(clean_plugins, mock_wearable):
    env = {"OMNI_PLUGIN_MOCK_ATMA_TOKEN": "tok"}
    plugins.enable_plugin("mock_whoop", owner_id=1)

    # First sync: inserts 2 records
    r1 = plugins.sync_plugin("mock_whoop", owner_id=1, env=env)
    assert r1["ok"] is True and r1["records_pulled"] == 2
    assert r1["records_inserted"] == 2 and r1["records_skipped"] == 0

    # Second sync unchanged: skipped via content_hash
    r2 = plugins.sync_plugin("mock_whoop", owner_id=1, env=env)
    assert r2["ok"] is True and r2["records_skipped"] == 2 and r2["records_upserted"] == 0

    # Empty poll preserves prior cursor instead of jumping forward
    mock_wearable.empty_pull = True
    r_empty = plugins.sync_plugin("mock_whoop", owner_id=1, env=env)
    assert r_empty["ok"] is True and r_empty["records_pulled"] == 0
    assert plugins.get_plugin_config("mock_whoop", owner_id=1)["cursor"]["last_sync_at"] == "2026-07-29T14:00:00Z"

    # Raising provider cleanly finalizes plugin_sync_runs to 'failed' (never stuck 'running')
    mock_wearable.empty_pull = False
    mock_wearable.raise_on_pull = True
    r_err = plugins.sync_plugin("mock_whoop", owner_id=1, env=env)
    assert r_err["ok"] is False and "upstream socket reset" in r_err["errors"][0]
    latest_run = plugins.list_sync_runs("mock_whoop", owner_id=1, limit=1)[0]
    assert latest_run["status"] == "failed" and latest_run["ended_at"] is not None
    assert "upstream socket reset" in latest_run["error"]
    assert plugins.get_plugin_config("mock_whoop", owner_id=1)["last_sync_status"] == "failed"

    # Handoff to omni -> standalone sync skips unless force=True
    mock_wearable.raise_on_pull = False
    plugins.handoff_plugin("mock_whoop", owner_id=1, managed_by="omni")
    r_skip = plugins.sync_plugin("mock_whoop", owner_id=1, env=env)
    assert r_skip["ok"] is True and r_skip["skipped"] is True and r_skip["managed_by"] == "omni"

    r_forced = plugins.sync_plugin("mock_whoop", owner_id=1, env=env, force=True)
    assert r_forced["ok"] is True and r_forced.get("skipped") is not True


def test_apple_health_standalone_sync_e2e(clean_plugins, tmp_path):
    export_json = tmp_path / "export.json"
    export_json.write_text(
        json.dumps({
            "workouts": [
                {
                    "id": "ah-1",
                    "workoutActivityType": "HKWorkoutActivityTypeRunning",
                    "start": "2026-07-29T12:00:00Z",
                    "end": "2026-07-29T12:35:00Z",
                    "kcal": 350,
                }
            ],
            "heart_rate": [
                {"start": "2026-07-29T12:05:00Z", "end": "2026-07-29T12:30:00Z", "bpm": 158},
            ],
            "resting_heart_rate": [
                {"start": "2026-07-29T06:00:00Z", "bpm": 52},
            ],
        }),
        encoding="utf-8",
    )
    env = {"OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH": str(export_json)}
    plugins.enable_plugin("apple_health", owner_id=1)
    h = plugins.check_plugin_health("apple_health", owner_id=1, env=env)
    assert h["ok"] is True and h["status"] == "ok"

    res = plugins.sync_plugin("apple_health", owner_id=1, env=env)
    assert res["ok"] is True and res["records_inserted"] == 2
    recs = plugins.list_plugin_records("apple_health", owner_id=1)
    assert {r["record_type"] for r in recs} == {"workout", "daily_hr"}


# ---------------------------------------------------------------- Omni Core CLI contract (ingest / export / handoff)

def test_cli_ingest_export_handoff_matches_core_contract(clean_plugins, monkeypatch):
    # 1. Ingest canonical WHOOP JSONL via `atma plugin ingest --provider whoop --managed-by omni`
    rec = PluginRecord(
        plugin_id="whoop",
        stream="workouts",
        external_id="workout:cli-77",
        record_type="workout",
        observed_at="2026-07-29T14:00:00Z",
        ended_at="2026-07-29T14:50:00Z",
        normalized={
            "duration_min": 50.0,
            "strain": 14.2,
            "sport_id": 45,
            "sport": "weightlifting",
            "avg_hr_bpm": 145.0,
            "max_hr_bpm": 176.0,
            "kilojoules": 1700.0,
            "zone_duration_ms": {},
            "elevated_minutes": 38.0,
        },
        raw={"id": "cli-77"},
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(records_to_jsonl([rec])))
    out = io.StringIO()
    with redirect_stdout(out):
        rc = atma_cli.main(["plugin", "ingest", "--provider", "whoop", "--managed-by", "omni", "--json"])
    assert rc == 0
    ingested = json.loads(out.getvalue())
    assert ingested["ok"] is True and ingested["records_inserted"] == 1 and ingested["managed_by"] == "omni"

    # 2. Export via `atma plugin export --json` and verify exact contract expected by core/omni_core/plugins.py
    out = io.StringIO()
    with redirect_stdout(out):
        rc = atma_cli.main(["plugin", "export", "--json"])
    assert rc == 0
    exported = json.loads(out.getvalue())
    assert len(exported["configs"]) == 1
    cfg0 = exported["configs"][0]
    assert cfg0["plugin_id"] == "whoop"
    assert cfg0["enabled"] is True
    assert cfg0["dokim_registered"] is True
    assert "streams" in cfg0 and "options" in cfg0 and "cursor" in cfg0 and "last_health_ok" in cfg0
    assert len(exported["records"]) == 1
    assert PluginRecord.from_dict(exported["records"][0]).content_hash == rec.content_hash

    # 3. Handoff via `atma plugin handoff --provider whoop --managed-by atma` then back to omni
    out = io.StringIO()
    with redirect_stdout(out):
        rc = atma_cli.main(["plugin", "handoff", "--provider", "whoop", "--managed-by", "atma", "--json"])
    assert rc == 0 and json.loads(out.getvalue())["managed_by"] == "atma"

    out = io.StringIO()
    with redirect_stdout(out):
        rc = atma_cli.main(["plugin", "handoff", "--provider", "whoop", "--managed-by", "omni", "--json"])
    assert rc == 0 and json.loads(out.getvalue())["managed_by"] == "omni"


# ---------------------------------------------------------------- verifier bridge

def test_verifiers_prefer_plugin_records_and_fallback_to_sqlite(clean_plugins, tmp_path, monkeypatch):
    wed = date(2026, 7, 29)
    ws = datetime.combine(wed, time.min)
    we = datetime.combine(wed, time.max)

    # Point legacy SQLite path to a nonexistent file -> must succeed purely from public.plugin_records!
    monkeypatch.setattr(verifiers, "WHOOP_DB_PATH", str(tmp_path / "missing.db"))

    # Ingest a WHOOP workout + daily_hr into public.plugin_records
    start_utc = datetime.combine(wed, time(10, 0)).astimezone(timezone.utc)
    workout_rec = PluginRecord(
        plugin_id="whoop",
        stream="workouts",
        external_id="workout:pg-1",
        record_type="workout",
        observed_at=start_utc,
        ended_at=start_utc + timedelta(minutes=45),
        normalized={
            "duration_min": 45.0,
            "strain": 11.5,
            "sport_id": 45,
            "sport": "weightlifting",
            "avg_hr_bpm": 140.0,
            "max_hr_bpm": 172.0,
            "kilojoules": 1500.0,
            "zone_duration_ms": {},
            "elevated_minutes": 30.0,
        },
        raw={"id": "pg-1"},
    )
    daily_rec = PluginRecord(
        plugin_id="whoop",
        stream="cycles",
        external_id="cycle:pg-1",
        record_type="daily_hr",
        observed_at=start_utc,
        ended_at=start_utc + timedelta(hours=12),
        normalized={
            "avg_hr_bpm": 72.0,
            "max_hr_bpm": 172.0,
            "resting_hr_bpm": 52.0,
            "hr_delta_bpm": 120.0,
            "strain": 15.0,
            "kilojoules": 12000.0,
            "elevated_minutes": None,
        },
        raw={"id": "pg-1"},
    )
    plugins.ingest_plugin_records("whoop", records_to_jsonl([workout_rec, daily_rec]), owner_id=1)

    done, q, summary, ev = verifiers.whoop_workout_detail({}, ws, we)
    assert done is True and q == 5
    assert "45 min" in summary and "strain 11.5" in summary
    assert ev["source"] == "whoop" and ev["external_id"] == "workout:pg-1"
    assert ev["content_hash"] == workout_rec.content_hash
    assert ev["meta"]["record_type"] == "workout"

    # Daily HR helper also verifies activity from daily_hr hr_delta_bpm
    hr_ok, hr_q, hr_summary, hr_ev = verifiers.daily_hr_activity_from_plugin_records(ws, we, owner_id=1)
    assert hr_ok is True and hr_q == 4 and "+120 bpm" in hr_summary
    assert hr_ev["external_id"] == "cycle:pg-1"

    # Fallback to legacy SQLite when window has no plugin_records
    other_day = date(2026, 8, 5)
    ws2, we2 = datetime.combine(other_day, time.min), datetime.combine(other_day, time.max)
    sqlite_path = tmp_path / "legacy_whoop.db"
    scon = sqlite3.connect(sqlite_path)
    scon.execute(
        "CREATE TABLE workouts (workout_id TEXT, start_time TEXT, end_time TEXT, "
        "duration_ms INTEGER, strain_score REAL, sport_id INTEGER)"
    )
    s_ts = datetime.combine(other_day, time(9, 0)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    e_ts = datetime.combine(other_day, time(9, 40)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    scon.execute("INSERT INTO workouts VALUES ('leg-1', ?, ?, NULL, 8.2, 63)", (s_ts, e_ts))
    scon.commit()
    scon.close()
    monkeypatch.setattr(verifiers, "WHOOP_DB_PATH", str(sqlite_path))

    done2, q2, summary2, ev2 = verifiers.whoop_workout_detail({}, ws2, we2)
    assert done2 is True and q2 == 4 and "Running 40 min" in summary2 and ev2["external_id"] == "leg-1"


# ---------------------------------------------------------------- MCP & REST bridge routes

@pytest.mark.asyncio
async def test_bridge_rest_and_mcp_plugins_endpoints(clean_plugins, bridge, monkeypatch):
    secret = "whoop-secret-must-not-leak"
    monkeypatch.setenv("OMNI_PLUGIN_WHOOP_ACCESS_TOKEN", secret)

    rec = PluginRecord(
        plugin_id="whoop",
        stream="workouts",
        external_id="workout:rest-1",
        record_type="workout",
        observed_at="2026-07-29T14:00:00Z",
        ended_at="2026-07-29T14:40:00Z",
        normalized={"duration_min": 40.0, "strain": 10.5, "sport": "running"},
        raw={"id": "rest-1"},
    )
    plugins.ingest_plugin_records("whoop", records_to_jsonl([rec]), owner_id=1)

    # Insert a record for another owner to confirm owner isolation
    other_owner = clean_plugins.query("INSERT INTO public.users (name) VALUES ('Other') RETURNING id")[0]["id"]
    other_rec = PluginRecord(
        plugin_id="whoop",
        stream="workouts",
        external_id="workout:other-owner",
        record_type="workout",
        observed_at="2026-07-29T15:00:00Z",
        normalized={"duration_min": 30.0, "strain": 9.0, "sport": "cycling"},
        raw={"id": "other-owner"},
    )
    plugins.ingest_plugin_records("whoop", records_to_jsonl([other_rec]), owner_id=other_owner)

    _, read_tok = connections.issue("observer", ["read"])
    server, client = _connect(bridge)
    doc = bridge.openapi_document()

    def _validate(schema_name, item):
        schema = {"$ref": f"#/components/schemas/{schema_name}", "components": doc["components"]}
        errs = list(Draft202012Validator(schema).iter_errors(item))
        assert not errs, [e.message for e in errs]

    async with server.session_manager.run(), client as http:
        # Unauthenticated rejected
        assert (await http.get("/api/plugins")).status_code == 401
        assert (await http.get("/api/plugins/whoop/records")).status_code == 401

        # GET /api/plugins returns non-secret list conforming to OpenAPI PluginConfig
        resp = await http.get("/api/plugins", headers=_auth(read_tok))
        assert resp.status_code == 200
        body = resp.json()
        assert secret not in resp.text
        whoop_item = next(p for p in body if p["plugin_id"] == "whoop")
        _validate("PluginConfig", whoop_item)
        assert whoop_item["enabled"] is True and whoop_item["dokim_registered"] is True

        # GET /api/plugins/whoop/records returns normalized records conforming to PluginRecord
        recs_resp = await http.get(
            "/api/plugins/whoop/records",
            params={"record_type": "workout", "limit": 10},
            headers=_auth(read_tok),
        )
        assert recs_resp.status_code == 200
        recs_body = recs_resp.json()
        assert len(recs_body) == 1
        _validate("PluginRecord", recs_body[0])
        assert recs_body[0]["external_id"] == "workout:rest-1"
        assert "raw" not in recs_body[0]

        # MCP tools return identical data
        mcp_plugins = bridge.list_plugins_api(read_tok)
        assert [p["plugin_id"] for p in mcp_plugins] == [p["plugin_id"] for p in body]
        mcp_recs = bridge.list_plugin_records_api(read_tok, "whoop", record_type="workout", limit=10)
        assert mcp_recs == recs_body

        # Invalid limit returns 422
        bad = await http.get("/api/plugins/whoop/records", params={"limit": 0}, headers=_auth(read_tok))
        assert bad.status_code == 422

        # Contracts endpoints return DataContract schemas
        contracts_resp = await http.get("/api/plugins/contracts", headers=_auth(read_tok))
        assert contracts_resp.status_code == 200
        contracts_body = contracts_resp.json()
        assert {"whoop", "spotify"} <= {c["plugin_id"] for c in contracts_body}
        _validate("PluginContract", contracts_body[0])

        # Read-only token cannot mutate plugin config
        assert (
            await http.put(
                "/api/plugins/whoop/config",
                json={"streams": ["workouts"]},
                headers=_auth(read_tok),
            )
        ).status_code == 403

        # Manage token can update streams & schedule, enable/disable, and check health
        _, manage_tok = connections.issue("manager", ["read", "manage"])
        cfg_resp = await http.put(
            "/api/plugins/whoop/config",
            json={"streams": ["workouts", "recovery"], "poll_schedule": "every 1h"},
            headers=_auth(manage_tok),
        )
        assert cfg_resp.status_code == 200
        cfg_body = cfg_resp.json()
        _validate("PluginConfig", cfg_body)
        assert cfg_body["streams"] == ["workouts", "recovery"]
        assert cfg_body["poll_schedule"] == "every 1h"

        # Secret options rejected
        bad_secret = await http.put(
            "/api/plugins/whoop/config",
            json={"options": {"access_token": "leak"}},
            headers=_auth(manage_tok),
        )
        assert bad_secret.status_code == 400

        dis_resp = await http.post("/api/plugins/whoop/disable", headers=_auth(manage_tok))
        assert dis_resp.status_code == 200 and dis_resp.json()["enabled"] is False
        en_resp = await http.post("/api/plugins/whoop/enable", headers=_auth(manage_tok))
        assert en_resp.status_code == 200 and en_resp.json()["enabled"] is True

        health_resp = await http.post("/api/plugins/whoop/health", headers=_auth(manage_tok))
        assert health_resp.status_code == 200
        _validate("PluginHealthResult", health_resp.json())


def test_cli_plugin_contract_subcommand(clean_plugins, capsys):
    rc = atma_cli.main(["plugin", "contract", "--json"])
    assert rc == 0
    all_contracts = json.loads(capsys.readouterr().out)
    assert {"whoop", "spotify"} <= {c["plugin_id"] for c in all_contracts}

    rc_one = atma_cli.main(["plugin", "contract", "whoop", "--json"])
    assert rc_one == 0
    whoop_c = json.loads(capsys.readouterr().out)
    assert whoop_c["plugin_id"] == "whoop"
    assert [s["stream"] for s in whoop_c["streams"]] == ["workouts", "cycles", "recovery", "sleep"]


def test_build_sdk_config_respects_atma_compat_consumers(clean_plugins):
    from omnikit.plugins import get_plugin

    whoop_cfg = plugins._build_sdk_config(get_plugin("whoop"), None)
    assert whoop_cfg.consumers == ("atma",)

    spotify_cfg = plugins._build_sdk_config(get_plugin("spotify"), None)
    assert spotify_cfg.consumers == ()
    get_plugin("spotify").validate_config(spotify_cfg)

    spotify_row_cfg = plugins._build_sdk_config(
        get_plugin("spotify"),
        {"enabled": True, "streams": ["profile"], "poll_schedule": "every 1m", "options": {}, "cursor": {}},
    )
    assert spotify_row_cfg.consumers == ()
    get_plugin("spotify").validate_config(spotify_row_cfg)


class _OverlappingAtmaWearable:
    """Offline wearable whose first (slow) poll blocks on a barrier and returns stale data."""

    def __init__(self, plugin_id: str = "mock_overlap") -> None:
        self._id = plugin_id
        self._lock = threading.Lock()
        self._pull_index = 0
        self.old_pull_blocked = threading.Event()
        self.release_old = threading.Event()

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            id=self._id,
            version="1.0.0",
            display_name="Mock Overlap",
            description="Offline test wearable",
            auth=AuthSpec(kind="none"),
            streams=(StreamSpec("workouts", "workout"),),
            default_schedule="every 30m",
            atma_compat=AtmaCompatSpec(compatible=False),
        )

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        return HealthResult(ok=True, status="ok")

    def _records(self, strain: float):
        return [
            PluginRecord(
                plugin_id=self._id,
                stream="workouts",
                external_id="workout:overlap-1",
                record_type="workout",
                observed_at=datetime(2026, 7, 29, 14, 0, tzinfo=timezone.utc),
                ended_at=datetime(2026, 7, 29, 14, 45, tzinfo=timezone.utc),
                normalized={"strain": strain, "sport": "weightlifting"},
                raw={"id": "overlap-1"},
            )
        ]

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        with self._lock:
            self._pull_index += 1
            idx = self._pull_index
        if idx == 1:
            # Slow, older poll: capture stale data, then wait until the newer poll commits.
            recs = self._records(12.4)
            self.old_pull_blocked.set()
            if not self.release_old.wait(timeout=20):
                raise RuntimeError("old poll was never released")
            return SyncResult(
                plugin_id=self._id,
                ok=True,
                records=recs,
                next_cursor={"last_sync_at": "2026-07-29T14:00:00Z"},
                counts={"workouts": 1},
            )
        # Fast, newer poll: a legitimate provider correction (strain 12.4 -> 15.0).
        return SyncResult(
            plugin_id=self._id,
            ok=True,
            records=self._records(15.0),
            next_cursor={"last_sync_at": "2026-07-30T14:00:00Z"},
            counts={"workouts": 1},
        )


def test_overlapping_syncs_do_not_regress_records_or_cursor(clean_plugins):
    p = _OverlappingAtmaWearable()
    register_plugin(p, replace=True)
    try:
        plugins.enable_plugin("mock_overlap", owner_id=1)

        results: dict = {}

        def old_poll():
            results["old"] = plugins.sync_plugin("mock_overlap", owner_id=1, database=clean_plugins)

        t = threading.Thread(target=old_poll, daemon=True)
        t.start()
        assert p.old_pull_blocked.wait(timeout=10), "old poll never reached its pull barrier"

        new_res = plugins.sync_plugin("mock_overlap", owner_id=1, database=clean_plugins)
        assert new_res["ok"] is True and new_res["records_inserted"] == 1

        p.release_old.set()
        t.join(timeout=20)
        assert not t.is_alive(), "old poll did not finish after release"
        old_res = results["old"]
        assert old_res["ok"] is True

        # The newer provider correction (15.0) survives; the stale 12.4 is rejected.
        recs = plugins.list_plugin_records("mock_overlap", owner_id=1)
        assert len(recs) == 1 and recs[0]["normalized"]["strain"] == 15.0
        cfg = plugins.get_plugin_config("mock_overlap", owner_id=1)
        assert cfg["cursor"]["last_sync_at"] == "2026-07-30T14:00:00Z"

        # The stale poll's run has an accurate outcome: nothing upserted, one record skipped.
        assert old_res["records_upserted"] == 0
        assert old_res["records_skipped"] == 1
        old_run = next(
            r for r in plugins.list_sync_runs("mock_overlap", owner_id=1, limit=5)
            if r["id"] == old_res["sync_run_id"]
        )
        assert old_run["status"] == "ok"
        assert old_run["records_upserted"] == 0
    finally:
        unregister_plugin("mock_overlap")


def test_newer_provider_correction_is_applied(clean_plugins, mock_wearable):
    env = {"OMNI_PLUGIN_MOCK_ATMA_TOKEN": "tok"}
    plugins.enable_plugin("mock_whoop", owner_id=1)

    r1 = plugins.sync_plugin("mock_whoop", owner_id=1, env=env)
    assert r1["ok"] is True and r1["records_inserted"] == 2

    mock_wearable.strain = 15.0
    r2 = plugins.sync_plugin("mock_whoop", owner_id=1, env=env)
    assert r2["ok"] is True and r2["records_updated"] == 2

    recs = plugins.list_plugin_records("mock_whoop", owner_id=1)
    assert {r["normalized"]["strain"] for r in recs} == {15.0}


class _GatePlugin:
    """Offline plugin whose pull fails when it has no token, or when ``fail_pull`` is set."""

    def __init__(self, plugin_id: str, token_env: str) -> None:
        self._id = plugin_id
        self._token_env = token_env
        self.fail_pull = False

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            id=self._id,
            version="1.0.0",
            display_name="Gate",
            description="Offline sync-gate plugin",
            auth=AuthSpec(kind="oauth2", env_vars=(self._token_env,)),
            streams=(StreamSpec("files", "document_activity"),),
            default_schedule="every 30m",
        )

    def health_check(self, config: PluginConfig, env: Mapping[str, str]) -> HealthResult:
        if not str(env.get(self._token_env, "")).strip():
            return HealthResult(ok=False, status="auth_missing", detail=f"missing {self._token_env}")
        if self.fail_pull:
            return HealthResult(ok=False, status="error", detail="upstream 503")
        return HealthResult(ok=True, status="ok", detail="ok")

    def pull(
        self,
        config: PluginConfig,
        env: Mapping[str, str],
        *,
        since: Optional[datetime] = None,
        cursor: Optional[Mapping[str, Any]] = None,
    ) -> SyncResult:
        if not str(env.get(self._token_env, "")).strip():
            return SyncResult(plugin_id=self._id, ok=False, errors=[f"missing {self._token_env}"])
        if self.fail_pull:
            return SyncResult(plugin_id=self._id, ok=False, errors=["upstream 503"])
        return SyncResult(plugin_id=self._id, ok=True, records=[], next_cursor={}, counts={})


def test_unconfigured_plugin_is_skipped_and_a_real_pull_error_fails(clean_plugins, monkeypatch):
    """No credentials is a one-time skip (exit 0). A connected plugin that errors still fails."""
    bare = _GatePlugin("mock_bare", "OMNI_PLUGIN_MOCK_BARE_TOKEN")
    ready = _GatePlugin("mock_ready", "OMNI_PLUGIN_MOCK_READY_TOKEN")
    register_plugin(bare, replace=True)
    register_plugin(ready, replace=True)
    monkeypatch.delenv("OMNI_PLUGIN_MOCK_BARE_TOKEN", raising=False)
    monkeypatch.setenv("OMNI_PLUGIN_MOCK_READY_TOKEN", "tok")
    try:
        plugins.enable_plugin("mock_bare", owner_id=1)
        plugins.enable_plugin("mock_ready", owner_id=1)

        out = io.StringIO()
        with redirect_stdout(out):
            rc = atma_cli.main(["plugin", "sync", "--all", "--no-dokim"])
        text = out.getvalue()
        assert rc == 0
        assert "mock_bare" in text and "skipped: not configured" in text
        assert "failed" not in text
        assert "mock_ready" in text and "ok" in text
        saved = plugins.get_plugin_config("mock_bare", owner_id=1)
        assert saved["last_sync_status"] == "not_configured"
        assert saved["last_health_status"] == "not_configured"
        assert saved["last_sync_error"] is None
        assert plugins.read_plugin_health("mock_bare", owner_id=1)["status"] == "not_configured"
        assert plugins.list_sync_runs("mock_bare", owner_id=1) == []

        # Already recorded: the next tick stays quiet and still exits 0.
        out = io.StringIO()
        with redirect_stdout(out):
            rc = atma_cli.main(["plugin", "sync", "--all", "--no-dokim"])
        text = out.getvalue()
        assert rc == 0
        assert "skipped: not configured" not in text
        assert "mock_bare" not in text
        assert "mock_ready" in text and "ok" in text

        ready.fail_pull = True
        out = io.StringIO()
        with redirect_stdout(out):
            rc = atma_cli.main(["plugin", "sync", "--all", "--no-dokim"])
        text = out.getvalue()
        assert rc == 1
        assert "mock_ready" in text and "failed" in text
        assert "skipped: not configured" not in text
        assert plugins.list_sync_runs("mock_ready", owner_id=1, limit=1)[0]["status"] == "failed"
        assert plugins.get_plugin_config("mock_ready", owner_id=1)["last_sync_status"] == "failed"
        assert plugins.get_plugin_config("mock_bare", owner_id=1)["last_sync_status"] == "not_configured"
    finally:
        unregister_plugin("mock_bare")
        unregister_plugin("mock_ready")


# ---------------------------------------------------------------- status shown in the app (OMNI-307)

def _set_sync(**cols):
    from utils.db import db
    sets = ", ".join(f"{k} = %s" for k in cols)
    db.query(f"UPDATE public.plugin_configs SET {sets} WHERE plugin_id = 'mock_whoop'", tuple(cols.values()))


def test_a_good_sync_clears_an_old_bad_health_reading(clean_plugins, mock_wearable):
    env = {"OMNI_PLUGIN_MOCK_ATMA_TOKEN": "tok"}
    plugins.enable_plugin("mock_whoop", owner_id=1)
    assert plugins.check_plugin_health("mock_whoop", env={})["status"] == "auth_missing"
    assert plugins.sync_plugin("mock_whoop", env=env)["ok"] is True
    assert plugins.read_plugin_health("mock_whoop")["status"] == "ok"


def test_a_process_without_credentials_reports_what_the_sync_job_proved(clean_plugins, mock_wearable):
    """The bridge has no plugin credentials, so its check must not call a syncing plugin disconnected."""
    plugins.enable_plugin("mock_whoop", owner_id=1)
    plugins.sync_plugin("mock_whoop", env={"OMNI_PLUGIN_MOCK_ATMA_TOKEN": "tok"})

    checked = plugins.check_plugin_health("mock_whoop", env={})
    assert checked["ok"] is True and checked["status"] == "ok"
    listed = {p["plugin_id"]: p for p in plugins.list_plugin_configs(env={})}["mock_whoop"]
    assert listed["auth"]["configured"] is True and listed["last_health_status"] == "ok"

    # A sync job that stopped is not healthy, and neither is one that fails.
    _set_sync(last_sync_at=datetime.now(timezone.utc) - timedelta(days=5))
    stale = plugins.check_plugin_health("mock_whoop", env={})
    assert stale["ok"] is False and "no sync since" in stale["detail"]
    _set_sync(last_sync_status="failed", last_sync_error="HTTP 401", last_health_status="auth_expired")
    failed = plugins.check_plugin_health("mock_whoop", env={})
    assert failed["status"] == "auth_expired" and failed["detail"] == "HTTP 401"

    # The sync job itself found no credentials: that is a real disconnect.
    _set_sync(last_sync_status="not_configured")
    assert plugins.check_plugin_health("mock_whoop", env={})["status"] == "auth_missing"


def test_a_plugin_polled_by_omni_shows_as_connected(clean_plugins, mock_wearable):
    now = datetime.now(timezone.utc)
    plugins.report_plugin_health("mock_whoop", status="ok", detail="sync succeeded", checked_at=now,
                                 sync_status="ok", streams=["workouts"], poll_schedule="every 30m")
    listed = {p["plugin_id"]: p for p in plugins.list_plugin_configs(env={})}["mock_whoop"]
    assert listed["enabled"] is True and listed["managed_by"] == "omni"
    assert listed["streams"] == ["workouts"] and listed["poll_schedule"] == "every 30m"
    assert listed["last_sync_status"] == "ok" and listed["auth"]["configured"] is True
    # Atma leaves the polling to Omni.
    assert plugins.sync_plugin("mock_whoop", env={"OMNI_PLUGIN_MOCK_ATMA_TOKEN": "t"}).get("skipped") is True
    with pytest.raises(ValueError, match="sync_status"):
        plugins.report_plugin_health("mock_whoop", status="ok", sync_status="maybe")


def test_omni_does_not_take_over_a_plugin_atma_polls(clean_plugins, mock_wearable):
    plugins.enable_plugin("mock_whoop", owner_id=1)
    plugins.report_plugin_health("mock_whoop", status="ok", sync_status="ok", streams=["cycles"])
    cfg = plugins.get_plugin_config("mock_whoop")
    assert cfg["managed_by"] == "atma" and set(cfg["streams"]) == {"workouts", "cycles"}


def test_hook_error_returns_failure_without_advancing_atma_cursor(clean_plugins, mock_wearable):
    from omnikit.plugins import register_pull_hook, unregister_hook

    def broken(*args):
        raise ValueError("invalid extension record")

    plugins.enable_plugin("mock_whoop")
    register_pull_hook("mock_whoop", "broken", broken)
    try:
        result = plugins.sync_plugin("mock_whoop", env={})
    finally:
        unregister_hook("mock_whoop", "broken")
    assert result["ok"] is False
    assert result["errors"] == ["extension hook failed: invalid extension record"]
    assert plugins.list_sync_runs("mock_whoop")[0]["status"] == "failed"
    assert plugins.get_plugin_config("mock_whoop")["cursor"] == {}
