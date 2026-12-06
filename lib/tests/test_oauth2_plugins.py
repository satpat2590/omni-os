"""Offline unit tests for shared OAuth2 auth, refresh-on-401, and atomic .env persistence (OMNI-139)."""
from __future__ import annotations

import json
import os
import stat
import threading
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import pytest

from omnikit.plugins import (
    OAUTH2_PROVIDERS,
    OAuth2AuthError,
    OAuth2ConfigError,
    PluginConfig,
    build_authorize_url,
    exchange_authorization_code,
    persist_env_tokens,
    refresh_oauth2_token,
    run_interactive_oauth2_flow,
)
from omnikit.plugins.oauth2 import read_env_tokens
from omnikit.plugins.providers.google_drive import GoogleDrivePlugin


def test_exchange_authorization_code_persists_mode_600_and_preserves_other_lines(tmp_path):
    env_file = tmp_path / "plugins.env"
    env_file.write_text("# header\nUNRELATED_KEY=keep_me\n")
    os.chmod(env_file, 0o600)

    provider = OAUTH2_PROVIDERS["whoop"]
    session = build_authorize_url(provider, "cid-whoop")
    assert "state=" in session.url
    assert "scope=" in session.url

    captured = {}

    def transport(method, url, headers, timeout, body=None):
        captured["method"] = method
        captured["url"] = url
        captured["form"] = urllib.parse.parse_qs(body.decode("utf-8"))
        return 200, {}, json.dumps({
            "access_token": "acc-new-1",
            "refresh_token": "ref-new-1",
            "expires_in": 3600,
            "scope": "offline read:profile",
        }).encode("utf-8")

    # Reject state mismatch
    with pytest.raises(OAuth2AuthError, match="state mismatch"):
        exchange_authorization_code(
            provider,
            session,
            f"{session.redirect_uri}?code=abc&state=wrong-state",
            {"OMNI_PLUGIN_WHOOP_CLIENT_ID": "cid-whoop", "OMNI_PLUGIN_WHOOP_CLIENT_SECRET": "csec-whoop"},
            token_file=env_file,
            transport=transport,
        )

    summary = exchange_authorization_code(
        provider,
        session,
        f"{session.redirect_uri}?code=auth-code-123&state={session.state}",
        {"OMNI_PLUGIN_WHOOP_CLIENT_ID": "cid-whoop", "OMNI_PLUGIN_WHOOP_CLIENT_SECRET": "csec-whoop"},
        token_file=env_file,
        transport=transport,
    )
    assert summary["plugin_id"] == "whoop"
    assert summary["has_refresh_token"] is True
    assert "acc-new-1" not in json.dumps(summary)
    assert "csec-whoop" not in json.dumps(summary)

    mode = stat.S_IMODE(env_file.stat().st_mode)
    assert mode == 0o600
    text = env_file.read_text()
    assert "UNRELATED_KEY=keep_me" in text
    stored = read_env_tokens(env_file, provider.env_prefix)
    assert stored["OMNI_PLUGIN_WHOOP_ACCESS_TOKEN"] == "acc-new-1"
    assert stored["OMNI_PLUGIN_WHOOP_REFRESH_TOKEN"] == "ref-new-1"


def test_spotify_pkce_manual_fallback_without_client_secret(tmp_path):
    env_file = tmp_path / "spotify.env"

    def transport(method, url, headers, timeout, body=None):
        form = urllib.parse.parse_qs(body.decode("utf-8"))
        assert "code_verifier" in form
        assert "client_secret" not in form
        assert form["code"] == ["manual-code-xyz"]
        return 200, {}, json.dumps({
            "access_token": "sp-acc-1",
            "refresh_token": "sp-ref-1",
            "expires_in": 3600,
        }).encode("utf-8")

    summary = run_interactive_oauth2_flow(
        "spotify",
        {"OMNI_PLUGIN_SPOTIFY_CLIENT_ID": "sp-cid"},
        token_file=env_file,
        no_browser=True,
        manual=True,
        browser_open=lambda _u: None,
        input_fn=lambda _prompt: "manual-code-xyz",
        transport=transport,
    )
    assert summary["plugin_id"] == "spotify"
    assert summary["has_refresh_token"] is True
    assert read_env_tokens(env_file, "OMNI_PLUGIN_SPOTIFY_")["OMNI_PLUGIN_SPOTIFY_ACCESS_TOKEN"] == "sp-acc-1"


