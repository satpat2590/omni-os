"""Same-origin WebAuthn enrollment and sessions for the Atma web app."""

import asyncio
import json
import secrets
import threading
import time
from urllib.parse import urlsplit

from fastapi.encoders import jsonable_encoder
from psycopg2.errors import UniqueViolation
from starlette.responses import JSONResponse
from starlette.routing import Route

from utils import connections
from utils.db import db


def _webauthn():
    """Import WebAuthn only when a passkey ceremony runs, so MCP stdio stays silent."""
    import warnings
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"webauthn(\.|$)")
        warnings.filterwarnings("ignore", message="DSA is deprecated")
        from webauthn import (
            generate_authentication_options,
            generate_registration_options,
            options_to_json,
            verify_authentication_response,
            verify_registration_response,
        )
        from webauthn.helpers import parse_authentication_credential_json
        from webauthn.helpers.exceptions import WebAuthnException
        from webauthn.helpers.structs import (
            AuthenticatorSelectionCriteria,
            CredentialDeviceType,
            ResidentKeyRequirement,
            UserVerificationRequirement,
        )
    return {
        "generate_authentication_options": generate_authentication_options,
        "generate_registration_options": generate_registration_options,
        "options_to_json": options_to_json,
        "verify_authentication_response": verify_authentication_response,
        "verify_registration_response": verify_registration_response,
        "parse_authentication_credential_json": parse_authentication_credential_json,
        "WebAuthnException": WebAuthnException,
        "AuthenticatorSelectionCriteria": AuthenticatorSelectionCriteria,
        "CredentialDeviceType": CredentialDeviceType,
        "ResidentKeyRequirement": ResidentKeyRequirement,
        "UserVerificationRequirement": UserVerificationRequirement,
    }

PREFIX = "/api/passkeys"
COOKIE = "__Host-atma-session"
SESSION_SECONDS = 8 * 60 * 60
NO_STORE = {"Cache-Control": "no-store"}
INVALID_KEY = "Atma couldn't verify this passkey. Try again or ask the owner for a new invite."
LOOPBACK_HOSTS = {"localhost", "127.0.0.1"}


def configured_origin(env):
    origin = env.get("ATMA_PASSKEY_ORIGIN", "").strip()
    if not origin:
        return None
    url = urlsplit(origin)
    http_loopback = url.scheme == "http" and url.hostname in LOOPBACK_HOSTS
    if (origin != f"{url.scheme}://{url.netloc}" or not url.hostname or url.username is not None
            or url.hostname != url.hostname.lower() or url.netloc != url.netloc.lower()
            or not (url.scheme == "https" or http_loopback)):
        raise ValueError("ATMA_PASSKEY_ORIGIN must be the exact HTTPS app origin (HTTP loopback for tests)")
    return origin


def request_session(request, origin):
    if origin and request.url.netloc == urlsplit(origin).netloc:
        value = request.cookies.get(COOKIE)
        if value and len(value) <= 128:
            return connections.BrowserSession(value)
    return None


def same_origin(request, origin):
    return request.url.netloc == urlsplit(origin).netloc and request.headers.get("origin") == origin


class Challenges:
    """Short-lived, one-use challenges for this single-worker bridge."""

    def __init__(self):
        self.pending = {}
        self.lock = threading.Lock()

    def start(self, kind, challenge, user_handle=None):
        key = secrets.token_urlsafe(24)
        with self.lock:
            now = time.monotonic()
            self.pending = {key: entry for key, entry in self.pending.items() if entry[0] > now}
            if len(self.pending) >= 1024:
                raise OverflowError
            self.pending[key] = (now + 120, kind, challenge, user_handle)
        return key

    def consume(self, kind, key):
        with self.lock:
            entry = self.pending.pop(key, None)
        if entry is None or entry[0] <= time.monotonic() or entry[1] != kind:
            raise PermissionError(INVALID_KEY)
        return entry[2:]


def _new_session(cur, connection_id):
    token = secrets.token_urlsafe(32)
    cur.execute("DELETE FROM public.atma_browser_sessions WHERE expires_at <= now()")
    cur.execute("""INSERT INTO public.atma_browser_sessions(token_digest,connection_id,expires_at)
                   VALUES (%s,%s,now() + %s * interval '1 second')""",
                (connections.digest(token), connection_id, SESSION_SECONDS))
    return token


def _register(body, challenge, user_handle, origin, rp_id):
    code = body.get("code")
    if not isinstance(code, str) or len(code) > 32:
        raise PermissionError(connections.INVALID_CODE)
    webauthn = _webauthn()
    key = webauthn["verify_registration_response"](
        credential=body["credential"], expected_challenge=challenge, expected_rp_id=rp_id,
        expected_origin=origin, require_user_verification=True,
    )
    if key.credential_device_type != webauthn["CredentialDeviceType"].SINGLE_DEVICE:
        raise ValueError("Use a device-bound passkey or a physical security key for this Atma connection.")
    with db.cursor() as cur:
        paired = connections.redeem(code, passkey_only=True, cursor=cur)
        cur.execute("""INSERT INTO public.atma_passkeys(credential_id,connection_id,public_key,sign_count,user_handle)
                       VALUES (%s,%s,%s,%s,%s)""",
                    (key.credential_id, paired["connection_id"], key.credential_public_key,
                     key.sign_count, user_handle))
        token = _new_session(cur, paired["connection_id"])
        return token, dict(id=paired["connection_id"], name=paired["name"], permissions=paired["permissions"])


