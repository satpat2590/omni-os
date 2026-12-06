"""atma_pair sends an explicit User-Agent. Cloudflare blocks urllib's default one."""
import io
import json
import re
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = spec_from_file_location("atma_pair", ROOT / "atma" / "mcp" / "atma_pair.py")
atma_pair = module_from_spec(_spec)
_spec.loader.exec_module(atma_pair)

BRIDGE = "https://example.com"


class _Response(io.BytesIO):
    def __init__(self, status, payload):
        super().__init__(payload)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _scripted(responses):
    """urlopen double. Each response is (status, body). 4xx raises HTTPError, as urllib does."""
    pending = iter(responses)
    seen = []

    def urlopen(request, context=None, timeout=None):
        seen.append(request)
        assert timeout == 20
        status, body = next(pending)
        payload = body.encode() if isinstance(body, str) else body
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "error", {}, io.BytesIO(payload))
        return _Response(status, payload)

    return urlopen, seen


def _user_agent(request):
    return request.get_header("User-agent")


@contextmanager
def _bridge():
    """Local bridge. Records the User-Agent that arrived on the wire."""
    routes, seen = {}, []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self._finish()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            self._finish()

        def _finish(self):
            path = self.path.split("?", 1)[0]
            seen.append({"method": self.command, "path": path, "user_agent": self.headers.get("User-Agent")})
            status, body = routes.get(path, (500, "no route"))
            payload = body.encode() if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}", routes, seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_user_agent_uses_the_bridge_api_version():
    source = (ROOT / "atma" / "mcp" / "local_server.py").read_text(encoding="utf-8")
    found = re.search(r'^API_VERSION = "([^"]+)"', source, re.M)
    assert found, "local_server.API_VERSION is the version atma-pair should send"
    assert atma_pair.VERSION == found.group(1)
    assert atma_pair.USER_AGENT == f"atma-pair/{atma_pair.VERSION} (+https://github.com/satpat2590/omni-os)"
    assert "urllib" not in atma_pair.USER_AGENT.lower()


def test_request_construction_is_one_helper():
    source = Path(atma_pair.__file__).read_text(encoding="utf-8")
    assert source.count("urllib.request.Request(") == 1
    assert source.count("urllib.request.urlopen") == 1


def test_urlopen_sends_the_user_agent_on_discovery_and_pair(monkeypatch):
    paired = {"name": "phone", "permissions": ["read"], "credential": "s3cret",
              "mcp_url": BRIDGE + "/mcp", "rest_base": BRIDGE + "/api"}
    discovery = {"auth": {"pairing": {"url": BRIDGE + "/api/pair"}}}
    urlopen, seen = _scripted([(200, json.dumps(discovery)), (201, json.dumps(paired))])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    assert atma_pair.pair(BRIDGE, "ABCDE-FGHJK") == (discovery, paired)

    assert [request.method for request in seen] == ["GET", "POST"]
    assert [request.full_url for request in seen] == [BRIDGE + "/.well-known/atma", BRIDGE + "/api/pair"]
    assert [_user_agent(request) for request in seen] == [atma_pair.USER_AGENT, atma_pair.USER_AGENT]
    assert json.loads(seen[1].data) == {"code": "ABCDE-FGHJK"}


def test_discovery_403_names_cloudflare_or_a_proxy(monkeypatch):
    urlopen, seen = _scripted([(403, "error code: 1010")])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(RuntimeError) as caught:
        atma_pair.pair(BRIDGE, "ABCDE-FGHJK")

    assert str(caught.value) == (
        f"{BRIDGE} does not look like an Atma bridge "
        "(HTTP 403; Cloudflare or a proxy may be blocking the request)"
    )
    assert _user_agent(seen[0]) == atma_pair.USER_AGENT


