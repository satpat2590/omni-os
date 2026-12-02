"""MCP for one installed Omni owner. stdio and HTTP use the same domain commands.

Over HTTP the same listener also answers a small REST surface under ``/api`` for scripts and
harnesses that don't speak MCP. Both use the per-connection credentials from ``atma_agent.py grant``,
or ones a client obtains itself by redeeming a pairing code (``atma_agent.py invite``, ``POST
/api/pair``). ``/.well-known/atma`` describes the bridge to a client that is setting itself up.

The Atma app (``web/``) is one such client. The bridge serves its build at ``/app/`` (``ATMA_APP_DIR``),
and answers browsers on the origins in ``ATMA_APP_ORIGINS`` when the app is served from elsewhere.
"""
import asyncio
import hashlib
import os
import ssl
import sys
import threading
import time
import uuid
from collections import deque
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi.encoders import jsonable_encoder
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"atma/api"))
from main import complete_task_record, fetch_tasks, fetch_completion_rows, transform_completion_rows
from utils import change_feed, connections, dokim, governance
from fastapi import HTTPException
from utils.data import CompletionData, CompletionEvidence, TaskCreate
from utils.routines import Routine

http_token = ContextVar("atma_http_token", default=None)
RequestId = Annotated[str, Field(min_length=1, max_length=180)]
Title = Annotated[str, Field(min_length=1, max_length=255)]
# auto: Odin decides growth or errand, and schedule words ("3x a week") make a routine.
# task / routine: growth, linked to the Soul Tree. errand: no Soul Tree tag and no points.
Kind = Literal["auto", "task", "routine", "errand"]
LOOPBACK = ("127.0.0.1", "::1", "localhost")
# Reachable without a credential: what a new client needs to set itself up, and nothing else.
PUBLIC_PATHS = ("/.well-known/atma", "/.well-known/atma/ca.pem", "/api/pair")
# The app's own files are public too: it holds no data until it pairs, and every /api call it makes
# carries its credential.
APP_PREFIX = "/app"
DISCOVERY_VERSION = 1


class TaskFields(BaseModel):
    """Omit fields to keep them. Clear a routine or manual tag with explicit null."""
    model_config = ConfigDict(extra="forbid")
    title: Title | None = None
    description: str | None = None
    routine: Routine | None = None
    tag_id: int | None = None
    kind: Literal["task", "routine", "errand"] | None = None


class NewTask(BaseModel):
    """The body of ``POST /api/tasks``."""
    model_config = ConfigDict(extra="forbid")
    title: Title
    description: str | None = None
    kind: Kind | None = None
    routine: Routine | None = None
    tag_id: int | None = None
    request_id: RequestId | None = None


def token():
    incoming = http_token.get()
    if incoming is not None:
        return incoming
    credential = os.environ.get("ATMA_CONNECTION_FILE")
    if not credential:
        raise PermissionError("Set ATMA_CONNECTION_FILE to this client's private credential file")
    return Path(credential).read_text().strip()


def create_task(credential, request_id, draft: TaskCreate):
    owner = connections.owner_id()
    return connections.command(credential, "manage", request_id, "create", draft.model_dump(mode="json"),
                               lambda cur, _: governance.create(draft, owner, owner, cursor=cur))


def complete_task(credential, request_id, task_id, notes="", source="mcp", quality=None,
                  evidence: CompletionEvidence | None = None):
    """Check in as this connection: the completion records the channel, the connection (its id and
    the name it had when it acted) and any evidence offered."""
    data = CompletionData(notes=notes, quality=quality, evidence=evidence)
    args = {"task_id":task_id, "notes":notes}
    if quality is not None:
        args["quality"] = quality
    if evidence is not None:
        args["evidence"] = evidence.model_dump(mode="json", exclude_none=True)
    return connections.command(credential, "check_in", request_id, "complete", args,
                               lambda cur, identity: complete_task_record(
                                   task_id, data, cursor=cur, owner=connections.owner_id(),
                                   source=source, connection_id=identity["id"],
                                   actor={"kind":"connection", "connection_id":str(identity["id"]),
                                          "name":identity["name"]}))


