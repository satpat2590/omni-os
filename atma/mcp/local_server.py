"""MCP for one installed Omni owner. stdio and HTTP use the same domain commands."""
import asyncio
import os
import sys
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"atma/api"))
from main import complete_task_record, fetch_tasks, fetch_completion_rows, transform_completion_rows
from utils import change_feed, connections, governance
from utils.data import CompletionData, TaskCreate
from utils.routines import Routine

http_token = ContextVar("atma_http_token", default=None)
RequestId = Annotated[str, Field(min_length=1, max_length=180)]
Title = Annotated[str, Field(min_length=1, max_length=255)]


class TaskFields(BaseModel):
    """Omit fields to keep them. Clear a routine or manual tag with explicit null."""
    model_config = ConfigDict(extra="forbid")
    title: Title | None = None
    description: str | None = None
    routine: Routine | None = None
    tag_id: int | None = None


def token():
    incoming = http_token.get()
    if incoming is not None:
        return incoming
    credential = os.environ.get("ATMA_CONNECTION_FILE")
    if not credential:
        raise PermissionError("Set ATMA_CONNECTION_FILE to this client's private credential file")
    return Path(credential).read_text().strip()


class Authenticate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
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


def build_server(public_url=None):
    hosts = ["localhost:*","127.0.0.1:*","[::1]:*"]
    origins = ["http://localhost:*","http://127.0.0.1:*","http://[::1]:*"]
    if public_url:
        url = urlsplit(public_url)
        if (url.scheme != "https" or not url.hostname or url.path != "/mcp" or url.username is not None
                or url.query or url.fragment):
            raise ValueError("Use the exact external HTTPS URL ending in /mcp")
        hosts.append(url.netloc)
        origins.append("https://" + url.netloc)
    server = FastMCP("Atma", instructions="Use stable request IDs for writes. Confirm the intended activity before logging it.",
                     stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(
                         enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins))

    @server.tool()
    def atma_whoami() -> dict[str, Any]:
        """Return this connection's identity and granted permissions."""
        return dict(connections.read_identity(token()))

    @server.tool()
    def atma_list_active_tasks() -> list[dict[str, Any]]:
        """List the owner's active tasks, including routine quotas and check-in availability."""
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
    def atma_create_task(request_id: RequestId, title: Title, description: str | None = None,
                         routine: Routine | None = None, tag_id: int | None = None) -> dict[str, Any]:
        """Create an owner task with automatic tagging or a selected tag."""
        draft = TaskCreate(title=title, description=description, routine=routine, tag_id=tag_id)
        return connections.command(token(), "manage", request_id, "create", draft.model_dump(mode="json"),
                                   lambda cur: governance.create(draft, connections.owner_id(), connections.owner_id(), cursor=cur))

    def edit(request_id, task_id, changes, operation):
        def apply(cur):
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
        """Update selected fields. An explicit null tag_id restores automatic classification."""
        values = {key:getattr(changes,key) for key in changes.model_fields_set}
        if not values or ("title" in values and not (values["title"] or "").strip()):
            raise ValueError("Supply changed fields and a nonempty title")
        return edit(request_id, task_id, values, "update")

    @server.tool()
    def atma_archive_task(request_id: RequestId, task_id: int) -> dict[str, Any]:
        """Remove a task from the active list and preserve its completion history."""
        return edit(request_id, task_id, {"is_active": False}, "archive")

    @server.tool()
    def atma_complete_task(request_id: RequestId, task_id: int, notes: str = "") -> dict[str, Any]:
        """Log a confirmed check-in. A retry with the same ID returns the original receipt."""
        return connections.command(token(), "check_in", request_id, "complete", {"task_id":task_id,"notes":notes},
                                   lambda cur: complete_task_record(task_id, CompletionData(notes=notes),
                                                                    cursor=cur, owner=connections.owner_id()))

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


def serve(transport):
    server = build_server(os.environ.get("ATMA_PUBLIC_URL"))
    if transport == "stdio":
        connections.read_identity(token())
        server.run(transport="stdio")
    elif transport == "streamable-http":
        import uvicorn
        app = server.streamable_http_app()
        app.add_middleware(Authenticate)
        uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("ATMA_PORT","8765")))
    else:
        raise ValueError("Choose stdio or streamable-http")
