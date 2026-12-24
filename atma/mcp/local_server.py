"""MCP for one installed Omni owner. stdio and HTTP use the same domain commands.

Over HTTP the same listener also answers a REST surface under ``/api`` for scripts, harnesses and
app clients that don't speak MCP: every MCP tool has a REST twin, described by the OpenAPI document
at ``/api/openapi.json``. Both use the per-connection credentials from ``atma_agent.py grant``, or
ones a client obtains itself by redeeming a pairing code (``atma_agent.py invite``, ``POST
/api/pair``). ``/.well-known/atma`` describes the bridge to a client that is setting itself up.

The Atma app (``web/``) is one such client. The bridge serves its build at ``/app/`` (``ATMA_APP_DIR``,
else ``web/dist`` once built); served from elsewhere, its origin must pass the CORS allowlist.
"""
import asyncio
import hashlib
import importlib.util
import inspect
import os
import ssl
import sys
import threading
import time
import uuid
from collections import deque
from contextvars import ContextVar
from datetime import date, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi.encoders import jsonable_encoder
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic.json_schema import models_json_schema
from starlette.datastructures import QueryParams
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Match, Mount, Route
from starlette.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"atma/api"))
_MCP_DIR = str(Path(__file__).resolve().parent)
if _MCP_DIR not in sys.path:
    sys.path.insert(0, _MCP_DIR)
import exam_routes
import host_routes


def _load_web_build():
    """The stdlib rebuild helper, loaded by path so ``scripts/`` is not on ``sys.path``."""
    path = ROOT / "scripts" / "web_build.py"
    spec = importlib.util.spec_from_file_location("omni_web_build", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


web_build = _load_web_build()
from main import (
    build_skill_tree_node_detail,
    build_skill_tree_payload,
    complete_task_record,
    fetch_completion_rows,
    fetch_tasks,
    transform_completion_rows,
)
from utils import change_feed, connections, dokim, dokim_rules, dokim_runner, external_actions, governance, plugins, web_auth
from fastapi import HTTPException
from utils.data import CompletionData, CompletionEvidence, TaskCreate
from utils.router import tag_paths_for
from utils.routines import Routine
from utils import agenda

http_token = ContextVar("atma_http_token", default=None)
RequestId = Annotated[str, Field(min_length=1, max_length=180)]
Title = Annotated[str, Field(min_length=1, max_length=255)]
CardTitle = Annotated[str, Field(min_length=1, max_length=200)]
# auto: Odin decides growth or errand, and schedule words ("3x a week") make a routine.
# task / routine: growth, linked to the Soul Tree. errand: no Soul Tree tag and no points.
Kind = Literal["auto", "task", "routine", "errand"]
Limit = Annotated[int, Field(ge=1, le=100)]
Offset = Annotated[int, Field(ge=0)]
Revision = Annotated[int, Field(ge=0)]
WaitSeconds = Annotated[int, Field(ge=0, le=25)]
ReviewStatus = Literal["open", "reviewed", "planned", "embedded", "dismissed"]
LOOPBACK = ("127.0.0.1", "::1", "localhost")
# Reachable without a credential: what a new client needs to set itself up, and nothing else.
PUBLIC_PATHS = (
    "/.well-known/atma",
    "/.well-known/atma/ca.pem",
    "/api/pair",
    "/api/auth/status",
    "/api/auth/login",
    "/api/openapi.json",
)
# The app's own files are public too: it holds no data until it pairs, and every /api call it makes
# carries its credential.
APP_PREFIX = "/app"
DISCOVERY_VERSION = 1
API_VERSION = "1.0.0"


def _release(root=ROOT):
    """The Omni release this checkout is (VERSION at the repo root), or None without one."""
    try:
        return (root / "VERSION").read_text().strip() or None
    except OSError:
        return None


RELEASE = _release()


class TaskFields(BaseModel):
    """Omit fields to keep them. Clear a routine, manual tag, or verification rule with explicit null."""
    model_config = ConfigDict(extra="forbid")
    title: Title | None = None
    description: str | None = None
    routine: Routine | None = None
    scheduled_on: date | None = None
    due_date: AwareDatetime | None = None
    tag_id: int | None = None
    kind: Literal["task", "routine", "errand"] | None = None
    verification: dict[str, Any] | None = None

    @field_validator("verification")
    @classmethod
    def check_verification(cls, v):
        return dokim_rules.validate_task_verification(v)


class NewTask(BaseModel):
    """The body of ``POST /api/tasks``."""
    model_config = ConfigDict(extra="forbid")
    title: Title
    description: str | None = None
    kind: Kind | None = None
    routine: Routine | None = None
    scheduled_on: date | None = None
    due_date: AwareDatetime | None = None
    tag_id: int | None = None
    verification: dict[str, Any] | None = None
    request_id: RequestId | None = None

    @field_validator("verification")
    @classmethod
    def check_verification(cls, v):
        return dokim_rules.validate_task_verification(v)


class CheckIn(BaseModel):
    """The body of ``POST /api/tasks/{id}/complete``. Every field is optional.

    ``occurred_at`` is the moment the activity happened, carried by clients that queue a check-in
    while offline and replay it later so the completion lands on its original routine day. Omit it
    (older clients) and the bridge records now."""
    notes: str | None = ""
    quality: Annotated[int, Field(ge=1, le=5)] | None = None
    evidence: CompletionEvidence | None = None
    request_id: RequestId | None = None
    occurred_at: datetime | None = None


class Retry(BaseModel):
    """The optional body of ``POST /api/tasks/{id}/archive``."""
    request_id: RequestId | None = None


class QueryModel(BaseModel):
    """Query models refuse fields they do not declare.

    A parameter the route does not know is a 422, not a silent no-op. Routes with no
    filters use ``EmptyQuery``.
    """
    model_config = ConfigDict(extra="forbid")


class EmptyQuery(QueryModel):
    """A route that accepts no query string."""


class CalendarQuery(QueryModel):
    start: date
    days: int = Field(default=7, ge=1, le=42)
    timezone: str = "UTC"


class CompletionsQuery(QueryModel):
    """``GET /api/completions``: newest first. ``task_id`` keeps one task's history."""
    limit: Limit = 20
    offset: Offset = 0
    task_id: Annotated[int, Field(ge=1)] | None = None


class ProgressQuery(QueryModel):
    """``GET /api/progress``: omit after for a snapshot, then pass its revision back to wait."""
    after: Revision | None = None
    seconds: WaitSeconds = 20


class PreviewQuery(QueryModel):
    """``GET /api/preview``: how a title would be filed. ``title`` may be empty; the handler says so."""
    title: str = ""
    description: str | None = None


class ExternalActionCreate(BaseModel):
    """The body of ``POST /api/external-actions``."""
    model_config = ConfigDict(extra="forbid")
    service: Annotated[str, Field(min_length=1, max_length=100)]
    action: Annotated[str, Field(min_length=1, max_length=100)]
    summary: Annotated[str, Field(min_length=1, max_length=1000)]
    occurred_at: str | None = None
    task_id: Annotated[int, Field(ge=1)] | None = None
    external_ref: Annotated[str, Field(max_length=500)] | None = None
    gap_category: Annotated[str, Field(max_length=100)] | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    request_id: RequestId | None = None


class ExternalActionsQuery(QueryModel):
    """``GET /api/external-actions``: newest first."""
    service: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    review_status: ReviewStatus | None = None
    gap_category: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    since: str | None = None
    limit: Limit = 50


class PluginRecordsQuery(QueryModel):
    """``GET /api/plugins/{plugin_id}/records``: normalized telemetry records, newest first.

    ``stream`` is the provider stream (``cycles``, ``workouts``), not ``record_type``.
    """
    record_type: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    stream: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    since: str | None = None
    limit: Limit = 50

    @field_validator("stream")
    @classmethod
    def nonempty_stream(cls, value):
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("stream must be a non-empty string")
        return cleaned


class PluginConfigUpdateBody(BaseModel):
    """Body of ``PUT /api/plugins/{plugin_id}/config`` (non-secret settings only)."""
    model_config = ConfigDict(extra="forbid")
    streams: list[Annotated[str, Field(min_length=1, max_length=64)]] | None = None
    poll_schedule: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    options: dict[str, Any] | None = None
    enabled: bool | None = None


class TaskVerificationBody(BaseModel):
    """The body of ``PUT /api/tasks/{task_id}/verification``. Pass null to clear."""
    model_config = ConfigDict(extra="forbid")
    verification: dict[str, Any] | None = None
    request_id: RequestId | None = None

    @field_validator("verification")
    @classmethod
    def check_verification(cls, v):
        return dokim_rules.validate_task_verification(v)


ReclassifyAction = Literal["set", "clear", "resuggest", "accept"]


class ReclassifyBody(BaseModel):
    """The body of ``POST /api/tasks/{task_id}/classification``. Works on archived tasks.

    set links tag_id; clear removes the Soul Tree node (unclassified); resuggest classifies the
    current title and description again; accept links the pending suggestion at index."""
    model_config = ConfigDict(extra="forbid")
    action: ReclassifyAction
    tag_id: Annotated[int, Field(ge=1)] | None = None
    index: Annotated[int, Field(ge=0, le=20)] = 0
    request_id: RequestId | None = None


class DokimRunBody(BaseModel):
    """The optional body of ``POST /api/dokim/run``."""
    model_config = ConfigDict(extra="forbid")
    provider_id: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    task_id: Annotated[int, Field(ge=1)] | None = None
    proactive: bool = True
    dry_run: bool = False
    force_due: bool = False
    request_id: RequestId | None = None


class SkillTreeQuery(QueryModel):
    """``GET /api/skill-tree``: optional credit filter for effective points."""
    credit: Literal["all", "trusted", "verified"] = "all"


class SkillTreeDetailQuery(QueryModel):
    """``GET /api/skill-tree/nodes/{tag_id}`` and ``/api/skill-tree/categories/{category}``."""
    credit: Literal["all", "trusted", "verified"] = "all"
    limit: Limit = 30


BoardStatusFilter = Literal["all", "open", "backlog", "ready", "in_progress", "review", "blocked",
                            "done", "dropped"]


class BoardListQuery(QueryModel):
    """``GET /api/board``: cards by status, scope, domain and label. Defaults to every status."""
    status: BoardStatusFilter = "all"
    scope: Literal["base", "instance"] | None = None
    domain: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    label: Annotated[str, Field(min_length=1, max_length=60)] | None = None


class BoardCardCreate(BaseModel):
    """The body of ``POST /api/board``. The connection's name is the card's board identity."""
    model_config = ConfigDict(extra="forbid")
    title: CardTitle
    body: str = ""
    scope: Literal["base", "instance"] = "base"
    priority: Annotated[int, Field(ge=1, le=5)] = 3
    status: Literal["backlog", "ready"] = "backlog"
    domain: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    labels: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    request_id: RequestId | None = None


class BoardCommentBody(BaseModel):
    """The body of ``POST /api/board/{card_id}/comments``."""
    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, Field(min_length=1)]
    request_id: RequestId | None = None


WebUserRole = Literal["owner", "viewer"]


class WebLoginBody(BaseModel):
    """The body of ``POST /api/auth/login``."""
    model_config = ConfigDict(extra="forbid")
    username: Annotated[str, Field(max_length=120)]
    password: Annotated[str, Field(max_length=1024)]
    device: Annotated[str, Field(max_length=64)] | None = None


class WebUserUpsertBody(BaseModel):
    """The body of ``POST /api/auth/users``."""
    model_config = ConfigDict(extra="forbid")
    username: Annotated[str, Field(min_length=2, max_length=120)]
    password: Annotated[str, Field(min_length=8, max_length=1024)]
    role: WebUserRole = "viewer"
    display_name: Annotated[str, Field(max_length=120)] = ""


class NotFound(LookupError):
    """An unknown task, or one this owner can't see or change. REST answers 404."""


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
    args = draft.model_dump(mode="json")
    if args["scheduled_on"] is None:
        del args["scheduled_on"]  # Keep pre-calendar idempotency fingerprints.
    return connections.command(credential, "manage", request_id, "create", args,
                               lambda cur, identity: governance.create(
                                   draft, owner, owner, cursor=cur,
                                   reporter=f"connection:{identity['id']}"))


def complete_task(credential, request_id, task_id, notes="", source="mcp", quality=None,
                  evidence: CompletionEvidence | None = None, occurred_at: datetime | None = None):
    """Check in as this connection: the completion records the channel, the connection (its id and
    the name it had when it acted) and any evidence offered.

    ``occurred_at`` back-dates the completion to when the activity happened; a client that queued a
    check-in offline replays it with its original occurrence time, so the day (and the routine's
    quota) is decided in the routine's home time zone, not at replay time. It is part of the
    idempotency fingerprint, so the same request ID with a different time is a different command."""
    data = CompletionData(notes=notes, quality=quality, evidence=evidence)
    args = {"task_id":task_id, "notes":notes}
    if quality is not None:
        args["quality"] = quality
    if evidence is not None:
        args["evidence"] = evidence.model_dump(mode="json", exclude_none=True)
    if occurred_at is not None:
        args["occurred_at"] = occurred_at.isoformat()
    receipt = connections.command(credential, "check_in", request_id, "complete", args,
                                  lambda cur, identity: complete_task_record(
                                      task_id, data, cursor=cur, owner=connections.owner_id(),
                                      source=source, connection_id=identity["id"],
                                      actor={"kind":"connection", "connection_id":str(identity["id"]),
                                             "name":identity["name"]},
                                      at=occurred_at))
    exam_routes.settle(task_id)  # an exam taken earlier today may already prove it
    return receipt