def _sign_in(body, challenge, origin, rp_id):
    webauthn = _webauthn()
    credential = webauthn["parse_authentication_credential_json"](body["credential"])
    with db.cursor() as cur:
        cur.execute("""SELECT c.id,c.name,c.permissions,k.public_key,k.sign_count,k.user_handle
                       FROM public.atma_passkeys k JOIN public.atma_connections c ON c.id=k.connection_id
                       WHERE k.credential_id=%s AND c.revoked_at IS NULL
                         AND (c.expires_at IS NULL OR c.expires_at > now()) FOR UPDATE OF c,k""",
                    (credential.raw_id,))
        identity = cur.fetchone()
        if not identity or credential.response.user_handle != bytes(identity["user_handle"]):
            raise PermissionError(INVALID_KEY)
        verified = webauthn["verify_authentication_response"](
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
            expected_origin=origin, credential_public_key=bytes(identity["public_key"]),
            credential_current_sign_count=identity["sign_count"], require_user_verification=True,
        )
        if verified.credential_device_type != webauthn["CredentialDeviceType"].SINGLE_DEVICE:
            raise PermissionError(INVALID_KEY)
        cur.execute("UPDATE public.atma_passkeys SET sign_count=%s WHERE connection_id=%s",
                    (verified.new_sign_count, identity["id"]))
        token = _new_session(cur, identity["id"])
        return token, {name: identity[name] for name in ("id", "name", "permissions")}


async def _body(request):
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > 32_768:
            raise ValueError("Passkey response is too large.")
        payload.extend(chunk)
    body = json.loads(payload)
    if not isinstance(body, dict) or not isinstance(body.get("challenge_id"), str) or not isinstance(body.get("credential"), dict):
        raise ValueError("Send a passkey response.")
    return body


def routes(origin, throttle, client_address):
    challenges = Challenges()
    rp_id = urlsplit(origin).hostname if origin else None

    async def status(request):
        enabled = bool(origin and request.url.netloc == urlsplit(origin).netloc)
        return JSONResponse({"enabled": enabled}, headers=NO_STORE)

    def guard(request):
        if not origin:
            return JSONResponse({"error": "Passkeys are unavailable."}, status_code=404, headers=NO_STORE)
        if not same_origin(request, origin):
            return JSONResponse({"error": "Open Atma at its configured HTTPS address."}, status_code=403,
                                headers=NO_STORE)
        return None

    async def options(request):
        if refused := guard(request):
            return refused
        kind = request.path_params["kind"]
        webauthn = _webauthn()
        if kind == "register":
            handle = secrets.token_bytes(32)
            data = webauthn["generate_registration_options"](
                rp_id=rp_id, rp_name="Atma", user_id=handle, user_name="Atma device",
                authenticator_selection=webauthn["AuthenticatorSelectionCriteria"](
                    resident_key=webauthn["ResidentKeyRequirement"].REQUIRED, require_resident_key=True,
                    user_verification=webauthn["UserVerificationRequirement"].REQUIRED,
                ),
            )
        elif kind == "sign-in":
            handle = None
            data = webauthn["generate_authentication_options"](
                rp_id=rp_id, user_verification=webauthn["UserVerificationRequirement"].REQUIRED)
        else:
            return JSONResponse({"error": "Unknown passkey action."}, status_code=404, headers=NO_STORE)
        try:
            key = challenges.start(kind, data.challenge, handle)
        except OverflowError:
            return JSONResponse({"error": "Too many pending passkey requests. Try again shortly."}, status_code=429,
                                headers=NO_STORE)
        return JSONResponse({"challenge_id": key, "public_key": json.loads(webauthn["options_to_json"](data))},
                            headers=NO_STORE)

    async def finish(request):
        if refused := guard(request):
            return refused
        kind = request.path_params["kind"]
        client = client_address(request)
        if kind == "register" and throttle.blocked(client):
            return JSONResponse({"error": "Too many pairing attempts. Wait a minute."}, status_code=429,
                                headers={**NO_STORE, "Retry-After": "60"})
        try:
            body = await _body(request)
            challenge, handle = challenges.consume(kind, body["challenge_id"])
            if kind == "register":
                token, identity = await asyncio.to_thread(_register, body, challenge, handle, origin, rp_id)
            else:
                token, identity = await asyncio.to_thread(_sign_in, body, challenge, origin, rp_id)
        except PermissionError as exc:
            if kind == "register" and str(exc) == connections.INVALID_CODE:
                throttle.failed(client)
            return JSONResponse({"error": str(exc)}, status_code=400, headers=NO_STORE)
        except (_webauthn()["WebAuthnException"], UniqueViolation, ValueError, TypeError, AttributeError, KeyError) as exc:
            # Library validation details and database errors can contain client material.
            message = str(exc) if type(exc) is ValueError and str(exc).startswith("Use a device-bound") else INVALID_KEY
            return JSONResponse({"error": message}, status_code=400, headers=NO_STORE)
        response = JSONResponse(jsonable_encoder(identity), headers=NO_STORE)
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, secure=True, httponly=True, samesite="strict")
        return response

    async def sign_out(request):
        if refused := guard(request):
            return refused
        if token := request_session(request, origin):
            await asyncio.to_thread(db.query, "DELETE FROM public.atma_browser_sessions WHERE token_digest=%s",
                                    (connections.digest(token),))
        response = JSONResponse({"signed_out": True}, headers=NO_STORE)
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
        return response

    return [
        Route(PREFIX, status),
        Route(PREFIX + "/sign-out", sign_out, methods=["POST"]),
        Route(PREFIX + "/{kind}/options", options, methods=["POST"]),
        Route(PREFIX + "/{kind}/finish", finish, methods=["POST"]),
    ]