def confirm_completion(credential, request_id, completion_id):
    """Confirm, for the owner, a completion Dokim left waiting for them. Needs the confirm permission."""
    return connections.command(credential, "confirm", request_id, "confirm", {"completion_id": completion_id},
                               lambda cur, identity: dokim.confirm(cur, completion_id, owner=connections.owner_id(),
                                                                   actor=f"connection:{identity['id']}"))


def preview_task(title, description=None):
    """What capture would decide, without writing: kind, schedule, and the Soul Tree suggestions."""
    return governance.preview(title, description, None)


class Authenticate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (scope["type"] != "http" or path in PUBLIC_PATHS or path == APP_PREFIX
                or path.startswith(APP_PREFIX + "/")):
            return await self.app(scope, receive, send)
        header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
        scheme, _, value = header.partition(" ")
        try:
            if scheme.lower() != "bearer":
                raise PermissionError
            await asyncio.to_thread(connections.read_identity, value)
        except PermissionError:
            response = JSONResponse({"error":"Valid Atma connection required"}, status_code=401,
                                    headers={"WWW-Authenticate":'Bearer realm="atma"'})
            return await response(scope, receive, send)
        ctx = http_token.set(value)
        try:
            await self.app(scope, receive, send)
        finally:
            http_token.reset(ctx)


def public_urls(raw):
    """The external HTTPS URLs (comma-separated) clients use, each ending in /mcp."""
    urls = [u.strip() for u in (raw or "").split(",") if u.strip()]
    for value in urls:
        url = urlsplit(value)
        if (url.scheme != "https" or not url.hostname or url.path != "/mcp" or url.username is not None
                or url.query or url.fragment):
            raise ValueError("Use the exact external HTTPS URL ending in /mcp")
    return urls