def preview_task(title, description=None):
    """What capture would decide, without writing: kind, schedule, and the Soul Tree suggestions."""
    return governance.preview(title, description, None)


# The rest of the commands MCP and REST share. Reads check the credential can read; writes go
# through connections.command, which checks their own permission and keeps the receipt.

def list_tasks(credential):
    connections.read_identity(credential)
    return fetch_tasks(active_only=True, owner_id=connections.owner_id())


def list_tags(credential):
    from utils.daily import tag_paths
    connections.read_identity(credential)
    return tag_paths()


def get_task(credential, task_id):
    connections.read_identity(credential)
    tasks = fetch_tasks(owner_id=connections.owner_id(), task_id=task_id)
    if not tasks:
        raise NotFound("Unknown task")
    task = tasks[0]
    # One task: include the spec history. Lists stay at the current version number.
    from utils import rule_versions
    from utils.db import db
    task["verification_history"] = rule_versions.history_for_task(task["id"])
    with db.cursor() as cur:
        task["classification_history"] = governance.history(cur, task["id"])
        task["soul_tree_paths"] = tag_paths_for(cur, governance.linked_tags(cur, task["id"]))
    return task


def list_completions(credential, limit=20, offset=0, task_id=None):
    connections.read_identity(credential)
    return transform_completion_rows(
        fetch_completion_rows(limit, offset, owner_id=connections.owner_id(), task_id=task_id)
    )


def edit_task(credential, request_id, task_id, changes, operation):
    def apply(cur, identity):
        result = governance.edit(
            task_id, changes, owner=connections.owner_id(), cursor=cur,
            reporter=f"connection:{identity['id']}",
        )
        if not result:
            raise NotFound("Unknown or archived task")
        return result
    args = {"task_id":task_id, **changes}
    if changes.get("routine"):
        args["routine"] = changes["routine"].model_dump()
    return connections.command(credential, "manage", request_id, operation, jsonable_encoder(args), apply)


def update_task(credential, request_id, task_id, changes: TaskFields):
    """Only the fields the caller set change; an explicit null clears a routine or manual tag."""
    values = {key:getattr(changes,key) for key in changes.model_fields_set}
    if not values or ("title" in values and not (values["title"] or "").strip()):
        raise ValueError("Supply changed fields and a nonempty title")
    return edit_task(credential, request_id, task_id, values, "update")


def archive_task(credential, request_id, task_id):
    return edit_task(credential, request_id, task_id, {"is_active": False}, "archive")


def reclassify_task(credential, request_id, task_id, action, tag_id=None, index=0):
    """Set, clear or re-suggest a task's Soul Tree node, archived or not. Needs manage, not confirm."""
    def apply(cur, identity):
        result = governance.reclassify(task_id, action, tag_id=tag_id, index=index, owner=connections.owner_id(),
                                       cursor=cur, actor=f"connection:{identity['id']}")
        if not result:
            raise NotFound("Unknown task")
        return result
    args = {"task_id": task_id, "action": action, "tag_id": tag_id, "index": index}
    return connections.command(credential, "manage", request_id, "reclassify", args, apply)


def confirm_completion(credential, request_id, completion_id):
    """Confirm, for the owner, a completion Dokim left waiting for them. Needs the confirm permission."""
    def apply(cur, identity):
        try:
            return dokim.confirm(cur, completion_id, owner=connections.owner_id(), actor=f"connection:{identity['id']}")
        except dokim.NotPending:
            raise
        except LookupError as exc:
            raise NotFound(str(exc))
    return connections.command(credential, "confirm", request_id, "confirm", {"completion_id": completion_id}, apply)


def log_external_action(credential, request_id, entry: ExternalActionCreate):
    """Record an off-Atma action performed on an external service. Needs the log_external permission."""
    args = entry.model_dump(mode="json", exclude={"request_id"})

    def apply(cur, identity):
        try:
            return external_actions.log_external_action(
                owner_id=connections.owner_id(),
                connection_id=str(identity["id"]),
                connection_name=identity["name"],
                service=entry.service,
                action=entry.action,
                summary=entry.summary,
                occurred_at=entry.occurred_at,
                task_id=entry.task_id,
                external_ref=entry.external_ref,
                gap_category=entry.gap_category,
                payload=entry.payload,
                cursor=cur,
            )
        except LookupError as exc:
            raise NotFound(str(exc))

    return connections.command(credential, "log_external", request_id, "log_external_action", args, apply)


def list_external_actions(credential, service=None, review_status=None, gap_category=None,
                          since=None, limit=50):
    connections.read_identity(credential)
    return external_actions.list_external_actions(
        owner_id=connections.owner_id(),
        service=service,
        review_status=review_status,
        gap_category=gap_category,
        since=since,
        limit=limit,
    )


def list_plugins_api(credential):
    connections.read_identity(credential)
    return plugins.list_plugin_configs(owner_id=connections.owner_id())


def _find_plugin_config(owner_id: int, plugin_id: str):
    for item in plugins.list_plugin_configs(owner_id=owner_id):
        if item["plugin_id"] == plugin_id:
            return item
    raise LookupError(f"unknown plugin {plugin_id!r}")


def list_plugin_contracts_api(credential):
    connections.read_identity(credential)
    return plugins.list_plugin_data_contracts()


def get_plugin_contract_api(credential, plugin_id):
    connections.read_identity(credential)
    return plugins.get_plugin_data_contract(plugin_id)


def _require_manage(credential):
    ident = connections.read_identity(credential)
    if "manage" not in ident.get("permissions", ()):
        raise PermissionError("Connection is unavailable or lacks this permission")
    return ident


def _require_owner_permissions(credential):
    """Require both ``manage`` and ``confirm`` (owner-only accounts and owner apps)."""
    ident = connections.read_identity(credential)
    perms = set(ident.get("permissions", ()))
    if not {"manage", "confirm"} <= perms:
        raise PermissionError("Connection is unavailable or lacks owner permissions")
    return ident


def logout_connection_api(credential):
    ident = connections.read_identity(credential)
    connections.revoke_connection(ident["id"])
    return {"revoked": True, "connection_id": str(ident["id"])}


def list_web_users_api(credential):
    _require_owner_permissions(credential)
    return web_auth.list_web_users()


def upsert_web_user_api(credential, username, password, role="viewer", display_name=""):
    _require_owner_permissions(credential)
    return web_auth.upsert_web_user(username, password, role=role, display_name=display_name)


def disable_web_user_api(credential, username):
    _require_owner_permissions(credential)
    cleaned = (username or "").strip().lower()
    if not web_auth.disable_web_user(cleaned, protect_last_owner=True):
        raise NotFound(f"Unknown web user: {username}")
    return {"disabled": True, "username": cleaned}


def list_connections_api(credential):
    ident = connections.read_identity(credential)
    current_id = str(ident["id"])
    rows = connections.list_connections_summary()
    return [{**row, "is_current": row["id"] == current_id} for row in rows]


def revoke_connection_api(credential, connection_id):
    ident = _require_owner_permissions(credential)
    target = (connection_id or "").strip()
    if target.lower() == str(ident["id"]).lower():
        raise ValueError("Cannot revoke your current connection here; use POST /api/auth/logout instead")
    try:
        return connections.revoke_connection(target)
    except LookupError as exc:
        raise NotFound(str(exc)) from None


def configure_plugin_api(credential, plugin_id, streams=None, poll_schedule=None, options=None, enabled=None):
    _require_manage(credential)
    owner_id = connections.owner_id()
    plugins.configure_plugin(
        plugin_id,
        owner_id=owner_id,
        streams=streams,
        poll_schedule=poll_schedule,
        options=options,
    )
    if enabled is True:
        plugins.enable_plugin(plugin_id, owner_id=owner_id)
    elif enabled is False:
        plugins.disable_plugin(plugin_id, owner_id=owner_id)
    return _find_plugin_config(owner_id, plugin_id)


def enable_plugin_api(credential, plugin_id):
    _require_manage(credential)
    owner_id = connections.owner_id()
    plugins.enable_plugin(plugin_id, owner_id=owner_id)
    return _find_plugin_config(owner_id, plugin_id)


def disable_plugin_api(credential, plugin_id):
    _require_manage(credential)
    owner_id = connections.owner_id()
    plugins.disable_plugin(plugin_id, owner_id=owner_id)
    return _find_plugin_config(owner_id, plugin_id)


def check_plugin_health_api(credential, plugin_id):
    _require_manage(credential)
    return plugins.check_plugin_health(plugin_id, owner_id=connections.owner_id())


def read_plugin_health_api(credential, plugin_id):
    """Stored health for a read-scoped connection. Does not check, sync, or write."""
    connections.read_identity(credential)
    return plugins.read_plugin_health(plugin_id, owner_id=connections.owner_id())


def list_plugin_records_api(credential, plugin_id, record_type=None, since=None, limit=50, stream=None):
    connections.read_identity(credential)
    return plugins.list_plugin_records(
        plugin_id,
        owner_id=connections.owner_id(),
        record_type=record_type,
        stream=stream,
        since=since,
        limit=limit,
    )


def list_dokim_providers_api(credential):
    connections.read_identity(credential)
    return dokim.list_providers(owner_id=connections.owner_id())


def get_skill_tree_api(credential, credit: Literal["all", "trusted", "verified"] = "all"):
    connections.read_identity(credential)
    return build_skill_tree_payload(credit=credit, owner_id=connections.owner_id())


def get_skill_tree_node_api(
    credential,
    tag_id: int,
    credit: Literal["all", "trusted", "verified"] = "all",
    limit: int = 30,
):
    connections.read_identity(credential)
    detail = build_skill_tree_node_detail(
        tag_id=int(tag_id),
        credit=credit,
        owner_id=connections.owner_id(),
        limit=limit,
    )
    if detail is None:
        raise NotFound("Unknown tag")
    return detail


def get_skill_tree_category_api(
    credential,
    category: str,
    credit: Literal["all", "trusted", "verified"] = "all",
    limit: int = 30,
):
    connections.read_identity(credential)
    detail = build_skill_tree_node_detail(
        category=category,
        credit=credit,
        owner_id=connections.owner_id(),
        limit=limit,
    )
    if detail is None:
        raise NotFound("Unknown category")
    return detail


def list_assessments_api(credential, completion_id):
    connections.read_identity(credential)
    try:
        return dokim.list_assessments(completion_id, owner_id=connections.owner_id())
    except LookupError as exc:
        raise NotFound(str(exc))


def set_task_verification_api(credential, request_id, task_id, verification):
    validated = dokim_rules.validate_task_verification(verification)
    return edit_task(credential, request_id, task_id, {"verification": validated}, "set_verification")


def run_dokim_check_api(
    credential,
    request_id,
    *,
    provider_id=None,
    task_id=None,
    proactive=True,
    dry_run=False,
    force_due=False,
):
    args = {
        "provider_id": provider_id,
        "task_id": task_id,
        "proactive": bool(proactive),
        "dry_run": bool(dry_run),
        "force_due": bool(force_due),
    }

    def apply(_cur, _identity):
        return dokim_runner.run_dokim_checks(
            None,
            owner_id=connections.owner_id(),
            provider_id=provider_id,
            task_id=task_id,
            proactive=bool(proactive),
            dry_run=bool(dry_run),
            force_due=bool(force_due) or bool(provider_id),
        )

    return connections.command(credential, "manage", request_id, "run_dokim_check", args, apply)


async def wait_for_progress(credential, after=None, seconds=20):
    """A snapshot when after is None; otherwise wait up to seconds for a revision past it."""
    await asyncio.to_thread(connections.read_identity, credential)
    revision = await asyncio.to_thread(change_feed.wait, after, seconds)
    await asyncio.to_thread(connections.read_identity, credential)   # revoked while waiting?
    if revision == after:
        return {"revision":revision, "changed":False}
    tasks = await asyncio.to_thread(fetch_tasks, True, owner_id=connections.owner_id())
    return {"revision":revision, "changed":True, "tasks":tasks}


# ---- the shared development board (OMNI-241)

def _board_module():
    """Import Omni's board package lazily; an Atma-only install may not include core/."""
    path = str(ROOT / "core")
    if path not in sys.path:
        sys.path.insert(0, path)
    try:
        from omni_core import board as board_module
    except ImportError as exc:
        raise RuntimeError("The Omni board is not available in this checkout") from exc
    return board_module


def _board_error(exc):
    """A board refusal is a 400, except an unknown card, which is a 404 like an unknown task."""
    message = str(exc)
    return NotFound(message) if message.startswith("no card") else ValueError(message)


def _board_url():
    """The same resolver the core CLI uses: OMNI_BOARD_URL, or ``board not configured``."""
    board_module = _board_module()
    try:
        return board_module.dsn()
    except board_module.BoardError as exc:
        raise _board_error(exc) from None


def list_board_cards(credential, status="all", scope=None, domain=None, label=None):
    """Read cards. The default status is every status, so a client can dedupe against closed cards."""
    connections.read_identity(credential)
    board_module = _board_module()
    url = _board_url()
    statuses = {"all": board_module.STATUSES, "open": board_module.OPEN}.get(status, (status,))
    try:
        return board_module.Board(url).list(statuses=statuses, scope=scope, domain=domain, label=label)
    except board_module.BoardError as exc:
        raise _board_error(exc) from None


def get_board_card(credential, card_id):
    connections.read_identity(credential)
    board_module = _board_module()
    url = _board_url()
    try:
        return board_module.Board(url).show(card_id)
    except board_module.BoardError as exc:
        raise _board_error(exc) from None


