"""Offline unit tests for WhoopPlugin (health_check, pagination, canonical normalization)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

from omnikit.plugins import PluginConfig
from omnikit.plugins.providers.whoop import WhoopPlugin


def _cfg(**kwargs) -> PluginConfig:
    return PluginConfig(plugin_id="whoop", enabled=True, **kwargs)


def test_whoop_manifest_and_atma_compat():
    plugin = WhoopPlugin()
    m = plugin.manifest()
    assert m.id == "whoop"
    assert m.auth.kind == "oauth2"
    assert m.auth.env_vars == ("OMNI_PLUGIN_WHOOP_ACCESS_TOKEN",)
    assert m.stream_names() == ("workouts", "cycles", "recovery")
    assert m.atma_compat.compatible is True
    assert m.atma_compat.dokim_sources == ("whoop",)
    assert m.atma_compat.signal_types == ("workout", "daily_hr", "recovery")
    assert "physical/movement" in m.atma_compat.suggested_subtrees


def test_whoop_health_check_classifications_and_secret_safety():
    secret = "whoop-super-secret-value-999"
    env = {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": secret}

    # auth_missing
    missing = WhoopPlugin(transport=lambda *a: (200, {})).health_check(_cfg(), {})
    assert not missing.ok and missing.status == "auth_missing"

    # ok
    def ok_transport(method, url, headers, timeout):
        assert method == "GET"
        assert url.endswith("/v2/user/profile/basic")
        assert headers["Authorization"] == f"Bearer {secret}"
        return 200, {"user_id": 4242, "email": "hidden@example.com"}

    res_ok = WhoopPlugin(transport=ok_transport).health_check(_cfg(), env)
    assert res_ok.ok and res_ok.status == "ok"
    assert res_ok.account_hint == "user:4242"
    assert secret not in json.dumps(res_ok.to_dict())

    # auth_expired (401 & 403)
    for code in (401, 403):
        r = WhoopPlugin(transport=lambda *a, c=code: (c, b"unauthorized")).health_check(_cfg(), env)
        assert not r.ok and r.status == "auth_expired"
        assert secret not in r.detail

    # rate_limited (429)
    r429 = WhoopPlugin(transport=lambda *a: (429, b"too many requests")).health_check(_cfg(), env)
    assert not r429.ok and r429.status == "rate_limited"

    # unreachable (URLError / TimeoutError)
    def unreachable_transport(*a):
        raise urllib.error.URLError("connection refused")

    r_unreach = WhoopPlugin(transport=unreachable_transport).health_check(_cfg(), env)
    assert not r_unreach.ok and r_unreach.status == "unreachable"

    # server error (500) & bad JSON
    r500 = WhoopPlugin(transport=lambda *a: (500, b"boom")).health_check(_cfg(), env)
    assert not r500.ok and r500.status == "error"
    r_bad = WhoopPlugin(transport=lambda *a: (200, b"not-json")).health_check(_cfg(), env)
    assert not r_bad.ok and r_bad.status == "error"


def test_whoop_pull_pagination_and_canonical_records():
    calls = []

    def fake_transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        calls.append((parsed.path, qs))
        token = qs.get("nextToken", [None])[0]

        if parsed.path.endswith("/v2/activity/workout"):
            if token is None:
                return 200, {
                    "records": [
                        {
                            "id": "ecfc6a15-4661-442f-a9a4-f160dd7afae8",
                            "user_id": 9012,
                            "sport_id": 45,
                            "sport_name": "weightlifting",
                            "score_state": "SCORED",
                            "start": "2026-04-01T14:00:00.000Z",
                            "end": "2026-04-01T14:50:00.000Z",
                            "score": {
                                "strain": 13.4,
                                "average_heart_rate": 138,
                                "max_heart_rate": 172,
                                "kilojoule": 1620.5,
                                "zone_durations": {
                                    "zone_zero_milli": 120000,
                                    "zone_one_milli": 300000,
                                    "zone_two_milli": 900000,
                                    "zone_three_milli": 1200000,
                                    "zone_four_milli": 480000,
                                    "zone_five_milli": 0,
                                },
                            },
                        }
                    ],
                    "next_token": "page2",
                }
            assert token == "page2"
            return 200, {
                "records": [
                    {
                        "id": "7bfc6a15-5521-612f-b9a4-e274dd7afae9",
                        "user_id": 9012,
                        "sport_name": "running",
                        "score_state": "SCORED",
                        "start": "2026-04-02T11:00:00-04:00",
                        "end": "2026-04-02T11:30:00-04:00",
                        "score": {
                            "strain": 11.1,
                            "average_heart_rate": 152,
                            "max_heart_rate": 178,
                            "kilojoule": 1100.0,
                        },
                    }
                ],
                "next_token": None,
            }

        if parsed.path.endswith("/v2/cycle"):
            return 200, {
                "records": [
                    {
                        "id": 5001,
                        "user_id": 9012,
                        "score_state": "SCORED",
                        "start": "2026-04-01T05:00:00Z",
                        "end": "2026-04-02T05:00:00Z",
                        "score": {
                            "strain": 15.2,
                            "kilojoule": 9850.0,
                            "average_heart_rate": 72,
                            "max_heart_rate": 172,
                        },
                    }
                ],
                "next_token": None,
            }

        if parsed.path.endswith("/v2/recovery"):
            return 200, {
                "records": [
                    {
                        "cycle_id": 5001,
                        "sleep_id": "123e4567-e89b-12d3-a456-426614174000",
                        "user_id": 9012,
                        "score_state": "SCORED",
                        "created_at": "2026-04-01T10:00:00Z",
                        "score": {
                            "recovery_score": 82,
                            "resting_heart_rate": 52,
                            "hrv_rmssd_milli": 68.4,
                            "spo2_percentage": 97.5,
                        },
                    }
                ],
                "next_token": None,
            }

        raise AssertionError(f"unexpected URL: {url}")

    plugin = WhoopPlugin(transport=fake_transport)
    env = {
        "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok-123",
        "OMNI_PLUGIN_WHOOP_API_BASE": "https://mock.whoop.local/dev",
    }
    res = plugin.pull(
        _cfg(streams=("workouts", "cycles", "recovery")),
        env,
        since=datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc),
    )

    assert res.ok is True
    assert res.counts == {"workouts": 2, "cycles": 1, "recovery": 1}
    assert len(res.records) == 4
    # Workouts paginated across 2 pages
    workout_calls = [c for c in calls if c[0].endswith("/v2/activity/workout")]
    assert len(workout_calls) == 2

    by_type = {}
    for rec in res.records:
        by_type.setdefault(rec.record_type, []).append(rec)

    w1 = by_type["workout"][0]
    assert w1.external_id == "workout:ecfc6a15-4661-442f-a9a4-f160dd7afae8"
    assert w1.observed_at == datetime(2026, 4, 1, 14, 0, tzinfo=timezone.utc)
    assert w1.normalized["duration_min"] == 50.0
    assert w1.normalized["sport_id"] == 45
    assert w1.normalized["sport"] == "weightlifting"
    assert w1.normalized["strain"] == 13.4
    assert w1.normalized["avg_hr_bpm"] == 138.0
    assert w1.normalized["max_hr_bpm"] == 172.0
    assert w1.normalized["kilojoules"] == 1620.5
    # zones 2..5: (900_000 + 1_200_000 + 480_000) / 60_000 = 43.0 min
    assert w1.normalized["elevated_minutes"] == 43.0
    assert w1.normalized["zone_duration_ms"]["zone_3"] == 1200000

    w2 = by_type["workout"][1]
    assert w2.external_id == "workout:7bfc6a15-5521-612f-b9a4-e274dd7afae9"
    assert w2.normalized["sport"] == "running"
    assert w2.normalized["elevated_minutes"] is None
    assert w2.observed_at == datetime(2026, 4, 2, 15, 0, tzinfo=timezone.utc)

    # daily_hr joined with recovery by cycle_id=5001 -> hr_delta_bpm = 172 - 52 = 120.0
    dhr = by_type["daily_hr"][0]
    assert dhr.external_id == "cycle:5001"
    assert dhr.normalized["avg_hr_bpm"] == 72.0
    assert dhr.normalized["max_hr_bpm"] == 172.0
    assert dhr.normalized["resting_hr_bpm"] == 52.0
    assert dhr.normalized["hr_delta_bpm"] == 120.0
    assert dhr.normalized["strain"] == 15.2
    assert dhr.normalized["kilojoules"] == 9850.0
    assert dhr.normalized["elevated_minutes"] is None

    # recovery
    recov = by_type["recovery"][0]
    assert recov.external_id == "recovery:5001"
    assert recov.normalized["cycle_id"] == 5001
    assert recov.normalized["recovery_score"] == 82.0
    assert recov.normalized["resting_hr_bpm"] == 52.0
    assert recov.normalized["hrv_rmssd_milli"] == 68.4
    assert recov.normalized["spo2_percentage"] == 97.5

    assert res.next_cursor["last_sync_at"] == "2026-04-02T15:00:00Z"


def test_whoop_pull_errors():
    plugin = WhoopPlugin(transport=lambda *a: (401, b"expired"))
    # Missing token
    r_missing = plugin.pull(_cfg(), {})
    assert not r_missing.ok and "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN" in r_missing.errors[0]

    # Expired token during pull
    r_401 = plugin.pull(_cfg(streams=("workouts",)), {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"})
    assert not r_401.ok and "401" in r_401.errors[0]

    # Unknown stream
    r_bad = plugin.pull(_cfg(streams=("sleep_invalid",)), {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"})
    assert not r_bad.ok and "unknown WHOOP stream" in r_bad.errors[0]


def test_whoop_empty_poll_preserves_cursor_instead_of_jumping_to_now():
    plugin = WhoopPlugin(transport=lambda *a: (200, {"records": [], "next_token": None}))
    env = {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"}

    # With no prior cursor, empty poll must not invent a last_sync_at at now()
    r_none = plugin.pull(_cfg(streams=("workouts",)), env)
    assert r_none.ok and r_none.records == []
    assert "last_sync_at" not in r_none.next_cursor

    # With a prior cursor, empty poll preserves it verbatim so in-progress workouts are never skipped
    prior = "2026-04-01T10:00:00Z"
    r_kept = plugin.pull(_cfg(streams=("workouts",), cursor={"last_sync_at": prior}), env)
    assert r_kept.ok and r_kept.records == []
    assert r_kept.next_cursor["last_sync_at"] == prior


def test_whoop_uses_v2_endpoints_only():
    """WHOOP retired v1: every request must use a /v2/ path."""
    seen = []

    def transport(method, url, headers, timeout):
        seen.append(urllib.parse.urlparse(url).path)
        return 200, {"records": [], "next_token": None}

    plugin = WhoopPlugin(transport=transport)
    env = {
        "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok",
        "OMNI_PLUGIN_WHOOP_API_BASE": "https://mock.whoop.local",
    }
    assert plugin.pull(_cfg(streams=("workouts", "cycles", "recovery")), env).ok
    assert plugin.health_check(_cfg(), env).ok
    assert seen == [
        "/v2/activity/workout",
        "/v2/cycle",
        "/v2/recovery",
        "/v2/user/profile/basic",
    ]
    assert not any(path.startswith("/v1/") for path in seen)


def test_whoop_workout_accepts_legacy_v1_zone_duration():
    """v2 renamed score.zone_duration to score.zone_durations; keep reading old payloads."""

    def transport(method, url, headers, timeout):
        return 200, {
            "records": [
                {
                    "id": 7,
                    "sport_id": 45,
                    "start": "2026-04-01T14:00:00Z",
                    "end": "2026-04-01T14:30:00Z",
                    "score": {
                        "zone_duration": {
                            "zone_two_milli": 600000,
                            "zone_three_milli": 600000,
                        }
                    },
                }
            ],
            "next_token": None,
        }

    res = WhoopPlugin(transport=transport).pull(
        _cfg(streams=("workouts",)), {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"}
    )
    assert res.ok and len(res.records) == 1
    rec = res.records[0]
    assert rec.normalized["elevated_minutes"] == 20.0
    assert rec.normalized["zone_duration_ms"] == {"zone_2": 600000, "zone_3": 600000}


def test_whoop_sport_map_matches_v2_ids():
    from omnikit.plugins.providers.whoop import SPORT_MAP

    assert SPORT_MAP[42] == "dance"
    assert SPORT_MAP[45] == "weightlifting"
    assert SPORT_MAP[55] == "kayaking"
    assert SPORT_MAP[57] == "mountain_biking"
    assert SPORT_MAP[62] == "triathlon"
    assert SPORT_MAP[63] == "walking"
    assert SPORT_MAP[70] == "meditation"
    assert SPORT_MAP[97] == "spin"
    assert SPORT_MAP[123] == "strength_trainer"