def build_server(public_url=None):
    hosts = ["localhost:*","127.0.0.1:*","[::1]:*"]
    origins = ["http://localhost:*","http://127.0.0.1:*","http://[::1]:*"]
    for value in public_urls(public_url):
        netloc = urlsplit(value).netloc
        hosts.append(netloc)
        origins.append("https://" + netloc)
    server = FastMCP("Atma", instructions="Use stable request IDs for writes. Confirm the intended activity before logging it.",
                     stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(
                         enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins))

    @server.tool()
    def atma_whoami() -> dict[str, Any]:
        """Return this connection's identity and granted permissions."""
        return dict(connections.read_identity(token()))

    @server.tool()
    def atma_list_active_tasks() -> list[dict[str, Any]]:
        """List the owner's active tasks, including kind, routine quotas and check-in availability."""
        connections.read_identity(token())
        return fetch_tasks(active_only=True, owner_id=connections.owner_id())

    @server.tool()
    def atma_list_tags() -> list[dict[str, Any]]:
        """List available tags with their category and path for selecting an existing tag."""
        from utils.daily import tag_paths
        connections.read_identity(token())
        return tag_paths()

    @server.tool()
    def atma_get_task(task_id: int) -> dict[str, Any]:
        """Read one owner task, including an archived task."""
        connections.read_identity(token())
        tasks = fetch_tasks(owner_id=connections.owner_id(), task_id=task_id)
        if not tasks:
            raise ValueError("Unknown task")
        return tasks[0]

    @server.tool()
    def atma_list_completed_tasks(limit: Annotated[int,Field(ge=1,le=100)] = 20,
                                  offset: Annotated[int,Field(ge=0)] = 0) -> list[dict[str, Any]]:
        """Read check-in history and the original award and tag snapshots."""
        connections.read_identity(token())
        return transform_completion_rows(fetch_completion_rows(limit, offset, owner_id=connections.owner_id()))

    @server.tool()
    def atma_preview_task(title: Title, description: str | None = None) -> dict[str, Any]:
        """Show how a title would be filed (kind, schedule, Soul Tree suggestions) without saving it."""
        connections.read_identity(token())
        return preview_task(title, description)

    @server.tool()
    def atma_create_task(request_id: RequestId, title: Title, description: str | None = None,
                         routine: Routine | None = None, tag_id: int | None = None,
                         kind: Kind | None = None) -> dict[str, Any]:
        """Create an owner task. Leave kind unset (auto) to let Atma decide task, routine or errand:
        schedule words like "3x a week" make a routine, and chores or logistics become errands,
        which get no Soul Tree tag or points. Pass kind to decide yourself, or tag_id to pick a tag."""
        draft = TaskCreate(title=title, description=description, routine=routine, tag_id=tag_id, kind=kind)
        return create_task(token(), request_id, draft)

    def edit(request_id, task_id, changes, operation):
        def apply(cur, _identity):
            result = governance.edit(task_id, changes, owner=connections.owner_id(), cursor=cur)
            if not result:
                raise ValueError("Unknown or archived task")
            return result
        args = {"task_id":task_id, **changes}
        if changes.get("routine"):
            args["routine"] = changes["routine"].model_dump()
        return connections.command(token(), "manage", request_id, operation, args, apply)

    @server.tool()
    def atma_update_task(request_id: RequestId, task_id: int, changes: TaskFields) -> dict[str, Any]:
        """Update selected fields. An explicit null tag_id restores automatic classification.
        kind refiles the task: errand drops its tags; task or routine reclassifies it as growth."""
        values = {key:getattr(changes,key) for key in changes.model_fields_set}
        if not values or ("title" in values and not (values["title"] or "").strip()):
            raise ValueError("Supply changed fields and a nonempty title")
        return edit(request_id, task_id, values, "update")

    @server.tool()
    def atma_archive_task(request_id: RequestId, task_id: int) -> dict[str, Any]:
        """Remove a task from the active list and preserve its completion history."""
        return edit(request_id, task_id, {"is_active": False}, "archive")

    @server.tool()
    def atma_complete_task(request_id: RequestId, task_id: int, notes: str = "",
                           quality: Annotated[int, Field(ge=1, le=5)] | None = None,
                           evidence: CompletionEvidence | None = None) -> dict[str, Any]:
        """Log a confirmed check-in. A retry with the same ID returns the original receipt.
        When the activity came from a device or service (a Whoop or Apple Watch workout), pass
        evidence with its source and external_id (the workout's ID) and a short summary, plus
        meta such as duration_min: the same workout is never counted twice, and a task whose
        policy trusts that source records the completion as verified."""
        return complete_task(token(), request_id, task_id, notes, quality=quality, evidence=evidence)

    @server.tool()
    def atma_confirm_completion(request_id: RequestId, completion_id: int) -> dict[str, Any]:
        """Confirm, as the owner, a check-in whose verdict is needs_owner: its credit becomes
        self_verified. Needs the confirm permission, which only the owner's own clients should hold."""
        return confirm_completion(token(), request_id, completion_id)

    @server.tool()
    async def atma_wait_for_progress(after: Annotated[int,Field(ge=0)] | None = None,
                                     seconds: Annotated[int,Field(ge=0,le=25)] = 20) -> dict[str, Any]:
        """First call returns a progress snapshot. Reuse revision to wait for committed changes."""
        credential = token()
        await asyncio.to_thread(connections.read_identity, credential)
        revision = await asyncio.to_thread(change_feed.wait, after, seconds)
        await asyncio.to_thread(connections.read_identity, credential)
        if revision == after:
            return {"revision":revision, "changed":False}
        tasks = await asyncio.to_thread(fetch_tasks, True, owner_id=connections.owner_id())
        return {"revision":revision, "changed":True, "tasks":tasks}

    return server


# REST: the same commands for curl and harnesses without MCP. Authenticate has already checked the
# credential can read; each write checks its own permission, so a read-only grant gets 403.

def _credential(request: Request) -> str:
    return request.headers.get("authorization", "").partition(" ")[2]