def test_concurrent_refresh_is_serialized_and_deduplicates_network_calls(tmp_path):
    env_file = tmp_path / "plugins.env"
    persist_env_tokens(
        env_file,
        {
            "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_ID": "gd-cid",
            "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_SECRET": "gd-csec",
            "OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "stale-tok",
            "OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN": "ref-1",
        },
    )

    calls = {"n": 0}
    lock = threading.Lock()

    def transport(method, url, headers, timeout, body=None):
        with lock:
            calls["n"] += 1
        return 200, {}, json.dumps({
            "access_token": "fresh-tok-2",
            "refresh_token": "ref-2",
            "expires_in": 3600,
        }).encode("utf-8")

    env = {
        "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_ID": "gd-cid",
        "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_SECRET": "gd-csec",
        "OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "stale-tok",
        "OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN": "ref-1",
        "OMNI_PLUGIN_GOOGLE_DRIVE_TOKEN_FILE": str(env_file),
    }
    provider = OAUTH2_PROVIDERS["google_drive"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(
                lambda _: refresh_oauth2_token(
                    provider, env, stale_access_token="stale-tok", transport=transport
                ),
                range(6),
            )
        )

    assert results == ["fresh-tok-2"] * 6
    assert calls["n"] == 1
    assert read_env_tokens(env_file, "OMNI_PLUGIN_GOOGLE_DRIVE_")["OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN"] == "ref-2"


def test_google_drive_health_and_pull_refresh_on_401_and_error_diagnostics(tmp_path):
    env_file = tmp_path / "plugins.env"
    persist_env_tokens(
        env_file,
        {
            "OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "expired-tok",
            "OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN": "ref-gd-1",
        },
    )
    cfg = PluginConfig(plugin_id="google_drive", streams=("files",))
    env = {
        "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_ID": "gd-cid",
        "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_SECRET": "gd-csec",
        "OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "expired-tok",
        "OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN": "ref-gd-1",
        "OMNI_PLUGIN_GOOGLE_DRIVE_TOKEN_FILE": str(env_file),
    }

    def transport_ok(method, url, headers, timeout, body=None):
        if method == "POST" and "oauth2.googleapis.com/token" in url:
            return 200, {}, json.dumps({"access_token": "new-gd-tok", "expires_in": 3600}).encode("utf-8")
        if headers.get("Authorization") == "Bearer expired-tok":
            return 401, {}, b'{"error": {"code": 401}}'
        if "/about" in url:
            return 200, {}, json.dumps({"user": {"permissionId": "perm-42"}}).encode("utf-8")
        if "/files" in url:
            return 200, {}, json.dumps({
                "files": [
                    {
                        "id": "file-1",
                        "name": "Workout Notes.md",
                        "mimeType": "text/markdown",
                        "modifiedTime": "2026-07-29T12:00:00Z",
                    }
                ]
            }).encode("utf-8")
        raise AssertionError(f"unexpected request {method} {url}")

    plugin = GoogleDrivePlugin(transport=transport_ok, token_file=str(env_file))
    health = plugin.health_check(cfg, env)
    assert health.ok is True
    assert health.status == "ok"
    assert health.account_hint == "perm:perm-42"

    # Reset file token to expired to test pull() 401 refresh as well
    persist_env_tokens(env_file, {"OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "expired-tok"})
    sync = plugin.pull(cfg, env)
    assert sync.ok is True
    assert len(sync.records) == 1
    assert sync.records[0].external_id == "file:file-1"

    # Diagnostics: missing token -> auth_missing
    assert plugin.health_check(cfg, {}).status == "auth_missing"

    # Diagnostics: rejected refresh token -> auth_expired
    def transport_bad_refresh(method, url, headers, timeout, body=None):
        if method == "POST":
            return 400, {}, b'{"error": "invalid_grant"}'
        return 401, {}, b""

    bad_plugin = GoogleDrivePlugin(transport=transport_bad_refresh, token_file=str(env_file))
    assert bad_plugin.health_check(cfg, env).status == "auth_expired"

    # Diagnostics: unreachable token endpoint -> unreachable
    def transport_net_err(method, url, headers, timeout, body=None):
        raise urllib.error.URLError("dns failure")

    net_plugin = GoogleDrivePlugin(transport=transport_net_err, token_file=str(env_file))
    assert net_plugin.health_check(cfg, env).status == "unreachable"


def test_symlink_rejected_for_token_store(tmp_path):
    target = tmp_path / "real.env"
    target.write_text("OMNI_PLUGIN_WHOOP_ACCESS_TOKEN=abc\n")
    link = tmp_path / "link.env"
    link.symlink_to(target)
    with pytest.raises(OAuth2ConfigError, match="symlink"):
        persist_env_tokens(link, {"OMNI_PLUGIN_WHOOP_ACCESS_TOKEN": "xyz"})
    with pytest.raises(OAuth2ConfigError, match="symlink"):
        read_env_tokens(link, "OMNI_PLUGIN_WHOOP_")


def test_cli_plugin_auth_parsers_accept_auth_subcommand():
    import argparse
    from core.omni_core import plugins as core_plugins

    parser = argparse.ArgumentParser()
    core_plugins.add_arguments(parser)
    opts = parser.parse_args(["auth", "whoop", "--manual", "--no-browser", "--json"])
    assert opts.plugin_cmd == "auth"
    assert opts.plugin_id == "whoop"
    assert opts.manual is True
    assert opts.no_browser is True
    assert opts.as_json is True
