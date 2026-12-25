"""The Dharma operations that began on the legacy FastAPI app: due tasks, summaries, completion notes,
permanent deletion, moving tags, and Dokim's rules, provider precedence and check queue (OMNI-334).

They are REST only. To give one to agents as an MCP tool, add ``tool=`` to its row.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import models_json_schema

from bridge_registry import NotFound, Operation, QueryModel, nullable, ref
from utils import connections, dharma, dokim, dokim_precedence, governance
from utils.data import DomainSummaryResponse, MaintenanceSnapshotResponse, ProviderPrecedenceCreate, SubtreeRuleCreate

RequestId = Annotated[str, Field(min_length=1, max_length=180)]
Credit = Literal["all", "trusted", "verified"]
Hours = Annotated[int, Field(ge=1, le=168)]
Recent = Annotated[int, Field(ge=1, le=50)]


# ---- Queries and bodies

class DueQuery(QueryModel):
    """``GET /api/tasks/remainder`` and ``/api/tasks/overdue``."""
    category: str | None = None


class DueSoonQuery(DueQuery):
    """``GET /api/tasks/due-soon``."""
    hours: Hours = dharma.DEFAULT_DUE_SOON_HOURS


class DomainSummaryQuery(QueryModel):
    """``GET /api/summary/domains``."""
    hours: Hours = dharma.DEFAULT_DUE_SOON_HOURS
    recent_completion_limit: Recent = 10
    credit: Credit = "all"


class MaintenanceQuery(DomainSummaryQuery):
    """``GET /api/summary/maintenance``."""
    stale_days: Annotated[int, Field(ge=1, le=90)] = dharma.DEFAULT_STALE_DAYS


class DokimRulesQuery(QueryModel):
    """``GET /api/dokim/rules``."""
    subtree_slug: str | None = None
    enabled_only: bool = False


class DokimPrecedenceQuery(DokimRulesQuery):
    """``GET /api/dokim/precedence``."""
    record_type: str | None = None


class DokimChecksQuery(QueryModel):
    """``GET /api/dokim/checks``."""
    status: str | None = None
    task_id: int | None = None
    provider_id: str | None = None
    limit: Annotated[int, Field(ge=1, le=500)] = 50


class CompletionNotes(BaseModel):
    """The body of ``PATCH /api/completions/{completion_id}``."""
    model_config = ConfigDict(extra="forbid")
    notes: str
    request_id: RequestId | None = None


class TagParent(BaseModel):
    """The body of ``PATCH /api/tags/{tag_id}/parent``. ``null`` moves the tag to the top of its category."""
    model_config = ConfigDict(extra="forbid")
    parent_tag_id: int | None


class DokimRuleBody(SubtreeRuleCreate):
    """The body of ``POST /api/dokim/rules``: one rule per subtree and name."""
    model_config = ConfigDict(extra="forbid")
    priority: Annotated[int, Field(ge=-2**31, le=2**31 - 1)] = 100      # a Postgres integer
    request_id: RequestId | None = None


class DokimPrecedenceBody(ProviderPrecedenceCreate):
    """The body of ``POST /api/dokim/precedence``: one ranking per subtree and record type."""
    model_config = ConfigDict(extra="forbid")
    request_id: RequestId | None = None


# ---- Reads

def _active_tasks(credential, category):
    connections.read_identity(credential)
    tasks = dharma.fetch_tasks(active_only=True, owner_id=connections.owner_id())
    return dharma.filter_tasks_by_category(tasks, category)


def _timed(tasks, now):
    return [dharma.with_time_remaining(task, now) for task in tasks]


def list_time_remaining(credential, category=None):
    tasks = _active_tasks(credential, category)
    return _timed(sorted(tasks, key=dharma.due_sort_key), datetime.now(timezone.utc))


def list_overdue(credential, category=None):
    now = datetime.now(timezone.utc)
    overdue, _soon, _none = dharma.classify_active_tasks(
        _active_tasks(credential, category), dharma.DEFAULT_DUE_SOON_HOURS, now)
    return _timed(overdue, now)


def list_due_soon(credential, hours, category=None):
    now = datetime.now(timezone.utc)
    _overdue, soon, _none = dharma.classify_active_tasks(_active_tasks(credential, category), hours, now)
    return _timed(soon, now)


def domain_summary(credential, hours, recent_completion_limit, credit):
    connections.read_identity(credential)
    return dharma.build_domain_summary_payload(hours, recent_completion_limit, credit,
                                               owner_id=connections.owner_id())


def maintenance_snapshot(credential, hours, stale_days, recent_completion_limit, credit):
    connections.read_identity(credential)
    return dharma.build_maintenance_snapshot_payload(hours, stale_days, recent_completion_limit, credit,
                                                     owner_id=connections.owner_id())


def list_dokim_rules(credential, subtree_slug=None, enabled_only=False):
    connections.read_identity(credential)
    return dokim.list_subtree_rules(connections.owner_id(), subtree_slug=subtree_slug, enabled_only=enabled_only)


def list_dokim_precedence(credential, subtree_slug=None, record_type=None, enabled_only=False):
    connections.read_identity(credential)
    return dokim_precedence.list_provider_precedence(
        connections.owner_id(), subtree_slug=subtree_slug, record_type=record_type, enabled_only=enabled_only)


def list_dokim_checks(credential, status=None, task_id=None, provider_id=None, limit=50):
    connections.read_identity(credential)
    return dokim.list_checks(connections.owner_id(), status=status, task_id=task_id, provider_id=provider_id,
                             limit=limit)


# ---- Writes

def _owner_only(identity):
    """Deleting history and moving tags need ``manage`` and ``confirm``, which only the owner's clients hold."""
    if not {"manage", "confirm"} <= set(identity["permissions"]):
        raise PermissionError("Connection is unavailable or lacks owner permissions")


