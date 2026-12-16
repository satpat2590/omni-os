 # main.py
import os
import asyncio
import calendar
import re
from contextlib import nullcontext
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from dotenv import load_dotenv
from utils.auth import AgentPrincipal, principal_scope, require_read_agent, require_write_agent, user_for_agent
from utils.data import (
    CompletionActionResponse,
    CompletionData,
    CompletionResponse,
    CompletionUpdate,
    DokimRunRequest,
    DomainSummaryItem,
    DomainSummaryResponse,
    DomainSummaryTotals,
    MaintenanceSnapshotResponse,
    SubtreeRuleCreate,
    ProviderPrecedenceCreate,
    TaskCreate,
    TaskRemainderResponse,
    TaskResponse,
    TaskUpdate,
    TaskVerificationUpdate,
)
from utils.tags import auto_tag_task
from psycopg2.extras import Json
from utils import connections, dokim, dokim_precedence, dokim_rules, dokim_runner, evidence as evidence_store, governance, routines
from utils.data import TagMove

# Set up the FastAPI backend. Use uvicorn as your web server (preferably)
app = FastAPI()

load_dotenv()

# Shared Postgres query client (see utils/db.py) — the tags pipeline reuses the same instance.
from utils.db import db  # noqa: E402

DEFAULT_CATEGORIES = ("mental", "physical", "social", "financial")
DEFAULT_DUE_SOON_HOURS = 24
DEFAULT_STALE_DAYS = 7
DEFAULT_CORS_ORIGINS = ("http://localhost:3000", "http://localhost:5173")
VALID_CREDIT_FILTERS = ("all", "trusted", "verified")
CreditFilter = Literal["all", "trusted", "verified"]


def _normalize_credit_state(raw: Optional[str]) -> str:
    if raw in ("verified", "self_verified", "unverified"):
        return raw
    return "unverified"


def _task_credit_mode(task: Optional[Dict]) -> str:
    if not task:
        return "standard"
    spec = dokim_rules.parse_task_verification(task)
    if spec and spec.get("credit_mode") == "verified_only":
        return "verified_only"
    return "standard"


def _effective_points(points: float, credit_state: str, credit_filter: str, task_credit_mode: str = "standard") -> float:
    """Effective points for one completion under the requested credit filter and per-task credit_mode.

    ``task_completions.points`` is never mutated ("book credit once"). A task with
    ``verification.credit_mode == 'verified_only'`` contributes 0 effective points until
    ``credit_state == 'verified'``, while still appearing in ``unverified_points`` or
    ``self_verified_points`` breakdowns.
    """
    state = _normalize_credit_state(credit_state)
    if task_credit_mode == "verified_only" and state != "verified":
        return 0.0
    if credit_filter == "verified":
        return points if state == "verified" else 0.0
    if credit_filter == "trusted":
        return points if state in ("verified", "self_verified") else 0.0
    return points


def _completion_earns_points(points) -> bool:
    """Whether one completion counts toward ``completed_tasks`` and ``verified_completions``.

    Only a completion that earns points counts (OMNI-183). The amount is the book
    credit stored on that completion (``task_completions.points``, the same number
    check-in recorded), not the credit-filter effective total. Credit filters and
    ``verified_only`` gating change displayed point totals only, so a booked award
    still counts while it is waiting to be verified and showing 0 effective points.

    Zero and missing points do not count: errands and other no-award check-ins stay
    in the completion list without moving these counters. A negative value is a
    penalty (a late one-off); it still changes point totals and does not count as
    points earned. Magnitude does not matter past the sign: one point counts as
    one completion. A completion linked to several tags still counts once on each
    of those tags; the point split is not a fractional completion, and a zero-point
    completion increments none of them.
    """
    try:
        return float(points or 0) > 0
    except (TypeError, ValueError):
        return False


def cors_origins() -> List[str]:
    """Allowed CORS origins: loopback defaults plus comma-separated ATMA_CORS_ORIGINS."""
    origins = list(DEFAULT_CORS_ORIGINS)
    for raw in os.getenv("ATMA_CORS_ORIGINS", "").split(","):
        origin = raw.strip()
        if origin and origin not in origins:
            origins.append(origin)
    return origins


# CORS for your frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)


def _declared_query_names(dependant) -> set:
    """Query parameter names a route and its dependencies actually read."""
    names = set()
    for field in getattr(dependant, "query_params", ()):
        names.add(getattr(field, "alias", None) or field.name)
    for child in getattr(dependant, "dependencies", ()):
        names.update(_declared_query_names(child))
    return names


class StrictQueryRoute(APIRoute):
    """Refuse query parameters the handler does not declare.

    FastAPI otherwise ignores them, so a caller can believe a filter ran.
    The body matches FastAPI's own validation error: ``{"detail": [...]}``.
    """

    def get_route_handler(self):
        original = super().get_route_handler()

        async def strict_query(request: Request):
            allowed = _declared_query_names(self.dependant)
            unknown = [key for key in request.query_params.keys() if key not in allowed]
            if unknown:
                return JSONResponse(
                    status_code=422,
                    content={
                        "detail": [
                            {
                                "type": "extra_forbidden",
                                "loc": ["query", name],
                                "msg": f"Unrecognized query parameter: {name}",
                                "input": request.query_params.get(name),
                            }
                            for name in unknown
                        ]
                    },
                )
            return await original(request)

        return strict_query


app.router.route_class = StrictQueryRoute


def parse_datetime(value: Optional[str]) -> Optional[datetime]:
    """Parse ISO timestamps from Postgres into timezone-aware datetimes."""
    if not value:
        return None

    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso_utc(value) -> Optional[str]:
    """Format a datetime or ISO string as an ISO-8601 UTC timestamp string."""
    dt = parse_datetime(value)
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat()


def _completion_connection_name(item: Dict) -> Optional[str]:
    """Resolve the acting connection's name from the row or its check_in actor snapshot."""
    if item.get("connection_name"):
        return item["connection_name"]
    check_in = item.get("check_in")
    if isinstance(check_in, dict):
        actor = check_in.get("actor")
        if isinstance(actor, dict) and actor.get("name"):
            return actor["name"]
    return None


def due_sort_key(task: Dict) -> datetime:
    due_date = parse_datetime(task.get("due_date"))
    return due_date or datetime.max.replace(tzinfo=timezone.utc)


