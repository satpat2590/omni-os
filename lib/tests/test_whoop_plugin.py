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
    assert m.stream_names() == ("workouts", "cycles", "recovery", "sleep")
    assert m.default_streams() == ("workouts", "cycles", "recovery", "sleep")
    assert {s.name: s.record_type for s in m.streams} == {
        "workouts": "workout",
        "cycles": "daily_hr",
        "recovery": "recovery",
        "sleep": "sleep",
    }
    assert "read:sleep" in m.auth.scopes
    assert m.atma_compat.compatible is True
    assert m.atma_compat.dokim_sources == ("whoop",)
    assert m.atma_compat.signal_types == ("workout", "daily_hr", "recovery", "sleep")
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
    r_bad = plugin.pull(_cfg(streams=("not_a_stream",)), {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"})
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
    assert plugin.pull(_cfg(streams=("workouts", "cycles", "recovery", "sleep")), env).ok
    assert plugin.health_check(_cfg(), env).ok
    assert seen == [
        "/v2/activity/workout",
        "/v2/cycle",
        "/v2/recovery",
        "/v2/activity/sleep",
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


def test_whoop_refresh_on_401_health_check_persists_and_retries(tmp_path):
    token_file = tmp_path / "plugins.env"
    token_file.write_text("OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=expired-token\n")
    calls = []

    def transport(method, url, headers, timeout, body=None):
        calls.append((method, url, headers, body))
        if method == "POST":
            assert headers.get("Content-Type") == "application/x-www-form-urlencoded"
            form = urllib.parse.parse_qs((body or b"").decode("utf-8"))
            assert form["grant_type"] == ["refresh_token"]
            assert form["refresh_token"] == ["refresh-secret"]
            assert form["client_id"] == ["client-id"]
            assert form["client_secret"] == ["client-secret"]
            assert form["scope"] == ["offline"]
            return 200, {"access_token": "fresh-access", "refresh_token": "fresh-refresh", "expires_in": 3600}
        if method == "GET":
            if headers.get("Authorization") == "Bearer fresh-access":
                return 200, {"user_id": 4242}
            return 401, b"expired"
        raise AssertionError(f"unexpected {method} {url}")

    env = {
        "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "expired-token",
        "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN": "refresh-secret",
        "OMNI_PLUGIN_WHOOP_CLIENT_ID": "client-id",
        "OMNI_PLUGIN_WHOOP_CLIENT_SECRET": "client-secret",
        "OMNI_PLUGIN_WHOOP_TOKEN_URL": "https://mock.whoop.local/oauth/oauth2/token",
        "OMNI_PLUGIN_WHOOP_TOKEN_FILE": str(token_file),
    }
    res = WhoopPlugin(transport=transport).health_check(_cfg(), env)
    assert res.ok and res.status == "ok" and res.account_hint == "user:4242"

    text = token_file.read_text()
    assert "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=fresh-access" in text
    assert "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN=fresh-refresh" in text
    post_urls = [u for m, u, _h, _b in calls if m == "POST"]
    assert post_urls == ["https://mock.whoop.local/oauth/oauth2/token"]


def test_whoop_refresh_on_401_pull_persists_and_retries(tmp_path):
    token_file = tmp_path / "whoop.env"
    token_file.write_text("OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=old\nSOMETHING_ELSE=keep-me\n")

    def transport(method, url, headers, timeout, body=None):
        if method == "POST":
            return 200, {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600}
        if "/v2/activity/workout" in url:
            if headers.get("Authorization") == "Bearer new-access":
                return 200, {
                    "records": [
                        {
                            "id": "w1",
                            "sport_name": "running",
                            "start": "2026-04-01T14:00:00Z",
                            "end": "2026-04-01T14:30:00Z",
                            "score": {
                                "strain": 9.5,
                                "average_heart_rate": 150,
                                "max_heart_rate": 170,
                                "kilojoule": 800.0,
                            },
                        }
                    ],
                    "next_token": None,
                }
            return 401, b"expired"
        raise AssertionError(f"unexpected URL: {url}")

    env = {
        "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "old",
        "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN": "refresh-secret",
        "OMNI_PLUGIN_WHOOP_CLIENT_ID": "client-id",
        "OMNI_PLUGIN_WHOOP_CLIENT_SECRET": "client-secret",
        "OMNI_PLUGIN_WHOOP_API_BASE": "https://mock.whoop.local/developer",
        "OMNI_PLUGIN_WHOOP_TOKEN_URL": "https://mock.whoop.local/oauth/oauth2/token",
        "OMNI_PLUGIN_WHOOP_TOKEN_FILE": str(token_file),
    }
    res = WhoopPlugin(transport=transport).pull(_cfg(streams=("workouts",)), env)
    assert res.ok and res.counts["workouts"] == 1
    assert res.records[0].normalized["sport"] == "running"

    text = token_file.read_text()
    assert "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=new-access" in text
    assert "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN=new-refresh" in text
    assert "SOMETHING_ELSE=keep-me" in text
    assert token_file.stat().st_mode & 0o777 == 0o600


def test_whoop_refresh_skipped_when_no_token_file(tmp_path):
    """Never rotate WHOOP tokens when there is no env file to persist the new pair into."""
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    calls = []

    def transport(method, url, headers, timeout, body=None):
        calls.append(method)
        return 401, b"expired"

    env = {
        "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "old",
        "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN": "refresh-secret",
        "OMNI_PLUGIN_WHOOP_CLIENT_ID": "client-id",
        "OMNI_PLUGIN_WHOOP_CLIENT_SECRET": "client-secret",
        "OMNI_ENV_DIR": str(env_dir),
    }
    res = WhoopPlugin(transport=transport).health_check(_cfg(), env)
    assert not res.ok and res.status == "auth_expired"
    assert calls == ["GET"]


def test_whoop_refresh_concurrent_single_flight(tmp_path):
    """Concurrent health/pull calls on an expired token perform exactly one POST refresh."""
    import threading

    token_file = tmp_path / "whoop.env"
    token_file.write_text(
        "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=expired-access\n"
        "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN=refresh-1\n"
    )
    post_lock = threading.Lock()
    post_count = 0
    barrier = threading.Barrier(4)

    def transport(method, url, headers, timeout, body=None):
        nonlocal post_count
        if method == "POST":
            with post_lock:
                post_count += 1
                # Simulate slow token endpoint so any unserialized caller would race.
                import time
                time.sleep(0.05)
                assert post_count == 1, f"concurrent refresh burned rotated token (post_count={post_count})"
            return 200, {
                "access_token": "rotated-access-2",
                "refresh_token": "rotated-refresh-2",
                "expires_in": 3600,
            }
        if method == "GET":
            if headers.get("Authorization") == "Bearer rotated-access-2":
                return 200, {"user_id": 777}
            return 401, b"expired"
        raise AssertionError(f"unexpected {method} {url}")

    env = {
        "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "expired-access",
        "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN": "refresh-1",
        "OMNI_PLUGIN_WHOOP_CLIENT_ID": "cid",
        "OMNI_PLUGIN_WHOOP_CLIENT_SECRET": "csecret",
        "OMNI_PLUGIN_WHOOP_TOKEN_URL": "https://mock.whoop.local/oauth/oauth2/token",
        "OMNI_PLUGIN_WHOOP_TOKEN_FILE": str(token_file),
    }

    results = []
    errors = []

    def worker():
        try:
            barrier.wait(timeout=5)
            results.append(WhoopPlugin(transport=transport).health_check(_cfg(), env))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    assert len(results) == 4
    assert all(r.ok and r.status == "ok" and r.account_hint == "user:777" for r in results)
    assert post_count == 1

    # A subsequent call with the still-stale in-memory env dict reuses the persisted token on disk.
    res_seq = WhoopPlugin(transport=transport).health_check(_cfg(), env)
    assert res_seq.ok and res_seq.status == "ok"
    assert post_count == 1


def test_whoop_refresh_failure_classifications_and_secret_safety(tmp_path):
    token_file = tmp_path / "whoop.env"
    token_file.write_text("OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=expired-secret\n")
    secret_refresh = "super-secret-refresh-token"
    secret_client = "super-secret-client-secret"

    base_env = {
        "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "expired-secret",
        "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN": secret_refresh,
        "OMNI_PLUGIN_WHOOP_CLIENT_ID": "client-id",
        "OMNI_PLUGIN_WHOOP_CLIENT_SECRET": secret_client,
        "OMNI_PLUGIN_WHOOP_TOKEN_URL": "https://mock.whoop.local/oauth/oauth2/token",
        "OMNI_PLUGIN_WHOOP_TOKEN_FILE": str(token_file),
    }

    # 1. WHOOP rejects refresh token (400 invalid_grant) -> auth_expired, no secrets leaked
    def rejected_transport(method, url, headers, timeout, body=None):
        if method == "POST":
            return 400, {"error": "invalid_grant", "echo": secret_refresh}
        return 401, b"expired"

    r_auth = WhoopPlugin(transport=rejected_transport).health_check(_cfg(), base_env)
    assert not r_auth.ok and r_auth.status == "auth_expired"
    dumped = json.dumps(r_auth.to_dict())
    assert secret_refresh not in dumped and secret_client not in dumped and "expired-secret" not in dumped

    p_auth = WhoopPlugin(transport=rejected_transport).pull(_cfg(streams=("workouts",)), base_env)
    assert not p_auth.ok and p_auth.errors
    err_text = " ".join(p_auth.errors)
    assert secret_refresh not in err_text and secret_client not in err_text and "expired-secret" not in err_text

    # 2. Token endpoint unreachable -> unreachable
    def net_err_transport(method, url, headers, timeout, body=None):
        if method == "POST":
            raise urllib.error.URLError("dns failure")
        return 401, b"expired"

    r_unreach = WhoopPlugin(transport=net_err_transport).health_check(_cfg(), base_env)
    assert not r_unreach.ok and r_unreach.status == "unreachable"

    # 3. Token endpoint rate-limited -> rate_limited
    def rate_limit_transport(method, url, headers, timeout, body=None):
        if method == "POST":
            return 429, b"slow down"
        return 401, b"expired"

    r_429 = WhoopPlugin(transport=rate_limit_transport).health_check(_cfg(), base_env)
    assert not r_429.ok and r_429.status == "rate_limited"


def test_whoop_missing_access_token_with_refresh_token_refreshes_and_discovers_env_dir(tmp_path):
    """When ACCESS_TOKEN is missing but REFRESH_TOKEN + $OMNI_ENV_DIR/*.env exist, refresh & persist."""
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    whoop_env = env_dir / "whoop.env"
    whoop_env.write_text("OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=stale\n")

    def transport(method, url, headers, timeout, body=None):
        if method == "POST":
            return 200, {"access_token": "bootstrapped-access", "refresh_token": "bootstrapped-refresh"}
        if headers.get("Authorization") == "Bearer bootstrapped-access":
            return 200, {"user_id": 99}
        return 401, b"unauthorized"

    env = {
        "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN": "refresh-init",
        "OMNI_PLUGIN_WHOOP_CLIENT_ID": "cid",
        "OMNI_PLUGIN_WHOOP_CLIENT_SECRET": "csecret",
        "OMNI_PLUGIN_WHOOP_TOKEN_URL": "https://mock.whoop.local/oauth/oauth2/token",
        "OMNI_ENV_DIR": str(env_dir),
    }
    res = WhoopPlugin(transport=transport).health_check(_cfg(), env)
    assert res.ok and res.status == "ok" and res.account_hint == "user:99"
    text = whoop_env.read_text()
    assert "OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=bootstrapped-access" in text
    assert "OMNI_PLUGIN_WHOOP_REFRESH_TOKEN=bootstrapped-refresh" in text
    assert whoop_env.stat().st_mode & 0o777 == 0o600


def test_whoop_pending_score_refetched_and_updated_in_place_without_duplicates(tmp_path):
    """Poll 1 PENDING_SCORE -> Poll 2 SCORED updates the stored record in-place via content_hash."""
    from omnikit.plugins.storage import JsonlDumpSink

    seen_starts = []
    poll = 1

    def transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        seen_starts.append((poll, parsed.path, qs.get("start", [None])[0]))

        if parsed.path.endswith("/v2/activity/workout"):
            if poll == 1:
                return 200, {
                    "records": [
                        {
                            "id": "w-pending",
                            "sport_name": "weightlifting",
                            "score_state": "PENDING_SCORE",
                            "start": "2026-04-01T03:13:00Z",
                            "end": "2026-04-01T04:05:00Z",
                            "score": None,
                        }
                    ],
                    "next_token": None,
                }
            return 200, {
                "records": [
                    {
                        "id": "w-pending",
                        "sport_name": "weightlifting",
                        "score_state": "SCORED",
                        "start": "2026-04-01T03:13:00Z",
                        "end": "2026-04-01T04:05:00Z",
                        "score": {
                            "strain": 14.2,
                            "average_heart_rate": 155,
                            "max_heart_rate": 178,
                            "kilojoule": 1400.0,
                            "zone_durations": {"zone_three_milli": 1200000},
                        },
                    }
                ],
                "next_token": None,
            }

        if parsed.path.endswith("/v2/cycle"):
            return 200, {
                "records": [
                    {
                        "id": 9001,
                        "start": "2026-04-01T05:19:00Z",
                        "end": "2026-04-02T05:19:00Z",
                        "score": {"strain": 14.2, "average_heart_rate": 70, "max_heart_rate": 178},
                    }
                ],
                "next_token": None,
            }
        raise AssertionError(f"unexpected {parsed.path}")

    plugin = WhoopPlugin(transport=transport)
    env = {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"}
    sink = JsonlDumpSink(tmp_path / "records.jsonl")

    res1 = plugin.pull(_cfg(streams=("workouts", "cycles")), env)
    assert res1.ok and len(res1.records) == 2
    assert res1.next_cursor["last_sync_at"] == "2026-04-01T05:19:00Z"
    assert res1.next_cursor["stream_cursors"] == {
        "workouts": "2026-04-01T03:13:00Z",
        "cycles": "2026-04-01T05:19:00Z",
    }
    assert res1.next_cursor["pending_since"] == "2026-04-01T03:13:00Z"

    w_res1 = sink.write(res1.records)
    assert w_res1.inserted == 2 and w_res1.updated == 0
    stored1 = {r.external_id: r for r in sink.read_records()}
    assert stored1["workout:w-pending"].normalized["strain"] is None
    assert stored1["workout:w-pending"].normalized["score_state"] == "PENDING_SCORE"

    # Poll 2: workout is now SCORED
    poll = 2
    res2 = plugin.pull(_cfg(streams=("workouts", "cycles")), env, cursor=res1.next_cursor)
    assert res2.ok and len(res2.records) == 2
    assert "pending_since" not in res2.next_cursor

    # Verify workouts start was <= 2026-04-01T03:13:00Z (overlap window covers it)
    workout_start_p2 = next(s for p, path, s in seen_starts if p == 2 and path.endswith("/workout"))
    assert workout_start_p2 == "2026-03-31T03:13:00Z"

    w_res2 = sink.write(res2.records)
    assert w_res2.inserted == 0
    assert w_res2.updated == 1
    assert w_res2.skipped == 1

    stored2 = {r.external_id: r for r in sink.read_records()}
    assert len(stored2) == 2
    w_updated = stored2["workout:w-pending"]
    assert w_updated.normalized["score_state"] == "SCORED"
    assert w_updated.normalized["strain"] == 14.2
    assert w_updated.normalized["avg_hr_bpm"] == 155.0
    assert w_updated.normalized["elevated_minutes"] == 20.0


def test_whoop_late_workout_before_cursor_fetched_within_overlap():
    """A late workout starting before last_sync_at is still fetched when inside the 24h overlap."""
    seen_starts = []

    def transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        start_param = qs.get("start", [None])[0]
        seen_starts.append(start_param)
        # Only return the late workout if start <= 2026-04-02T03:13:00Z
        if start_param <= "2026-04-02T03:13:00Z":
            return 200, {
                "records": [
                    {
                        "id": "w-late",
                        "sport_name": "running",
                        "score_state": "SCORED",
                        "start": "2026-04-02T03:13:00Z",
                        "end": "2026-04-02T03:45:00Z",
                        "score": {"strain": 10.5, "average_heart_rate": 148, "max_heart_rate": 170},
                    }
                ],
                "next_token": None,
            }
        return 200, {"records": [], "next_token": None}

    prior_cursor = {"last_sync_at": "2026-04-02T05:19:00Z"}
    res = WhoopPlugin(transport=transport).pull(
        _cfg(streams=("workouts",)),
        {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"},
        cursor=prior_cursor,
    )
    assert res.ok and res.counts["workouts"] == 1
    assert res.records[0].external_id == "workout:w-late"
    # Overlap of 24h shifts start back from 2026-04-02T05:19:00Z to 2026-04-01T05:19:00Z
    assert seen_starts == ["2026-04-01T05:19:00Z"]
    # Cursor must never move backward when only older records are returned in the overlap window
    assert res.next_cursor["last_sync_at"] == "2026-04-02T05:19:00Z"


def _sleep_payload(
    *,
    sleep_id: str,
    start: str,
    end: str,
    cycle_id: int = 5001,
    nap: bool = False,
) -> dict:
    return {
        "id": sleep_id,
        "cycle_id": cycle_id,
        "user_id": 9012,
        "score_state": "SCORED",
        "nap": nap,
        "start": start,
        "end": end,
        "score": {
            "stage_summary": {
                "total_in_bed_time_milli": 28_800_000,
                "total_awake_time_milli": 1_800_000,
                "total_light_sleep_time_milli": 14_400_000,
                "total_slow_wave_sleep_time_milli": 7_200_000,
                "total_rem_sleep_time_milli": 5_400_000,
                "sleep_cycle_count": 4,
                "disturbance_count": 8,
            },
            "respiratory_rate": 15.5,
            "sleep_performance_percentage": 92,
            "sleep_consistency_percentage": 88,
            "sleep_efficiency_percentage": 91.25,
        },
    }


def test_whoop_sleep_ingestion_normalizes_stages_and_metrics():
    def transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        if parsed.path.endswith("/v2/activity/sleep"):
            return 200, {
                "records": [
                    _sleep_payload(
                        sleep_id="123e4567-e89b-12d3-a456-426614174000",
                        start="2026-04-01T02:00:00Z",
                        end="2026-04-01T10:00:00Z",
                    )
                ],
                "next_token": None,
            }
        raise AssertionError(f"unexpected URL: {url}")

    res = WhoopPlugin(transport=transport).pull(
        _cfg(streams=("sleep",)),
        {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"},
        since=datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc),
    )
    assert res.ok and res.counts == {"sleep": 1}
    rec = res.records[0]
    assert rec.stream == "sleep"
    assert rec.record_type == "sleep"
    assert rec.external_id == "sleep:123e4567-e89b-12d3-a456-426614174000"
    assert rec.observed_at == datetime(2026, 4, 1, 2, 0, tzinfo=timezone.utc)
    assert rec.ended_at == datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc)
    n = rec.normalized
    assert n["duration_min"] == 480.0
    assert n["in_bed_min"] == 480.0
    assert n["awake_min"] == 30.0
    assert n["light_sleep_min"] == 240.0
    assert n["slow_wave_sleep_min"] == 120.0
    assert n["rem_sleep_min"] == 90.0
    assert n["asleep_min"] == 450.0
    assert n["sleep_cycle_count"] == 4
    assert n["disturbance_count"] == 8
    assert n["respiratory_rate"] == 15.5
    assert n["sleep_performance_pct"] == 92.0
    assert n["sleep_efficiency_pct"] == 91.25
    assert n["sleep_consistency_pct"] == 88.0
    assert n["nap"] is False
    assert n["cycle_id"] == 5001
    assert n["score_state"] == "SCORED"


def test_whoop_cycles_keep_canonical_daily_hr_record_type():
    """Stream name is the WHOOP collection; record_type stays the shared daily_hr type."""

    def transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        if parsed.path.endswith("/v2/cycle"):
            return 200, {
                "records": [
                    {
                        "id": 5001,
                        "start": "2026-04-01T05:00:00Z",
                        "end": "2026-04-02T05:00:00Z",
                        "score": {
                            "strain": 12.0,
                            "average_heart_rate": 70,
                            "max_heart_rate": 160,
                            "kilojoule": 8000.0,
                        },
                    }
                ],
                "next_token": None,
            }
        raise AssertionError(f"unexpected URL: {url}")

    res = WhoopPlugin(transport=transport).pull(
        _cfg(streams=("cycles",)),
        {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"},
    )
    assert res.ok and len(res.records) == 1
    rec = res.records[0]
    assert rec.stream == "cycles"
    assert rec.record_type == "daily_hr"
    assert rec.external_id == "cycle:5001"


def test_whoop_cursor_pagination_follows_next_token_across_pages():
    calls = []

    def transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        calls.append(qs)
        token = qs.get("nextToken", [None])[0]
        assert parsed.path.endswith("/v2/activity/sleep")
        if token is None:
            return 200, {
                "records": [
                    _sleep_payload(
                        sleep_id="sleep-page-1",
                        start="2026-04-02T02:00:00Z",
                        end="2026-04-02T09:00:00Z",
                    )
                ],
                "next_token": "cursor-2",
            }
        if token == "cursor-2":
            return 200, {
                "records": [
                    _sleep_payload(
                        sleep_id="sleep-page-2",
                        start="2026-04-01T02:00:00Z",
                        end="2026-04-01T09:30:00Z",
                    )
                ],
                "nextToken": "cursor-3",
            }
        assert token == "cursor-3"
        return 200, {
            "records": [
                _sleep_payload(
                    sleep_id="sleep-page-3",
                    start="2026-03-31T03:00:00Z",
                    end="2026-03-31T10:00:00Z",
                    nap=True,
                )
            ],
            "next_token": None,
        }

    res = WhoopPlugin(transport=transport).pull(
        _cfg(streams=("sleep",), options={"page_limit": 1}),
        {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"},
        since=datetime(2026, 3, 31, 0, 0, tzinfo=timezone.utc),
    )
    assert res.ok and res.counts == {"sleep": 3}
    assert [r.external_id for r in res.records] == [
        "sleep:sleep-page-1",
        "sleep:sleep-page-2",
        "sleep:sleep-page-3",
    ]
    assert res.records[2].normalized["nap"] is True
    assert len(calls) == 3
    assert "nextToken" not in calls[0]
    assert calls[1]["nextToken"] == ["cursor-2"]
    assert calls[2]["nextToken"] == ["cursor-3"]
    assert all(c["limit"] == ["1"] for c in calls)
    assert all(c["start"] == ["2026-03-31T00:00:00Z"] for c in calls)


def test_whoop_offset_pagination_follows_next_offset_across_pages():
    calls = []

    def transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        calls.append(qs)
        offset = int(qs.get("offset", ["0"])[0])
        assert parsed.path.endswith("/v2/cycle")
        pages = {
            0: (
                [
                    {
                        "id": 1,
                        "start": "2026-04-03T05:00:00Z",
                        "end": "2026-04-04T05:00:00Z",
                        "score": {"average_heart_rate": 70, "max_heart_rate": 150},
                    }
                ],
                1,
            ),
            1: (
                [
                    {
                        "id": 2,
                        "start": "2026-04-02T05:00:00Z",
                        "end": "2026-04-03T05:00:00Z",
                        "score": {"average_heart_rate": 71, "max_heart_rate": 151},
                    }
                ],
                2,
            ),
            2: (
                [
                    {
                        "id": 3,
                        "start": "2026-04-01T05:00:00Z",
                        "end": "2026-04-02T05:00:00Z",
                        "score": {"average_heart_rate": 72, "max_heart_rate": 152},
                    }
                ],
                None,
            ),
        }
        records, next_offset = pages[offset]
        payload = {"records": records, "offset": offset}
        if next_offset is not None:
            payload["next_offset"] = next_offset
        return 200, payload

    res = WhoopPlugin(transport=transport).pull(
        _cfg(streams=("cycles",), options={"page_limit": 1}),
        {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"},
        since=datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc),
    )
    assert res.ok and res.counts == {"cycles": 3}
    assert [r.external_id for r in res.records] == ["cycle:1", "cycle:2", "cycle:3"]
    assert all(r.record_type == "daily_hr" for r in res.records)
    assert len(calls) == 3
    assert "offset" not in calls[0]
    assert calls[1]["offset"] == ["1"]
    assert calls[2]["offset"] == ["2"]


def test_whoop_page_limit_is_clamped_to_api_max():
    seen_limits = []

    def transport(method, url, headers, timeout):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        seen_limits.append(qs.get("limit", [None])[0])
        return 200, {"records": [], "next_token": None}

    res = WhoopPlugin(transport=transport).pull(
        _cfg(streams=("workouts",), options={"page_limit": 100}),
        {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "tok"},
    )
    assert res.ok
    assert seen_limits == ["25"]
