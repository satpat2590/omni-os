"""Offline unit tests for GoogleDrivePlugin (health_check, pagination, options, cursors, hashing)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest

from omnikit.plugins import Plugin, PluginConfig
from omnikit.plugins.providers.google_drive import GoogleDrivePlugin


def _cfg(**kwargs) -> PluginConfig:
    return PluginConfig(plugin_id="google_drive", enabled=True, **kwargs)


def test_google_drive_manifest_and_atma_compat():
    plugin = GoogleDrivePlugin()
    assert isinstance(plugin, Plugin)
    m = plugin.manifest()
    assert m.id == "google_drive"
    assert m.auth.kind == "oauth2"
    assert m.auth.env_vars == ("OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN",)
    assert set(m.auth.optional_env_vars) == {
        "OMNI_PLUGIN_GOOGLE_DRIVE_REFRESH_TOKEN",
        "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_ID",
        "OMNI_PLUGIN_GOOGLE_DRIVE_CLIENT_SECRET",
        "OMNI_PLUGIN_GOOGLE_DRIVE_API_BASE",
        "OMNI_PLUGIN_GOOGLE_DRIVE_TOKEN_URL",
        "OMNI_PLUGIN_GOOGLE_DRIVE_TOKEN_FILE",
    }
    assert m.stream_names() == ("files", "changes")
    assert {s.name: s.record_type for s in m.streams} == {
        "files": "document_activity",
        "changes": "file_change",
    }
    assert m.atma_compat.compatible is True
    assert m.atma_compat.dokim_sources == ("google_drive",)
    assert m.atma_compat.signal_types == ("document_activity",)
    assert m.atma_compat.suggested_subtrees == (
        "mental/reading-and-research",
        "mental/writing-and-communication",
    )


def test_google_drive_health_check_classifications_and_pii_safety():
    secret = "gdrive-super-secret-token-777"
    env = {"OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": secret}

    # auth_missing
    missing = GoogleDrivePlugin(transport=lambda *a: (200, {})).health_check(_cfg(), {})
    assert not missing.ok and missing.status == "auth_missing"

    # ok — verify opaque permissionId only, never email/displayName or token
    def ok_transport(method, url, headers, timeout):
        assert method == "GET"
        parsed = urllib.parse.urlparse(url)
        assert parsed.path.endswith("/about")
        qs = urllib.parse.parse_qs(parsed.query)
        assert qs["fields"] == ["user(permissionId),storageQuota(usage,limit)"]
        assert headers["Authorization"] == f"Bearer {secret}"
        return 200, {
            "user": {
                "permissionId": "12345678901234567890",
                "emailAddress": "private@example.com",
                "displayName": "Private Person",
            },
            "storageQuota": {"usage": "1048576", "limit": "16106127360"},
        }

    res_ok = GoogleDrivePlugin(transport=ok_transport).health_check(_cfg(), env)
    assert res_ok.ok and res_ok.status == "ok"
    assert res_ok.account_hint == "perm:12345678901234567890"
    serialized = json.dumps(res_ok.to_dict())
    assert secret not in serialized
    assert "private@example.com" not in serialized
    assert "Private Person" not in serialized

    # auth_expired (401 and non-rate-limit 403)
    for code in (401, 403):
        r = GoogleDrivePlugin(transport=lambda *a, c=code: (c, b"unauthorized")).health_check(
            _cfg(), env
        )
        assert not r.ok and r.status == "auth_expired"
        assert secret not in r.detail

    # rate_limited (429 and Google 403 rateLimitExceeded)
    r429 = GoogleDrivePlugin(transport=lambda *a: (429, b"too many requests")).health_check(
        _cfg(), env
    )
    assert not r429.ok and r429.status == "rate_limited"

    r403_rl = GoogleDrivePlugin(
        transport=lambda *a: (
            403,
            {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}},
        )
    ).health_check(_cfg(), env)
    assert not r403_rl.ok and r403_rl.status == "rate_limited"

    # unreachable (URLError & TimeoutError)
    def unreach(*a):
        raise urllib.error.URLError("connection refused")

    r_unreach = GoogleDrivePlugin(transport=unreach).health_check(_cfg(), env)
    assert not r_unreach.ok and r_unreach.status == "unreachable"

    def timed_out(*a):
        raise TimeoutError("timed out")

    r_to = GoogleDrivePlugin(transport=timed_out).health_check(_cfg(), env)
    assert not r_to.ok and r_to.status == "unreachable"

    # server error (500) & bad JSON
    r500 = GoogleDrivePlugin(transport=lambda *a: (500, b"boom")).health_check(_cfg(), env)
    assert not r500.ok and r500.status == "error"
    r_bad = GoogleDrivePlugin(transport=lambda *a: (200, b"not-json")).health_check(_cfg(), env)
    assert not r_bad.ok and r_bad.status == "error"


def test_google_drive_pull_files_pagination_options_and_normalization():
    calls = []

    def fake_transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        calls.append((parsed.path, qs))
        assert parsed.path.endswith("/files")
        page_token = qs.get("pageToken", [None])[0]
        if page_token is None:
            return 200, {
                "nextPageToken": "tok-page-2",
                "files": [
                    {
                        "id": "file-1",
                        "name": "Research Notes",
                        "mimeType": "application/vnd.google-apps.document",
                        "modifiedTime": "2026-04-02T14:30:00.000Z",
                        "createdTime": "2026-04-01T09:00:00.000Z",
                        "size": "4096",
                        "parents": ["folder-abc"],
                        "trashed": False,
                        "webViewLink": "https://docs.google.com/document/d/file-1/edit",
                    }
                ],
            }
        assert page_token == "tok-page-2"
        return 200, {
            "files": [
                {
                    "id": "file-2",
                    "name": "Paper.pdf",
                    "mimeType": "application/pdf",
                    "modifiedTime": "2026-04-03T10:00:00-04:00",
                    "createdTime": "2026-04-03T08:00:00-04:00",
                    "size": "204800",
                    "parents": ["folder-abc"],
                    "trashed": True,
                    "webViewLink": "https://drive.google.com/file/d/file-2/view",
                }
            ],
        }

    plugin = GoogleDrivePlugin(transport=fake_transport)
    env = {
        "OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "tok-123",
        "OMNI_PLUGIN_GOOGLE_DRIVE_API_BASE": "https://mock.drive.local/drive/v3",
    }
    cfg = _cfg(
        streams=("files",),
        options={
            "folder_id": "folder-abc",
            "mime_types": [
                "application/vnd.google-apps.document",
                "application/pdf",
            ],
            "page_size": 50,
            "include_shared_drives": True,
        },
    )
    res = plugin.pull(cfg, env, since=datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc))

    assert res.ok is True
    assert res.counts == {"files": 2}
    assert len(res.records) == 2
    assert len(calls) == 2

    q_expr = calls[0][1]["q"][0]
    assert "modifiedTime > '2026-04-01T00:00:00Z'" in q_expr
    assert "'folder-abc' in parents" in q_expr
    assert "mimeType = 'application/vnd.google-apps.document'" in q_expr
    assert "mimeType = 'application/pdf'" in q_expr
    assert calls[0][1]["pageSize"] == ["50"]
    assert calls[0][1]["supportsAllDrives"] == ["true"]

    r1, r2 = res.records
    assert r1.plugin_id == "google_drive"
    assert r1.stream == "files"
    assert r1.record_type == "document_activity"
    assert r1.external_id == "file:file-1"
    assert r1.observed_at == datetime(2026, 4, 2, 14, 30, tzinfo=timezone.utc)
    assert r1.normalized == {
        "name": "Research Notes",
        "mime_type": "application/vnd.google-apps.document",
        "modified_time": "2026-04-02T14:30:00Z",
        "created_time": "2026-04-01T09:00:00Z",
        "size_bytes": 4096,
        "parents": ["folder-abc"],
        "trashed": False,
        "web_view_link": "https://docs.google.com/document/d/file-1/edit",
    }

    assert r2.external_id == "file:file-2"
    assert r2.observed_at == datetime(2026, 4, 3, 14, 0, tzinfo=timezone.utc)
    assert r2.normalized["size_bytes"] == 204800
    assert r2.normalized["trashed"] is True
    assert res.next_cursor["last_sync_at"] == "2026-04-03T14:00:00Z"


def test_google_drive_pull_changes_start_token_pagination_and_incremental():
    calls = []

    def fake_transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        calls.append((parsed.path, qs))

        if parsed.path.endswith("/changes/startPageToken"):
            return 200, {"startPageToken": "start-10"}

        if parsed.path.endswith("/changes"):
            tok = qs["pageToken"][0]
            if tok == "start-10":
                return 200, {
                    "nextPageToken": "page-11",
                    "changes": [
                        {
                            "changeType": "file",
                            "time": "2026-04-05T12:00:00Z",
                            "removed": False,
                            "fileId": "doc-9",
                            "file": {
                                "id": "doc-9",
                                "name": "Design Doc",
                                "mimeType": "application/vnd.google-apps.document",
                                "modifiedTime": "2026-04-05T11:59:00Z",
                                "size": "1200",
                                "parents": ["root"],
                                "trashed": False,
                                "webViewLink": "https://docs.google.com/document/d/doc-9/edit",
                            },
                        }
                    ],
                }
            if tok == "page-11":
                return 200, {
                    "newStartPageToken": "start-12",
                    "changes": [
                        {
                            "changeType": "file",
                            "time": "2026-04-05T13:00:00Z",
                            "removed": True,
                            "fileId": "doc-old",
                        }
                    ],
                }
            if tok == "start-12":
                return 200, {"newStartPageToken": "start-13", "changes": []}

        raise AssertionError(f"unexpected URL: {url}")

    plugin = GoogleDrivePlugin(transport=fake_transport)
    env = {"OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "tok-123"}

    # First pull obtains startPageToken and paginates to newStartPageToken
    r1 = plugin.pull(_cfg(streams=("changes",)), env)
    assert r1.ok is True
    assert r1.counts == {"changes": 2}
    assert r1.next_cursor["changes_page_token"] == "start-12"
    assert r1.next_cursor["last_sync_at"] == "2026-04-05T13:00:00Z"

    c1, c2 = r1.records
    assert c1.record_type == "file_change"
    assert c1.external_id == "change:doc-9:2026-04-05T12:00:00Z"
    assert c1.normalized["file_id"] == "doc-9"
    assert c1.normalized["removed"] is False
    assert c1.normalized["name"] == "Design Doc"

    assert c2.external_id == "change:doc-old:2026-04-05T13:00:00Z"
    assert c2.normalized["removed"] is True
    assert c2.normalized["name"] is None

    # Second pull reuses changes_page_token directly (does not call /startPageToken)
    calls.clear()
    r2 = plugin.pull(_cfg(streams=("changes",)), env, cursor=r1.next_cursor)
    assert r2.ok is True
    assert r2.records == []
    assert len(calls) == 1 and calls[0][0].endswith("/changes")
    assert calls[0][1]["pageToken"] == ["start-12"]
    assert r2.next_cursor["changes_page_token"] == "start-13"
    # Empty poll preserves prior last_sync_at verbatim
    assert r2.next_cursor["last_sync_at"] == "2026-04-05T13:00:00Z"


def test_google_drive_changes_start_page_option_passes_config_validation():
    calls = []

    def fake_transport(method, url, headers, timeout):
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        calls.append((parsed.path, qs))
        assert parsed.path.endswith("/changes")
        assert qs["pageToken"] == ["opt-42"]
        return 200, {"newStartPageToken": "opt-43", "changes": []}

    cfg = _cfg(streams=("changes",), options={"changes_start_page": "opt-42"})
    assert cfg.options["changes_start_page"] == "opt-42"
    res = GoogleDrivePlugin(transport=fake_transport).pull(
        cfg,
        {"OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "tok-123"},
    )
    assert res.ok is True
    assert len(calls) == 1
    assert res.next_cursor["changes_page_token"] == "opt-43"


def test_google_drive_empty_poll_preserves_cursor_and_incremental_since():
    seen_q = []

    def transport(method, url, headers, timeout):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        seen_q.append(qs.get("q", [""])[0])
        return 200, {"files": []}

    plugin = GoogleDrivePlugin(transport=transport)
    env = {"OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "tok"}

    # No prior cursor -> must not invent last_sync_at at now()
    r_none = plugin.pull(_cfg(streams=("files",)), env)
    assert r_none.ok and r_none.records == []
    assert "last_sync_at" not in r_none.next_cursor

    # Prior cursor -> used in query and preserved verbatim on empty poll
    prior = "2026-04-01T10:00:00Z"
    r_kept = plugin.pull(_cfg(streams=("files",), cursor={"last_sync_at": prior}), env)
    assert r_kept.ok and r_kept.records == []
    assert r_kept.next_cursor["last_sync_at"] == prior
    assert f"modifiedTime > '{prior}'" in seen_q[-1]


def test_google_drive_content_hash_determinism():
    item_a = {
        "id": "doc-42",
        "name": "Architecture",
        "mimeType": "text/markdown",
        "modifiedTime": "2026-04-02T14:00:00Z",
        "createdTime": "2026-04-01T10:00:00Z",
        "size": "512",
        "parents": ["p1"],
        "trashed": False,
        "webViewLink": "https://drive.google.com/file/d/doc-42/view",
        "extra_unnormalized": "first",
    }
    item_b = {
        **item_a,
        "modifiedTime": "2026-04-02T10:00:00-04:00",  # Same UTC instant
        "extra_unnormalized": "second",
    }
    item_c = {**item_a, "name": "Architecture v2"}

    p = GoogleDrivePlugin()
    rec_a = p._normalize_file(item_a)
    rec_b = p._normalize_file(item_b)
    rec_c = p._normalize_file(item_c)
    assert rec_a is not None and rec_b is not None and rec_c is not None
    assert rec_a.content_hash.startswith("sha256:")
    assert rec_a.content_hash == rec_b.content_hash
    assert rec_a.content_hash != rec_c.content_hash


def test_google_drive_pull_errors_and_secret_option_guard():
    plugin = GoogleDrivePlugin(transport=lambda *a: (401, b"expired"))

    r_missing = plugin.pull(_cfg(), {})
    assert not r_missing.ok and "OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN" in r_missing.errors[0]

    r_401 = plugin.pull(
        _cfg(streams=("files",)),
        {"OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "super-secret"},
    )
    assert not r_401.ok and "401" in r_401.errors[0]
    assert "super-secret" not in r_401.errors[0]

    r_unknown = plugin.pull(
        _cfg(streams=("revisions_invalid",)),
        {"OMNI_PLUGIN_GOOGLE_DRIVE_ACCESS_TOKEN": "tok"},
    )
    assert not r_unknown.ok and "unknown Google Drive stream" in r_unknown.errors[0]

    with pytest.raises(ValueError, match="secrets must not be stored"):
        _cfg(options={"access_token": "never-allowed"})