def add_board_card(credential, request_id, title, body="", scope="base", priority=3, status="backlog",
                   domain=None, labels=None, metadata=None):
    """File a card as this connection: its name is the board agent identity, never chosen by the caller."""
    if not str(title).strip():
        raise ValueError("a board card needs a nonempty title")
    if isinstance(labels, str):
        labels = [labels]
    args = {
        "title": title,
        "body": body,
        "scope": scope,
        "priority": priority,
        "status": status,
        "domain": domain,
        "labels": list(labels or []),
        "metadata": metadata or {},
    }

    def apply(_cur, identity):
        board_module = _board_module()
        url = _board_url()
        try:
            board = board_module.Board(url, actor=identity["name"])
            cleaned_labels = board_module.validate_labels(labels or [])
            if domain is not None:
                domain_value = board_module.validate_domain(domain)
                vocabulary = board.vocabulary()
                if domain_value not in vocabulary["domains"]:
                    raise ValueError(
                        f"domain {domain_value!r} is not in use on the board; use one of: "
                        + ", ".join(vocabulary["domains"])
                    )
            else:
                domain_value = None
                vocabulary = board.vocabulary() if cleaned_labels else None
            if cleaned_labels:
                vocabulary = vocabulary or board.vocabulary()
                unknown = [label for label in cleaned_labels if label not in vocabulary["labels"]]
                if unknown:
                    raise ValueError(
                        "label(s) not in use on the board: " + ", ".join(unknown)
                        + "; use existing labels or omit labels"
                    )
            return board.add(
                title, body=body, scope=scope, priority=priority, status=status, domain=domain_value,
                labels=cleaned_labels, metadata=metadata,
            )
        except board_module.BoardError as exc:
            raise _board_error(exc) from None

    return connections.command(credential, "manage", request_id, "board_add", args, apply)


