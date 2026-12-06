"""Unit tests for AppleHealthPlugin (XML & JSON local exports + canonical schema parity)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from omnikit.plugins import PluginConfig
from omnikit.plugins.providers.apple_health import AppleHealthPlugin
from omnikit.plugins.providers.whoop import WhoopPlugin

SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_US">
  <Record type="HKQuantityTypeIdentifierRestingHeartRate" unit="count/min"
          startDate="2026-04-01 06:00:00 -0400" endDate="2026-04-01 06:01:00 -0400" value="54"/>
  <Record type="HKQuantityTypeIdentifierHeartRate" unit="count/min"
          startDate="2026-04-01 07:00:00 -0400" endDate="2026-04-01 07:05:00 -0400" value="70"/>
  <Record type="HKQuantityTypeIdentifierHeartRate" unit="count/min"
          startDate="2026-04-01 10:00:00 -0400" endDate="2026-04-01 10:15:00 -0400" value="135"/>
  <Record type="HKQuantityTypeIdentifierHeartRate" unit="count/min"
          startDate="2026-04-01 10:15:00 -0400" endDate="2026-04-01 10:35:00 -0400" value="160"/>
  <Workout workoutActivityType="HKWorkoutActivityTypeTraditionalStrengthTraining"
           duration="45.0" durationUnit="min"
           totalEnergyBurned="320.0" totalEnergyBurnedUnit="kcal"
           startDate="2026-04-01 10:00:00 -0400" endDate="2026-04-01 10:45:00 -0400">
    <WorkoutStatistics type="HKQuantityTypeIdentifierHeartRate" average="145" maximum="168"/>
  </Workout>
</HealthData>
"""


def _cfg(**kwargs) -> PluginConfig:
    return PluginConfig(plugin_id="apple_health", enabled=True, **kwargs)


def test_apple_health_health_check_states(tmp_path):
    plugin = AppleHealthPlugin()
    assert plugin.manifest().auth.kind == "local_export"
    assert plugin.manifest().atma_compat.compatible is True

    # Missing env
    r_missing = plugin.health_check(_cfg(), {})
    assert not r_missing.ok and r_missing.status == "auth_missing"

    # Nonexistent file
    r_gone = plugin.health_check(_cfg(), {"OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH": str(tmp_path / "nope.xml")})
    assert not r_gone.ok and r_gone.status == "unreachable"

    # Corrupt XML
    bad = tmp_path / "bad.xml"
    bad.write_text("<<<not xml", encoding="utf-8")
    r_bad = plugin.health_check(_cfg(), {"OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH": str(bad)})
    assert not r_bad.ok and r_bad.status == "error"

    # Valid XML
    good = tmp_path / "export.xml"
    good.write_text(SAMPLE_XML, encoding="utf-8")
    r_ok = plugin.health_check(_cfg(), {"OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH": str(good)})
    assert r_ok.ok and r_ok.status == "ok"
    assert r_ok.account_hint and r_ok.account_hint.startswith("file:export.xml")


def test_apple_health_xml_pull_workouts_and_daily_hr(tmp_path):
    xml_path = tmp_path / "export.xml"
    xml_path.write_text(SAMPLE_XML, encoding="utf-8")

    plugin = AppleHealthPlugin()
    res = plugin.pull(_cfg(), {"OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH": str(xml_path)})
    assert res.ok is True
    assert res.counts == {"workouts": 1, "daily_hr": 1}

    by_type = {r.record_type: r for r in res.records}
    w = by_type["workout"]
    assert w.plugin_id == "apple_health"
    assert w.observed_at == datetime(2026, 4, 1, 14, 0, tzinfo=timezone.utc)
    assert w.normalized["sport"] == "strength_training"
    assert w.normalized["duration_min"] == 45.0
    assert w.normalized["avg_hr_bpm"] == 145.0
    assert w.normalized["max_hr_bpm"] == 168.0
    assert w.normalized["kilojoules"] == round(320.0 * 4.184, 2)
    # 15m (135 bpm) + 20m (160 bpm) inside workout window = 35.0 elevated minutes
    assert w.normalized["elevated_minutes"] == 35.0

    dhr = by_type["daily_hr"]
    assert dhr.external_id == "daily_hr:2026-04-01"
    assert dhr.normalized["resting_hr_bpm"] == 54.0
    assert dhr.normalized["max_hr_bpm"] == 160.0
    assert dhr.normalized["hr_delta_bpm"] == 106.0
    assert dhr.normalized["elevated_minutes"] == 35.0


