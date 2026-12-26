"""HTTP endpoints for Atma's OAuth 2.1 authorization server."""
from __future__ import annotations

import asyncio

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from utils import oauth

NO_STORE = {"Cache-Control": "no-store"}
HTML_HEADERS = {
    **NO_STORE,
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def consent_headers(redirect_uri: str) -> dict:
    """Consent pages must allow the form POST to redirect to the registered client."""
    return {
        **HTML_HEADERS,
        "Content-Security-Policy": oauth.consent_content_security_policy(redirect_uri),
    }


def _base_url(request: Request) -> str:
    from local_server import _base_url as bridge_base
    return bridge_base(request)


def _client_address(request: Request) -> str:
    from local_server import _client_address as bridge_client
    return bridge_client(request)


def _consent_throttle():
    from local_server import CONSENT
    return CONSENT


async def _read_payload(request: Request) -> dict:
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if content_type == "application/json":
        try:
            body = await request.json()
        except Exception as exc:
            raise oauth.OAuthError("invalid_request", "JSON body required") from exc
        if not isinstance(body, dict):
            raise oauth.OAuthError("invalid_request", "JSON object required")
        return body
    form = await request.form()
    payload = {}
    for key in form.keys():
        values = form.getlist(key)
        payload[key] = values if len(values) > 1 else values[0]
    return payload


def _oauth_error(exc: oauth.OAuthError):
    return JSONResponse(exc.as_dict(), status_code=exc.status, headers=NO_STORE)


async def register(request: Request):
    try:
        body = await request.json()
        registered = await asyncio.to_thread(oauth.register_client, body)
    except oauth.OAuthError as exc:
        return _oauth_error(exc)
    except Exception:
        return JSONResponse({"error": "invalid_client_metadata",
                             "error_description": "Registration body must be JSON"},
                            status_code=400, headers=NO_STORE)
    return JSONResponse(registered, status_code=201, headers=NO_STORE)


async def authorize(request: Request):
    base = _base_url(request)
    if request.method == "GET":
        try:
            pending = await asyncio.to_thread(oauth.start_authorization, dict(request.query_params), base=base)
        except oauth.OAuthError as exc:
            redirect_uri = request.query_params.get("redirect_uri")
            if exc.redirect and redirect_uri:
                target = oauth.redirect_with(str(redirect_uri), {
                    "error": exc.error, "error_description": exc.description,
                    "state": request.query_params.get("state"),
                })
                return RedirectResponse(target, status_code=302, headers=NO_STORE)
            return HTMLResponse(oauth.error_page(exc.description), status_code=exc.status, headers=HTML_HEADERS)
        return HTMLResponse(oauth.consent_page(pending), headers=consent_headers(pending["redirect_uri"]))

    throttle = _consent_throttle()
    client = _client_address(request)
    if throttle.blocked(client):
        return HTMLResponse(oauth.error_page("Too many consent attempts. Wait a minute."),
                            status_code=429, headers={**HTML_HEADERS, "Retry-After": "60"})
    try:
        form = await _read_payload(request)
    except oauth.OAuthError as exc:
        return HTMLResponse(oauth.error_page(exc.description), status_code=400, headers=HTML_HEADERS)

    request_id = form.get("request_id")
    decision = str(form.get("decision") or "")
    approve = decision == "approve"
    scopes = form.get("scope")
    proof = {
        "pairing_code": form.get("pairing_code"),
        "username": form.get("username"),
        "password": form.get("password"),
        "owner_credential": form.get("owner_credential") or _bearer(request),
    }
    try:
        location = await asyncio.to_thread(
            oauth.decide_authorization, request_id, approve=approve, proof=proof, approved_scopes=scopes,
        )
    except PermissionError as exc:
        throttle.failed(client)
        pending = await _reload_pending(request_id, base)
        if pending:
            return HTMLResponse(
                oauth.consent_page(pending, error=str(exc)),
                status_code=401,
                headers=consent_headers(pending["redirect_uri"]),
            )
        return HTMLResponse(oauth.error_page(str(exc)), status_code=401, headers=HTML_HEADERS)
    except oauth.OAuthError as exc:
        return HTMLResponse(oauth.error_page(exc.description), status_code=exc.status, headers=HTML_HEADERS)
    return RedirectResponse(location, status_code=302, headers=NO_STORE)


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    scheme, _, value = header.partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


async def _reload_pending(request_id, base):
    """Rebuild the consent page after a failed owner proof, if the request is still live."""
    from utils.db import db
    try:
        import uuid
        parsed = str(uuid.UUID(str(request_id)))
    except (ValueError, TypeError, AttributeError):
        return None
    rows = await asyncio.to_thread(
        db.query,
        """SELECT r.id, r.client_id, r.redirect_uri, r.state, r.scopes, r.resource, c.client_name
           FROM atma_oauth_requests r
           JOIN atma_oauth_clients c ON c.client_id = r.client_id
           WHERE r.id=%s AND r.expires_at > now()""",
        (parsed,),
    )
    if not rows:
        return None
    row = rows[0]
    return {
        "request_id": str(row["id"]),
        "client_id": row["client_id"],
        "client_name": row["client_name"],
        "redirect_uri": row["redirect_uri"],
        "state": row["state"],
        "scopes": list(row["scopes"]),
        "resource": row["resource"],
    }


async def token(request: Request):
    base = _base_url(request)
    try:
        form = await _read_payload(request)
        issued = await asyncio.to_thread(oauth.exchange_code, form, base=base)
    except oauth.OAuthError as exc:
        headers = dict(NO_STORE)
        if exc.status == 401:
            headers["WWW-Authenticate"] = 'Bearer realm="atma"'
        return JSONResponse(exc.as_dict(), status_code=exc.status, headers=headers)
    body = {k: issued[k] for k in ("access_token", "token_type", "expires_in", "scope")}
    return JSONResponse(body, headers=NO_STORE)


def routes():
    return [
        Route("/oauth/register", register, methods=["POST"]),
        Route("/oauth/authorize", authorize, methods=["GET", "POST"]),
        Route("/oauth/token", token, methods=["POST"]),
    ]