def comment_on_board_card(credential, request_id, card_id, text):
    if not str(text).strip():
        raise ValueError("write something")
    args = {"card_id": int(card_id), "text": text}

    def apply(_cur, identity):
        board_module = _board_module()
        url = _board_url()
        try:
            return board_module.Board(url, actor=identity["name"]).comment(card_id, text)
        except board_module.BoardError as exc:
            raise _board_error(exc) from None

    return connections.command(credential, "manage", request_id, "board_comment", args, apply)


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
    server = FastMCP("Atma", instructions="Use stable request IDs for writes. Confirm the intended activity before logging it. "
                                         "Board reads need read; board writes need manage and use this connection's name as the board agent.",
                     stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(
                         enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins))
    # MCP serverInfo.version: the Omni release, not the mcp package's own version.
    server._mcp_server.version = RELEASE

    @server.tool()
    def atma_whoami() -> dict[str, Any]:
        """Return this connection's identity and granted permissions."""
        return dict(connections.read_identity(token()))

    @server.tool()
    def atma_list_active_tasks() -> list[dict[str, Any]]:
        """List the owner's active tasks, including kind, routine quotas and check-in availability."""
        return list_tasks(token())

    @server.tool()
    def atma_list_tags() -> list[dict[str, Any]]:
        """List available tags with their category and path for selecting an existing tag."""
        return list_tags(token())

    @server.tool()
    def atma_get_task(task_id: int) -> dict[str, Any]:
        """Read one owner task, including an archived task."""
        return get_task(token(), task_id)

    @server.tool()
    def atma_list_completed_tasks(
        limit: Limit = 20,
        offset: Offset = 0,
        task_id: Annotated[int, Field(ge=1)] | None = None,
    ) -> list[dict[str, Any]]:
        """Read check-in history and the original award and tag snapshots.

        Pass task_id to keep one task's history. Omit it for every task, newest first.
        """
        return list_completions(token(), limit, offset, task_id)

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

    @server.tool()
    def atma_update_task(request_id: RequestId, task_id: int, changes: TaskFields) -> dict[str, Any]:
        """Update selected fields. An explicit null tag_id restores automatic classification.
        kind refiles the task: errand drops its tags; task or routine reclassifies it as growth."""
        return update_task(token(), request_id, task_id, changes)

    @server.tool()
    def atma_reclassify_task(request_id: RequestId, task_id: int, action: ReclassifyAction,
                             tag_id: Annotated[int, Field(ge=1)] | None = None,
                             index: Annotated[int, Field(ge=0, le=20)] = 0) -> dict[str, Any]:
        """Change a task's Soul Tree node, including a completed or archived task, without unarchiving it.
        action set links tag_id (see atma_list_tags); clear removes the node (unclassified);
        resuggest classifies the current title and description again; accept links pending suggestion
        index. Its points move with it. Every change is kept in the task's classification_history."""
        return reclassify_task(token(), request_id, task_id, action, tag_id, index)

    @server.tool()
    def atma_archive_task(request_id: RequestId, task_id: int) -> dict[str, Any]:
        """Remove a task from the active list and preserve its completion history."""
        return archive_task(token(), request_id, task_id)

    @server.tool()
    def atma_complete_task(request_id: RequestId, task_id: int, notes: str = "",
                           quality: Annotated[int, Field(ge=1, le=5)] | None = None,
                           evidence: CompletionEvidence | None = None,
                           occurred_at: datetime | None = None) -> dict[str, Any]:
        """Log a confirmed check-in. A retry with the same ID returns the original receipt.
        When the activity came from a device or service (a Whoop or Apple Watch workout), pass
        evidence with its source and external_id (the workout's ID) and a short summary, plus
        meta such as duration_min: the same workout is never counted twice, and a task whose
        policy trusts that source records the completion as verified. A client replaying a
        check-in it queued offline passes occurred_at so it lands on its original routine day."""
        return complete_task(token(), request_id, task_id, notes, quality=quality, evidence=evidence,
                             occurred_at=occurred_at)

    @server.tool()
    def atma_confirm_completion(request_id: RequestId, completion_id: int) -> dict[str, Any]:
        """Confirm, as the owner, a check-in whose verdict is needs_owner: its credit becomes
        self_verified. Needs the confirm permission, which only the owner's own clients should hold."""
        return confirm_completion(token(), request_id, completion_id)

    @server.tool()
    async def atma_wait_for_progress(after: Revision | None = None, seconds: WaitSeconds = 20) -> dict[str, Any]:
        """First call returns a progress snapshot. Reuse revision to wait for committed changes."""
        return await wait_for_progress(token(), after, seconds)

    @server.tool()
    def atma_log_external_action(
        request_id: RequestId,
        service: Annotated[str, Field(min_length=1, max_length=100)],
        action: Annotated[str, Field(min_length=1, max_length=100)],
        summary: Annotated[str, Field(min_length=1, max_length=1000)],
        occurred_at: str | None = None,
        task_id: Annotated[int, Field(ge=1)] | None = None,
        external_ref: Annotated[str, Field(max_length=500)] | None = None,
        gap_category: Annotated[str, Field(max_length=100)] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Log an off-Atma action performed on an external service (calendar, email, notes, reminders)
        so the owner can review capability gaps for Atma. Requires the log_external permission and a
        stable request_id for idempotent retries."""
        entry = ExternalActionCreate(
            service=service,
            action=action,
            summary=summary,
            occurred_at=occurred_at,
            task_id=task_id,
            external_ref=external_ref,
            gap_category=gap_category,
            payload={} if payload is None else payload,
        )
        return log_external_action(token(), request_id, entry)

    @server.tool()
    def atma_list_external_actions(
        service: Annotated[str, Field(min_length=1, max_length=100)] | None = None,
        review_status: ReviewStatus | None = None,
        gap_category: Annotated[str, Field(min_length=1, max_length=100)] | None = None,
        since: str | None = None,
        limit: Limit = 50,
    ) -> list[dict[str, Any]]:
        """List logged off-Atma external actions, newest first. Requires the read permission."""
        return list_external_actions(
            token(),
            service=service,
            review_status=review_status,
            gap_category=gap_category,
            since=since,
            limit=limit,
        )

    @server.tool()
    def atma_list_plugins() -> list[dict[str, Any]]:
        """List available plugins and their non-secret status, Dokim compatibility, and health for this owner.
        Requires the read permission."""
        return list_plugins_api(token())

    @server.tool()
    def atma_list_plugin_records(
        plugin_id: Annotated[str, Field(min_length=1, max_length=64)],
        record_type: Annotated[str, Field(min_length=1, max_length=64)] | None = None,
        stream: Annotated[str, Field(min_length=1, max_length=64)] | None = None,
        since: str | None = None,
        limit: Limit = 50,
    ) -> list[dict[str, Any]]:
        """List normalized telemetry records ingested for a plugin, newest first.

        ``stream`` is the provider stream name (``cycles``, ``workouts``), not ``record_type``.
        Requires the read permission.
        """
        return list_plugin_records_api(
            token(),
            plugin_id=plugin_id,
            record_type=record_type,
            since=since,
            limit=limit,
            stream=stream,
        )

    @server.tool()
    def atma_list_exams() -> list[dict[str, Any]]:
        """List level exams (such as Japanese), the owner's tested level, scores per skill and past results.
        Only the owner can sit an exam, in the app. Requires the read permission."""
        return exam_routes.list_exams(token())

    @server.tool()
    def atma_list_dokim_providers() -> list[dict[str, Any]]:
        """List available Dokim verification providers (enabled & registered plugins plus built-in verifiers).
        Requires the read permission."""
        return list_dokim_providers_api(token())

    @server.tool()
    def atma_list_assessments(completion_id: Annotated[int, Field(ge=1)]) -> list[dict[str, Any]]:
        """List append-only Dokim verification assessments for a completion, newest first.
        Requires the read permission."""
        return list_assessments_api(token(), completion_id)

    @server.tool()
    def atma_set_task_verification(
        request_id: RequestId,
        task_id: Annotated[int, Field(ge=1)],
        verification: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Set or clear a task's Dokim verification policy/rules (pass null to clear).
        Requires the manage permission and a stable request_id for idempotent retries."""
        return set_task_verification_api(token(), request_id, task_id, verification)

    @server.tool()
    def atma_run_dokim_check(
        request_id: RequestId,
        provider_id: Annotated[str, Field(min_length=1, max_length=64)] | None = None,
        task_id: Annotated[int, Field(ge=1)] | None = None,
        proactive: bool = True,
        dry_run: bool = False,
        force_due: bool = False,
    ) -> dict[str, Any]:
        """Run Dokim corroboration checks and optional proactive auto-verification sweep.
        Requires the manage permission and a stable request_id for idempotent retries."""
        return run_dokim_check_api(
            token(),
            request_id,
            provider_id=provider_id,
            task_id=task_id,
            proactive=proactive,
            dry_run=dry_run,
            force_due=force_due,
        )

    @server.tool()
    def atma_get_skill_tree(
        credit: Literal["all", "trusted", "verified"] = "all",
    ) -> dict[str, Any]:
        """Return the owner's hierarchical Soul Tree with credit-segmented point rollups
        (points, verified_points, self_verified_points, unverified_points, verified_completions).
        Pass credit='all' (default), 'trusted', or 'verified' to filter effective points.
        Requires the read permission."""
        return get_skill_tree_api(token(), credit=credit)

    @server.tool()
    def atma_get_skill_tree_node(
        tag_id: Annotated[int, Field(ge=1)],
        credit: Literal["all", "trusted", "verified"] = "all",
        limit: Limit = 30,
    ) -> dict[str, Any]:
        """Return Soul Tree credit rollups, active tasks, and recent completions for one tag subtree.
        Requires the read permission."""
        return get_skill_tree_node_api(token(), tag_id=tag_id, credit=credit, limit=limit)

    @server.tool()
    def atma_get_skill_tree_category(
        category: Annotated[str, Field(min_length=1, max_length=64)],
        credit: Literal["all", "trusted", "verified"] = "all",
        limit: Limit = 30,
    ) -> dict[str, Any]:
        """Return Soul Tree credit rollups, active tasks, and recent completions for one category domain.
        Requires the read permission."""
        return get_skill_tree_category_api(token(), category=category, credit=credit, limit=limit)

    @server.tool()
    def board_list(status: BoardStatusFilter = "all",
                   scope: Literal["base", "instance"] | None = None,
                   domain: str | None = None,
                   label: str | None = None) -> list[dict[str, Any]]:
        """List the shared Omni development board. Defaults to every status, including done and
        dropped, so a caller can dedupe before filing. Pass status='open' for unfinished work, or
        one specific status. Optional scope, domain and label filters. Requires the read permission."""
        return list_board_cards(token(), status, scope, domain, label)

    @server.tool()
    def board_show(card_id: Annotated[int, Field(ge=1)]) -> dict[str, Any]:
        """Read one Omni board card, including its dependencies, blockers and event history.
        Requires the read permission."""
        return get_board_card(token(), card_id)

    @server.tool()
    def board_add(request_id: RequestId, title: CardTitle, body: str = "",
                  scope: Literal["base", "instance"] = "base",
                  priority: Annotated[int, Field(ge=1, le=5)] = 3,
                  status: Literal["backlog", "ready"] = "backlog",
                  domain: str | None = None,
                  labels: list[str] | None = None,
                  metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        """File a card on the shared Omni development board. Requires the manage permission.
        The connection's name is recorded as the board agent; this tool cannot claim, assign, move
        or edit a card. A retry with the same request_id returns the original card. Use only
        domains and labels already in use on the board (omit labels for none)."""
        return add_board_card(token(), request_id, title, body, scope, priority, status,
                              domain, labels, metadata)

    @server.tool()
    def board_comment(request_id: RequestId, card_id: Annotated[int, Field(ge=1)],
                      text: Annotated[str, Field(min_length=1)]) -> dict[str, Any]:
        """Append a comment to one Omni board card. Requires the manage permission and a stable
        request_id for idempotent retries; the connection's name is recorded as the actor."""
        return comment_on_board_card(token(), request_id, card_id, text)

    return server


# REST: the same commands for curl, harnesses and app clients without MCP. Authenticate has already
# checked the credential can read; each write checks its own permission, so a read-only grant gets 403.

def _credential(request: Request) -> str:
    return request.headers.get("authorization", "").partition(" ")[2]


def _request_id(request: Request, given=None) -> str:
    """A client that may retry sends Idempotency-Key (or request_id); otherwise each call is new.
    Receipts are per connection and request ID, shared with MCP's request_id."""
    return str(request.headers.get("idempotency-key") or given or f"rest:{uuid.uuid4()}")


def _invalid(what, exc: ValidationError):
    return JSONResponse({"error": what, "detail": jsonable_encoder(exc.errors(include_url=False))}, status_code=422)


def _error_message(detail, status_code):
    """One string for ``{"error": ...}``, the shape application errors already use."""
    if isinstance(detail, str) and detail:
        return detail
    if detail is None or detail == "":
        return HTTPStatus(status_code).phrase
    return str(detail)


def json_http_error(_request, exc: StarletteHTTPException):
    """Starlette's own 404 and 405 (and any other HTTPException) are JSON, not text/plain."""
    return JSONResponse({"error": _error_message(exc.detail, exc.status_code)},
                        status_code=exc.status_code, headers=exc.headers)


def json_server_error(_request, _exc):
    """An unhandled error stays a JSON body and does not include the exception text."""
    return JSONResponse({"error": "Internal Server Error"}, status_code=500)


def _query_error(exc: ValidationError):
    """422 for a bad query. An undeclared parameter is named in ``error``; ``detail`` stays the field list."""
    unknown = [
        str(err["loc"][0])
        for err in exc.errors()
        if err.get("type") == "extra_forbidden" and err.get("loc")
    ]
    if unknown:
        noun = "parameter" if len(unknown) == 1 else "parameters"
        return _invalid(f"Unrecognized query {noun}: {', '.join(unknown)}", exc)
    return _invalid("Invalid query", exc)


async def _respond(call, *args, status=200):
    try:
        if inspect.iscoroutinefunction(call):
            result = await call(*args)
        else:
            result = await asyncio.to_thread(call, *args)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc) or "Not permitted"}, status_code=403)
    except HTTPException as exc:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    except ValidationError as exc:
        return _invalid("Invalid request", exc)
    except NotFound as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except (ValueError, LookupError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(jsonable_encoder(result), status_code=status)


async def _body(request: Request, *, optional=False) -> dict:
    if optional and not await request.body():
        return {}
    try:
        body = await request.json()
    except ValueError:
        raise ValueError("Send a JSON object")
    if not isinstance(body, dict):
        raise ValueError("Send a JSON object")
    return body


async def rest_whoami(request: Request):
    return await _respond(lambda: dict(connections.read_identity(_credential(request))))


def calendar_items(credential, query):
    connections.read_identity(credential)
    return agenda.schedule(connections.owner_id(), query.start, query.days, query.timezone)


async def rest_calendar(request: Request):
    try:
        query = CalendarQuery.model_validate(dict(request.query_params))
    except ValidationError as exc:
        return _query_error(exc)
    return await _respond(calendar_items, _credential(request), query)


async def rest_list_tasks(request: Request):
    return await _respond(list_tasks, _credential(request))


async def rest_list_tags(request: Request):
    return await _respond(list_tags, _credential(request))


async def rest_get_task(request: Request):
    return await _respond(get_task, _credential(request), request.path_params["task_id"])


async def rest_list_completions(request: Request):
    try:
        query = CompletionsQuery.model_validate(dict(request.query_params))
    except ValidationError as exc:
        return _query_error(exc)
    return await _respond(
        list_completions, _credential(request), query.limit, query.offset, query.task_id,
    )


async def rest_progress(request: Request):
    try:
        query = ProgressQuery.model_validate(dict(request.query_params))
    except ValidationError as exc:
        return _query_error(exc)
    return await _respond(wait_for_progress, _credential(request), query.after, query.seconds)


async def rest_create_task(request: Request):
    credential = _credential(request)
    try:
        new = NewTask.model_validate(await _body(request))
    except ValidationError as exc:
        return _invalid("Invalid task", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    draft = TaskCreate(**new.model_dump(exclude={"request_id"}))
    return await _respond(create_task, credential, _request_id(request, new.request_id), draft, status=201)


async def rest_update_task(request: Request):
    """PATCH semantics are TaskFields': omitted fields stay, an explicit null clears."""
    credential = _credential(request)
    try:
        body = await _body(request)
        given = body.pop("request_id", None)
        changes = TaskFields.model_validate(body)
    except ValidationError as exc:
        return _invalid("Invalid changes", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(update_task, credential, _request_id(request, given), request.path_params["task_id"],
                          changes)


async def rest_reclassify_task(request: Request):
    credential = _credential(request)
    try:
        body = ReclassifyBody.model_validate(await _body(request))
    except ValidationError as exc:
        return _invalid("Invalid reclassification", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(reclassify_task, credential, _request_id(request, body.request_id),
                          request.path_params["task_id"], body.action, body.tag_id, body.index)


async def rest_archive_task(request: Request):
    credential = _credential(request)
    try:
        retry = Retry.model_validate(await _body(request, optional=True))
    except ValidationError as exc:
        return _invalid("Invalid request", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(archive_task, credential, _request_id(request, retry.request_id),
                          request.path_params["task_id"])


async def rest_complete_task(request: Request):
    credential = _credential(request)
    try:
        check_in = CheckIn.model_validate(await _body(request, optional=True))
    except ValidationError as exc:
        return _invalid("Invalid check-in", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(complete_task, credential, _request_id(request, check_in.request_id),
                          request.path_params["task_id"], check_in.notes or "", "rest", check_in.quality,
                          check_in.evidence, check_in.occurred_at)


async def rest_confirm_completion(request: Request):
    credential = _credential(request)
    try:
        retry = Retry.model_validate(await _body(request, optional=True))
    except ValidationError as exc:
        return _invalid("Invalid request", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    request_id = _request_id(request, retry.request_id)

    def run():
        try:
            return confirm_completion(credential, request_id, request.path_params["completion_id"])
        except dokim.NotPending as exc:
            raise HTTPException(status_code=409, detail=str(exc))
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


async def rest_log_external_action(request: Request):
    credential = _credential(request)
    try:
        entry = ExternalActionCreate.model_validate(await _body(request))
    except ValidationError as exc:
        return _invalid("Invalid external action", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(log_external_action, credential, _request_id(request, entry.request_id), entry, status=201)


async def rest_list_external_actions(request: Request):
    try:
        query = ExternalActionsQuery.model_validate(dict(request.query_params))
    except ValidationError as exc:
        return _query_error(exc)
    return await _respond(
        list_external_actions,
        _credential(request),
        query.service,
        query.review_status,
        query.gap_category,
        query.since,
        query.limit,
    )


async def rest_list_plugins(request: Request):
    return await _respond(list_plugins_api, _credential(request))


async def rest_list_plugin_contracts(request: Request):
    return await _respond(list_plugin_contracts_api, _credential(request))


async def rest_get_plugin_contract(request: Request):
    return await _respond(get_plugin_contract_api, _credential(request), request.path_params["plugin_id"])


async def rest_configure_plugin(request: Request):
    credential = _credential(request)
    try:
        body = PluginConfigUpdateBody.model_validate(await _body(request))
    except ValidationError as exc:
        return _invalid("Invalid plugin config", exc)
    return await _respond(
        configure_plugin_api,
        credential,
        request.path_params["plugin_id"],
        body.streams,
        body.poll_schedule,
        body.options,
        body.enabled,
    )


async def rest_enable_plugin(request: Request):
    return await _respond(enable_plugin_api, _credential(request), request.path_params["plugin_id"])


async def rest_disable_plugin(request: Request):
    return await _respond(disable_plugin_api, _credential(request), request.path_params["plugin_id"])


async def rest_check_plugin_health(request: Request):
    return await _respond(check_plugin_health_api, _credential(request), request.path_params["plugin_id"])


async def rest_read_plugin_health(request: Request):
    return await _respond(read_plugin_health_api, _credential(request), request.path_params["plugin_id"])


async def rest_plugin_health(request: Request):
    """GET reads the stored snapshot. POST runs the live check. HEAD follows GET."""
    if request.method == "POST":
        return await rest_check_plugin_health(request)
    return await rest_read_plugin_health(request)


async def rest_list_plugin_records(request: Request):
    try:
        query = PluginRecordsQuery.model_validate(dict(request.query_params))
    except ValidationError as exc:
        return _query_error(exc)
    return await _respond(
        list_plugin_records_api,
        _credential(request),
        request.path_params["plugin_id"],
        query.record_type,
        query.since,
        query.limit,
        query.stream,
    )


async def rest_list_dokim_providers(request: Request):
    return await _respond(list_dokim_providers_api, _credential(request))


async def rest_list_assessments(request: Request):
    return await _respond(list_assessments_api, _credential(request), request.path_params["completion_id"])


async def rest_set_task_verification(request: Request):
    credential = _credential(request)
    try:
        body = TaskVerificationBody.model_validate(await _body(request))
    except ValidationError as exc:
        return _invalid("Invalid verification rule", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(
        set_task_verification_api,
        credential,
        _request_id(request, body.request_id),
        request.path_params["task_id"],
        body.verification,
    )


async def rest_run_dokim_check(request: Request):
    credential = _credential(request)
    try:
        body = DokimRunBody.model_validate(await _body(request, optional=True))
    except ValidationError as exc:
        return _invalid("Invalid Dokim run request", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(
        lambda: run_dokim_check_api(
            credential,
            _request_id(request, body.request_id),
            provider_id=body.provider_id,
            task_id=body.task_id,
            proactive=body.proactive,
            dry_run=body.dry_run,
            force_due=body.force_due,
        )
    )


async def rest_get_skill_tree(request: Request):
    try:
        query = SkillTreeQuery.model_validate(dict(request.query_params))
    except ValidationError as exc:
        return _query_error(exc)
    return await _respond(get_skill_tree_api, _credential(request), query.credit)


async def rest_get_skill_tree_node(request: Request):
    try:
        query = SkillTreeDetailQuery.model_validate(dict(request.query_params))
    except ValidationError as exc:
        return _query_error(exc)
    return await _respond(
        get_skill_tree_node_api,
        _credential(request),
        request.path_params["tag_id"],
        query.credit,
        query.limit,
    )


async def rest_get_skill_tree_category(request: Request):
    try:
        query = SkillTreeDetailQuery.model_validate(dict(request.query_params))
    except ValidationError as exc:
        return _query_error(exc)
    return await _respond(
        get_skill_tree_category_api,
        _credential(request),
        request.path_params["category"],
        query.credit,
        query.limit,
    )


async def rest_board_list(request: Request):
    try:
        query = BoardListQuery.model_validate(dict(request.query_params))
    except ValidationError as exc:
        return _query_error(exc)
    return await _respond(list_board_cards, _credential(request), query.status, query.scope,
                          query.domain, query.label)


async def rest_board_show(request: Request):
    return await _respond(get_board_card, _credential(request), request.path_params["card_id"])


async def rest_board_add(request: Request):
    credential = _credential(request)
    try:
        card = BoardCardCreate.model_validate(await _body(request))
    except ValidationError as exc:
        return _invalid("Invalid board card", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(
        add_board_card,
        credential,
        _request_id(request, card.request_id),
        card.title,
        card.body,
        card.scope,
        card.priority,
        card.status,
        card.domain,
        card.labels,
        card.metadata,
        status=201,
    )


async def rest_board_comment(request: Request):
    credential = _credential(request)
    try:
        comment = BoardCommentBody.model_validate(await _body(request))
    except ValidationError as exc:
        return _invalid("Invalid board comment", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(
        comment_on_board_card,
        credential,
        _request_id(request, comment.request_id),
        request.path_params["card_id"],
        comment.text,
        status=201,
    )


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


def discovery_body(base, env=None):
    """The public discovery document. ``version`` stays 1; build identity is added beside it.

    ``commit`` is this checkout's HEAD. ``web_build`` is the SHA stamped into the app this
    process serves (read from disk, so a rebuild shows up without restarting the bridge).
    ``web_stale`` is true when that bundle does not match this checkout's ``web/`` tree.
    """
    if env is None:
        env = os.environ
    directory = app_dir(env)
    status = web_build.bundle_status(ROOT, directory)
    ca = ca_file()
    return {"service": "atma", "version": DISCOVERY_VERSION, "release": RELEASE,
            "commit": status.commit, "web_build": status.web_build, "web_stale": status.web_stale,
            "mcp_url": base + "/mcp", "rest_base": base + "/api",
            "openapi_url": base + "/api/openapi.json",
            "auth": {"scheme": "bearer", "header": "Authorization",
                     "pairing": {"url": base + "/api/pair", "method": "POST", "body": {"code": "XXXXX-XXXXX"}},
                     "password": {"url": base + "/api/auth/login", "method": "POST",
                                  "status_url": base + "/api/auth/status"}},
            "permissions": sorted(connections.PERMISSIONS),
            "tls": ({"private_ca": base + "/.well-known/atma/ca.pem", "fingerprint": fingerprint(ca.read_text())}
                    if ca else {"private_ca": None})}


async def well_known(request: Request):
    env = getattr(getattr(request.app, "state", None), "atma_env", None)
    return JSONResponse(discovery_body(_base_url(request), env), headers={"Cache-Control": "no-store"})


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
LOGIN = Throttle()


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


async def rest_auth_status(_request: Request):
    enabled = await asyncio.to_thread(web_auth.has_active_web_users)
    return JSONResponse(
        {"password_login_enabled": bool(enabled), "pairing_enabled": True},
        headers={"Cache-Control": "no-store"},
    )


async def rest_auth_login(request: Request):
    client = _client_address(request)
    headers = {"Cache-Control": "no-store"}
    if LOGIN.blocked(client):
        return JSONResponse(
            {"error": "Too many sign-in attempts. Wait a minute."},
            status_code=429,
            headers={**headers, "Retry-After": "60"},
        )
    try:
        body = WebLoginBody.model_validate(await _body(request))
    except ValidationError as exc:
        response = _invalid("Invalid sign-in request", exc)
        response.headers.update(headers)
        return response
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers=headers)

    session = await asyncio.to_thread(
        web_auth.authenticate_web_user,
        body.username,
        body.password,
        device_label=body.device or "web",
    )
    if session is None:
        LOGIN.failed(client)
        return JSONResponse({"error": "Invalid username or password."}, status_code=401, headers=headers)

    base = _base_url(request)
    return JSONResponse(
        {**jsonable_encoder(session), "mcp_url": base + "/mcp", "rest_base": base + "/api"},
        status_code=200,
        headers=headers,
    )


async def rest_auth_logout(request: Request):
    response = await _respond(logout_connection_api, _credential(request))
    response.headers["Cache-Control"] = "no-store"
    return response


async def rest_list_web_users(request: Request):
    return await _respond(list_web_users_api, _credential(request))


async def rest_upsert_web_user(request: Request):
    credential = _credential(request)
    try:
        body = WebUserUpsertBody.model_validate(await _body(request))
    except ValidationError as exc:
        return _invalid("Invalid web user", exc)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return await _respond(
        upsert_web_user_api,
        credential,
        body.username,
        body.password,
        body.role,
        body.display_name,
        status=201,
    )


async def rest_disable_web_user(request: Request):
    return await _respond(disable_web_user_api, _credential(request), request.path_params["username"])


async def rest_list_connections(request: Request):
    return await _respond(list_connections_api, _credential(request))


async def rest_revoke_connection(request: Request):
    return await _respond(revoke_connection_api, _credential(request), request.path_params["connection_id"])


# The OpenAPI 3.1 document for the REST surface, so a web or desktop client can generate its types.
# Request bodies come from the same pydantic models the handlers validate with; response shapes
# name the fields clients rely on and allow more, since rows gain columns as migrations add them.

def _json(schema, description="OK"):
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def _ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def _nullable(schema):
    return {"anyOf": [schema, {"type": "null"}]}


_BOARD_CARD_PROPERTIES = {
    "id": {"type": "integer"},
    "title": {"type": "string"},
    "body": {"type": "string"},
    "status": {"type": "string", "enum": ["backlog", "ready", "in_progress", "review", "blocked",
                                           "done", "dropped"]},
    "scope": {"type": "string", "enum": ["base", "instance"]},
    "priority": {"type": "integer", "minimum": 1, "maximum": 5},
    "assignee": _nullable({"type": "string"}),
    "claimed_at": _nullable({"type": "string", "format": "date-time"}),
    "branch": _nullable({"type": "string"}),
    "pr_url": _nullable({"type": "string"}),
    "created_by": {"type": "string"},
    "created_at": {"type": "string", "format": "date-time"},
    "updated_at": {"type": "string", "format": "date-time"},
    "domain": {"type": "string"},
    "labels": {"type": "array", "items": {"type": "string"}},
    "metadata": {"type": "object", "additionalProperties": True},
}


RESPONSE_SCHEMAS = {
    "Error": {"type": "object", "required": ["error"], "properties": {
        "error": {"description": "What went wrong, for a person to read."},
        "detail": {"type": "array", "items": {"type": "object"}, "description": "Field errors, on 422"}}},
    "Identity": {"type": "object", "required": ["id", "name", "permissions"], "properties": {
        "id": {"type": "string", "format": "uuid"}, "name": {"type": "string"},
        "permissions": {"type": "array", "items": {"type": "string", "enum": sorted(connections.PERMISSIONS)}}}},
    "Task": {"type": "object", "required": ["id", "title", "is_active", "kind"], "properties": {
        "id": {"type": "integer"}, "title": {"type": "string"}, "description": _nullable({"type": "string"}),
        "kind": {"type": "string", "enum": ["task", "routine", "errand"]},
        "category": _nullable({"type": "string"}), "is_active": {"type": "boolean"},
        "routine": _nullable(_ref("Routine")),
        "progress": _ref("RoutineProgress"),
        "scheduled_on": _nullable({"type": "string", "format": "date"}),
        "due_date": _nullable({"type": "string", "format": "date-time"}), "priority": _nullable({"type": "integer"}),
        "is_recurring": {"type": "boolean"},
        "created_at": {"type": "string", "format": "date-time"},
        "assigned_to": _nullable({"type": "integer"}), "assigned_to_name": _nullable({"type": "string"}),
        "verification": _nullable({"type": "object", "additionalProperties": True}),
        "verification_version": _nullable({
            "type": "integer",
            "description": "Latest Dokim verification spec version. Null when the task has no current spec.",
        }),
        "verification_history": {
            "type": "array",
            "description": "Immutable verification spec versions, oldest first. Present on a single-task read.",
            "items": {"type": "object", "additionalProperties": True},
        },
        "classification_history": {
            "type": "array",
            "description": "Soul Tree node changes, oldest first. Present on a single-task read.",
            "items": _ref("ClassificationChange"),
        },
        "soul_tree_paths": {
            "type": "array",
            "description": "The Soul Tree nodes the task links now. Present on a single-task read.",
            "items": _ref("TreePath"),
        }},
        "additionalProperties": True},
    "TreePath": {"type": "object", "required": ["tag_id", "category", "path"], "properties": {
        "tag_id": {"type": "integer"}, "category": _nullable({"type": "string"}),
        "path": {"type": "array", "items": {"type": "string"}, "description": "Below the root, root first"}}},
    "ClassificationChange": {"type": "object", "required": ["id", "kind", "method", "created_at"], "properties": {
        "id": {"type": "integer"},
        "kind": {"type": "string", "enum": ["correction", "confirmation", "manual", "category", "resuggest", "cleared"]},
        "method": {"type": "string", "enum": ["auto", "accepted", "manual"],
                   "description": "auto: Atma classified it again; accepted: the owner took Atma's suggestion"},
        "actor": _nullable({"type": "string", "description": "Who changed it: cli, connection:<id>, ..."}),
        "source": {"type": "string"},
        "created_at": {"type": "string", "format": "date-time"},
        "corrected_category": _nullable({"type": "string"}),
        "corrected_paths": {"type": "array", "items": _ref("TreePath"), "description": "The node after the change"},
        "previous_paths": {"type": "array", "items": _ref("TreePath"), "description": "The node before the change"}},
        "additionalProperties": True},
    "RoutineProgress": {"type": "object", "description": "This window's quota and check-ins, for an active routine",
                        "required": ["start", "end", "target", "done", "can_check_in"], "properties": {
        "start": {"type": "string", "format": "date"}, "end": {"type": "string", "format": "date"},
        "target": {"type": "integer"}, "done": {"type": "integer", "description": "Distinct days checked in"},
        "can_check_in": {"type": "boolean", "description": "False once today is logged or the target is met"}}},
    "Tag": {"type": "object", "required": ["id", "category", "path"], "properties": {
        "id": {"type": "integer"}, "category": {"type": "string"},
        "path": {"type": "array", "items": {"type": "string"}, "description": "Root first"}}},
    "Completion": {"type": "object", "required": ["id", "task_id", "task_title", "completed_at", "points",
                                                   "credit_state", "source"], "properties": {
        "id": {"type": "integer"}, "task_id": {"type": "integer"}, "task_title": {"type": "string"},
        "task_category": {"type": "string"}, "completed_at": {"type": "string", "format": "date-time"},
        "notes": _nullable({"type": "string"}), "was_late": _nullable({"type": "boolean"}),
        "quality": _nullable({"type": "integer"}), "time_spent_minutes": _nullable({"type": "integer"}),
        "points": {"type": "integer"}, "credit_state": {"type": "string", "enum": ["verified", "self_verified", "unverified"]}, "source": {"type": "string"},
        "connection_id": _nullable({"type": "string", "format": "uuid"}),
        "connection_name": _nullable({"type": "string"}),
        "check_in": _nullable({"type": "object", "description": "The award and tag snapshot taken at check-in"}),
        "verdict": _nullable({"type": "string", "enum": ["accepted", "rejected", "needs_owner"],
                              "description": "Dokim's latest verdict; null when it was never assessed"}),
        "rationale": _nullable({"type": "string"})},
        "additionalProperties": True},
    "Confirmation": {"type": "object", "required": ["completion_id", "verdict", "credit_state"], "properties": {
        "completion_id": {"type": "integer"}, "verdict": {"type": "string", "enum": ["accepted"]},
        "credit_state": {"type": "string", "enum": ["self_verified"]}}},
    "CheckInResult": {"type": "object", "required": ["message", "task_id"], "properties": {
        "message": {"type": "string"}, "task_id": {"type": "integer"},
        "points_earned": {"type": "integer"}, "completed_at": {"type": "string", "format": "date-time"},
        "completion_id": _nullable({"type": "integer"}), "credit_state": _nullable({"type": "string", "enum": ["verified", "self_verified", "unverified"]})},
        "additionalProperties": True},
    "Preview": {"type": "object", "required": ["method", "suggestions"], "properties": {
        "method": {"type": "string"}, "kind": {"type": "string", "enum": ["task", "routine", "errand"]},
        "schedule": _nullable({"type": "object"}), "suggestions": {"type": "array", "items": _ref("Suggestion")}},
        "additionalProperties": True},
    "Suggestion": {"type": "object", "required": ["category", "path", "confidence"], "properties": {
        "category": {"type": "string"}, "path": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"}, "label": {"type": "string"},
        "tag_id": _nullable({"type": "integer"}), "node_id": {"type": "string"}},
        "additionalProperties": True},
    "Progress": {"type": "object", "required": ["revision", "changed"], "properties": {
        "revision": {"type": "integer", "description": "Pass back as after to wait for the next change"},
        "changed": {"type": "boolean"},
        "tasks": {"type": "array", "items": _ref("Task"), "description": "Active tasks, when changed"}}},
    "Paired": {"type": "object", "required": ["connection_id", "name", "permissions", "credential", "mcp_url",
                                              "rest_base"], "properties": {
        "connection_id": {"type": "string", "format": "uuid"}, "name": {"type": "string"},
        "permissions": {"type": "array", "items": {"type": "string"}},
        "credential": {"type": "string", "description": "Shown once. Send it as Authorization: Bearer."},
        "mcp_url": {"type": "string"}, "rest_base": {"type": "string"}}, "additionalProperties": True},
    "Discovery": {"type": "object", "required": ["service", "version", "mcp_url", "rest_base", "auth"],
                  "properties": {
                      "service": {"type": "string"},
                      "version": {"type": "integer", "description": "Discovery document version. This stays 1."},
                      "release": {**_nullable({"type": "string"}),
                                  "description": "Omni release (VERSION at the repo root), e.g. 0.0.8. Null without one."},
                      "commit": {**_nullable({"type": "string"}),
                                 "description": "Git SHA of the checkout serving this bridge. Null when it is not a git checkout."},
                      "web_build": {**_nullable({"type": "string"}),
                                    "description": "Git SHA stamped into the served app (index.html meta name omni-build). "
                                                   "Null when the app is not built or has no stamp."},
                      "web_stale": {**_nullable({"type": "boolean"}),
                                    "description": "True when the served app was not built from this checkout's web/ tree "
                                                   "(sources or the lockfile). False when nothing is served or the bundle matches. "
                                                   "Null when a bundle is served and this checkout has no git HEAD."},
                      "mcp_url": {"type": "string"},
                      "rest_base": {"type": "string"},
                      "openapi_url": {"type": "string"},
                      "auth": {"type": "object", "additionalProperties": True},
                      "permissions": {"type": "array", "items": {"type": "string"}},
                      "tls": {"type": "object", "additionalProperties": True}},
                  "additionalProperties": True},
    "ExternalAction": {"type": "object", "required": [
        "id", "owner_id", "connection_name", "occurred_at", "service", "action", "summary",
        "payload", "review_status", "created_at"], "properties": {
        "id": {"type": "integer"},
        "owner_id": {"type": "integer"},
        "connection_id": _nullable({"type": "string", "format": "uuid"}),
        "connection_name": {"type": "string"},
        "occurred_at": {"type": "string", "format": "date-time"},
        "service": {"type": "string"},
        "action": {"type": "string"},
        "summary": {"type": "string"},
        "task_id": _nullable({"type": "integer"}),
        "external_ref": _nullable({"type": "string"}),
        "gap_category": _nullable({"type": "string"}),
        "payload": {"type": "object", "additionalProperties": True},
        "review_status": {"type": "string", "enum": ["open", "reviewed", "planned", "embedded", "dismissed"]},
        "review_note": _nullable({"type": "string"}),
        "reviewed_at": _nullable({"type": "string", "format": "date-time"}),
        "created_at": {"type": "string", "format": "date-time"}},
        "additionalProperties": True},
    "PluginConfig": {"type": "object", "required": [
        "plugin_id", "display_name", "version", "registered", "enabled", "managed_by",
        "dokim_registered", "streams", "options", "auth", "atma_compat"], "properties": {
        "plugin_id": {"type": "string"},
        "display_name": {"type": "string"},
        "version": {"type": "string"},
        "description": {"type": "string"},
        "registered": {"type": "boolean"},
        "enabled": {"type": "boolean"},
        "managed_by": {"type": "string", "enum": ["atma", "omni"]},
        "dokim_registered": {"type": "boolean"},
        "streams": {"type": "array", "items": {"type": "string"}},
        "poll_schedule": _nullable({"type": "string"}),
        "options": {"type": "object", "additionalProperties": True},
        "auth": {"type": "object", "additionalProperties": True},
        "atma_compat": {"type": "object", "additionalProperties": True},
        "last_health_status": _nullable({"type": "string"}),
        "last_health_detail": _nullable({"type": "string"}),
        "last_health_at": _nullable({"type": "string", "format": "date-time"}),
        "last_sync_status": _nullable({"type": "string"}),
        "last_sync_at": _nullable({"type": "string", "format": "date-time"}),
        "last_sync_error": _nullable({"type": "string"})},
        "additionalProperties": True},
    "PluginContract": {"type": "object", "required": [
        "plugin_id", "version", "streams", "default_pull"], "properties": {
        "plugin_id": {"type": "string"},
        "version": {"type": "string"},
        "description": {"type": "string"},
        "streams": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "default_pull": {"type": "object", "additionalProperties": True},
        "hooks": {"type": "object", "additionalProperties": True}},
        "additionalProperties": True},
    "PluginHealthResult": {"type": "object", "required": [
        "plugin_id", "status", "ok", "checked_at"], "properties": {
        "plugin_id": {"type": "string"},
        "status": {"type": "string", "description":
                   "ok, auth_missing, auth_expired, rate_limited, unreachable, error, "
                   "or unchecked when no check has been recorded"},
        "ok": {"type": "boolean"},
        "detail": _nullable({"type": "string"}),
        "checked_at": _nullable({"type": "string", "format": "date-time",
                                 "description": "When this snapshot was taken. Null when status is unchecked."}),
        "latency_ms": _nullable({"type": "integer"}),
        "account_hint": _nullable({"type": "string"})},
        "additionalProperties": True},
    "PluginRecord": {"type": "object", "required": [
        "id", "owner_id", "plugin_id", "stream", "external_id", "record_type",
        "observed_at", "normalized", "content_hash", "ingested_at"], "properties": {
        "id": {"type": "integer"},
        "owner_id": {"type": "integer"},
        "plugin_id": {"type": "string"},
        "stream": {"type": "string"},
        "external_id": {"type": "string"},
        "record_type": {"type": "string"},
        "observed_at": {"type": "string", "format": "date-time"},
        "ended_at": _nullable({"type": "string", "format": "date-time"}),
        "normalized": {"type": "object", "additionalProperties": True},
        "content_hash": {"type": "string"},
        "ingested_at": {"type": "string", "format": "date-time"}},
        "additionalProperties": True},
    "DokimProvider": {"type": "object", "required": [
        "provider_id", "kind", "display_name", "enabled", "dokim_registered", "managed_by",
        "streams", "signal_types", "dokim_sources", "suggested_subtrees"], "properties": {
        "provider_id": {"type": "string"},
        "kind": {"type": "string", "enum": ["plugin", "builtin_verifier"]},
        "display_name": {"type": "string"},
        "enabled": {"type": "boolean"},
        "dokim_registered": {"type": "boolean"},
        "managed_by": {"type": "string"},
        "streams": {"type": "array", "items": {"type": "string"}},
        "signal_types": {"type": "array", "items": {"type": "string"}},
        "dokim_sources": {"type": "array", "items": {"type": "string"}},
        "suggested_subtrees": {"type": "array", "items": {"type": "string"}},
        "last_health_status": _nullable({"type": "string"}),
        "last_sync_status": _nullable({"type": "string"}),
        "last_sync_at": _nullable({"type": "string", "format": "date-time"})},
        "additionalProperties": True},
    "DokimAssessment": {"type": "object", "required": [
        "id", "task_id", "completion_id", "tier", "policy", "actor", "verdict", "idempotency_key",
        "created_at"], "properties": {
        "id": {"type": "integer"},
        "task_id": _nullable({"type": "integer"}),
        "completion_id": _nullable({"type": "integer"}),
        "tier": {"type": "string", "enum": ["static", "dynamic", "agentic"]},
        "policy": {"type": "object", "additionalProperties": True},
        "actor": {"type": "string"},
        "skill": _nullable({"type": "string"}),
        "skill_version": _nullable({"type": "string"}),
        "inputs": _nullable({"type": "object", "additionalProperties": True}),
        "verdict": {"type": "string"},
        "confidence": _nullable({"type": "number"}),
        "rationale": _nullable({"type": "string"}),
        "transcript": _nullable({"type": "array", "items": {"type": "object"}}),
        "idempotency_key": {"type": "string"},
        "created_at": {"type": "string", "format": "date-time"}},
        "additionalProperties": True},
    "DokimRunResult": {"type": "object", "required": [
        "ok", "owner_id", "proactive", "dry_run", "checked", "verified", "pending",
        "expired", "skipped", "failed", "proactive_completed", "results"], "properties": {
        "ok": {"type": "boolean"},
        "owner_id": {"type": "integer"},
        "provider_id": _nullable({"type": "string"}),
        "task_id": _nullable({"type": "integer"}),
        "proactive": {"type": "boolean"},
        "dry_run": {"type": "boolean"},
        "checked": {"type": "integer"},
        "verified": {"type": "integer"},
        "pending": {"type": "integer"},
        "expired": {"type": "integer"},
        "skipped": {"type": "integer"},
        "failed": {"type": "integer"},
        "proactive_completed": {"type": "integer"},
        "results": {"type": "array", "items": {"type": "object", "additionalProperties": True}}},
        "additionalProperties": True},
    "SkillTreeNode": {"type": "object", "required": [
        "name", "tag_id", "category", "points", "verified_points", "self_verified_points", "unverified_points",
        "completed_tasks", "verified_completions", "active_tasks", "last_completed_at", "children"], "properties": {
        "tag_id": _nullable({"type": "integer"}),
        "name": {"type": "string"},
        "category": _nullable({"type": "string"}),
        "path": {"type": "string"},
        "points": {"type": "number"},
        "verified_points": {"type": "number"},
        "self_verified_points": {"type": "number"},
        "unverified_points": {"type": "number"},
        "completed_tasks": {"type": "integer"},
        "verified_completions": {"type": "integer"},
        "active_tasks": {"type": "integer"},
        "last_completed_at": _nullable({"type": "string", "format": "date-time"}),
        "children": {"type": "array", "items": _ref("SkillTreeNode")}},
        "additionalProperties": True},
    "SkillTree": {"type": "object", "required": [
        "name", "credit", "points", "verified_points", "self_verified_points", "unverified_points",
        "completed_tasks", "verified_completions", "active_tasks", "last_completed_at", "children"], "properties": {
        "name": {"type": "string"},
        "credit": {"type": "string", "enum": ["all", "trusted", "verified"]},
        "points": {"type": "number"},
        "verified_points": {"type": "number"},
        "self_verified_points": {"type": "number"},
        "unverified_points": {"type": "number"},
        "completed_tasks": {"type": "integer"},
        "verified_completions": {"type": "integer"},
        "active_tasks": {"type": "integer"},
        "last_completed_at": _nullable({"type": "string", "format": "date-time"}),
        "children": {"type": "array", "items": _ref("SkillTreeNode")}},
        "additionalProperties": True},
    "SkillTreeActiveTask": {"type": "object", "required": [
        "id", "title", "kind", "is_active", "due_date", "progress", "soul_tree_paths"], "properties": {
        "id": {"type": "integer"},
        "title": {"type": "string"},
        "kind": {"type": "string", "enum": ["task", "routine", "errand"]},
        "is_active": {"type": "boolean"},
        "due_date": _nullable({"type": "string", "format": "date-time"}),
        "progress": _nullable(_ref("RoutineProgress")),
        "soul_tree_paths": {"type": "array", "items": _ref("TreePath")}},
        "additionalProperties": True},
    "SkillTreeRecentCompletion": {"type": "object", "required": [
        "id", "task_id", "task_title", "points", "credit_state", "verdict",
        "completed_at", "notes", "source", "connection_name"], "properties": {
        "id": {"type": "integer"},
        "task_id": {"type": "integer"},
        "task_title": {"type": "string"},
        "points": {"type": "integer"},
        "credit_state": {"type": "string", "enum": ["verified", "self_verified", "unverified"]},
        "verdict": _nullable({"type": "string", "enum": ["accepted", "rejected", "needs_owner"]}),
        "completed_at": {"type": "string", "format": "date-time"},
        "notes": _nullable({"type": "string"}),
        "source": {"type": "string"},
        "connection_name": _nullable({"type": "string"})},
        "additionalProperties": True},
    "SkillTreeNodeDetail": {"type": "object", "required": [
        "kind", "tag_id", "name", "category", "path",
        "points", "verified_points", "self_verified_points", "unverified_points",
        "completed_tasks", "verified_completions", "last_completed_at",
        "active_tasks", "recent_completions"], "properties": {
        "kind": {"type": "string", "enum": ["tag", "category"]},
        "tag_id": _nullable({"type": "integer"}),
        "name": {"type": "string"},
        "category": _nullable({"type": "string"}),
        "path": {"type": "string"},
        "credit": {"type": "string", "enum": ["all", "trusted", "verified"]},
        "points": {"type": "number"},
        "verified_points": {"type": "number"},
        "self_verified_points": {"type": "number"},
        "unverified_points": {"type": "number"},
        "completed_tasks": {"type": "integer"},
        "verified_completions": {"type": "integer"},
        "last_completed_at": _nullable({"type": "string", "format": "date-time"}),
        "active_tasks": {"type": "array", "items": _ref("SkillTreeActiveTask")},
        "recent_completions": {"type": "array", "items": _ref("SkillTreeRecentCompletion")}},
        "additionalProperties": True},
    "BoardCard": {"type": "object", "required": [
        "id", "title", "body", "status", "scope", "priority", "created_by", "created_at", "updated_at"],
        "properties": _BOARD_CARD_PROPERTIES, "additionalProperties": True},
    "BoardEvent": {"type": "object", "required": [
        "id", "card_id", "at", "account", "os_user", "actor", "kind", "data"], "properties": {
        "id": {"type": "integer"}, "card_id": {"type": "integer"},
        "at": {"type": "string", "format": "date-time"},
        "account": {"type": "string"}, "os_user": {"type": "string"}, "actor": {"type": "string"},
        "kind": {"type": "string"},
        "data": {"type": "object", "additionalProperties": True}},
        "additionalProperties": True},
    "BoardCardDetail": {"type": "object", "required": [
        "id", "title", "body", "status", "scope", "priority", "created_by", "created_at", "updated_at",
        "depends_on", "blocks", "events"], "properties": {
        **_BOARD_CARD_PROPERTIES,
        "depends_on": {"type": "array", "items": {"type": "integer"}},
        "blocks": {"type": "array", "items": {"type": "integer"}},
        "events": {"type": "array", "items": _ref("BoardEvent")}},
        "additionalProperties": True},
    "BoardComment": {"type": "object", "required": ["id", "comment"], "properties": {
        "id": {"type": "integer"}, "comment": {"type": "string"}}, "additionalProperties": True},
    "AuthStatus": {"type": "object", "required": ["password_login_enabled", "pairing_enabled"], "properties": {
        "password_login_enabled": {"type": "boolean"},
        "pairing_enabled": {"type": "boolean"}}},
    "WebLoginResult": {"type": "object", "required": [
        "connection_id", "name", "permissions", "credential", "username", "display_name", "role",
        "expires_at", "mcp_url", "rest_base"], "properties": {
        "connection_id": {"type": "string", "format": "uuid"},
        "name": {"type": "string"},
        "permissions": {"type": "array", "items": {"type": "string"}},
        "credential": {"type": "string", "description": "Shown once. Send it as Authorization: Bearer."},
        "username": {"type": "string"},
        "display_name": {"type": "string"},
        "role": {"type": "string", "enum": ["owner", "viewer"]},
        "expires_at": {"type": "string", "format": "date-time"},
        "mcp_url": {"type": "string"},
        "rest_base": {"type": "string"}}, "additionalProperties": True},
    "RevokedConnection": {"type": "object", "required": ["revoked", "connection_id"], "properties": {
        "revoked": {"type": "boolean"},
        "connection_id": {"type": "string", "format": "uuid"}}},
    "WebUser": {"type": "object", "required": [
        "id", "username", "display_name", "role", "permissions", "is_active", "created_at", "updated_at"],
        "properties": {
        "id": {"type": "integer"},
        "username": {"type": "string"},
        "display_name": {"type": "string"},
        "role": {"type": "string", "enum": ["owner", "viewer"]},
        "permissions": {"type": "array", "items": {"type": "string", "enum": sorted(connections.PERMISSIONS)}},
        "is_active": {"type": "boolean"},
        "created_at": {"type": "string", "format": "date-time"},
        "updated_at": {"type": "string", "format": "date-time"},
        "last_login_at": _nullable({"type": "string", "format": "date-time"})},
        "additionalProperties": True},
    "DisabledWebUser": {"type": "object", "required": ["disabled", "username"], "properties": {
        "disabled": {"type": "boolean"},
        "username": {"type": "string"}}},
    "ConnectionSummary": {"type": "object", "required": [
        "id", "name", "permissions", "created_at", "active", "is_current"], "properties": {
        "id": {"type": "string", "format": "uuid"},
        "name": {"type": "string"},
        "permissions": {"type": "array", "items": {"type": "string", "enum": sorted(connections.PERMISSIONS)}},
        "created_at": {"type": "string", "format": "date-time"},
        "last_used_at": _nullable({"type": "string", "format": "date-time"}),
        "expires_at": _nullable({"type": "string", "format": "date-time"}),
        "revoked_at": _nullable({"type": "string", "format": "date-time"}),
        "active": {"type": "boolean"},
        "is_current": {"type": "boolean"}},
        "additionalProperties": True},
    **host_routes.HOST_RESPONSE_SCHEMAS,
    **exam_routes.EXAM_RESPONSE_SCHEMAS,
}


def _operation(op_id, summary, permission, response, *, status="200", body=None, params=(), retry=False,
               public=False, errors=("400",)):
    """One operation: its permission in the description, its errors, and whether it takes a retry key."""
    responses = {status: response}
    if not public:
        responses["401"] = {"$ref": "#/components/responses/Unauthorized"}
        if permission != "read":
            responses["403"] = {"$ref": "#/components/responses/Forbidden"}
    for code in errors:
        responses[code] = {"$ref": "#/components/responses/" +
                           {"400": "BadRequest", "401": "Unauthorized", "404": "NotFound",
                            "409": "Conflict", "422": "Invalid", "429": "TooMany"}[code]}
    operation = {"operationId": op_id, "summary": summary, "responses": responses,
                 "parameters": [*params, *([{"$ref": "#/components/parameters/IdempotencyKey"}] if retry else [])]}
    if public:
        operation["security"] = []
    else:
        operation["description"] = f"Needs the `{permission}` permission."
        operation["x-atma-permission"] = permission
    if body:
        operation["requestBody"] = body
    if not operation["parameters"]:
        del operation["parameters"]
    return operation


def _query(model):
    """Query parameters from a pydantic model, so the document and the validation agree."""
    schema = model.model_json_schema()
    params = []
    for name, prop in schema["properties"].items():
        # a query parameter is absent rather than null: document the value it takes when sent
        variants = [p for p in prop.pop("anyOf", ()) if p != {"type": "null"}]
        if variants:
            prop.update(variants[0])
        if "default" in prop and prop["default"] is None:
            del prop["default"]
        params.append({"name": name, "in": "query", "required": name in schema.get("required", ()), "schema": prop})
    return params


def openapi_document(base_url=""):
    requests = [agenda.CalendarItem, NewTask, TaskFields, CheckIn, Retry, ExternalActionCreate, TaskVerificationBody, DokimRunBody,
                PluginConfigUpdateBody, ReclassifyBody, BoardCardCreate, BoardCommentBody,
                WebLoginBody, WebUserUpsertBody, *host_routes.HOST_REQUEST_MODELS,
                *exam_routes.EXAM_REQUEST_MODELS]
    _, defs = models_json_schema([(model, "validation") for model in requests],
                                 ref_template="#/components/schemas/{model}")
    schemas = {**defs["$defs"], **RESPONSE_SCHEMAS}
    task_id = {"$ref": "#/components/parameters/TaskId"}
    body = lambda name, required=True: {"required": required,
                                        "content": {"application/json": {"schema": _ref(name)}}}
    task, tasks = _json(_ref("Task")), _json({"type": "array", "items": _ref("Task")})
    paths = {
        "/.well-known/atma": {"get": _operation(
            "discover", "Describe this bridge to a client setting itself up", None, _json(_ref("Discovery")),
            public=True, errors=())},
        "/.well-known/atma/ca.pem": {"get": _operation(
            "caCertificate", "The private CA to trust; compare its fingerprint with the one you were given",
            None, {"description": "PEM", "content": {"application/x-pem-file": {"schema": {"type": "string"}}}},
            public=True, errors=("404",))},
        "/api/pair": {"post": _operation(
            "pair", "Redeem a one-time pairing code for a credential", None,
            _json(_ref("Paired"), "Paired: store the credential"), status="201", public=True, errors=("400", "429"),
            body={"required": True, "content": {"application/json": {"schema": {
                "type": "object", "required": ["code"], "properties": {"code": {"type": "string"}}}}}})},
        "/api/auth/status": {"get": _operation(
            "authStatus", "Whether password sign-in and pairing are enabled on this bridge", None,
            _json(_ref("AuthStatus")), public=True, errors=())},
        "/api/auth/login": {"post": _operation(
            "webLogin", "Sign in with username and password for a scoped web session credential", None,
            _json(_ref("WebLoginResult"), "Signed in: store the credential"), status="200", public=True,
            body=body("WebLoginBody"), errors=("400", "401", "422", "429"))},
        "/api/auth/logout": {"post": _operation(
            "webLogout", "Revoke the caller's own connection credential immediately", "read",
            _json(_ref("RevokedConnection")), errors=())},
        "/api/auth/users": {
            "get": _operation(
                "listWebUsers", "List web sign-in users (owner-only; never includes password hashes)",
                "manage,confirm", _json({"type": "array", "items": _ref("WebUser")}), errors=()),
            "post": _operation(
                "upsertWebUser", "Create or update a web sign-in user (owner-only)", "manage,confirm",
                _json(_ref("WebUser"), "Saved"), status="201", body=body("WebUserUpsertBody"),
                errors=("400", "422"))},
        "/api/auth/users/{username}/disable": {
            "parameters": [{"name": "username", "in": "path", "required": True, "schema": {"type": "string"}}],
            "post": _operation(
                "disableWebUser", "Disable a web sign-in user and revoke their active web sessions (owner-only)",
                "manage,confirm", _json(_ref("DisabledWebUser")), errors=("400", "404"))},
        "/api/connections": {"get": _operation(
            "listConnections", "List granted connections and web sessions without exposing token hashes",
            "read", _json({"type": "array", "items": _ref("ConnectionSummary")}), errors=())},
        "/api/connections/{connection_id}/revoke": {
            "parameters": [{"name": "connection_id", "in": "path", "required": True,
                            "schema": {"type": "string", "format": "uuid"}}],
            "post": _operation(
                "revokeConnection", "Revoke a connection credential (owner-only; use /api/auth/logout for self)",
                "manage,confirm", _json(_ref("RevokedConnection")), errors=("400", "404"))},
        "/api/openapi.json": {"get": _operation(
            "openapi", "This document", None, _json({"type": "object"}), public=True, errors=())},
        "/api/whoami": {"get": _operation(
            "whoami", "This connection's identity and permissions", "read", _json(_ref("Identity")), errors=())},
        "/api/calendar": {"get": _operation(
            "calendar", "Dharma calendar and flexible weekly goals", "read",
            _json({"type": "array", "items": _ref("CalendarItem")}), params=_query(CalendarQuery))},
        "/api/tasks": {
            "get": _operation("listTasks", "Active tasks, with kind, routine quotas and check-in availability",
                              "read", tasks, errors=()),
            "post": _operation("createTask", "Create a task. Leave kind unset to let Atma decide", "manage",
                               _json(_ref("Task"), "Created"), status="201", body=body("NewTask"), retry=True,
                               errors=("400", "422"))},
        "/api/tasks/{task_id}": {
            "parameters": [task_id],
            "get": _operation("getTask", "One task, including an archived one", "read", task,
                              errors=("404",)),
            "patch": _operation(
                "updateTask", "Change the fields you send. Explicit null clears a routine or manual tag; "
                "kind refiles the task", "manage", task, body=body("TaskFields"), retry=True,
                errors=("400", "404", "422"))},
        "/api/tasks/{task_id}/classification": {"parameters": [task_id], "post": _operation(
            "reclassifyTask", "Set, clear or re-suggest a task's Soul Tree node, archived tasks too", "manage", task,
            body=body("ReclassifyBody"), retry=True, errors=("400", "404", "422"))},
        "/api/tasks/{task_id}/archive": {"parameters": [task_id], "post": _operation(
            "archiveTask", "Take a task off the active list, keeping its history", "manage", task,
            body=body("Retry", False), retry=True, errors=("400", "404", "422"))},
        "/api/tasks/{task_id}/complete": {"parameters": [task_id], "post": _operation(
            "completeTask", "Log a check-in, with evidence when a device or service saw it", "check_in",
            _json(_ref("CheckInResult")), body=body("CheckIn", False), retry=True, errors=("400", "404", "422"))},
        "/api/tags": {"get": _operation(
            "listTags", "Tags with their category and path, for choosing tag_id", "read",
            _json({"type": "array", "items": _ref("Tag")}), errors=())},
        "/api/completions": {"get": _operation(
            "listCompletions", "Check-in history, newest first", "read",
            _json({"type": "array", "items": _ref("Completion")}), params=_query(CompletionsQuery),
            errors=("422",))},
        "/api/completions/{completion_id}/confirm": {
            "parameters": [{"name": "completion_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
            "post": _operation(
                "confirmCompletion", "Confirm, as the owner, a check-in whose verdict is needs_owner", "confirm",
                _json(_ref("Confirmation")), body=body("Retry", False), retry=True,
                errors=("400", "404", "409", "422"))},
        "/api/progress": {"get": _operation(
            "waitForProgress", "A snapshot; with after=revision, wait up to seconds for the next change", "read",
            _json(_ref("Progress")), params=_query(ProgressQuery), errors=("422",))},
        "/api/preview": {"get": _operation(
            "previewTask", "How a title would be filed, without saving it", "read", _json(_ref("Preview")),
            params=[{"name": "title", "in": "query", "required": True, "schema": {"type": "string", "minLength": 1}},
                    {"name": "description", "in": "query", "required": False, "schema": {"type": "string"}}])},
        "/api/external-actions": {
            "get": _operation(
                "listExternalActions", "Logged off-Atma actions, newest first", "read",
                _json({"type": "array", "items": _ref("ExternalAction")}),
                params=_query(ExternalActionsQuery), errors=("400", "422")),
            "post": _operation(
                "logExternalAction", "Record an off-Atma action performed on an external service", "log_external",
                _json(_ref("ExternalAction"), "Created"), status="201",
                body=body("ExternalActionCreate"), retry=True, errors=("400", "404", "422"))},
        "/api/plugins": {
            "get": _operation(
                "listPlugins", "Available plugins with non-secret status, Dokim compatibility, and health", "read",
                _json({"type": "array", "items": _ref("PluginConfig")}), errors=())},
        "/api/plugins/contracts": {
            "get": _operation(
                "listPluginContracts", "Registered plugin data contracts and default pull configs", "read",
                _json({"type": "array", "items": _ref("PluginContract")}), errors=())},
        "/api/plugins/{plugin_id}/contract": {
            "parameters": [{"name": "plugin_id", "in": "path", "required": True, "schema": {"type": "string"}}],
            "get": _operation(
                "getPluginContract", "Data contract and extension hooks for one plugin", "read",
                _json(_ref("PluginContract")), errors=("404",))},
        "/api/plugins/{plugin_id}/config": {
            "parameters": [{"name": "plugin_id", "in": "path", "required": True, "schema": {"type": "string"}}],
            "put": _operation(
                "configurePlugin", "Update non-secret plugin streams, schedule, options, or enabled state", "manage",
                _json(_ref("PluginConfig")), body=body("PluginConfigUpdateBody"), errors=("400", "404", "422"))},
        "/api/plugins/{plugin_id}/enable": {
            "parameters": [{"name": "plugin_id", "in": "path", "required": True, "schema": {"type": "string"}}],
            "post": _operation(
                "enablePlugin", "Enable a plugin for this owner", "manage",
                _json(_ref("PluginConfig")), errors=("404",))},
        "/api/plugins/{plugin_id}/disable": {
            "parameters": [{"name": "plugin_id", "in": "path", "required": True, "schema": {"type": "string"}}],
            "post": _operation(
                "disablePlugin", "Disable a plugin for this owner", "manage",
                _json(_ref("PluginConfig")), errors=("404",))},
        "/api/plugins/{plugin_id}/health": {
            "parameters": [{"name": "plugin_id", "in": "path", "required": True, "schema": {"type": "string"}}],
            "get": _operation(
                "readPluginHealth",
                "Stored health snapshot for a plugin. Does not run a check or a sync",
                "read", _json(_ref("PluginHealthResult")), errors=("400",)),
            "post": _operation(
                "checkPluginHealth", "Trigger a live health check for a plugin", "manage",
                _json(_ref("PluginHealthResult")), errors=("404",))},
        "/api/plugins/{plugin_id}/records": {
            "parameters": [{"name": "plugin_id", "in": "path", "required": True, "schema": {"type": "string"}}],
            "get": _operation(
                "listPluginRecords", "Normalized telemetry records for one plugin, newest first", "read",
                _json({"type": "array", "items": _ref("PluginRecord")}),
                params=_query(PluginRecordsQuery), errors=("400", "422"))},
        "/api/dokim/providers": {
            "get": _operation(
                "listDokimProviders", "Available Dokim verification providers (registered plugins and built-in verifiers)",
                "read", _json({"type": "array", "items": _ref("DokimProvider")}), errors=())},
        "/api/completions/{completion_id}/assessments": {
            "parameters": [{"name": "completion_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
            "get": _operation(
                "listAssessments", "Append-only Dokim verification assessments for one completion, newest first", "read",
                _json({"type": "array", "items": _ref("DokimAssessment")}), errors=("404",))},
        "/api/tasks/{task_id}/verification": {
            "parameters": [task_id],
            "put": _operation(
                "setTaskVerification", "Set or clear a task's Dokim verification specification", "manage", task,
                body=body("TaskVerificationBody"), retry=True, errors=("400", "404", "422"))},
        "/api/dokim/run": {
            "post": _operation(
                "runDokimCheck", "Run Dokim corroboration checks and optional proactive auto-verification sweep",
                "manage", _json(_ref("DokimRunResult")), body=body("DokimRunBody", False), retry=True,
                errors=("400", "422"))},
        "/api/skill-tree": {
            "get": _operation(
                "getSkillTree", "Hierarchical Soul Tree with credit-segmented point rollups", "read",
                _json(_ref("SkillTree")), params=_query(SkillTreeQuery), errors=("422",))},
        "/api/skill-tree/nodes/{tag_id}": {
            "parameters": [{"name": "tag_id", "in": "path", "required": True, "schema": {"type": "integer", "minimum": 1}}],
            "get": _operation(
                "getSkillTreeNode", "Soul Tree credit rollups, active tasks, and recent completions for one tag subtree",
                "read", _json(_ref("SkillTreeNodeDetail")), params=_query(SkillTreeDetailQuery),
                errors=("404", "422"))},
        "/api/skill-tree/categories/{category}": {
            "parameters": [{"name": "category", "in": "path", "required": True, "schema": {"type": "string", "minLength": 1}}],
            "get": _operation(
                "getSkillTreeCategory", "Soul Tree credit rollups, active tasks, and recent completions for one category domain",
                "read", _json(_ref("SkillTreeNodeDetail")), params=_query(SkillTreeDetailQuery),
                errors=("404", "422"))},
        "/api/board": {
            "get": _operation(
                "listBoardCards", "Shared development board cards, every status by default", "read",
                _json({"type": "array", "items": _ref("BoardCard")}), params=_query(BoardListQuery),
                errors=("400", "422")),
            "post": _operation(
                "addBoardCard", "File a card as this connection's name; never claim or move one", "manage",
                _json(_ref("BoardCard"), "Created"), status="201", body=body("BoardCardCreate"), retry=True,
                errors=("400", "422"))},
        "/api/board/{card_id}": {
            "parameters": [{"$ref": "#/components/parameters/BoardCardId"}],
            "get": _operation(
                "getBoardCard", "One board card with dependencies, blockers and history", "read",
                _json(_ref("BoardCardDetail")), errors=("404",))},
        "/api/board/{card_id}/comments": {
            "parameters": [{"$ref": "#/components/parameters/BoardCardId"}],
            "post": _operation(
                "commentOnBoardCard", "Append a comment as this connection's name", "manage",
                _json(_ref("BoardComment"), "Created"), status="201", body=body("BoardCommentBody"),
                retry=True, errors=("400", "404", "422"))},
        **host_routes.host_openapi_paths(_operation, _json, body, _query),
        **exam_routes.exam_openapi_paths(_operation, _json, body),
    }
    error = lambda text: _json(_ref("Error"), text)
    return {
        "openapi": "3.1.0",
        "info": {"title": "Atma bridge", "version": API_VERSION,
                 "description": "The REST twin of Atma's MCP tools. Pair for a credential (POST /api/pair), "
                                "then send it as a bearer token. Send Idempotency-Key on writes you may retry. "
                                "Discovery (/.well-known/atma) keeps version 1 and this document's version stays "
                                "1.0.0. It also reports release (the Omni release number), commit (the checkout git SHA) and web_build (the SHA "
                                "stamped into the served app). web_stale is true when that app does not match web/."},
        "servers": [{"url": base_url}] if base_url else [],
        "security": [{"bearer": []}],
        "paths": paths,
        "components": {
            "schemas": schemas,
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer",
                                           "description": "A connection credential from pairing or a grant"}},
            "parameters": {
                "TaskId": {"name": "task_id", "in": "path", "required": True, "schema": {"type": "integer"}},
                "BoardCardId": {"name": "card_id", "in": "path", "required": True,
                                "schema": {"type": "integer", "minimum": 1}},
                "IdempotencyKey": {"name": "Idempotency-Key", "in": "header", "required": False,
                                   "description": "Retry with the same key to get the original result back. "
                                                  "Reusing a key for a different change is a 400.",
                                   "schema": {"type": "string", "minLength": 1, "maxLength": 180}}},
            "responses": {
                "BadRequest": error("Not JSON, or the command was refused"),
                "Unauthorized": error("No valid credential"),
                "Forbidden": error("This connection lacks the permission"),
                "NotFound": error("Unknown task, or not this owner's"),
                "Conflict": error("Not in a state this change applies to"),
                "Invalid": error("A field failed validation"),
                "TooMany": error("Too many failed attempts; wait a minute")},
        },
    }


async def rest_openapi(request: Request):
    return JSONResponse(openapi_document(_base_url(request)))


# CORS for app clients (a PWA, a Tauri webview) calling from their own origin. Loopback origins on
# any port are allowed for development; anything else must be listed in ATMA_CORS_ORIGINS.
CORS_LOOPBACK = r"https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?"
# Tauri's webview origins, for when a desktop or mobile build is listed explicitly.
CORS_SCHEMES = ("https", "http", "tauri")


def cors_origins(raw):
    """Parse ATMA_CORS_ORIGINS: comma-separated exact origins (scheme://host[:port]), no wildcard."""
    origins = []
    for value in (v.strip().rstrip("/") for v in (raw or "").split(",")):
        if not value:
            continue
        url = urlsplit(value)
        if (value == "*" or url.scheme not in CORS_SCHEMES or not url.hostname or url.path or url.query
                or url.fragment or url.username is not None or "*" in value):
            raise ValueError(f"ATMA_CORS_ORIGINS takes exact origins like https://app.example.test, not {value!r}")
        origins.append(value)
    return origins


def add_cors(app, env=None):
    env = os.environ if env is None else env
    app.add_middleware(CORSMiddleware, allow_origins=cors_origins(env.get("ATMA_CORS_ORIGINS")),
                       allow_origin_regex=CORS_LOOPBACK, allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
                       allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
                       expose_headers=["Retry-After"], max_age=600)


def _rest(path, endpoint, methods, query=EmptyQuery):
    """A REST route that 422s any query parameter ``query`` does not declare."""
    route = Route(path, endpoint, methods=methods)
    route.query_model = query
    return route


def rest_routes():
    return [
        _rest("/.well-known/atma", well_known, ["GET"]),
        _rest("/.well-known/atma/ca.pem", well_known_ca, ["GET"]),
        _rest("/api/pair", rest_pair, ["POST"]),
        _rest("/api/auth/status", rest_auth_status, ["GET"]),
        _rest("/api/auth/login", rest_auth_login, ["POST"]),
        _rest("/api/auth/logout", rest_auth_logout, ["POST"]),
        _rest("/api/auth/users", rest_list_web_users, ["GET"]),
        _rest("/api/auth/users", rest_upsert_web_user, ["POST"]),
        _rest("/api/auth/users/{username}/disable", rest_disable_web_user, ["POST"]),
        _rest("/api/connections", rest_list_connections, ["GET"]),
        _rest("/api/connections/{connection_id}/revoke", rest_revoke_connection, ["POST"]),
        _rest("/api/openapi.json", rest_openapi, ["GET"]),
        _rest("/api/whoami", rest_whoami, ["GET"]),
        _rest("/api/calendar", rest_calendar, ["GET"], CalendarQuery),
        _rest("/api/tasks", rest_list_tasks, ["GET"]),
        _rest("/api/tasks", rest_create_task, ["POST"]),
        _rest("/api/tasks/{task_id:int}", rest_get_task, ["GET"]),
        _rest("/api/tasks/{task_id:int}", rest_update_task, ["PATCH"]),
        _rest("/api/tasks/{task_id:int}/archive", rest_archive_task, ["POST"]),
        _rest("/api/tasks/{task_id:int}/classification", rest_reclassify_task, ["POST"]),
        _rest("/api/tasks/{task_id:int}/complete", rest_complete_task, ["POST"]),
        _rest("/api/tags", rest_list_tags, ["GET"]),
        _rest("/api/completions", rest_list_completions, ["GET"], CompletionsQuery),
        _rest("/api/progress", rest_progress, ["GET"], ProgressQuery),
        _rest("/api/preview", rest_preview, ["GET"], PreviewQuery),
        _rest("/api/completions/{completion_id:int}/confirm", rest_confirm_completion, ["POST"]),
        _rest("/api/external-actions", rest_list_external_actions, ["GET"], ExternalActionsQuery),
        _rest("/api/external-actions", rest_log_external_action, ["POST"]),
        _rest("/api/plugins", rest_list_plugins, ["GET"]),
        _rest("/api/plugins/contracts", rest_list_plugin_contracts, ["GET"]),
        _rest("/api/plugins/{plugin_id}/contract", rest_get_plugin_contract, ["GET"]),
        _rest("/api/plugins/{plugin_id}/config", rest_configure_plugin, ["PUT"]),
        _rest("/api/plugins/{plugin_id}/enable", rest_enable_plugin, ["POST"]),
        _rest("/api/plugins/{plugin_id}/disable", rest_disable_plugin, ["POST"]),
        _rest("/api/plugins/{plugin_id}/health", rest_plugin_health, ["GET", "POST"]),
        _rest("/api/plugins/{plugin_id}/records", rest_list_plugin_records, ["GET"], PluginRecordsQuery),
        _rest("/api/dokim/providers", rest_list_dokim_providers, ["GET"]),
        _rest("/api/completions/{completion_id:int}/assessments", rest_list_assessments, ["GET"]),
        _rest("/api/tasks/{task_id:int}/verification", rest_set_task_verification, ["PUT"]),
        _rest("/api/dokim/run", rest_run_dokim_check, ["POST"]),
        _rest("/api/skill-tree", rest_get_skill_tree, ["GET"], SkillTreeQuery),
        _rest("/api/skill-tree/nodes/{tag_id:int}", rest_get_skill_tree_node, ["GET"], SkillTreeDetailQuery),
        _rest("/api/skill-tree/categories/{category}", rest_get_skill_tree_category, ["GET"], SkillTreeDetailQuery),
        _rest("/api/board", rest_board_list, ["GET"], BoardListQuery),
        _rest("/api/board", rest_board_add, ["POST"]),
        _rest("/api/board/{card_id:int}", rest_board_show, ["GET"]),
        _rest("/api/board/{card_id:int}/comments", rest_board_comment, ["POST"]),
        *exam_routes.make_exam_routes(rest=_rest, respond=_respond, credential=_credential, read_body=_body,
                                      invalid=_invalid, not_found=NotFound),
        *host_routes.make_host_routes(
            rest_fn=_rest,
            respond_fn=_respond,
            credential_fn=_credential,
            query_error_fn=_query_error,
            connections_mod=connections,
            plugins_mod=plugins,
            require_owner_fn=_require_owner_permissions,
            not_found_cls=NotFound,
            release=RELEASE,
            bundle_status_fn=lambda env: web_build.bundle_status(ROOT, app_dir(env)),
        ),
    ]


def _query_model_for(router, scope):
    """The query model of the REST route this request matches, or None when it is not one."""
    for route in router.routes:
        if not isinstance(route, Route):
            continue
        try:
            matched, _child = route.matches(scope)
        except Exception:
            continue
        if matched == Match.FULL:
            return getattr(route, "query_model", None)
    return None


class RejectUnknownQuery:
    """422 a query parameter the matched REST route does not declare.

    Sits inside authentication, so a missing credential is still 401. MCP and the
    static app have no ``query_model`` and are left alone. An unmatched path stays a 404.
    """

    def __init__(self, app, router):
        self.app = app
        self.router = router

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("query_string"):
            model = _query_model_for(self.router, scope)
            if model is not None:
                try:
                    model.model_validate(dict(QueryParams(scope["query_string"])))
                except ValidationError as exc:
                    response = _query_error(exc)
                    return await response(scope, receive, send)
        await self.app(scope, receive, send)


# The app's build, served from the bridge so running it needs no Node.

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
    """The authenticated HTTP app: MCP at /mcp, the REST surface under /api, and the app at /app/. CORS sits outside
    authentication, so a browser's preflight (which carries no credential) gets its answer."""
    env = os.environ if env is None else env
    app = server.streamable_http_app()
    app.state.atma_env = env
    app.router.routes.extend(rest_routes())
    built = app_dir(env)
    if built:
        app.router.routes.append(Route(APP_PREFIX, lambda request: RedirectResponse(APP_PREFIX + "/"), methods=["GET"]))
        app.router.routes.append(Mount(APP_PREFIX, app=AppFiles(built)))
    app.add_middleware(RejectUnknownQuery, router=app.router)
    app.add_middleware(Authenticate)
    add_cors(app, env)
    # Built on the first request, so these are in place before any response is sent.
    # Application errors are already {"error": "..."}. Starlette's defaults are text/plain.
    app.add_exception_handler(StarletteHTTPException, json_http_error)
    app.add_exception_handler(Exception, json_server_error)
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


def _warn_if_web_stale():
    """Say so, once, when the bundle on disk does not match this checkout's web sources."""
    try:
        warning = web_build.stale_warning(web_build.bundle_status(ROOT, app_dir()))
    except Exception:
        return
    if warning:
        print(f"atma: {warning}", file=sys.stderr)


def serve(transport):
    server = build_server(os.environ.get("ATMA_PUBLIC_URL"))
    if transport == "stdio":
        connections.read_identity(token())
        server.run(transport="stdio")
    elif transport == "streamable-http":
        import uvicorn
        _warn_if_web_stale()
        uvicorn.run(http_app(server), **listen_settings())
    else:
        raise ValueError("Choose stdio or streamable-http")
