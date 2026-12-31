"""The stdlib HTTP the providers share."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional, Tuple

from ..oauth2 import _NoRedirect


def urllib_transport(
    user_agent: str,
    method: str,
    url: str,
    headers: Dict[str, str],
    timeout: float,
    body: Optional[bytes] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    """One request, never following a redirect: urllib would resend the token to the new host."""
    req_headers = {"User-Agent": user_agent, "Accept": "application/json", **headers}
    req = urllib.request.Request(url, headers=req_headers, method=method, data=body)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or 200
            raw = resp.read()
            resp_headers = dict(resp.headers.items()) if resp.headers else {}
            return int(status), resp_headers, raw
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001
            body = b""
        resp_headers = dict(exc.headers.items()) if exc.headers else {}
        return int(exc.code), resp_headers, body


def get_json(
    transport: Callable[..., Any],
    url: str,
    *,
    token: str,
    timeout: float,
) -> Tuple[int, Optional[Dict[str, Any]], str]:
    """GET with a bearer token. Returns the status, the body if it is a JSON object, and its text."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    resp = transport("GET", url, headers, timeout)
    if len(resp) == 2:
        status, body = resp
    elif len(resp) == 3:
        status, _resp_headers, body = resp
    else:
        raise RuntimeError(f"transport returned invalid tuple length {len(resp)}")

    if isinstance(body, dict):
        return int(status), body, ""
    if isinstance(body, bytes):
        text = body.decode("utf-8", errors="replace")
    else:
        text = str(body)
    if not text.strip():
        return int(status), None, ""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return int(status), parsed, text
        return int(status), None, text
    except json.JSONDecodeError:
        return int(status), None, text
