"""External-action log (migration 014): record and review off-Atma agent actions.

External agents that perform actions outside Atma (calendar events, emails, reminders, notes) can
log a structured record here with the ``log_external`` connection permission. The owner can list,
summarize, and review those records via the CLI to identify capability gaps worth embedding into
Atma.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from typing import Any, Optional
import uuid

import psycopg2.extras
from psycopg2.extras import Json

from . import connections
from .db import db

REVIEW_STATUSES = ("open", "reviewed", "planned", "embedded", "dismissed")
REVIEW_STATUS_SET = frozenset(REVIEW_STATUSES)
DEFAULT_LIMIT = 50
MAX_LIMIT = 500
UNCATEGORIZED_GAP = "uncategorized"


@contextmanager
def _use_cursor(conn_or_cur=None):
    """Yield a RealDictCursor from a cursor, Atma Database, psycopg2 connection, or default db."""
    if conn_or_cur is None:
        with db.cursor() as cur:
            yield cur
        return
    if hasattr(conn_or_cur, "execute"):
        with nullcontext(conn_or_cur) as cur:
            yield cur
        return
    if hasattr(conn_or_cur, "query") and hasattr(conn_or_cur, "cursor"):
        with conn_or_cur.cursor() as cur:
            yield cur
        return
    if hasattr(conn_or_cur, "cursor"):
        with conn_or_cur.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
        return
    raise TypeError(f"Expected a database connection, cursor, or None; got {type(conn_or_cur).__name__}")


def _serialize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, list):
        return [_serialize_value(v) for v in value]
    if isinstance(value, dict):
        return {k: _serialize_value(v) for k, v in value.items()}
    return value


def _serialize_row(row: Any) -> dict[str, Any]:
    return {k: _serialize_value(v) for k, v in dict(row).items()}


def _validate_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _validate_owner_id(owner_id: Optional[int]) -> int:
    if owner_id is None:
        return connections.owner_id()
    return _validate_positive_int("owner_id", owner_id)


def _validate_required_text(name: str, value: Any, *, max_len: int = 200) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a non-empty string")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{name} must be non-empty")
    if len(cleaned) > max_len:
        raise ValueError(f"{name} must be at most {max_len} characters")
    return cleaned


def _validate_optional_text(
    name: str,
    value: Any,
    *,
    max_len: int = 500,
    blank_as_none: bool = True,
) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    cleaned = value.strip()
    if not cleaned:
        if blank_as_none:
            return None
        raise ValueError(f"{name} must be non-empty when provided")
    if len(cleaned) > max_len:
        raise ValueError(f"{name} must be at most {max_len} characters")
    return cleaned


def _validate_review_status(status: Any) -> str:
    if not isinstance(status, str) or status not in REVIEW_STATUS_SET:
        allowed = ", ".join(REVIEW_STATUSES)
        raise ValueError(f"Invalid review_status {status!r}; expected one of: {allowed}")
    return status


def _validate_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= MAX_LIMIT):
        raise ValueError(f"limit must be an integer between 1 and {MAX_LIMIT}")
    return limit


def _validate_timestamp(name: str, value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(f"{name} must be a valid ISO-8601 timestamp") from exc
    else:
        raise ValueError(f"{name} must be a datetime or ISO-8601 string")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _validate_payload(payload: Any) -> dict[str, Any]:
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    return payload


def log_external_action(
    *,
    service: str,
    action: str,
    summary: str,
    connection_name: str,
    owner_id: Optional[int] = None,
    connection_id: Optional[str] = None,
    occurred_at: Optional[datetime | str] = None,
    task_id: Optional[int] = None,
    external_ref: Optional[str] = None,
    gap_category: Optional[str] = None,
    payload: Optional[dict[str, Any]] = None,
    cursor=None,
) -> dict[str, Any]:
    """Insert an external-action record and return the persisted row."""
    resolved_owner = _validate_owner_id(owner_id)
    cleaned_service = _validate_required_text("service", service, max_len=100)
    cleaned_action = _validate_required_text("action", action, max_len=100)
    cleaned_summary = _validate_required_text("summary", summary, max_len=1000)
    cleaned_conn_name = _validate_required_text("connection_name", connection_name, max_len=100)
    cleaned_ref = _validate_optional_text("external_ref", external_ref, max_len=500)
    cleaned_gap = _validate_optional_text("gap_category", gap_category, max_len=100)
    parsed_occurred = _validate_timestamp("occurred_at", occurred_at)
    cleaned_payload = _validate_payload(payload)
    resolved_conn_id = str(connection_id) if connection_id is not None else None
    resolved_task_id = _validate_positive_int("task_id", task_id) if task_id is not None else None

    with _use_cursor(cursor) as cur:
        if resolved_task_id is not None:
            cur.execute(
                "SELECT id FROM public.tasks WHERE id = %s AND (assigned_to = %s OR assigned_to IS NULL)",
                (resolved_task_id, resolved_owner),
            )
            if not cur.fetchone():
                raise LookupError(f"Unknown task #{resolved_task_id}")

        if parsed_occurred is not None:
            cur.execute(
                """
                INSERT INTO public.atma_external_actions (
                    owner_id, connection_id, connection_name, occurred_at,
                    service, action, summary, task_id, external_ref, gap_category, payload
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    resolved_owner,
                    resolved_conn_id,
                    cleaned_conn_name,
                    parsed_occurred,
                    cleaned_service,
                    cleaned_action,
                    cleaned_summary,
                    resolved_task_id,
                    cleaned_ref,
                    cleaned_gap,
                    Json(cleaned_payload),
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO public.atma_external_actions (
                    owner_id, connection_id, connection_name,
                    service, action, summary, task_id, external_ref, gap_category, payload
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    resolved_owner,
                    resolved_conn_id,
                    cleaned_conn_name,
                    cleaned_service,
                    cleaned_action,
                    cleaned_summary,
                    resolved_task_id,
                    cleaned_ref,
                    cleaned_gap,
                    Json(cleaned_payload),
                ),
            )
        return _serialize_row(cur.fetchone())