async def _respond(call, *args, status=200):
    try:
        result = await asyncio.to_thread(call, *args)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc) or "Not permitted"}, status_code=403)
    except HTTPException as exc:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    except ValidationError as exc:
        return JSONResponse({"error": "Invalid request", "detail": jsonable_encoder(exc.errors())}, status_code=422)
    except (ValueError, LookupError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(jsonable_encoder(result), status_code=status)


async def _body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise ValueError("Send a JSON object")
    if not isinstance(body, dict):
        raise ValueError("Send a JSON object")
    return body


async def rest_whoami(request: Request):
    return await _respond(lambda: dict(connections.read_identity(_credential(request))))


async def rest_list_tasks(request: Request):
    credential = _credential(request)

    def run():
        connections.read_identity(credential)
        return fetch_tasks(active_only=True, owner_id=connections.owner_id())
    return await _respond(run)


async def rest_create_task(request: Request):
    credential = _credential(request)
    try:
        new = NewTask.model_validate(await _body(request))
    except ValidationError as exc:
        return JSONResponse({"error": "Invalid task", "detail": jsonable_encoder(exc.errors())}, status_code=422)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    # A client that may retry sends Idempotency-Key (or request_id); otherwise each call is new.
    request_id = request.headers.get("idempotency-key") or new.request_id or f"rest:{uuid.uuid4()}"
    draft = TaskCreate(**new.model_dump(exclude={"request_id"}))
    return await _respond(create_task, credential, request_id, draft, status=201)


async def rest_complete_task(request: Request):
    credential = _credential(request)
    try:
        task_id = int(request.path_params["task_id"])
        body = await _body(request) if await request.body() else {}
        notes = str(body.get("notes") or "")
        quality = body.get("quality")
        if quality is not None and (not isinstance(quality, int) or not 1 <= quality <= 5):
            raise ValueError("quality is a whole number from 1 to 5")
        evidence = CompletionEvidence.model_validate(body["evidence"]) if body.get("evidence") else None
    except ValidationError as exc:
        return JSONResponse({"error": "Invalid evidence", "detail": jsonable_encoder(exc.errors())}, status_code=422)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    request_id = request.headers.get("idempotency-key") or body.get("request_id") or f"rest:{uuid.uuid4()}"
    return await _respond(complete_task, credential, str(request_id), task_id, notes, "rest", quality, evidence)


async def rest_list_completions(request: Request):
    credential = _credential(request)

    def run():
        connections.read_identity(credential)
        try:
            limit = int(request.query_params.get("limit", "20"))
            offset = int(request.query_params.get("offset", "0"))
        except ValueError:
            raise ValueError("limit and offset are whole numbers")
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("limit is 1 to 100 and offset is 0 or more")
        return transform_completion_rows(fetch_completion_rows(limit, offset, owner_id=connections.owner_id()))
    return await _respond(run)


async def rest_confirm_completion(request: Request):
    credential = _credential(request)
    completion_id = int(request.path_params["completion_id"])
    body = await _body(request) if await request.body() else {}
    request_id = request.headers.get("idempotency-key") or body.get("request_id") or f"rest:{uuid.uuid4()}"

    def run():
        try:
            return confirm_completion(credential, str(request_id), completion_id)
        except dokim.NotPending as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    return await _respond(run)


async def rest_preview(request: Request):
    credential = _credential(request)
    title = request.query_params.get("title", "")
    description = request.query_params.get("description")

    def run():
        connections.read_identity(credential)
        if not title.strip():
            raise ValueError("Pass ?title=")
        return preview_task(title, description)
    return await _respond(run)


# Onboarding: discovery, the private CA (pinned by fingerprint), and pairing-code redemption.

def ca_file(env=None):
    """The CA clients must trust for this bridge's certificate, if it uses a private one:
    ATMA_TLS_CA, else ca.pem beside ATMA_TLS_CERT (where ``atma_agent.py tls`` puts it)."""
    env = os.environ if env is None else env
    explicit = env.get("ATMA_TLS_CA")
    if explicit:
        return Path(explicit) if Path(explicit).is_file() else None
    cert = env.get("ATMA_TLS_CERT")
    beside = Path(cert).with_name("ca.pem") if cert else None
    return beside if beside and beside.is_file() else None


def fingerprint(pem_text):
    """SHA-256 of a certificate's DER bytes, as SHA256:AB:CD:... (what openssl and browsers show)."""
    der = ssl.PEM_cert_to_DER_cert(pem_text)
    hexed = hashlib.sha256(der).hexdigest().upper()
    return "SHA256:" + ":".join(hexed[i:i+2] for i in range(0, len(hexed), 2))


def _base_url(request: Request):
    urls = public_urls(os.environ.get("ATMA_PUBLIC_URL"))
    host = request.headers.get("host", "")
    for value in urls:  # answer with the public URL the client used, else the first one
        if urlsplit(value).netloc == host:
            return value.removesuffix("/mcp")
    if urls:
        return urls[0].removesuffix("/mcp")
    return f"{request.url.scheme}://{host}"


async def well_known(request: Request):
    base = _base_url(request)
    ca = ca_file()
    body = {"service": "atma", "version": DISCOVERY_VERSION, "mcp_url": base + "/mcp", "rest_base": base + "/api",
            "auth": {"scheme": "bearer", "header": "Authorization",
                     "pairing": {"url": base + "/api/pair", "method": "POST", "body": {"code": "XXXXX-XXXXX"}}},
            "permissions": sorted(connections.PERMISSIONS),
            "tls": ({"private_ca": base + "/.well-known/atma/ca.pem", "fingerprint": fingerprint(ca.read_text())}
                    if ca else {"private_ca": None})}
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


async def well_known_ca(request: Request):
    ca = ca_file()
    if not ca:
        return JSONResponse({"error": "This bridge uses a publicly trusted certificate"}, status_code=404)
    from starlette.responses import Response
    return Response(ca.read_text(), media_type="application/x-pem-file")


class Throttle:
    """Refuse pairing attempts after too many failures: per client address and in total, per window."""

    def __init__(self, per_client=10, total=60, window=60.0, clock=time.monotonic):
        self.per_client, self.total, self.window, self.clock = per_client, total, window, clock
        self.failures = deque()
        self.lock = threading.Lock()

    def _trim(self):
        cutoff = self.clock() - self.window
        while self.failures and self.failures[0][0] < cutoff:
            self.failures.popleft()

    def blocked(self, client):
        with self.lock:
            self._trim()
            mine = sum(1 for _, who in self.failures if who == client)
            return mine >= self.per_client or len(self.failures) >= self.total

    def failed(self, client):
        with self.lock:
            self.failures.append((self.clock(), client))


PAIRING = Throttle()


def _client_address(request: Request):
    # Behind a tunnel every request comes from the proxy; it forwards the caller's address.
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "unknown")


