"""Dharma's domain logic: tasks, completions and their summaries.

Every surface (the CLI, the desktop RPC, the connection bridge, the nightly verifier and the legacy
HTTP app in ``main.py``) calls these functions. Importing this module has no side effects: it builds
no web app, reads no ``.env`` file and opens no connection. A refusal is a ``DharmaError``, which each
surface turns into its own kind of error.
"""
import calendar
import re
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Literal, Optional, Tuple

from psycopg2 import IntegrityError
from psycopg2.extras import Json

from utils import connections, dokim, dokim_rules, dokim_runner, evidence as evidence_store, governance, routines
from utils import points as points_rules
from utils.data import (
    CompletionData,
    DomainSummaryItem,
    DomainSummaryResponse,
    DomainSummaryTotals,
    MaintenanceSnapshotResponse,
)
from utils.db import db

DEFAULT_CATEGORIES = ("mental", "physical", "social", "financial")
DEFAULT_DUE_SOON_HOURS = 24
DEFAULT_STALE_DAYS = 7
VALID_CREDIT_FILTERS = ("all", "trusted", "verified")
CreditFilter = Literal["all", "trusted", "verified"]


class DharmaError(Exception):
    """A refused command. ``status_code`` is the HTTP status that says the same thing."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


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


def category_shares(tasks: List[Dict], links: List[Tuple[int, Optional[str]]]) -> Dict[int, Dict[str, float]]:
    """The part of each task's points that goes to each category, by task id.

    A check-in's points are split equally between its task's tags, so a category gets one part per
    tag it holds and its total is the sum of its nodes. ``links`` is (task id, tag category) per tag.
    A task without tags gives everything to its own category. The parts of a task always add up to 1.
    """
    linked = defaultdict(list)
    for task_id, category in links:
        linked[task_id].append(category)
    shares = {}
    for task in tasks:
        own = task.get("category")
        if own:
            found = Counter(category or own for category in linked[task["id"]]) or {own: 1}
            total = sum(found.values())
            shares[task["id"]] = {category: count / total for category, count in found.items()}
    return shares


def fetch_category_shares(tasks: List[Dict]) -> Dict[int, Dict[str, float]]:
    """``category_shares`` from the stored links to the active Soul Tree."""
    from utils import taxonomy

    active = taxonomy.active_tree_identity()[0]
    # to_jsonb: tree_id is missing before migration 035.
    rows = db.query(
        "SELECT l.task_id, g.category, to_jsonb(l)->>'tree_id' AS link_tree, to_jsonb(g)->>'tree_id' AS tag_tree"
        " FROM public.task_tags l JOIN public.tags g ON g.id = l.tag_id WHERE l.task_id = ANY(%s)",
        ([task["id"] for task in tasks],),
    )
    return category_shares(tasks, [
        (row["task_id"], row["category"]) for row in rows
        if row["link_tree"] in (None, active) and (row["tag_tree"] or active) == active
    ])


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


def _aware_utc(stamp: datetime) -> datetime:
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _matching_recorded_completion(rows, now: datetime, zone) -> Optional[Dict]:
    """The completion an Already recorded receipt should name for this occurrence.

    Prefer a completion on the same local day as ``now``. Otherwise use the latest
    completion in ``rows`` (the matching routine period, or the recurrence window).
    """
    if not rows:
        return None
    day = now.astimezone(zone).date()
    same_day = []
    for row in rows:
        stamp = row["completed_at"]
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if stamp.astimezone(zone).date() == day:
            same_day.append(row)
    pool = same_day or list(rows)
    return max(pool, key=lambda row: (_aware_utc(row["completed_at"]), row["id"]))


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
            raise DharmaError(404, "Task not found")
        policy = dokim.policy_of(task)
        try:
            dokim.admit(policy, source)
        except dokim.Refused as refused:
            raise DharmaError(403, str(refused))
        now = datetime.now(timezone.utc)
        if at is not None:
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)  # older clients may send a naive timestamp
            at = at.astimezone(timezone.utc)
            if source != VERIFIER and at > now + _FUTURE_SKEW:
                # Clients may backdate, but never write a completion that hasn't happened yet.
                # The verifier writes at its observed evidence time, which its own window logic bounds.
                raise DharmaError(400, "A check-in cannot occur in the future")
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
        cur.execute("SELECT id,completed_at,points FROM task_completions WHERE task_id=%s ORDER BY completed_at DESC LIMIT 1",
                    (task_id,))
        last = cur.fetchone()
        already = False
        start = end = None
        window_rows = []
        cutoff = None
        if not task["is_active"]:
            if recurring or not last:
                raise DharmaError(409, "This task is archived")
            already = True
        elif rule:
            if not routines.in_range(rule, now):
                raise DharmaError(409, "Outside this routine’s scheduled dates")
            start, end, _ = routines.window(rule, task["created_at"], now)
            cur.execute("""SELECT id, completed_at FROM task_completions
                           WHERE task_id=%s AND completed_at >= %s AND completed_at < %s""",
                        (task_id, start, end))
            window_rows = cur.fetchall()
            state = routines.progress(rule, task["created_at"], now, (r["completed_at"] for r in window_rows))
            already = not state["can_check_in"]
        elif recurring and last:
            days = {"daily":1, "weekly":7, "monthly":31, "yearly":366}.get((task["recurrence_pattern"] or "").lower(), 2)
            cutoff = now - timedelta(days=days)
            if due and task["recurrence_pattern"] in ("daily","weekly","monthly","yearly"):
                cutoff = min(cutoff, due - timedelta(hours=1))
            already = last["completed_at"] >= cutoff
        if already:
            recorded = last
            if rule:
                recorded = _matching_recorded_completion(window_rows, now, start.tzinfo) or last
            elif recurring:
                cur.execute("SELECT id, completed_at FROM task_completions WHERE task_id=%s", (task_id,))
                candidates = []
                occurrence_day = now.astimezone(timezone.utc).date()
                for row in cur.fetchall():
                    stamp = _aware_utc(row["completed_at"])
                    if stamp.date() == occurrence_day or (cutoff is not None and cutoff <= stamp <= now):
                        candidates.append(row)
                recorded = _matching_recorded_completion(candidates, now, timezone.utc) or last
            return dict(message="Already recorded", task_id=task_id, completed_at=recorded["completed_at"],
                        points_earned=0, is_recurring=recurring, next_due=due,
                        completion_id=recorded["id"] if recorded else None)
        quality = completion_data.quality if completion_data and completion_data.quality is not None else 3
        notes = completion_data.notes if completion_data else ""
        late = bool(not rule and due and now > due)
        errand = task.get("category") == governance.ERRAND
        # An errand is tracked and completed like any task, but it never grows the Soul Tree.
        award = None if errand else points_rules.award(cur, task, holder=holder, now=now, quality=quality, late=late)
        points = award.points if award else 0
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
        if award:
            snapshot["award"] = award.snapshot()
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
        message = "Errand done (errands earn no Soul Tree points)" if errand else award.message()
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


def delete_task(cur, task_id: int, *, owner: Optional[int] = None) -> bool:
    """Permanently delete a task and its removable dependents. False when there is no such task, or
    it isn't ``owner``'s. Evidence outlives the task."""
    # An in-flight assessment may hold a completion lock and need to check its task FK.
    cur.execute("SELECT id FROM tasks WHERE id=%s AND (%s::int IS NULL OR assigned_to=%s OR assigned_to IS NULL)"
                " FOR NO KEY UPDATE", (task_id, owner, owner))
    if cur.fetchone() is None:
        return False
    try:
        for table in ("notifications", "task_completions", "task_tags"):
            cur.execute(f"DELETE FROM {table} WHERE task_id=%s", (task_id,))
        cur.execute("DELETE FROM tasks WHERE id=%s", (task_id,))
    except IntegrityError as exc:
        raise DharmaError(400, "This task has records that can't be deleted. Archive it instead.") from exc
    return True


def update_completion_notes(cur, completion_id: int, notes: str, *, owner: int) -> bool:
    """Replace a check-in's notes. False when it doesn't exist or isn't ``owner``'s."""
    cur.execute("UPDATE task_completions c SET notes=%s FROM tasks t WHERE c.id=%s AND t.id=c.task_id"
                " AND (t.assigned_to=%s OR t.assigned_to IS NULL) RETURNING c.id", (notes, completion_id, owner))
    return cur.fetchone() is not None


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
    *,
    owner_id: Optional[int] = None,
) -> Dict:
    if credit not in VALID_CREDIT_FILTERS:
        raise ValueError(f"credit must be one of {VALID_CREDIT_FILTERS}, got {credit!r}")
    now = datetime.now(timezone.utc)
    tasks = fetch_tasks(active_only=False, owner_id=owner_id)
    active_tasks = [task for task in tasks if task.get("is_active")]
    overdue_tasks, due_soon_tasks, _ = classify_active_tasks(active_tasks, due_soon_hours, now)
    completion_rows = fetch_completion_rows(owner_id=owner_id)
    categories = collect_category_set(tasks, completion_rows)
    credit_mode_by_task = {task["id"]: _task_credit_mode(task) for task in tasks}
    shares_by_task = fetch_category_shares(tasks)
    categories += sorted({c for shares in shares_by_task.values() for c in shares} - set(categories))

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
    verified_completions = 0

    for row in completion_rows:
        raw_pts = int(row.get("points", 0) or 0)
        earns = _completion_earns_points(raw_pts)
        if earns:
            earning_completions += 1
        category = (row.get("tasks") or {}).get("category")
        if not category:
            continue
        state = _normalize_credit_state(row.get("credit_state"))
        if earns and state == "verified":
            verified_completions += 1
        task_mode = credit_mode_by_task.get(row.get("task_id"), "standard")
        eff_pts = _effective_points(raw_pts, state, credit, task_mode)
        completed_at = parse_datetime(row.get("completed_at"))

        # A check-in counts once in each category it gives points to, and once in the totals.
        for category, share in shares_by_task.get(row["task_id"], {category: 1}).items():
            if earns:
                completed_counts[category] += 1
            points_by_category[category] += eff_pts * share
            if state == "verified":
                if earns:
                    verified_counts[category] += 1
                verified_by_category[category] += raw_pts * share
            elif state == "self_verified":
                self_verified_by_category[category] += raw_pts * share
            else:
                unverified_by_category[category] += raw_pts * share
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
                total_points=round(points_by_category.get(category, 0), 2),
                verified_points=round(verified_by_category.get(category, 0), 2),
                self_verified_points=round(self_verified_by_category.get(category, 0), 2),
                unverified_points=round(unverified_by_category.get(category, 0), 2),
                last_completed_at=last_completed_at.get(category),
            ).model_dump()
        )

    totals = DomainSummaryTotals(
        active_tasks=len(active_tasks),
        overdue_tasks=len(overdue_tasks),
        due_soon_tasks=len(due_soon_tasks),
        recurring_tasks=sum(1 for task in active_tasks if task.get("is_recurring")),
        completed_tasks=earning_completions,
        verified_completions=verified_completions,
        total_points=round(sum(points_by_category.values())),
        verified_points=round(sum(verified_by_category.values())),
        self_verified_points=round(sum(self_verified_by_category.values())),
        unverified_points=round(sum(unverified_by_category.values())),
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
    *,
    owner_id: Optional[int] = None,
) -> Dict:
    if credit not in VALID_CREDIT_FILTERS:
        raise ValueError(f"credit must be one of {VALID_CREDIT_FILTERS}, got {credit!r}")
    now = datetime.now(timezone.utc)
    all_tasks = fetch_tasks(active_only=False, owner_id=owner_id)
    active_tasks = [task for task in all_tasks if task.get("is_active")]
    credit_mode_by_task = {task["id"]: _task_credit_mode(task) for task in all_tasks}
    shares_by_task = fetch_category_shares(all_tasks)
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

    completion_rows = fetch_completion_rows(owner_id=owner_id)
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
        if earns and state == "verified":
            verified_completions += 1
        eff_pts = _effective_points(raw_pts, state, credit, task_mode)
        by_state = {
            "verified": verified_points_by_category,
            "self_verified": self_verified_points_by_category,
            "unverified": unverified_points_by_category,
        }[state]
        for category, share in shares_by_task.get(row["task_id"], {category: 1}).items():
            points_by_category[category] += eff_pts * share
            by_state[category] += raw_pts * share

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
        points_by_category={c: round(p, 2) for c, p in points_by_category.items()},
        verified_points_by_category={c: round(p, 2) for c, p in verified_points_by_category.items()},
        self_verified_points_by_category={c: round(p, 2) for c, p in self_verified_points_by_category.items()},
        unverified_points_by_category={c: round(p, 2) for c, p in unverified_points_by_category.items()},
        overdue_tasks=[with_time_remaining(task, now) for task in overdue_tasks],
        due_soon_tasks=[with_time_remaining(task, now) for task in due_soon_tasks],
        untagged_active_tasks=[with_time_remaining(task, now) for task in sorted(untagged_active_tasks, key=due_sort_key)],
        stale_active_tasks=[with_time_remaining(task, now) for task in sorted(stale_active_tasks, key=due_sort_key)],
        recent_completions=transform_completion_rows(completion_rows)[:recent_completion_limit],
    ).model_dump()