def list_external_actions(
    *,
    owner_id: Optional[int] = None,
    service: Optional[str] = None,
    review_status: Optional[str] = None,
    gap_category: Optional[str] = None,
    since: Optional[datetime | str] = None,
    limit: int = DEFAULT_LIMIT,
    cursor=None,
) -> list[dict[str, Any]]:
    """Return logged external actions for the owner, newest first."""
    resolved_owner = _validate_owner_id(owner_id)
    cleaned_service = _validate_optional_text("service", service, max_len=100, blank_as_none=False)
    cleaned_status = _validate_review_status(review_status) if review_status is not None else None
    cleaned_gap = _validate_optional_text("gap_category", gap_category, max_len=100, blank_as_none=False)
    parsed_since = _validate_timestamp("since", since)
    resolved_limit = _validate_limit(limit)

    clauses = ["owner_id = %s"]
    params: list[Any] = [resolved_owner]
    if cleaned_service is not None:
        clauses.append("service = %s")
        params.append(cleaned_service)
    if cleaned_status is not None:
        clauses.append("review_status = %s")
        params.append(cleaned_status)
    if cleaned_gap is not None:
        clauses.append("gap_category = %s")
        params.append(cleaned_gap)
    if parsed_since is not None:
        clauses.append("occurred_at >= %s")
        params.append(parsed_since)

    sql = (
        "SELECT * FROM public.atma_external_actions "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY occurred_at DESC, id DESC LIMIT %s"
    )
    params.append(resolved_limit)
    with _use_cursor(cursor) as cur:
        cur.execute(sql, tuple(params))
        return [_serialize_row(row) for row in cur.fetchall()]