def test_pin_and_pair_403_name_cloudflare_or_a_proxy(monkeypatch):
    urlopen, seen = _scripted([(403, "error code: 1010")])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError) as caught:
        atma_pair.pin_ca(BRIDGE, "SHA256:AA")
    assert str(caught.value) == (
        "The bridge has no private CA to pin "
        "(HTTP 403; Cloudflare or a proxy may be blocking the request); drop --fingerprint"
    )
    assert seen[0].full_url == BRIDGE + "/.well-known/atma/ca.pem"
    assert _user_agent(seen[0]) == atma_pair.USER_AGENT

    discovery = {"auth": {"pairing": {"url": BRIDGE + "/api/pair"}}}
    urlopen, seen = _scripted([(200, json.dumps(discovery)), (403, "<html>error code: 1010</html>")])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError) as caught:
        atma_pair.pair(BRIDGE, "ABCDE-FGHJK")
    assert str(caught.value) == "Pairing failed (HTTP 403; Cloudflare or a proxy may be blocking the request)"
    assert [_user_agent(request) for request in seen] == [atma_pair.USER_AGENT, atma_pair.USER_AGENT]


def test_other_statuses_do_not_blame_a_proxy(monkeypatch):
    urlopen, _seen = _scripted([(404, "missing")])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError) as caught:
        atma_pair.pair(BRIDGE, "ABCDE-FGHJK")
    assert str(caught.value) == f"{BRIDGE} does not look like an Atma bridge (HTTP 404)"

    discovery = {"auth": {"pairing": {"url": BRIDGE + "/api/pair"}}}
    urlopen, _seen = _scripted([
        (200, json.dumps(discovery)),
        (400, json.dumps({"error": "That code is wrong, expired, or already used."})),
    ])
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError, match="wrong, expired") as caught:
        atma_pair.pair(BRIDGE, "ABCDE-FGHJK")
    assert "Cloudflare" not in str(caught.value)


def test_the_header_is_on_the_wire():
    paired = {"name": "phone", "permissions": ["read"], "credential": "s3cret",
              "mcp_url": "https://example.com/mcp", "rest_base": "https://example.com/api"}
    with _bridge() as (base, routes, seen):
        routes["/.well-known/atma/ca.pem"] = (404, "")
        routes["/.well-known/atma"] = (200, json.dumps(
            {"auth": {"pairing": {"url": base + "/api/pair"}}}))
        routes["/api/pair"] = (201, json.dumps(paired))
        with pytest.raises(RuntimeError, match=r"HTTP 404"):
            atma_pair.pin_ca(base, "SHA256:AA")
        assert atma_pair.pair(base, "ABCDE-FGHJK")[1] == paired

    assert [(call["method"], call["path"]) for call in seen] == [
        ("GET", "/.well-known/atma/ca.pem"),
        ("GET", "/.well-known/atma"),
        ("POST", "/api/pair"),
    ]
    assert {call["user_agent"] for call in seen} == {atma_pair.USER_AGENT}
    assert all("urllib" not in call["user_agent"].lower() for call in seen)


def test_config_supports_remote_mcp_and_mcp_json_without_printing_secret(tmp_path):
    assert {"remote-mcp", "mcp-json"} <= set(atma_pair.CLIENTS)
    cred_path = tmp_path / "bot.credential"
    ca_path = tmp_path / "atma-ca.pem"

    remote_raw = atma_pair.config(
        "remote-mcp",
        "https://example.com/mcp",
        "https://example.com/api",
        cred_path,
        ca_path=ca_path,
    )
    remote = json.loads(remote_raw)
    assert remote["mcp_url"] == "https://example.com/mcp"
    assert remote["rest_base"] == "https://example.com/api"
    assert remote["headers"] == {"Authorization": f"Bearer <the contents of {cred_path}>"}
    assert remote["ca_file"] == str(ca_path)

    remote_no_ca = json.loads(
        atma_pair.config("remote-mcp", "https://example.com/mcp", "https://example.com/api", cred_path)
    )
    assert "ca_file" not in remote_no_ca

    mcp_raw = atma_pair.config(
        "mcp-json",
        "https://example.com/mcp",
        "https://example.com/api",
        cred_path,
    )
    mcp = json.loads(mcp_raw)
    assert mcp == {
        "mcpServers": {
            "atma": {
                "url": "https://example.com/mcp",
                "headers": {"Authorization": f"Bearer <the contents of {cred_path}>"},
            }
        }
    }