async def rest_pair(request: Request):
    client = _client_address(request)
    headers = {"Cache-Control": "no-store"}
    if PAIRING.blocked(client):
        return JSONResponse({"error": "Too many pairing attempts. Wait a minute."}, status_code=429,
                            headers={**headers, "Retry-After": "60"})
    try:
        code = str((await _body(request)).get("code") or "")
        paired = await asyncio.to_thread(connections.redeem, code)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers=headers)
    except PermissionError as exc:
        PAIRING.failed(client)
        return JSONResponse({"error": str(exc)}, status_code=400, headers=headers)
    base = _base_url(request)
    return JSONResponse({**jsonable_encoder(paired), "mcp_url": base + "/mcp", "rest_base": base + "/api"},
                        status_code=201, headers=headers)


def rest_routes():
    return [
        Route("/.well-known/atma", well_known, methods=["GET"]),
        Route("/.well-known/atma/ca.pem", well_known_ca, methods=["GET"]),
        Route("/api/pair", rest_pair, methods=["POST"]),
        Route("/api/whoami", rest_whoami, methods=["GET"]),
        Route("/api/tasks", rest_list_tasks, methods=["GET"]),
        Route("/api/tasks", rest_create_task, methods=["POST"]),
        Route("/api/tasks/{task_id:int}/complete", rest_complete_task, methods=["POST"]),
        Route("/api/preview", rest_preview, methods=["GET"]),
        Route("/api/completions", rest_list_completions, methods=["GET"]),
        Route("/api/completions/{completion_id:int}/confirm", rest_confirm_completion, methods=["POST"]),
    ]


# The app: its build served from the bridge, and the browser origins allowed to call /api.

APP_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; connect-src 'self' https: http://localhost:* "
                                "http://127.0.0.1:* http://[::1]:*; img-src 'self' data:; "
                                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def app_dir(env=None):
    """The built app to serve at /app/: ATMA_APP_DIR, else web/dist in this checkout if it was built."""
    env = os.environ if env is None else env
    explicit = env.get("ATMA_APP_DIR")
    directory = Path(explicit) if explicit else ROOT / "web" / "dist"
    if (directory / "index.html").is_file():
        return directory
    if explicit:
        raise ValueError(f"ATMA_APP_DIR has no index.html: {explicit}")
    return None


