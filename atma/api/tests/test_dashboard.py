"""Tests for the base dashboard after retiring legacy mindmap.py / static/mindmap.html (OMNI-258)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import dashboard  # noqa: E402


@pytest.fixture
def client():
    return TestClient(dashboard.app)


def test_legacy_mindmap_files_removed():
    assert not (ROOT / "mindmap.py").exists()
    assert not (ROOT / "static" / "mindmap.html").exists()
    assert (ROOT / "static" / "system.html").is_file()


def test_index_redirects_to_system(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/system"


def test_system_and_static_routes_work(client):
    r_sys = client.get("/system")
    assert r_sys.status_code == 200
    assert "Omni system" in r_sys.text

    r_static = client.get("/static/system.html")
    assert r_static.status_code == 200
    assert "Omni system" in r_static.text

    r_gone = client.get("/static/mindmap.html")
    assert r_gone.status_code == 404


def test_mindmap_retirement_notice_when_unconfigured(client, monkeypatch):
    monkeypatch.delenv("ATMA_APP_URL", raising=False)
    r = client.get("/mindmap", follow_redirects=False)
    assert r.status_code == 410
    assert "text/html" in r.headers["content-type"]
    assert "/app/" in r.text
    assert "/system" in r.text


@pytest.mark.parametrize("target", ["https://bridge.example/app/", "http://127.0.0.1:8765/app/", "/app/"])
def test_mindmap_redirects_when_atma_app_url_configured(client, monkeypatch, target):
    monkeypatch.setenv("ATMA_APP_URL", target)
    r = client.get("/mindmap", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == target


@pytest.mark.parametrize("bad_url", ["javascript:alert(1)", "//evil.example/app/", "https://a.example\r\nX-Inject: 1", "   "])
def test_mindmap_ignores_unsafe_atma_app_url(client, monkeypatch, bad_url):
    monkeypatch.setenv("ATMA_APP_URL", bad_url)
    r = client.get("/mindmap", follow_redirects=False)
    assert r.status_code == 410
    assert "/app/" in r.text


def test_tunnel_guard_protects_dashboard_routes(client, monkeypatch):
    monkeypatch.delenv("ATMA_APP_URL", raising=False)
    for path in ("/", "/system", "/mindmap", "/static/system.html"):
        r = client.get(path, headers={"cf-ray": "test-ray-123"}, follow_redirects=False)
        assert r.status_code == 401, f"expected TunnelGuard 401 on {path}, got {r.status_code}"