def test_apple_health_json_pull_and_canonical_parity_with_whoop(tmp_path):
    payload = {
        "workouts": [
            {
                "id": "ah-w-1",
                "workoutActivityType": "HKWorkoutActivityTypeRunning",
                "start": "2026-04-03T12:00:00Z",
                "end": "2026-04-03T12:30:00Z",
                "kcal": 300,
            }
        ],
        "heart_rate": [
            {"start": "2026-04-03T08:00:00Z", "bpm": 62},
            {"start": "2026-04-03T12:05:00Z", "end": "2026-04-03T12:25:00Z", "bpm": 155},
        ],
        "resting_heart_rate": [
            {"start": "2026-04-03T06:00:00Z", "bpm": 50},
        ],
    }
    json_path = tmp_path / "export.json"
    json_path.write_text(json.dumps(payload), encoding="utf-8")

    ah = AppleHealthPlugin()
    ah_res = ah.pull(_cfg(), {"OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH": str(json_path)})
    assert ah_res.ok and ah_res.counts == {"workouts": 1, "daily_hr": 1}

    ah_workout = next(r for r in ah_res.records if r.record_type == "workout")
    ah_daily = next(r for r in ah_res.records if r.record_type == "daily_hr")
    assert ah_workout.normalized["sport"] == "running"
    assert ah_workout.normalized["avg_hr_bpm"] == 155.0
    assert ah_workout.normalized["elevated_minutes"] == 20.0
    assert ah_daily.normalized["hr_delta_bpm"] == 105.0
    assert ah_daily.normalized["elevated_minutes"] == 20.0

    # Verify canonical key parity with WhoopPlugin!
    def whoop_transport(method, url, headers, timeout):
        if "/workout" in url:
            return 200, {
                "records": [
                    {
                        "id": 1,
                        "sport_id": 0,
                        "start": "2026-04-03T12:00:00Z",
                        "end": "2026-04-03T12:30:00Z",
                        "score": {"strain": 10.0, "average_heart_rate": 155, "max_heart_rate": 165, "kilojoule": 1200},
                    }
                ]
            }
        if "/cycle" in url:
            return 200, {
                "records": [
                    {
                        "id": 10,
                        "start": "2026-04-03T00:00:00Z",
                        "end": "2026-04-03T23:59:59Z",
                        "score": {"strain": 10.0, "average_heart_rate": 70, "max_heart_rate": 165, "kilojoule": 8000},
                    }
                ]
            }
        return 200, {
            "records": [{"cycle_id": 10, "created_at": "2026-04-03T06:00:00Z", "score": {"resting_heart_rate": 50}}]
        }

    w_res = WhoopPlugin(transport=whoop_transport).pull(
        PluginConfig(plugin_id="whoop"),
        {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"},
    )
    w_workout = next(r for r in w_res.records if r.record_type == "workout")
    w_daily = next(r for r in w_res.records if r.record_type == "daily_hr")

    # Workout normalized schemas match 1-to-1
    assert set(ah_workout.normalized.keys()) == set(w_workout.normalized.keys())
    # Daily HR core metrics match (Whoop also carries optional cycle_id)
    assert set(ah_daily.normalized.keys()).issubset(set(w_daily.normalized.keys()))

    # since filter skips older records and preserves prior cursor instead of jumping to now()
    later = ah.pull(
        _cfg(cursor={"last_sync_at": "2026-04-03T12:00:00Z"}),
        {"OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH": str(json_path)},
        since=datetime(2026, 4, 4, 0, 0, tzinfo=timezone.utc),
    )
    assert later.ok and later.records == []
    assert later.next_cursor["last_sync_at"] == "2026-04-03T12:00:00Z"

    # Empty export with no prior cursor omits last_sync_at so delayed exports are not skipped
    empty_path = tmp_path / "empty.json"
    empty_path.write_text("{}", encoding="utf-8")
    r_empty = ah.pull(_cfg(), {"OMNI_PLUGIN_APPLE_HEALTH_EXPORT_PATH": str(empty_path)})
    assert r_empty.ok and r_empty.records == []
    assert "last_sync_at" not in r_empty.next_cursor