def with_time_remaining(task: Dict, now: Optional[datetime] = None) -> Dict:
    now = now or datetime.now(timezone.utc)
    enriched = dict(task)
    due_date = parse_datetime(task.get("due_date"))
    if due_date:
        enriched["time_remaining"] = int((due_date - now).total_seconds() // 3600)
    else:
        enriched["time_remaining"] = None
    return enriched


def _resolve_user_id(name: Optional[str]) -> Optional[int]:
    """Look up a user ID by name from the users table."""
    if not name:
        return None
    try:
        response = db.table("users").select("id").eq("name", name).execute()
        return response.data[0]["id"] if response.data else None
    except Exception:
        return None


def _resolve_user_name(user_id: Optional[int]) -> Optional[str]:
    """Look up a user name by ID from the users table."""
    if not user_id:
        return None
    try:
        response = db.table("users").select("name").eq("id", user_id).execute()
        return response.data[0]["name"] if response.data else None
    except Exception:
        return None


def fetch_tasks(active_only: bool = False, assigned_to: Optional[str] = None, *, owner_id=None, task_id=None) -> List[Dict]:
    """Fetch tasks, optionally filtered by active status and assigned user."""
    query = db.table("tasks").select("*")
    if active_only:
        query = query.eq("is_active", True)
    if assigned_to:
        user_id = _resolve_user_id(assigned_to)
        if user_id:
            query = query.eq("assigned_to", user_id)
        else:
            return []  # Unknown user — return empty
    if owner_id is not None:
        tasks = db.query("""SELECT * FROM tasks WHERE (assigned_to=%s OR assigned_to IS NULL)
                            AND (%s=false OR is_active) AND (%s::int IS NULL OR id=%s) ORDER BY id""",
                         (owner_id, active_only, task_id, task_id))
    else:
        tasks = query.execute().data or []

    if not tasks:
        return tasks

    # Resolve all referenced user IDs in a batch instead of one query per task (avoids N+1).
    user_ids = {t.get("assigned_to") for t in tasks} | {t.get("created_by") for t in tasks}
    user_ids.discard(None)
    name_by_id: Dict[int, str] = {}
    if user_ids:
        users_resp = db.table("users").select("id, name").in_("id", sorted(user_ids)).execute()
        name_by_id = {row["id"]: row["name"] for row in (users_resp.data or [])}

    for t in tasks:
        t["assigned_to_name"] = name_by_id.get(t.get("assigned_to"))
        t["created_by_name"] = name_by_id.get(t.get("created_by"))
    scheduled = [t for t in tasks if t.get("routine") and t["is_active"]]
    if scheduled:
        now = datetime.now(timezone.utc)
        earliest = min(routines.window(t["routine"], parse_datetime(t["created_at"]), now)[0] for t in scheduled)
        recent = db.query("""SELECT task_id,completed_at FROM task_completions
                             WHERE task_id=ANY(%s) AND completed_at >= %s AND completed_at <= %s""",
                          ([t["id"] for t in scheduled], earliest, now))
        stamps = defaultdict(list)
        for event in recent:
            stamps[event["task_id"]].append(parse_datetime(event["completed_at"]))
        for t in scheduled:
            t["progress"] = routines.progress(t["routine"], parse_datetime(t["created_at"]), now, stamps[t["id"]])
    return tasks


def filter_tasks_by_category(tasks: List[Dict], category: Optional[str]) -> List[Dict]:
    if not category:
        return tasks
    return [task for task in tasks if task.get("category") == category]


def classify_active_tasks(tasks: List[Dict], due_soon_hours: int, now: Optional[datetime] = None):
    now = now or datetime.now(timezone.utc)
    due_soon_cutoff = now + timedelta(hours=due_soon_hours)

    overdue = []
    due_soon = []
    no_due_date = []

    for task in tasks:
        due_date = parse_datetime(task.get("due_date"))
        if not due_date:
            no_due_date.append(task)
            continue
        if due_date < now:
            overdue.append(task)
        elif due_date <= due_soon_cutoff:
            due_soon.append(task)

    overdue.sort(key=due_sort_key)
    due_soon.sort(key=due_sort_key)
    no_due_date.sort(key=lambda task: task.get("id", 0))
    return overdue, due_soon, no_due_date


def fetch_completion_rows(limit: Optional[int] = None, offset: int = 0, *, owner_id=None,
                          include_unassigned: bool = True, task_id: Optional[int] = None) -> List[Dict]:
    """Completions, newest first, each with its task's title and category under "tasks", and the
    verdict and rationale of Dokim's latest assessment (None when it was never assessed).

    ``owner_id`` scopes the result to that user's tasks. Unassigned legacy rows (no ``assigned_to``)
    predate task assignment and belong to the owner, so they are included for owner principals;
    pass ``include_unassigned=False`` to exclude them for a named agent's own history.
    ``task_id`` keeps only that task's rows."""
    statement = (
        "select c.*, case when t.id is null then null"
        " else json_build_object('title', t.title, 'category', t.category) end as tasks,"
        " coalesce(c.check_in->'actor'->>'name', conn.name) as connection_name,"
        " a.verdict, a.rationale"
        " from task_completions c left join tasks t on t.id = c.task_id"
        " left join atma_connections conn on conn.id = c.connection_id"
        " left join lateral (select verdict, rationale from dokim_assessments d where d.completion_id = c.id"
        " order by d.created_at desc, d.id desc limit 1) a on true"
    )
    params: list = []
    filters = []
    if owner_id is not None:
        if include_unassigned:
            filters.append("t.id is not null and (t.assigned_to=%s or t.assigned_to is null)")
        else:
            filters.append("t.id is not null and t.assigned_to=%s")
        params.append(owner_id)
    if task_id is not None:
        filters.append("c.task_id=%s")
        params.append(task_id)
    if filters:
        statement += " where " + " and ".join(filters)
    statement += " order by c.completed_at desc,c.id desc"
    if limit is not None:
        statement += " limit %s offset %s"
        params.extend([limit, offset])
    return db.query(statement, params)


def transform_completion_rows(rows: List[Dict]) -> List[Dict]:
    completions = []
    for item in rows:
        task_info = item.get("check_in") or item.get("tasks") or {}
        completions.append(
            {
                "id": item["id"],
                "check_in": item.get("check_in"),
                "task_id": item["task_id"],
                "task_title": task_info.get("title", "Unknown Task"),
                "task_category": task_info.get("category", "unknown"),
                "completed_at": item["completed_at"],
                "notes": item.get("notes"),
                "was_late": item.get("was_late", False),
                "quality": item.get("completion_quality"),
                "time_spent_minutes": item.get("time_spent_minutes"),
                "points": item.get("points", 0) or 0,
                "credit_state": item.get("credit_state") or "unverified",
                "source": item.get("source") or SELF_REPORT,
                "connection_id": item.get("connection_id"),
                "connection_name": _completion_connection_name(item),
                "verdict": item.get("verdict"),
                "rationale": item.get("rationale"),
            }
        )
    return completions


def _principal_tasks(agent: AgentPrincipal, *, active_only: bool = True) -> List[Dict]:
    """Tasks in the authenticated principal's ownership scope.

    Owner principals also see unassigned legacy rows; named agents see only their own assignments.
    """
    user_id, is_owner = principal_scope(agent)
    if is_owner:
        return fetch_tasks(active_only=active_only, owner_id=user_id)
    return fetch_tasks(active_only=active_only, assigned_to=agent.name)


def _completion_owned_by(completion_id: int, agent: AgentPrincipal) -> Dict:
    """Load a completion and enforce that it belongs to the principal's ownership scope.

    Raises 404 for a missing completion or one owned by someone else, so a caller learns nothing
    about another owner's rows.
    """
    user_id, is_owner = principal_scope(agent)
    if user_id is None:
        raise HTTPException(status_code=404, detail="Completion not found")
    if is_owner:
        rows = db.query(
            "SELECT c.id, c.task_id FROM task_completions c JOIN tasks t ON t.id = c.task_id"
            " WHERE c.id = %s AND (t.assigned_to = %s OR t.assigned_to IS NULL)",
            (completion_id, user_id),
        )
    else:
        rows = db.query(
            "SELECT c.id, c.task_id FROM task_completions c JOIN tasks t ON t.id = c.task_id"
            " WHERE c.id = %s AND t.assigned_to = %s",
            (completion_id, user_id),
        )
    if not rows:
        raise HTTPException(status_code=404, detail="Completion not found")
    return rows[0]


def _task_owned_by(task_id: int, agent: AgentPrincipal) -> Dict:
    """Load a task and enforce that it belongs to the principal's ownership scope.

    Same rule as ``_completion_owned_by``: 404 for a missing task or one owned by someone else,
    so a caller learns nothing about another owner's rows. Owner principals may also reach
    unassigned legacy rows. A named agent reaches only rows assigned to its own ``users`` row,
    and a principal with no ``users`` row reaches nothing.
    """
    user_id, is_owner = principal_scope(agent)
    if user_id is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if is_owner:
        rows = db.query(
            "SELECT id FROM tasks WHERE id = %s AND (assigned_to = %s OR assigned_to IS NULL)",
            (task_id, user_id),
        )
    else:
        rows = db.query(
            "SELECT id FROM tasks WHERE id = %s AND assigned_to = %s",
            (task_id, user_id),
        )
    if not rows:
        raise HTTPException(status_code=404, detail="Task not found")
    return rows[0]


def calculate_points(task_data: Dict, quality_score: int, was_late: bool) -> int:
    base_points = (task_data.get("priority") or 0) * 10

    recurrence_pattern = (task_data.get("recurrence_pattern") or "").lower()
    if task_data.get("is_recurring") and "daily" in recurrence_pattern:
        base_points = int(base_points * 0.3)

    if quality_score >= 4:
        base_points = int(base_points * 1.2)
    elif quality_score <= 2:
        base_points = int(base_points * 0.8)

    if was_late:
        base_points = -base_points

    return base_points


def _scoped_completion_history(agent: AgentPrincipal, *, limit: int, offset: int,
                               task_id: Optional[int] = None) -> List[Dict]:
    """Completion history in the principal's ownership scope.

    Owner principals include unassigned legacy rows. A named agent with no ``users`` row sees
    nothing, the same as the agent history route. ``task_id`` keeps only that task's rows.
    """
    user_id, is_owner = principal_scope(agent)
    if user_id is None:
        return []
    rows = fetch_completion_rows(
        limit=limit, offset=offset, owner_id=user_id, include_unassigned=is_owner, task_id=task_id,
    )
    return transform_completion_rows(rows)


def _creation_attribution(task: TaskCreate, agent: AgentPrincipal) -> tuple[Optional[int], Optional[int]]:
    """``(assigned_to, created_by)`` for a new task.

    The owner principal keeps the legacy default: assigned to ``ATMA_OWNER_ID`` unless the body
    names someone, and ``created_by`` only when the body names someone. A named agent is attributed
    to its own ``users`` row. Naming another owner is a 404 and creates nothing, the same answer as
    touching another owner's row.
    """
    user_id, is_owner = principal_scope(agent)
    if is_owner:
        assigned = _resolve_user_id(task.assigned_to) if task.assigned_to else user_id
        creator = _resolve_user_id(task.created_by)
        return assigned, creator
    if user_id is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.assigned_to and _resolve_user_id(task.assigned_to) != user_id:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.created_by and _resolve_user_id(task.created_by) != user_id:
        raise HTTPException(status_code=404, detail="Task not found")
    return user_id, user_id


def add_months(current_due: datetime, months: int) -> datetime:
    month_index = current_due.month - 1 + months
    year = current_due.year + month_index // 12
    month = month_index % 12 + 1
    day = min(current_due.day, calendar.monthrange(year, month)[1])
    return current_due.replace(year=year, month=month, day=day)


def add_years(current_due: datetime, years: int) -> datetime:
    target_year = current_due.year + years
    day = min(current_due.day, calendar.monthrange(target_year, current_due.month)[1])
    return current_due.replace(year=target_year, day=day)


def calculate_next_due_date(
    current_due: datetime,
    pattern: Optional[str],
    completed_at: Optional[datetime] = None,
) -> datetime:
    """Next due date for a recurring task.

    Anchored on `completed_at` (when given), NOT on the stored due_date:
    anchoring on a stale/corrupted stored date makes the error compound
    forever (a daily task whose due_date drifted to 2027 would keep
    returning 2027+1d on every completion). The stored due_date only
    contributes its time-of-day, so the daily boundary stays stable.
    """
    normalized = (pattern or "").strip().lower()

    anchor = completed_at or current_due
    if current_due is not None:
        # Preserve the recurrence boundary's time-of-day when it's sane.
        anchor = anchor.replace(
            hour=current_due.hour,
            minute=current_due.minute,
            second=current_due.second,
            microsecond=current_due.microsecond,
        )

    def next_after(dt: datetime, step: timedelta) -> datetime:
        candidate = dt
        # Walk forward until strictly after the anchor moment.
        while candidate <= anchor:
            candidate += step
        return candidate

    if normalized == "daily":
        return next_after(anchor, timedelta(days=1))
    if normalized == "weekly":
        return next_after(anchor, timedelta(weeks=1))
    if normalized == "monthly":
        return next_after(add_months(anchor, 1), timedelta(0)) if anchor <= add_months(anchor, 1) else add_months(anchor, 2)
    if normalized == "yearly":
        return add_years(anchor, 1) if add_years(anchor, 1) > anchor else add_years(anchor, 2)

    match = re.match(r"every (\d+) days?", normalized)
    if match:
        return next_after(anchor, timedelta(days=max(1, int(match.group(1)))))

    match = re.match(r"every (\d+) weeks?", normalized)
    if match:
        return next_after(anchor, timedelta(weeks=max(1, int(match.group(1)))))

    return next_after(anchor, timedelta(weeks=1))


SELF_REPORT = "self_report"  # the owner's own check-in, and every completion before migration 009
VERIFIER = "verifier"        # a device or data verifier (scripts/auto_verify.py) found the evidence
# An occurrence time this far in the future still counts as "now": a client clock a few minutes
# ahead must not turn a legitimate offline check-in into a rejected one.
_FUTURE_SKEW = timedelta(minutes=5)


def complete_task_record(task_id: int, completion_data: Optional[CompletionData], *, cursor=None, owner=None,
                         source: str = SELF_REPORT, connection_id=None, actor: Optional[Dict] = None,
                         at: Optional[datetime] = None) -> Dict:
    """Record a check-in. Every completion is written here: the app, the CLI, the connection bridge
    and the nightly verifier.

    source is the channel (self_report, mcp, rest, verifier) and connection_id the atma_connections
    row that made it; actor names who acted, as the snapshot keeps it. at back-dates the completion
    (an offline client replaying its queue, or a verifier checking an earlier day); it defaults to
    now. The occurrence time is normalized to aware UTC; a client's occurrence must not be in the
    future (a little slack absorbs clock skew), while the verifier writes at its own observed evidence
    time. A routine task's window and quota are then computed in its home time zone at that occurrence
    time. Evidence offered with the check-in is stored as an immutable version and
    linked (one observed thing per source and external ID, so the same workout can't complete the task
    twice), and the task's trust policy (utils/dokim) decides credit_state; without a policy the
    completion stays unverified."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (task_id,))
        task = cur.fetchone()
        if not task or (owner is not None and task["assigned_to"] not in (None, owner)):
            raise HTTPException(status_code=404, detail="Task not found")
        policy = dokim.policy_of(task)
        try:
            dokim.admit(policy, source)
        except dokim.Refused as refused:
            raise HTTPException(status_code=403, detail=str(refused))
        now = datetime.now(timezone.utc)
        if at is not None:
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)  # older clients may send a naive timestamp
            at = at.astimezone(timezone.utc)
            if source != VERIFIER and at > now + _FUTURE_SKEW:
                # Clients may backdate, but never write a completion that hasn't happened yet.
                # The verifier writes at its observed evidence time, which its own window logic bounds.
                raise HTTPException(status_code=400, detail="A check-in cannot occur in the future")
            now = at
        rule = task["routine"]
        recurring = bool(task["is_recurring"])
        due = task["due_date"]
        offered = completion_data.evidence.model_dump(mode="json") if completion_data and completion_data.evidence else None
        holder = owner if owner is not None else (task["assigned_to"] or connections.owner_id())
        if offered:
            known = evidence_store.find(cur, holder, offered)
            backed = known and evidence_store.completion_backed_by_external(
                cur, holder, known["source"], known["external_id"], task_id)
            if backed:
                return dict(message="Already recorded: this evidence already completed the task", task_id=task_id,
                            completed_at=backed["completed_at"], points_earned=0, is_recurring=recurring,
                            next_due=due, completion_id=backed["id"], evidence_id=known["id"])
        cur.execute("SELECT completed_at,points FROM task_completions WHERE task_id=%s ORDER BY completed_at DESC LIMIT 1",
                    (task_id,))
        last = cur.fetchone()
        already = False
        if not task["is_active"]:
            if recurring or not last:
                raise HTTPException(status_code=409, detail="This task is archived")
            already = True
        elif rule:
            start, end, _ = routines.window(rule, task["created_at"], now)
            cur.execute("SELECT completed_at FROM task_completions WHERE task_id=%s AND completed_at >= %s AND completed_at < %s",
                        (task_id, start, end))
            state = routines.progress(rule, task["created_at"], now, (r["completed_at"] for r in cur.fetchall()))
            already = not state["can_check_in"]
        elif recurring and last:
            days = {"daily":1, "weekly":7, "monthly":31, "yearly":366}.get((task["recurrence_pattern"] or "").lower(), 2)
            cutoff = now - timedelta(days=days)
            if due and task["recurrence_pattern"] in ("daily","weekly","monthly","yearly"):
                cutoff = min(cutoff, due - timedelta(hours=1))
            already = last["completed_at"] >= cutoff
        if already:
            return dict(message="Already recorded", task_id=task_id, completed_at=last["completed_at"],
                        points_earned=0, is_recurring=recurring, next_due=due)
        quality = completion_data.quality if completion_data and completion_data.quality is not None else 3
        notes = completion_data.notes if completion_data else ""
        late = bool(not rule and due and now > due)
        errand = task.get("category") == governance.ERRAND
        # An errand is tracked and completed like any task, but it never grows the Soul Tree.
        points = 0 if errand else (routines.POINTS if rule else calculate_points(task, quality, late))
        cur.execute("""WITH RECURSIVE paths AS (
            SELECT t.id AS leaf,t.category,t.parent_tag_id,ARRAY[t.name::text] AS names
              FROM tags t JOIN task_tags l ON t.id=l.tag_id WHERE l.task_id=%s
            UNION ALL SELECT p.leaf,p.category,t.parent_tag_id,t.name::text || p.names
              FROM paths p JOIN tags t ON t.id=p.parent_tag_id)
            SELECT leaf,category,names FROM paths WHERE parent_tag_id IS NULL ORDER BY leaf""", (task_id,))
        paths = cur.fetchall()
        who = actor or ({"kind": "owner"} if source == SELF_REPORT else {"kind": dokim.actor_kind(source)})
        snapshot = dict(title=task["title"], category=task["category"], tag_ids=[p["leaf"] for p in paths],
                        tag_paths=[[p["category"].title(), *p["names"]] for p in paths], source=source,
                        kind=governance.task_kind(task), actor=who)
        proof = evidence_store.record(cur, holder, task_id, offered, reporter=_actor_label(who, source)) if offered else None
        if proof:
            evidence_summary = {key: proof[key] for key in ("kind", "source", "external_id")}
            metadata = proof["meta"]
            summary = metadata.get("summary") if isinstance(metadata, dict) else None
            if isinstance(summary, str):
                evidence_summary["summary"] = summary
            snapshot["evidence"] = {key: value for key, value in evidence_summary.items() if value is not None}
        next_due = None
        if rule:
            snapshot.update(routine=rule, period_start=state["start"], period_end=state["end"],
                            target=state["target"], local_day=now.astimezone(start.tzinfo).date().isoformat())
        elif recurring:
            next_due = calculate_next_due_date(due or now, task["recurrence_pattern"], completed_at=now)
        cur.execute("""INSERT INTO task_completions(task_id,completed_at,completion_quality,notes,was_late,points,check_in,
                                                     source,connection_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id, credit_state""",
                    (task_id,now,quality,notes,late,points,Json(snapshot),source,connection_id))
        completion = cur.fetchone()
        if proof:
            evidence_store.link(cur, completion["id"], proof["id"])
        credit = completion["credit_state"]
        if policy is not None and source != VERIFIER:  # a verifier records its own, richer assessment
            decision = dokim.judge(policy, source=source, quality=quality, evidence=proof)
            inputs = {"evidence": [str(proof["id"])] if proof else []}
            if proof:
                inputs["evidence_versions"] = [evidence_store.version_ref(proof)]
            dokim.assess(cur, completion_id=completion["id"], task_id=task_id, tier="static", policy=policy,
                         actor=_actor_label(who, source), inputs=inputs,
                         **decision)
            credit = decision["credit_state"]
        if source != VERIFIER and credit != "verified":
            resolved_rule = dokim_rules.resolve_task_rule(cur, task, holder)
            if resolved_rule is not None:
                ws, we = dokim_runner.check_window_for_completion(task, now, resolved_rule)
                provs = dokim_rules.rule_providers(
                    resolved_rule.rule,
                    legacy_verifier=resolved_rule.legacy_verifier,
                )
                if provs and len(provs) == 1:
                    check_provider = next(iter(provs))
                elif resolved_rule.legacy_verifier in ("whoop_workout", "whoop_deficit"):
                    check_provider = "whoop"
                else:
                    check_provider = None
                dokim.enqueue_check(
                    cur,
                    owner_id=holder,
                    task_id=task_id,
                    completion_id=completion["id"],
                    window_start=ws,
                    window_end=we,
                    provider_id=check_provider,
                    rule_snapshot=resolved_rule.snapshot(),
                    next_run_at=now,
                )
        if not recurring:
            cur.execute("UPDATE tasks SET is_active=false WHERE id=%s", (task_id,))
        elif next_due:
            cur.execute("UPDATE tasks SET due_date=%s WHERE id=%s", (next_due,task_id))
        message = "Errand done (errands earn no Soul Tree points)" if errand else f"Recorded {points} points"
        return dict(message=message, task_id=task_id, completed_at=now, points_earned=points,
                    is_recurring=recurring, next_due=next_due, completion_id=completion["id"],
                    credit_state=credit, evidence_id=proof["id"] if proof else None)


def _actor_label(who: Dict, source: str) -> str:
    """The assessment's actor: the connection, the verifier, or the owner."""
    if who.get("connection_id"):
        return f"connection:{who['connection_id']}"
    if who.get("verifier"):
        return f"verifier:{who['verifier']}"
    return who.get("kind") or source


def collect_category_set(tasks: List[Dict], completion_rows: List[Dict]) -> List[str]:
    categories = set(DEFAULT_CATEGORIES)
    categories.update(task.get("category") for task in tasks if task.get("category"))
    categories.update((row.get("tasks") or {}).get("category") for row in completion_rows if row.get("tasks"))
    return [category for category in DEFAULT_CATEGORIES if category in categories] + sorted(
        category for category in categories if category and category not in DEFAULT_CATEGORIES
    )


def build_domain_summary_payload(
    due_soon_hours: int = DEFAULT_DUE_SOON_HOURS,
    recent_completion_limit: int = 10,
    credit: CreditFilter = "all",
) -> Dict:
    if credit not in VALID_CREDIT_FILTERS:
        raise ValueError(f"credit must be one of {VALID_CREDIT_FILTERS}, got {credit!r}")
    now = datetime.now(timezone.utc)
    tasks = fetch_tasks(active_only=False)
    active_tasks = [task for task in tasks if task.get("is_active")]
    overdue_tasks, due_soon_tasks, _ = classify_active_tasks(active_tasks, due_soon_hours, now)
    completion_rows = fetch_completion_rows()
    categories = collect_category_set(tasks, completion_rows)
    credit_mode_by_task = {task["id"]: _task_credit_mode(task) for task in tasks}

    active_counts = Counter(task["category"] for task in active_tasks if task.get("category"))
    overdue_counts = Counter(task["category"] for task in overdue_tasks if task.get("category"))
    due_soon_counts = Counter(task["category"] for task in due_soon_tasks if task.get("category"))
    recurring_counts = Counter(
        task["category"]
        for task in active_tasks
        if task.get("category") and task.get("is_recurring")
    )
    completed_counts = Counter()
    verified_counts = Counter()
    points_by_category = Counter()
    verified_by_category = Counter()
    self_verified_by_category = Counter()
    unverified_by_category = Counter()
    last_completed_at: Dict[str, Optional[datetime]] = {}
    # Counters follow book credit (points > 0). Point totals below are unchanged.
    earning_completions = 0

    for row in completion_rows:
        raw_pts = int(row.get("points", 0) or 0)
        earns = _completion_earns_points(raw_pts)
        if earns:
            earning_completions += 1
        task_info = row.get("tasks") or {}
        category = task_info.get("category")
        if not category:
            continue
        state = _normalize_credit_state(row.get("credit_state"))
        task_mode = credit_mode_by_task.get(row.get("task_id"), "standard")
        eff_pts = int(_effective_points(raw_pts, state, credit, task_mode))

        if earns:
            completed_counts[category] += 1
        points_by_category[category] += eff_pts
        if state == "verified":
            if earns:
                verified_counts[category] += 1
            verified_by_category[category] += raw_pts
        elif state == "self_verified":
            self_verified_by_category[category] += raw_pts
        else:
            unverified_by_category[category] += raw_pts

        completed_at = parse_datetime(row.get("completed_at"))
        if completed_at and (
            category not in last_completed_at or completed_at > last_completed_at[category]
        ):
            last_completed_at[category] = completed_at

    domains = []
    for category in categories:
        domains.append(
            DomainSummaryItem(
                category=category,
                active_tasks=active_counts.get(category, 0),
                overdue_tasks=overdue_counts.get(category, 0),
                due_soon_tasks=due_soon_counts.get(category, 0),
                recurring_tasks=recurring_counts.get(category, 0),
                completed_tasks=completed_counts.get(category, 0),
                verified_completions=verified_counts.get(category, 0),
                total_points=points_by_category.get(category, 0),
                verified_points=verified_by_category.get(category, 0),
                self_verified_points=self_verified_by_category.get(category, 0),
                unverified_points=unverified_by_category.get(category, 0),
                last_completed_at=last_completed_at.get(category),
            ).model_dump()
        )

    totals = DomainSummaryTotals(
        active_tasks=len(active_tasks),
        overdue_tasks=len(overdue_tasks),
        due_soon_tasks=len(due_soon_tasks),
        recurring_tasks=sum(1 for task in active_tasks if task.get("is_recurring")),
        completed_tasks=earning_completions,
        verified_completions=sum(verified_counts.values()),
        total_points=sum(points_by_category.values()),
        verified_points=sum(verified_by_category.values()),
        self_verified_points=sum(self_verified_by_category.values()),
        unverified_points=sum(unverified_by_category.values()),
    ).model_dump()

    return DomainSummaryResponse(
        generated_at=now,
        due_soon_window_hours=due_soon_hours,
        totals=totals,
        domains=domains,
        recent_completions=transform_completion_rows(completion_rows)[:recent_completion_limit],
    ).model_dump()


def build_maintenance_snapshot_payload(
    due_soon_hours: int = DEFAULT_DUE_SOON_HOURS,
    stale_after_days: int = DEFAULT_STALE_DAYS,
    recent_completion_limit: int = 10,
    credit: CreditFilter = "all",
) -> Dict:
    if credit not in VALID_CREDIT_FILTERS:
        raise ValueError(f"credit must be one of {VALID_CREDIT_FILTERS}, got {credit!r}")
    now = datetime.now(timezone.utc)
    all_tasks = fetch_tasks(active_only=False)
    active_tasks = [task for task in all_tasks if task.get("is_active")]
    credit_mode_by_task = {task["id"]: _task_credit_mode(task) for task in all_tasks}
    overdue_tasks, due_soon_tasks, no_due_date_tasks = classify_active_tasks(active_tasks, due_soon_hours, now)
    task_tags = db.table("task_tags").select("*").execute().data or []
    tagged_task_ids = {row["task_id"] for row in task_tags}
    stale_cutoff = now - timedelta(days=stale_after_days)

    untagged_active_tasks = [task for task in active_tasks if task.get("id") not in tagged_task_ids]
    stale_active_tasks = [
        task
        for task in active_tasks
        if parse_datetime(task.get("updated_at")) and parse_datetime(task.get("updated_at")) < stale_cutoff
    ]

    completion_rows = fetch_completion_rows()
    points_by_category = Counter()
    verified_points_by_category = Counter()
    self_verified_points_by_category = Counter()
    unverified_points_by_category = Counter()
    verified_completions = 0
    # Counters follow book credit (points > 0). Point totals below are unchanged.
    earning_completions = 0
    for row in completion_rows:
        raw_pts = int(row.get("points", 0) or 0)
        earns = _completion_earns_points(raw_pts)
        if earns:
            earning_completions += 1
        task_info = row.get("tasks") or {}
        category = task_info.get("category")
        if not category:
            continue
        state = _normalize_credit_state(row.get("credit_state"))
        task_mode = credit_mode_by_task.get(row.get("task_id"), "standard")
        points_by_category[category] += int(_effective_points(raw_pts, state, credit, task_mode))
        if state == "verified":
            if earns:
                verified_completions += 1
            verified_points_by_category[category] += raw_pts
        elif state == "self_verified":
            self_verified_points_by_category[category] += raw_pts
        else:
            unverified_points_by_category[category] += raw_pts

    return MaintenanceSnapshotResponse(
        generated_at=now,
        due_soon_window_hours=due_soon_hours,
        stale_after_days=stale_after_days,
        counts={
            "active_tasks": len(active_tasks),
            "overdue_tasks": len(overdue_tasks),
            "due_soon_tasks": len(due_soon_tasks),
            "tasks_without_due_date": len(no_due_date_tasks),
            "untagged_active_tasks": len(untagged_active_tasks),
            "stale_active_tasks": len(stale_active_tasks),
            "recurring_tasks": sum(1 for task in active_tasks if task.get("is_recurring")),
            "completed_tasks": earning_completions,
            "verified_completions": verified_completions,
        },
        active_by_category=dict(Counter(task["category"] for task in active_tasks if task.get("category"))),
        overdue_by_category=dict(Counter(task["category"] for task in overdue_tasks if task.get("category"))),
        due_soon_by_category=dict(Counter(task["category"] for task in due_soon_tasks if task.get("category"))),
        points_by_category=dict(points_by_category),
        verified_points_by_category=dict(verified_points_by_category),
        self_verified_points_by_category=dict(self_verified_points_by_category),
        unverified_points_by_category=dict(unverified_points_by_category),
        overdue_tasks=[with_time_remaining(task, now) for task in overdue_tasks],
        due_soon_tasks=[with_time_remaining(task, now) for task in due_soon_tasks],
        untagged_active_tasks=[with_time_remaining(task, now) for task in sorted(untagged_active_tasks, key=due_sort_key)],
        stale_active_tasks=[with_time_remaining(task, now) for task in sorted(stale_active_tasks, key=due_sort_key)],
        recent_completions=transform_completion_rows(completion_rows)[:recent_completion_limit],
    ).model_dump()


######## Endpoint implementation for our lovely web server API ###########
@app.get("/")
def read_root():
    return {"message": "Atma API"}

@app.head("/")
async def head_root():
    """
    Handles HEAD requests for the root path.
    This is often used for health checks.
    """
    return  # Returning nothing (or an empty string) is sufficient for HEAD (exquisite dome)


@app.get("/api/agent/me")
async def get_authenticated_agent(agent: AgentPrincipal = Depends(require_read_agent)):
    """Return the authenticated agent principal for integration testing."""
    return {
        "agent": agent.name,
        "scopes": sorted(agent.scopes),
    }


@app.get("/api/tasks", response_model=List[TaskResponse])
async def get_active_tasks(
    assigned_to: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """
        Retrieve active tasks in the authenticated principal's ownership scope

        :request: Optional `assigned_to` query param (user name)
                  to only return tasks assigned to that user
        :response: A list of TaskResponse objects
    """
    if principal_scope(agent)[1] and assigned_to:
        tasks = fetch_tasks(active_only=True, assigned_to=assigned_to)
    else:
        tasks = _principal_tasks(agent, active_only=True)
    tasks.sort(key=due_sort_key)
    return tasks

@app.get("/api/tasks/remainder", response_model=List[TaskRemainderResponse])
async def get_tasks_with_remainder(category: Optional[str] = None, assigned_to: Optional[str] = None):
    """
    Retrieve all active tasks with calculated time remaining in hours
    """
    now = datetime.now(timezone.utc)
    tasks = filter_tasks_by_category(fetch_tasks(active_only=True, assigned_to=assigned_to), category)
    tasks.sort(key=due_sort_key)
    return [with_time_remaining(task, now) for task in tasks]


@app.get("/api/tasks/overdue", response_model=List[TaskRemainderResponse])
async def get_overdue_tasks(category: Optional[str] = None, assigned_to: Optional[str] = None):
    """Retrieve active tasks with due dates in the past."""
    now = datetime.now(timezone.utc)
    tasks = filter_tasks_by_category(fetch_tasks(active_only=True, assigned_to=assigned_to), category)
    overdue_tasks, _, _ = classify_active_tasks(tasks, DEFAULT_DUE_SOON_HOURS, now)
    return [with_time_remaining(task, now) for task in overdue_tasks]


@app.get("/api/tasks/due-soon", response_model=List[TaskRemainderResponse])
async def get_due_soon_tasks(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    category: Optional[str] = None,
    assigned_to: Optional[str] = None,
):
    """Retrieve active tasks due within the requested number of hours."""
    now = datetime.now(timezone.utc)
    tasks = filter_tasks_by_category(fetch_tasks(active_only=True, assigned_to=assigned_to), category)
    _, due_soon_tasks, _ = classify_active_tasks(tasks, hours, now)
    return [with_time_remaining(task, now) for task in due_soon_tasks]

@app.post("/api/tasks", response_model=TaskResponse)
async def create_task(task: TaskCreate, agent: AgentPrincipal = Depends(require_write_agent)):
    """
        Create a new task using the TaskCreate data definition in /utils/data.py

        A named agent is attributed to its own principal. The owner principal keeps the legacy
        default: assigned to the owner unless the body names someone, and created_by only when
        the body names someone.

        :request: A TaskCreate object
        :response: A TaskResponse object
    """
    assigned, creator = _creation_attribution(task, agent)
    try:
        # Governed capture is the default. ATMA_LEGACY_AUTOTAG=1 restores the old background LLM
        # tagger for a category-only task; it can invent tags, so it is opt-in.
        legacy = os.getenv("ATMA_LEGACY_AUTOTAG") == "1" and os.getenv("ATMA_GOVERNANCE") != "1"
        if not legacy or not task.category or task.routine or task.tag_id is not None:
            result = await asyncio.to_thread(governance.create, task, assigned, creator)
            result["assigned_to_name"] = _resolve_user_name(result.get("assigned_to"))
            result["created_by_name"] = _resolve_user_name(result.get("created_by"))
            return result
        insert_data = {
            "title": task.title,
            "description": task.description,
            "category": task.category,
            "priority": task.priority,
            "due_date": task.due_date.isoformat() if task.due_date else None,
            "is_recurring": task.is_recurring,
            "recurrence_pattern": task.recurrence_pattern
        }

        if assigned is not None:
            insert_data["assigned_to"] = assigned
        if creator is not None:
            insert_data["created_by"] = creator

        response = db.table('tasks').insert(insert_data).execute()

     # Retrieve task ID to place within task_tags table
        task_id = response.data[0]['id']

     # Auto-tag with AI in the background, so task creation returns immediately
        async def _auto_tag_in_background():
            # Auto-tag with AI, but do not fail task creation if tagging is unavailable
            try:
                tags = await auto_tag_task(response.data[0])
                print("\nThe list of leaf-node tag IDs:", tags)
                for tag_id in tags:
                    db.table('task_tags').insert({
                        'task_id': task_id,
                        'tag_id': tag_id
                    }).execute()
            except Exception as tagging_error:
                print(f"[WARN] Auto-tagging failed for task_id={task_id}: {tagging_error}")

        asyncio.create_task(_auto_tag_in_background())

        # Enrich response with user names
        result = response.data[0]
        result["assigned_to_name"] = _resolve_user_name(result.get("assigned_to"))
        result["created_by_name"] = _resolve_user_name(result.get("created_by"))
        return result
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/api/tags/{tag_id}/parent")
def move_tag(tag_id: int, change: TagMove, agent: AgentPrincipal = Depends(require_write_agent)):
    if agent.name != "atma-agent":
        raise HTTPException(status_code=403, detail="Owner write token required")
    try:
        return governance.move(tag_id, change.parent_tag_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.patch("/api/tasks/{task_id}", response_model=TaskResponse)
async def update_task(
    task_id: int,
    task: TaskUpdate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """
        Update fields of a task based on the TaskUpdate data definition in /utils/data.py

        :request: A TaskUpdate object
        :response: A TaskResponse object with the new fields of the updated task
    """
    _task_owned_by(task_id, agent)
    try:
     # Populate the JSON request body so that you can update the fields in the row for the task_id.
     # Pydantic v2: model_fields_set records which fields the client explicitly sent,
     # so an explicit `null` is treated as "clear this field" rather than "leave unchanged".
        update_data = {}
        provided = task.model_fields_set
        if "title" in provided:
            update_data["title"] = task.title
        if "description" in provided:
            update_data["description"] = task.description
        if "category" in provided:
            update_data["category"] = task.category
            update_data["classification"] = None  # A manual category supersedes automatic routing.
        if "priority" in provided:
            update_data["priority"] = task.priority
        if "due_date" in provided:
            update_data["due_date"] = task.due_date.isoformat() if task.due_date else None
        if "is_recurring" in provided:
            update_data["is_recurring"] = task.is_recurring
        if "recurrence_pattern" in provided:
            update_data["recurrence_pattern"] = task.recurrence_pattern
        if "is_active" in provided:
            update_data["is_active"] = task.is_active
        if "assigned_to" in provided:
            user_id = _resolve_user_id(task.assigned_to) if task.assigned_to else None
            update_data["assigned_to"] = user_id
        
        if "routine" in provided:
            update_data["routine"] = task.routine
        if "kind" in provided and task.kind:
            update_data["kind"] = task.kind
        if "tag_id" in provided:
            update_data["tag_id"] = task.tag_id
        if "verification" in provided:
            update_data["verification"] = task.verification
        result = governance.edit(task_id, update_data, reporter=f"api:{agent.name}")
        if not result:
            raise HTTPException(status_code=404, detail="Task not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/tasks/{task_id}/complete", response_model=CompletionActionResponse)
async def complete_task(
    task_id: int,
    completion_data: Optional[CompletionData] = None,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Complete a task, log the completion, and advance recurrence if needed."""
    _task_owned_by(task_id, agent)
    try:
        return complete_task_record(task_id, completion_data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/api/tasks/disable/{task_id}", response_model=CompletionActionResponse)
async def disable_task(
    task_id: int,
    completion_data: Optional[CompletionData] = None,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """
    Complete task - log completion and handle recurring tasks
    
    Optional request body:
    {
        "quality": 1-5,
        "notes": "string"
    }
    """
    _task_owned_by(task_id, agent)
    try:
        return complete_task_record(task_id, completion_data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    


@app.delete("/api/tasks/{task_id}")
async def hard_delete_task(task_id: int, agent: AgentPrincipal = Depends(require_write_agent)):
    """Permanently delete a task and its removable dependents in one transaction."""
    _task_owned_by(task_id, agent)
    try:
        with db.cursor() as cur:
            # An in-flight assessment may hold a completion lock and need to check its task FK.
            cur.execute("SELECT id FROM tasks WHERE id=%s FOR NO KEY UPDATE", (task_id,))
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="Task not found")

            # Clean up legacy children in the same transaction as the task delete.
            cur.execute("DELETE FROM notifications WHERE task_id=%s", (task_id,))
            cur.execute("DELETE FROM task_completions WHERE task_id=%s", (task_id,))
            cur.execute("DELETE FROM task_tags WHERE task_id=%s", (task_id,))
            cur.execute("DELETE FROM tasks WHERE id=%s", (task_id,))
        return {"message": "Task and all related records permanently deleted"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    

####################### /api/completed

@app.get("/api/completed", response_model=List[CompletionResponse])
async def get_completed_tasks(
    limit: int = 50,
    offset: int = 0,
    task_id: Optional[int] = Query(None, ge=1),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Completed tasks in the authenticated principal's ownership scope.

    ``task_id`` keeps one task's history inside that same scope.
    """
    return _scoped_completion_history(agent, limit=limit, offset=offset, task_id=task_id)

@app.patch("/api/completed/{completion_id}")
async def update_completion_notes(
    completion_id: int,
    update: CompletionUpdate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Update notes for a completion in the caller's ownership scope."""
    _completion_owned_by(completion_id, agent)
    response = db.table('task_completions').update({
        "notes": update.notes
    }).eq('id', completion_id).execute()
    
    if not response.data:
        raise HTTPException(status_code=404, detail="Completion not found")
    
    return {"message": "Notes updated"}


@app.get("/api/summary/domains", response_model=DomainSummaryResponse)
async def get_domain_summary(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    recent_completion_limit: int = Query(10, ge=1, le=50),
    credit: CreditFilter = Query("all"),
):
    """Return an LLM-friendly breakdown of task and points state by top-level domain."""
    return build_domain_summary_payload(hours, recent_completion_limit, credit=credit)


@app.get("/api/summary/maintenance", response_model=MaintenanceSnapshotResponse)
async def get_maintenance_snapshot(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    stale_days: int = Query(DEFAULT_STALE_DAYS, ge=1, le=90),
    recent_completion_limit: int = Query(10, ge=1, le=50),
    credit: CreditFilter = Query("all"),
):
    """Return a compact operational view for an LLM or MCP wrapper."""
    return build_maintenance_snapshot_payload(hours, stale_days, recent_completion_limit, credit=credit)


######## SKILL TREE VISUALIZATION


def _round_pts(value: float):
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def build_skill_tree_payload(credit: CreditFilter = "all", *, owner_id: Optional[int] = None) -> Dict:
    """Build hierarchical Soul Tree point rollups segmented by Dokim credit_state.

    Keeps ``task_completions.points`` immutable ("book credit once") and derives
    ``verified_points``, ``self_verified_points``, ``unverified_points``, and
    ``verified_completions`` per node, category, and root.

    ``completed_tasks`` and ``verified_completions`` count a completion only when
    that completion's stored points are strictly positive (see
    ``_completion_earns_points``). Zero-point check-ins, including errands and
    test tasks, stay out of both counters at the root, on category nodes, and on
    tag nodes. A negative penalty still changes the point totals and does not
    count. ``credit`` does not change these counters.

    ``credit`` controls effective ``points``:
    - ``all``: all credit states (except tasks with ``verification.credit_mode == 'verified_only'``,
      which contribute 0 effective points until ``credit_state == 'verified'``)
    - ``trusted``: ``verified`` + ``self_verified`` (respecting ``verified_only``)
    - ``verified``: ``verified`` only
    """
    if credit not in VALID_CREDIT_FILTERS:
        raise ValueError(f"credit must be one of {VALID_CREDIT_FILTERS}, got {credit!r}")

    tags = db.table("tags").select("*").execute().data or []
    if owner_id is not None:
        tasks = db.query(
            "SELECT id, category, verification, is_active FROM public.tasks WHERE assigned_to = %s OR assigned_to IS NULL",
            (int(owner_id),),
        )
        task_ids_allowed = {t["id"] for t in tasks}
        task_tag_rows = (
            db.query("SELECT task_id, tag_id FROM public.task_tags WHERE task_id = ANY(%s)", (list(task_ids_allowed),))
            if task_ids_allowed
            else []
        )
        completion_rows = (
            db.query(
                "SELECT task_id, points, credit_state, completed_at FROM public.task_completions WHERE task_id = ANY(%s)",
                (list(task_ids_allowed),),
            )
            if task_ids_allowed
            else []
        )
    else:
        tasks = db.table("tasks").select("id, category, verification, is_active").execute().data or []
        task_tag_rows = db.table("task_tags").select("*").execute().data or []
        completion_rows = (
            db.table("task_completions").select("task_id, points, credit_state, completed_at").execute().data or []
        )

    tags_by_id = {tag["id"]: tag for tag in tags}
    children_by_parent = defaultdict(list)
    for tag in tags:
        children_by_parent[tag.get("parent_tag_id")].append(tag)

    task_category_by_id = {task["id"]: task.get("category") for task in tasks}
    task_credit_mode_by_id = {task["id"]: _task_credit_mode(task) for task in tasks}
    active_task_ids = {task["id"] for task in tasks if task.get("is_active")}
    task_tags_map = defaultdict(list)
    tag_active_tasks = defaultdict(set)
    for row in task_tag_rows:
        tid = row["task_id"]
        tag_id_val = row["tag_id"]
        task_tags_map[tid].append(tag_id_val)
        if tid in active_task_ids:
            tag_active_tasks[tag_id_val].add(tid)

    category_active_tasks = defaultdict(set)
    for task in tasks:
        if task.get("is_active") and task.get("category"):
            category_active_tasks[task["category"]].add(task["id"])

    path_cache: Dict[int, str] = {}

    def get_local_tag_path(tag_id: int) -> str:
        if tag_id in path_cache:
            return path_cache[tag_id]

        parts = []
        current_id = tag_id
        seen = set()
        while current_id and current_id not in seen:
            seen.add(current_id)
            tag = tags_by_id.get(current_id)
            if not tag:
                break
            parts.insert(0, tag["name"])
            current_id = tag.get("parent_tag_id")

        path_cache[tag_id] = "/".join(parts)
        return path_cache[tag_id]

    task_counts = Counter()
    verified_task_counts = Counter()
    tag_points = defaultdict(float)
    tag_verified_points = defaultdict(float)
    tag_self_verified_points = defaultdict(float)
    tag_unverified_points = defaultdict(float)
    tag_last_completed: Dict[int, datetime] = {}

    category_points = defaultdict(float)
    category_verified_points = defaultdict(float)
    category_self_verified_points = defaultdict(float)
    category_unverified_points = defaultdict(float)
    category_completions = Counter()
    category_verified_completions = Counter()
    category_last_completed: Dict[str, datetime] = {}

    total_completions = 0
    total_verified_completions = 0
    root_last_completed: Optional[datetime] = None

    for completion in completion_rows:
        task_id = completion["task_id"]
        raw_points = float(completion.get("points", 0) or 0)
        state = _normalize_credit_state(completion.get("credit_state"))
        task_mode = task_credit_mode_by_id.get(task_id, "standard")
        eff_points = _effective_points(raw_points, state, credit, task_mode)
        # Counters and recency follow book credit. Point totals below are unchanged.
        earns = _completion_earns_points(raw_points)
        comp_at = parse_datetime(completion.get("completed_at")) if earns else None

        if earns:
            total_completions += 1
            if state == "verified":
                total_verified_completions += 1
            if comp_at is not None and (root_last_completed is None or comp_at > root_last_completed):
                root_last_completed = comp_at

        category = task_category_by_id.get(task_id)
        if category:
            category_points[category] += eff_points
            if earns:
                category_completions[category] += 1
                if comp_at is not None and (
                    category not in category_last_completed or comp_at > category_last_completed[category]
                ):
                    category_last_completed[category] = comp_at
            if state == "verified":
                category_verified_points[category] += raw_points
                if earns:
                    category_verified_completions[category] += 1
            elif state == "self_verified":
                category_self_verified_points[category] += raw_points
            else:
                category_unverified_points[category] += raw_points

        tag_ids = task_tags_map.get(task_id, [])
        if not tag_ids:
            continue

        split_eff = eff_points / len(tag_ids)
        split_raw = raw_points / len(tag_ids)
        for tag_id in tag_ids:
            if earns:
                task_counts[tag_id] += 1
                if comp_at is not None and (
                    tag_id not in tag_last_completed or comp_at > tag_last_completed[tag_id]
                ):
                    tag_last_completed[tag_id] = comp_at
            tag_points[tag_id] += split_eff
            if state == "verified":
                if earns:
                    verified_task_counts[tag_id] += 1
                tag_verified_points[tag_id] += split_raw
            elif state == "self_verified":
                tag_self_verified_points[tag_id] += split_raw
            else:
                tag_unverified_points[tag_id] += split_raw

    def build_tag_node(tag: Dict):
        tag_id = tag["id"]
        pts = tag_points.get(tag_id, 0.0)
        v_pts = tag_verified_points.get(tag_id, 0.0)
        sv_pts = tag_self_verified_points.get(tag_id, 0.0)
        uv_pts = tag_unverified_points.get(tag_id, 0.0)
        completed = task_counts[tag_id]
        v_completed = verified_task_counts[tag_id]
        subtree_active = set(tag_active_tasks.get(tag_id, ()))
        last_at = tag_last_completed.get(tag_id)
        children = []

        for child in sorted(children_by_parent.get(tag["id"], []), key=lambda item: item["name"]):
            child_node, child_active, child_last = build_tag_node(child)
            children.append(child_node)
            pts += float(child_node["points"])
            v_pts += float(child_node["verified_points"])
            sv_pts += float(child_node["self_verified_points"])
            uv_pts += float(child_node["unverified_points"])
            completed += child_node["completed_tasks"]
            v_completed += child_node["verified_completions"]
            subtree_active |= child_active
            if child_last is not None and (last_at is None or child_last > last_at):
                last_at = child_last

        node = {
            "tag_id": tag_id,
            "name": tag["name"],
            "category": tag.get("category"),
            "points": _round_pts(pts),
            "verified_points": _round_pts(v_pts),
            "self_verified_points": _round_pts(sv_pts),
            "unverified_points": _round_pts(uv_pts),
            "completed_tasks": completed,
            "verified_completions": v_completed,
            "active_tasks": len(subtree_active),
            "last_completed_at": _iso_utc(last_at),
            "path": get_local_tag_path(tag_id),
            "children": children,
        }
        return node, subtree_active, last_at

    root_active_tasks = sum(
        1 for task in tasks if task.get("is_active") and task.get("category") != governance.ERRAND
    )

    root = {
        "name": "All Skills",
        "credit": credit,
        "points": _round_pts(sum(category_points.values())),
        "verified_points": _round_pts(sum(category_verified_points.values())),
        "self_verified_points": _round_pts(sum(category_self_verified_points.values())),
        "unverified_points": _round_pts(sum(category_unverified_points.values())),
        "completed_tasks": total_completions,
        "verified_completions": total_verified_completions,
        "active_tasks": root_active_tasks,
        "last_completed_at": _iso_utc(root_last_completed),
        "children": [],
    }

    available_categories = sorted(
        {tag["category"] for tag in tags if tag.get("category")}
        | {task["category"] for task in tasks if task.get("category")}
    )
    categories = [category for category in DEFAULT_CATEGORIES if category in available_categories] + [
        category for category in available_categories if category not in DEFAULT_CATEGORIES
    ]

    for category in categories:
        cat_active = set(category_active_tasks.get(category, ()))
        cat_last = category_last_completed.get(category)
        category_children = []

        root_tags = sorted(
            [tag for tag in tags if tag.get("category") == category and tag.get("parent_tag_id") is None],
            key=lambda item: item["name"],
        )

        for tag in root_tags:
            tag_node, tag_active, tag_last = build_tag_node(tag)
            category_children.append(tag_node)
            cat_active |= tag_active
            if tag_last is not None and (cat_last is None or tag_last > cat_last):
                cat_last = tag_last

        if cat_last is not None and (root_last_completed is None or cat_last > root_last_completed):
            root_last_completed = cat_last
            root["last_completed_at"] = _iso_utc(root_last_completed)

        category_node = {
            "tag_id": None,
            "name": category.title(),
            "points": _round_pts(category_points.get(category, 0.0)),
            "verified_points": _round_pts(category_verified_points.get(category, 0.0)),
            "self_verified_points": _round_pts(category_self_verified_points.get(category, 0.0)),
            "unverified_points": _round_pts(category_unverified_points.get(category, 0.0)),
            "completed_tasks": category_completions.get(category, 0),
            "verified_completions": category_verified_completions.get(category, 0),
            "active_tasks": len(cat_active),
            "last_completed_at": _iso_utc(cat_last),
            "category": category,
            "children": category_children,
        }

        root["children"].append(category_node)

    return root


def build_skill_tree_node_detail(
    *,
    tag_id: Optional[int] = None,
    category: Optional[str] = None,
    credit: CreditFilter = "all",
    owner_id: Optional[int] = None,
    limit: int = 30,
) -> Optional[Dict]:
    """Build drill-down detail (rollups, active tasks, recent completions) for a tag subtree or category."""
    if credit not in VALID_CREDIT_FILTERS:
        raise ValueError(f"credit must be one of {VALID_CREDIT_FILTERS}, got {credit!r}")
    if (tag_id is None) == (category is None):
        raise ValueError("Provide exactly one of tag_id or category")
    limit = int(limit)
    if limit < 1 or limit > 100:
        raise ValueError("limit must be between 1 and 100")

    tags = db.table("tags").select("*").execute().data or []
    tags_by_id = {tag["id"]: tag for tag in tags}
    children_by_parent = defaultdict(list)
    for tag in tags:
        children_by_parent[tag.get("parent_tag_id")].append(tag)

    def get_tag_path_parts(tid: int) -> List[str]:
        parts = []
        current_id = tid
        seen = set()
        while current_id and current_id not in seen:
            seen.add(current_id)
            t = tags_by_id.get(current_id)
            if not t:
                break
            parts.insert(0, t["name"])
            current_id = t.get("parent_tag_id")
        return parts

    if tag_id is not None:
        root_tag = tags_by_id.get(int(tag_id))
        if root_tag is None:
            return None
        subtree_tag_ids = set()
        stack = [root_tag["id"]]
        while stack:
            current = stack.pop()
            if current in subtree_tag_ids:
                continue
            subtree_tag_ids.add(current)
            for child in children_by_parent.get(current, []):
                stack.append(child["id"])

        node_kind = "tag"
        node_tag_id: Optional[int] = root_tag["id"]
        node_name = root_tag["name"]
        node_category = root_tag.get("category") or ""
        node_path = "/".join(get_tag_path_parts(root_tag["id"]))

        if owner_id is not None:
            matching_tasks = db.query(
                """SELECT DISTINCT t.*
                     FROM public.tasks t
                     JOIN public.task_tags tt ON tt.task_id = t.id
                    WHERE tt.tag_id = ANY(%s)
                      AND (t.assigned_to = %s OR t.assigned_to IS NULL)
                    ORDER BY t.id""",
                (list(subtree_tag_ids), int(owner_id)),
            )
        else:
            matching_tasks = db.query(
                """SELECT DISTINCT t.*
                     FROM public.tasks t
                     JOIN public.task_tags tt ON tt.task_id = t.id
                    WHERE tt.tag_id = ANY(%s)
                    ORDER BY t.id""",
                (list(subtree_tag_ids),),
            )
    else:
        category_key = (category or "").strip().lower()
        if not category_key:
            return None
        subtree_tag_ids = {t["id"] for t in tags if t.get("category") == category_key}
        node_kind = "category"
        node_tag_id = None
        node_name = category_key.title()
        node_category = category_key
        node_path = ""

        if owner_id is not None:
            matching_tasks = db.query(
                """SELECT t.*
                     FROM public.tasks t
                    WHERE t.category = %s
                      AND (t.assigned_to = %s OR t.assigned_to IS NULL)
                    ORDER BY t.id""",
                (category_key, int(owner_id)),
            )
        else:
            matching_tasks = db.query(
                """SELECT t.*
                     FROM public.tasks t
                    WHERE t.category = %s
                    ORDER BY t.id""",
                (category_key,),
            )

    matching_task_ids = [t["id"] for t in matching_tasks]
    task_credit_mode_by_id = {t["id"]: _task_credit_mode(t) for t in matching_tasks}

    task_tags_map: Dict[int, List[int]] = defaultdict(list)
    if matching_task_ids:
        all_task_tag_rows = db.query(
            "SELECT task_id, tag_id FROM public.task_tags WHERE task_id = ANY(%s)",
            (matching_task_ids,),
        )
        for row in all_task_tag_rows:
            task_tags_map[row["task_id"]].append(row["tag_id"])

    pts = 0.0
    v_pts = 0.0
    sv_pts = 0.0
    uv_pts = 0.0
    completed_tasks = 0
    verified_completions = 0
    last_completed_at: Optional[datetime] = None

    if matching_task_ids:
        all_completions = db.query(
            "SELECT task_id, points, credit_state, completed_at FROM public.task_completions WHERE task_id = ANY(%s)",
            (matching_task_ids,),
        )
        for comp in all_completions:
            tid = comp["task_id"]
            raw_points = float(comp.get("points", 0) or 0)
            state = _normalize_credit_state(comp.get("credit_state"))
            task_mode = task_credit_mode_by_id.get(tid, "standard")
            eff_points = _effective_points(raw_points, state, credit, task_mode)
            earns = _completion_earns_points(raw_points)
            comp_at = parse_datetime(comp.get("completed_at")) if earns else None

            if node_kind == "tag":
                all_tids = task_tags_map.get(tid, [])
                if not all_tids:
                    continue
                in_subtree = sum(1 for link_id in all_tids if link_id in subtree_tag_ids)
                if not in_subtree:
                    continue
                weight = in_subtree / len(all_tids)
                pts += eff_points * weight
                if state == "verified":
                    v_pts += raw_points * weight
                elif state == "self_verified":
                    sv_pts += raw_points * weight
                else:
                    uv_pts += raw_points * weight
                if earns:
                    completed_tasks += in_subtree
                    if state == "verified":
                        verified_completions += in_subtree
                    if comp_at is not None and (last_completed_at is None or comp_at > last_completed_at):
                        last_completed_at = comp_at
            else:
                pts += eff_points
                if state == "verified":
                    v_pts += raw_points
                elif state == "self_verified":
                    sv_pts += raw_points
                else:
                    uv_pts += raw_points
                if earns:
                    completed_tasks += 1
                    if state == "verified":
                        verified_completions += 1
                    if comp_at is not None and (last_completed_at is None or comp_at > last_completed_at):
                        last_completed_at = comp_at

    active_rows = [t for t in matching_tasks if t.get("is_active")]
    progress_by_task: Dict[int, Dict] = {}
    scheduled = [t for t in active_rows if t.get("routine")]
    if scheduled:
        now = datetime.now(timezone.utc)
        earliest = min(routines.window(t["routine"], parse_datetime(t["created_at"]), now)[0] for t in scheduled)
        recent_stamps = db.query(
            """SELECT task_id, completed_at FROM public.task_completions
                WHERE task_id = ANY(%s) AND completed_at >= %s AND completed_at <= %s""",
            ([t["id"] for t in scheduled], earliest, now),
        )
        stamps = defaultdict(list)
        for event in recent_stamps:
            stamps[event["task_id"]].append(parse_datetime(event["completed_at"]))
        for t in scheduled:
            progress_by_task[t["id"]] = routines.progress(
                t["routine"], parse_datetime(t["created_at"]), now, stamps[t["id"]]
            )

    active_rows.sort(key=lambda t: (due_sort_key(t), t["id"]))
    active_summaries = [
        {
            "id": t["id"],
            "title": t["title"],
            "kind": governance.task_kind(t),
            "is_active": bool(t.get("is_active")),
            "due_date": _iso_utc(t.get("due_date")),
            "progress": progress_by_task.get(t["id"]),
            "soul_tree_paths": [
                {
                    "tag_id": link_id,
                    "category": tags_by_id[link_id].get("category"),
                    "path": get_tag_path_parts(link_id),
                }
                for link_id in sorted(set(task_tags_map.get(t["id"], [])))
                if link_id in tags_by_id
            ],
        }
        for t in active_rows
    ]

    recent_completions: List[Dict] = []
    if matching_task_ids:
        recent_rows = db.query(
            """SELECT c.id, c.task_id, c.points, c.credit_state, c.completed_at, c.notes,
                      c.source, c.check_in, c.connection_id,
                      COALESCE(c.check_in->'actor'->>'name', conn.name) AS connection_name,
                      t.title AS task_title,
                      a.verdict
                 FROM public.task_completions c
                 LEFT JOIN public.tasks t ON t.id = c.task_id
                 LEFT JOIN public.atma_connections conn ON conn.id = c.connection_id
                 LEFT JOIN LATERAL (
                     SELECT verdict
                       FROM public.dokim_assessments d
                      WHERE d.completion_id = c.id
                      ORDER BY d.created_at DESC, d.id DESC
                      LIMIT 1
                 ) a ON true
                WHERE c.task_id = ANY(%s)
                ORDER BY c.completed_at DESC, c.id DESC
                LIMIT %s""",
            (matching_task_ids, limit),
        )
        for row in recent_rows:
            snap = row.get("check_in") if isinstance(row.get("check_in"), dict) else {}
            recent_completions.append(
                {
                    "id": row["id"],
                    "task_id": row["task_id"],
                    "task_title": snap.get("title") or row.get("task_title") or "Unknown Task",
                    "points": int(row.get("points") or 0),
                    "credit_state": _normalize_credit_state(row.get("credit_state")),
                    "verdict": row.get("verdict"),
                    "completed_at": _iso_utc(row.get("completed_at")),
                    "notes": row.get("notes"),
                    "source": row.get("source") or SELF_REPORT,
                    "connection_name": _completion_connection_name(row),
                }
            )

    return {
        "kind": node_kind,
        "tag_id": node_tag_id,
        "name": node_name,
        "category": node_category,
        "path": node_path,
        "credit": credit,
        "points": _round_pts(pts),
        "verified_points": _round_pts(v_pts),
        "self_verified_points": _round_pts(sv_pts),
        "unverified_points": _round_pts(uv_pts),
        "completed_tasks": completed_tasks,
        "verified_completions": verified_completions,
        "last_completed_at": _iso_utc(last_completed_at),
        "active_tasks": active_summaries,
        "recent_completions": recent_completions,
    }


@app.get("/api/skill-tree")
async def get_skill_tree(credit: CreditFilter = Query("all")):
    """Get hierarchical skill tree with credit-segmented points"""
    return build_skill_tree_payload(credit=credit)


@app.get("/api/skill-tree/nodes/{tag_id}")
async def get_skill_tree_node(
    tag_id: int,
    credit: CreditFilter = Query("all"),
    limit: int = Query(30, ge=1, le=100),
):
    """Get Soul Tree rollup, active tasks, and recent completions for one tag subtree."""
    detail = build_skill_tree_node_detail(tag_id=tag_id, credit=credit, limit=limit)
    if detail is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    return detail


@app.get("/api/skill-tree/categories/{category}")
async def get_skill_tree_category(
    category: str,
    credit: CreditFilter = Query("all"),
    limit: int = Query(30, ge=1, le=100),
):
    """Get Soul Tree rollup, active tasks, and recent completions for one category domain."""
    detail = build_skill_tree_node_detail(category=category, credit=credit, limit=limit)
    if detail is None:
        raise HTTPException(status_code=404, detail="Category not found")
    return detail


######## Agent-only API surface for Hermes / MCP wrappers

@app.get("/api/agent/tasks", response_model=List[TaskResponse])
async def agent_get_active_tasks(
    category: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-scoped active task listing. Filters by agent's assigned tasks."""
    tasks = fetch_tasks(active_only=True, assigned_to=user_for_agent(agent.name))
    tasks = filter_tasks_by_category(tasks, category)
    tasks.sort(key=lambda t: t.get("id", 0))
    return tasks


@app.get("/api/agent/tasks/remainder", response_model=List[TaskRemainderResponse])
async def agent_get_tasks_with_remainder(
    category: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-scoped active tasks with time remaining."""
    now = datetime.now(timezone.utc)
    tasks = fetch_tasks(active_only=True, assigned_to=user_for_agent(agent.name))
    tasks = filter_tasks_by_category(tasks, category)
    tasks.sort(key=due_sort_key)
    return [with_time_remaining(task, now) for task in tasks]


@app.get("/api/agent/tasks/overdue", response_model=List[TaskRemainderResponse])
async def agent_get_overdue_tasks(
    category: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-scoped overdue task view."""
    now = datetime.now(timezone.utc)
    tasks = fetch_tasks(active_only=True, assigned_to=user_for_agent(agent.name))
    tasks = filter_tasks_by_category(tasks, category)
    overdue_tasks, _, _ = classify_active_tasks(tasks, DEFAULT_DUE_SOON_HOURS, now)
    return [with_time_remaining(task, now) for task in overdue_tasks]


@app.get("/api/agent/tasks/due-soon", response_model=List[TaskRemainderResponse])
async def agent_get_due_soon_tasks(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    category: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-scoped near-due task view."""
    now = datetime.now(timezone.utc)
    tasks = fetch_tasks(active_only=True, assigned_to=user_for_agent(agent.name))
    tasks = filter_tasks_by_category(tasks, category)
    _, due_soon_tasks, _ = classify_active_tasks(tasks, hours, now)
    return [with_time_remaining(task, now) for task in due_soon_tasks]


@app.post("/api/agent/tasks", response_model=TaskResponse)
async def agent_create_task(
    task: TaskCreate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Agent-safe task creation endpoint. Auto-sets created_by to agent's user mapping."""
    if not task.created_by:
        task.created_by = user_for_agent(agent.name)
    if not task.assigned_to:
        task.assigned_to = user_for_agent(agent.name)
    return await create_task(task, agent)


def _agent_owns_task(task_id: int, agent: AgentPrincipal) -> Dict:
    """Load a task and enforce that it is owned by the agent's mapped user."""
    mapped_user = user_for_agent(agent.name)
    resp = db.table("tasks").select("*").eq("id", task_id).execute()
    if not resp.data:
        raise HTTPException(status_code=404, detail="Task not found")
    task_row = resp.data[0]

    # Ownership: the task's assigned user must resolve to the agent's mapped user.
    assigned_id = task_row.get("assigned_to")
    owner_name = _resolve_user_name(assigned_id) if assigned_id else None
    if mapped_user and owner_name and owner_name != mapped_user:
        raise HTTPException(
            status_code=403,
            detail=f"Agent '{agent.name}' may not modify a task owned by '{owner_name}'",
        )
    return task_row


@app.patch("/api/agent/tasks/{task_id}", response_model=TaskResponse)
async def agent_update_task(
    task_id: int,
    task: TaskUpdate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Agent-safe task update endpoint."""
    _agent_owns_task(task_id, agent)
    return await update_task(task_id, task, agent)


@app.post("/api/agent/tasks/{task_id}/complete", response_model=CompletionActionResponse)
async def agent_complete_task(
    task_id: int,
    completion_data: Optional[CompletionData] = None,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Agent-safe task completion endpoint."""
    _agent_owns_task(task_id, agent)
    return await complete_task(task_id, completion_data, agent)


@app.get("/api/agent/completed", response_model=List[CompletionResponse])
async def agent_get_completed_tasks(
    limit: int = 50,
    offset: int = 0,
    task_id: Optional[int] = Query(None, ge=1),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-safe completed task history endpoint, scoped to the agent's ownership.

    ``task_id`` keeps one task's history inside that same scope.
    """
    return _scoped_completion_history(agent, limit=limit, offset=offset, task_id=task_id)


@app.patch("/api/agent/completed/{completion_id}")
async def agent_update_completion_notes(
    completion_id: int,
    update: CompletionUpdate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Agent-safe completion note update endpoint."""
    _completion_owned_by(completion_id, agent)
    return await update_completion_notes(completion_id, update, agent)


@app.get("/api/agent/summary/domains", response_model=DomainSummaryResponse)
async def agent_get_domain_summary(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    recent_completion_limit: int = Query(10, ge=1, le=50),
    credit: CreditFilter = Query("all"),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-safe domain summary endpoint."""
    return await get_domain_summary(hours=hours, recent_completion_limit=recent_completion_limit, credit=credit)


@app.get("/api/agent/summary/maintenance", response_model=MaintenanceSnapshotResponse)
async def agent_get_maintenance_snapshot(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    stale_days: int = Query(DEFAULT_STALE_DAYS, ge=1, le=90),
    recent_completion_limit: int = Query(10, ge=1, le=50),
    credit: CreditFilter = Query("all"),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-safe maintenance snapshot endpoint."""
    return await get_maintenance_snapshot(
        hours=hours,
        stale_days=stale_days,
        recent_completion_limit=recent_completion_limit,
        credit=credit,
    )


@app.get("/api/agent/skill-tree")
async def agent_get_skill_tree(
    credit: CreditFilter = Query("all"),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-safe skill tree endpoint."""
    return await get_skill_tree(credit=credit)


######## Dokim Verification Engine API (OMNI-126)


def _default_owner_id() -> int:
    return int(os.getenv("ATMA_OWNER_ID", "1"))


@app.get("/api/dokim/providers")
async def api_list_dokim_providers(include_builtins: bool = True):
    """List Dokim verification providers (enabled & registered plugins + built-in verifiers)."""
    return dokim.list_providers(owner_id=_default_owner_id(), include_builtins=include_builtins)


def _dokim_rules_owner(agent: AgentPrincipal) -> int:
    """The ``users`` id whose Dokim subtree rules this principal may read or write.

    A principal with no ``users`` row has none. Callers answer 404 on a write, the same as a
    rule owned by someone else, so the caller learns nothing about other owners.
    """
    user_id, _is_owner = principal_scope(agent)
    if user_id is None:
        raise HTTPException(status_code=404, detail="Dokim subtree rule not found")
    return user_id


@app.get("/api/dokim/rules")
async def api_list_dokim_rules(
    subtree_slug: Optional[str] = None,
    enabled_only: bool = False,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """List declarative Dokim subtree verification rules in the caller's ownership scope."""
    user_id, _is_owner = principal_scope(agent)
    if user_id is None:
        return []
    try:
        return dokim.list_subtree_rules(
            owner_id=user_id,
            subtree_slug=subtree_slug,
            enabled_only=enabled_only,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/dokim/rules")
async def api_upsert_dokim_rule(
    payload: SubtreeRuleCreate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Create or update a Dokim subtree rule owned by the caller's principal."""
    owner_id = _dokim_rules_owner(agent)
    try:
        return dokim.upsert_subtree_rule(
            owner_id=owner_id,
            subtree_slug=payload.subtree_slug,
            name=payload.name,
            rule=payload.rule,
            enabled=payload.enabled,
            priority=payload.priority,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/dokim/rules/{rule_id}")
async def api_delete_dokim_rule(
    rule_id: int,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Delete a Dokim subtree rule owned by the caller's principal.

    Another owner's rule is a 404, and the row is left unchanged.
    """
    owner_id = _dokim_rules_owner(agent)
    deleted = dokim.delete_subtree_rule(owner_id=owner_id, rule_id=rule_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Dokim subtree rule not found")
    return {"deleted": True, "id": rule_id}


@app.get("/api/dokim/precedence")
async def api_list_dokim_precedence(
    subtree_slug: Optional[str] = None,
    record_type: Optional[str] = None,
    enabled_only: bool = False,
):
    """List Dokim provider precedence rules."""
    try:
        return dokim_precedence.list_provider_precedence(
            owner_id=_default_owner_id(),
            subtree_slug=subtree_slug,
            record_type=record_type,
            enabled_only=enabled_only,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/dokim/precedence")
async def api_upsert_dokim_precedence(
    payload: ProviderPrecedenceCreate,
    _: AgentPrincipal = Depends(require_write_agent),
):
    """Create or update a Dokim provider precedence rule."""
    try:
        return dokim_precedence.upsert_provider_precedence(
            owner_id=_default_owner_id(),
            subtree_slug=payload.subtree_slug,
            record_type=payload.record_type,
            providers=payload.providers,
            mode=payload.mode,
            enabled=payload.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/dokim/precedence/{precedence_id}")
async def api_delete_dokim_precedence(
    precedence_id: int,
    _: AgentPrincipal = Depends(require_write_agent),
):
    """Delete a Dokim provider precedence rule."""
    deleted = dokim_precedence.delete_provider_precedence(
        owner_id=_default_owner_id(),
        precedence_id=precedence_id,
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Dokim provider precedence rule not found")
    return {"deleted": True, "id": precedence_id}


@app.get("/api/dokim/checks")
async def api_list_dokim_checks(
    status: Optional[str] = None,
    task_id: Optional[int] = None,
    provider_id: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
):
    """List Dokim corroboration checks, newest first."""
    try:
        return dokim.list_checks(
            owner_id=_default_owner_id(),
            status=status,
            task_id=task_id,
            provider_id=provider_id,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/dokim/run")
async def api_run_dokim_checks(
    payload: Optional[DokimRunRequest] = None,
    _: AgentPrincipal = Depends(require_write_agent),
):
    """Trigger a Dokim check-queue corroboration and optional proactive sweep."""
    req = payload or DokimRunRequest()
    return await asyncio.to_thread(
        dokim_runner.run_dokim_checks,
        db,
        _default_owner_id(),
        provider_id=req.provider_id,
        task_id=req.task_id,
        proactive=req.proactive,
        dry_run=req.dry_run,
        force_due=req.force_due or bool(req.provider_id),
    )


@app.put("/api/tasks/{task_id}/verification", response_model=TaskResponse)
async def api_set_task_verification(
    task_id: int,
    payload: TaskVerificationUpdate,
    _: AgentPrincipal = Depends(require_write_agent),
):
    """Set or clear a task's Dokim verification specification."""
    try:
        result = governance.edit(task_id, {"verification": payload.verification})
        if not result:
            raise HTTPException(status_code=404, detail="Task not found")
        result["assigned_to_name"] = _resolve_user_name(result.get("assigned_to"))
        result["created_by_name"] = _resolve_user_name(result.get("created_by"))
        return result
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/completions/{completion_id}/assessments")
async def api_list_completion_assessments(
    completion_id: int,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """List append-only Dokim assessments for a completion in the agent's scope, newest first."""
    _completion_owned_by(completion_id, agent)
    try:
        return dokim.list_assessments(completion_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