def edit_completion_notes(credential, request_id, completion_id, notes):
    def apply(cur, _identity):
        if not dharma.update_completion_notes(cur, completion_id, notes, owner=connections.owner_id()):
            raise NotFound("Unknown completion")
        return {"id": completion_id, "notes": notes}
    return connections.command(credential, "manage", request_id, "edit_completion_notes",
                               {"completion_id": completion_id, "notes": notes}, apply)


def delete_task(credential, request_id, task_id):
    def apply(cur, identity):
        _owner_only(identity)
        if not dharma.delete_task(cur, task_id, owner=connections.owner_id()):
            raise NotFound("Unknown task")
        return {"deleted": True, "id": task_id}
    return connections.command(credential, "manage", request_id, "delete_task", {"task_id": task_id}, apply)


def move_tag(credential, tag_id, parent_tag_id):
    _owner_only(connections.read_identity(credential))
    try:
        return governance.move(tag_id, parent_tag_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def save_dokim_rule(credential, request_id, subtree_slug, name, rule, enabled, priority):
    fields = dict(subtree_slug=subtree_slug, name=name, rule=rule, enabled=enabled, priority=priority)

    def apply(cur, identity):
        return dokim.upsert_subtree_rule(connections.owner_id(), **fields, cursor=cur,
                                         reporter=f"connection:{identity['id']}")
    return connections.command(credential, "manage", request_id, "save_dokim_rule", fields, apply)


def delete_dokim_rule(credential, request_id, rule_id):
    def apply(cur, _identity):
        if not dokim.delete_subtree_rule(connections.owner_id(), rule_id, cursor=cur):
            raise NotFound("Dokim subtree rule not found")
        return {"deleted": True, "id": rule_id}
    return connections.command(credential, "manage", request_id, "delete_dokim_rule", {"rule_id": rule_id}, apply)


def save_dokim_precedence(credential, request_id, subtree_slug, record_type, providers, mode, enabled):
    fields = dict(subtree_slug=subtree_slug, record_type=record_type, providers=providers, mode=mode, enabled=enabled)

    def apply(cur, _identity):
        return dokim_precedence.upsert_provider_precedence(connections.owner_id(), **fields, cursor=cur)
    return connections.command(credential, "manage", request_id, "save_dokim_precedence", fields, apply)


def delete_dokim_precedence(credential, request_id, precedence_id):
    def apply(cur, _identity):
        if not dokim_precedence.delete_provider_precedence(connections.owner_id(), precedence_id, cursor=cur):
            raise NotFound("Dokim provider precedence rule not found")
        return {"deleted": True, "id": precedence_id}
    return connections.command(credential, "manage", request_id, "delete_dokim_precedence",
                               {"precedence_id": precedence_id}, apply)


# ---- What they return. The summaries' schemas come from the models that build them.

_, _summaries = models_json_schema(
    [(model, "serialization") for model in (DomainSummaryResponse, MaintenanceSnapshotResponse)],
    ref_template="#/components/schemas/{model}")
SUMMARY_SCHEMAS = _summaries["$defs"]


def _row(required, **properties):
    return {"type": "object", "required": required, "properties": properties, "additionalProperties": True}


DHARMA_RESPONSE_SCHEMAS = {
    "TimedTask": {"allOf": [ref("Task"), _row(["time_remaining"], time_remaining=nullable(
        {"type": "integer", "description": "Hours until it is due, negative once overdue; null without a due date"}))]},
    "CompletionNotesResult": _row(["id", "notes"], id={"type": "integer"}, notes={"type": "string"}),
    "Deleted": _row(["deleted", "id"], deleted={"type": "boolean"}, id={"type": "integer"}),
    "MovedTag": _row(["id", "parent_tag_id"], id={"type": "integer"}, parent_tag_id=nullable({"type": "integer"})),
    "DokimRule": _row(["id", "subtree_slug", "name", "rule", "enabled", "priority"],
                      id={"type": "integer"}, subtree_slug={"type": "string"}, name={"type": "string"},
                      rule={"type": "object", "additionalProperties": True}, enabled={"type": "boolean"},
                      priority={"type": "integer"}),
    "DokimPrecedence": _row(["id", "subtree_slug", "record_type", "providers", "mode", "enabled"],
                            id={"type": "integer"}, subtree_slug={"type": "string"}, record_type={"type": "string"},
                            providers={"type": "array", "items": {"type": "string"}},
                            mode={"type": "string", "enum": sorted(dokim_precedence.VALID_PRECEDENCE_MODES)},
                            enabled={"type": "boolean"}),
    "DokimCheck": _row(["id", "task_id", "status"], id={"type": "integer"}, task_id=nullable({"type": "integer"}),
                       completion_id=nullable({"type": "integer"}), provider_id=nullable({"type": "string"}),
                       status={"type": "string", "enum": sorted(dokim.VALID_CHECK_STATUSES)}),
}


OPERATIONS = [
    Operation("listTimeRemaining", "GET", "/api/tasks/remainder", list_time_remaining,
              "Active tasks with the hours left on each, soonest first", "read", ["TimedTask"], query=DueQuery,
              errors=("422",)),
    Operation("listOverdueTasks", "GET", "/api/tasks/overdue", list_overdue, "Active tasks past their due date",
              "read", ["TimedTask"], query=DueQuery, errors=("422",)),
    Operation("listDueSoonTasks", "GET", "/api/tasks/due-soon", list_due_soon,
              "Active tasks due in the next hours", "read", ["TimedTask"], query=DueSoonQuery, errors=("422",)),
    Operation("deleteTask", "DELETE", "/api/tasks/{task_id:int}", delete_task,
              "Permanently delete a task and its history (owner-only). Archive it to keep the history",
              "manage,confirm", "Deleted", retry=True, errors=("400", "404")),
    Operation("editCompletionNotes", "PATCH", "/api/completions/{completion_id:int}", edit_completion_notes,
              "Replace the notes on a check-in", "manage", "CompletionNotesResult", body=CompletionNotes,
              invalid="Invalid notes", retry=True, errors=("400", "404", "422")),
    Operation("moveTag", "PATCH", "/api/tags/{tag_id:int}/parent", move_tag,
              "Move a tag, with everything under it, inside its category (owner-only)", "manage,confirm", "MovedTag",
              body=TagParent, invalid="Invalid tag move", errors=("400", "409", "422")),
    Operation("getDomainSummary", "GET", "/api/summary/domains", domain_summary,
              "Tasks, check-ins and points per category", "read", "DomainSummaryResponse", query=DomainSummaryQuery,
              errors=("422",)),
    Operation("getMaintenanceSnapshot", "GET", "/api/summary/maintenance", maintenance_snapshot,
              "What needs attention: overdue, due soon, untagged and stale tasks", "read",
              "MaintenanceSnapshotResponse", query=MaintenanceQuery, errors=("422",)),
    Operation("listDokimRules", "GET", "/api/dokim/rules", list_dokim_rules, "Dokim's rules per Soul Tree subtree",
              "read", ["DokimRule"], query=DokimRulesQuery, errors=("400", "422")),
    Operation("saveDokimRule", "POST", "/api/dokim/rules", save_dokim_rule,
              "Create or replace the rule with this subtree and name", "manage", "DokimRule", body=DokimRuleBody,
              invalid="Invalid Dokim rule", retry=True, errors=("400", "422")),
    Operation("deleteDokimRule", "DELETE", "/api/dokim/rules/{rule_id:int}", delete_dokim_rule,
              "Delete a subtree rule", "manage", "Deleted", retry=True, errors=("400", "404")),
    Operation("listDokimPrecedence", "GET", "/api/dokim/precedence", list_dokim_precedence,
              "Which provider wins when several report the same activity", "read", ["DokimPrecedence"],
              query=DokimPrecedenceQuery, errors=("400", "422")),
    Operation("saveDokimPrecedence", "POST", "/api/dokim/precedence", save_dokim_precedence,
              "Create or replace the ranking for this subtree and record type", "manage", "DokimPrecedence",
              body=DokimPrecedenceBody, invalid="Invalid provider precedence", retry=True, errors=("400", "422")),
    Operation("deleteDokimPrecedence", "DELETE", "/api/dokim/precedence/{precedence_id:int}",
              delete_dokim_precedence, "Delete a provider ranking", "manage", "Deleted", retry=True,
              errors=("400", "404")),
    Operation("listDokimChecks", "GET", "/api/dokim/checks", list_dokim_checks, "Dokim's check queue, newest first",
              "read", ["DokimCheck"], query=DokimChecksQuery, errors=("400", "422")),
]
