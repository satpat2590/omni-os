"""The providers' default transport never follows a redirect: urllib would resend the token."""
from __future__ import annotations

import contextlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from omnikit.plugins.providers import google_drive, spotify, whoop


@contextlib.contextmanager
def _server(status, headers=()):
    """A local server that answers every request the same way and records its Authorization header."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(self.headers.get("Authorization"))
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield server.server_address[1], seen
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("provider", [google_drive, spotify, whoop])
@pytest.mark.parametrize("method,status", [
    ("GET", 301), ("GET", 302), ("GET", 303), ("GET", 307), ("GET", 308),
    ("POST", 301), ("POST", 302), ("POST", 303),
])
def test_redirect_does_not_carry_the_token_to_another_host(monkeypatch, provider, method, status):
    monkeypatch.setenv("no_proxy", "*")
    with _server(200) as (other_port, other_seen):
        location = f"http://localhost:{other_port}/elsewhere"
        with _server(status, [("Location", location)]) as (port, seen):
            got, headers, _body = provider._default_urllib_transport(
                method,
                f"http://127.0.0.1:{port}/start",
                {"Authorization": "Bearer test-token"},
                5.0,
                b"grant_type=refresh_token" if method == "POST" else None,
            )

    assert seen == ["Bearer test-token"]
    assert other_seen == []
    assert got == status
    assert headers["Location"] == location