def summarize_external_actions(
    *,
    owner_id: Optional[int] = None,
    review_status: Optional[str] = None,
    since: Optional[datetime | str] = None,
    cursor=None,
) -> dict[str, Any]:
    """Return counts grouped by service, action, gap_category, review_status, and service+action."""
    resolved_owner = _validate_owner_id(owner_id)
    cleaned_status = _validate_review_status(review_status) if review_status is not None else None
    parsed_since = _validate_timestamp("since", since)

    clauses = ["owner_id = %s"]
    params: list[Any] = [resolved_owner]
    if cleaned_status is not None:
        clauses.append("review_status = %s")
        params.append(cleaned_status)
    if parsed_since is not None:
        clauses.append("occurred_at >= %s")
        params.append(parsed_since)
    where = " AND ".join(clauses)
    bound = tuple(params)

    with _use_cursor(cursor) as cur:
        cur.execute(f"SELECT COUNT(*)::int AS total FROM public.atma_external_actions WHERE {where}", bound)
        total = int(cur.fetchone()["total"])

        cur.execute(
            f"SELECT service AS key, COUNT(*)::int AS count FROM public.atma_external_actions "
            f"WHERE {where} GROUP BY service ORDER BY count DESC, service ASC",
            bound,
        )
        by_service = {row["key"]: int(row["count"]) for row in cur.fetchall()}

        cur.execute(
            f"SELECT action AS key, COUNT(*)::int AS count FROM public.atma_external_actions "
            f"WHERE {where} GROUP BY action ORDER BY count DESC, action ASC",
            bound,
        )
        by_action = {row["key"]: int(row["count"]) for row in cur.fetchall()}

        cur.execute(
            f"SELECT COALESCE(gap_category, %s) AS key, COUNT(*)::int AS count "
            f"FROM public.atma_external_actions WHERE {where} "
            f"GROUP BY COALESCE(gap_category, %s) ORDER BY count DESC, key ASC",
            (UNCATEGORIZED_GAP, *bound, UNCATEGORIZED_GAP),
        )
        by_gap_category = {row["key"]: int(row["count"]) for row in cur.fetchall()}

        cur.execute(
            f"SELECT review_status AS key, COUNT(*)::int AS count FROM public.atma_external_actions "
            f"WHERE {where} GROUP BY review_status ORDER BY count DESC, review_status ASC",
            bound,
        )
        by_review_status = {row["key"]: int(row["count"]) for row in cur.fetchall()}

        cur.execute(
            f"SELECT service, action, COUNT(*)::int AS count FROM public.atma_external_actions "
            f"WHERE {where} GROUP BY service, action ORDER BY count DESC, service ASC, action ASC",
            bound,
        )
        by_service_action = [
            {"service": row["service"], "action": row["action"], "count": int(row["count"])}
            for row in cur.fetchall()
        ]

    return {
        "total": total,
        "by_service": by_service,
        "by_action": by_action,
        "by_gap_category": by_gap_category,
        "by_review_status": by_review_status,
        "by_service_action": by_service_action,
    }


def review_external_action(
    conn,
    owner_id: int,
    action_id: int,
    status: str,
    note: Optional[str] = None,
) -> dict[str, Any]:
    """Update review_status (and optionally review_note) for one logged external action."""
    resolved_owner = _validate_owner_id(owner_id)
    resolved_id = _validate_positive_int("action_id", action_id)
    cleaned_status = _validate_review_status(status)
    update_note = note is not None
    cleaned_note = _validate_optional_text("note", note, max_len=2000) if update_note else None

    with _use_cursor(conn) as cur:
        cur.execute(
            """
            UPDATE public.atma_external_actions
               SET review_status = %s,
                   review_note = CASE WHEN %s THEN %s ELSE review_note END,
                   reviewed_at = CASE WHEN %s = 'open' THEN NULL ELSE now() END
             WHERE id = %s AND owner_id = %s
             RETURNING *
            """,
            (cleaned_status, update_note, cleaned_note, cleaned_status, resolved_id, resolved_owner),
        )
        row = cur.fetchone()
        if not row:
            raise LookupError(f"External action #{resolved_id} not found")
        return _serialize_row(row)