def app_origins(raw):
    """Browser origins (comma-separated) allowed to call /api: scheme://host[:port], nothing more.
    A desktop or mobile shell has its own origin (tauri://localhost, http://tauri.localhost)."""
    origins = [o.strip().rstrip("/") for o in (raw or "").split(",") if o.strip()]
    for value in origins:
        url = urlsplit(value)
        if (url.scheme not in ("https", "http", "tauri") or not url.hostname or url.path or url.query
                or url.fragment or url.username is not None or value == "*"):
            raise ValueError(f"ATMA_APP_ORIGINS takes origins like https://app.example.org, not {value!r}")
        if url.scheme == "http" and url.hostname not in (*LOOPBACK, "tauri.localhost"):
            raise ValueError(f"An http:// app origin must be on this machine: {value!r}")
    return origins


class AppFiles:
    """The built app, with the headers a page holding a credential should have. index.html and the
    service worker are revalidated on every load, so an update reaches the app at once."""

    def __init__(self, directory):
        self.files = StaticFiles(directory=directory, html=True)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        fresh = path.endswith(("/", ".html", "sw.js", ".webmanifest"))

        async def with_headers(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                for name, value in APP_HEADERS.items():
                    headers.append((name.lower().encode(), value.encode()))
                hashed = "/assets/" in path and not fresh  # Vite puts a content hash in these names
                headers.append((b"cache-control", b"public, max-age=31536000, immutable" if hashed else b"no-cache"))
            await send(message)
        await self.files(scope, receive, with_headers)


def http_app(server, env=None):
    """The authenticated HTTP app: MCP at /mcp, the REST surface under /api, and the app at /app/."""
    env = os.environ if env is None else env
    app = server.streamable_http_app()
    app.router.routes.extend(rest_routes())
    built = app_dir(env)
    if built:
        app.router.routes.append(Route(APP_PREFIX, lambda request: RedirectResponse(APP_PREFIX + "/"), methods=["GET"]))
        app.router.routes.append(Mount(APP_PREFIX, app=AppFiles(built)))
    app.add_middleware(Authenticate)
    origins = app_origins(env.get("ATMA_APP_ORIGINS"))
    if origins:  # outermost, so a preflight is answered before Authenticate asks for a credential
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                           allow_methods=["GET", "POST", "PATCH"],
                           allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
                           expose_headers=["Retry-After"], max_age=600)
    return app


def listen_settings(env=None):
    """Where the HTTP bridge listens. Anything beyond loopback must use TLS and name its URLs."""
    env = os.environ if env is None else env
    host = (env.get("ATMA_BIND_HOST") or "127.0.0.1").strip()
    cert, key = env.get("ATMA_TLS_CERT") or None, env.get("ATMA_TLS_KEY") or None
    if bool(cert) != bool(key):
        raise ValueError("Set both ATMA_TLS_CERT and ATMA_TLS_KEY, or neither")
    if host not in LOOPBACK:
        if not cert:
            raise ValueError("Serving beyond this machine needs TLS: set ATMA_TLS_CERT and ATMA_TLS_KEY")
        if not public_urls(env.get("ATMA_PUBLIC_URL")):
            raise ValueError("Set ATMA_PUBLIC_URL to the https://HOST:PORT/mcp URL(s) clients use")
    for path in filter(None, (cert, key)):
        if not Path(path).is_file():
            raise ValueError(f"TLS file not found: {path}")
    return dict(host=host, port=int(env.get("ATMA_PORT", "8765")), ssl_certfile=cert, ssl_keyfile=key)


def serve(transport):
    server = build_server(os.environ.get("ATMA_PUBLIC_URL"))
    if transport == "stdio":
        connections.read_identity(token())
        server.run(transport="stdio")
    elif transport == "streamable-http":
        import uvicorn
        uvicorn.run(http_app(server), **listen_settings())
    else:
        raise ValueError("Choose stdio or streamable-http")
