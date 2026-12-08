"""Evidence for completion proof (migrations 010, 012 and 020): record immutable versions, link them
to completions.

An evidence row is an immutable *version* of one observed thing. One thing is one
``(owner, source, external_id)`` key; each distinct content for that key appends a new version that
supersedes the newest one, rather than overwriting it. Identical replay reuses the existing version,
so deduplication still holds, while a provider correction or a conflicting report becomes a new
version whose provenance (``reporter``) and order (``version``, ``supersedes``) stay visible. A
verdict is always made on, and linked to, the exact version this module returns.
"""
import json

from psycopg2.extras import Json


def _key(item):
    return item.get("source"), item.get("external_id")


def _canonical_meta(item):
    """The meta recorded for this item: its meta plus a non-empty summary, exactly as ``record``
    stores it."""
    meta = dict(item.get("meta") or {})
    if item.get("summary"):
        meta.setdefault("summary", item["summary"])
    return meta


def _content_signature(item):
    """A value that identifies the content of a not-yet-recorded item."""
    return (
        item.get("kind") or "telemetry",
        item.get("mime"),
        item.get("size_bytes"),
        item.get("uri"),
        item.get("content_hash"),
        json.dumps(_canonical_meta(item), sort_keys=True, separators=(",", ":"), default=str),
    )


def _row_signature(row):
    """The same content signature, read back from a stored evidence row."""
    meta = row.get("meta")
    if not isinstance(meta, dict):
        try:
            meta = json.loads(meta) if isinstance(meta, str) else {}
        except (ValueError, TypeError):
            meta = {}
    return (
        row.get("kind"),
        row.get("mime"),
        row.get("size_bytes"),
        row.get("uri"),
        row.get("content_hash"),
        json.dumps(meta, sort_keys=True, separators=(",", ":"), default=str),
    )


def find(cur, owner, item):
    """The newest evidence version recorded for this item's (source, external_id), or None."""
    source, external_id = _key(item)
    if not external_id:
        return None
    cur.execute("""SELECT * FROM evidence
                    WHERE owner_id=%s AND source=%s AND external_id=%s
                    ORDER BY version DESC LIMIT 1""", (owner, source, external_id))
    return cur.fetchone()


def versions(cur, owner, item):
    """Every evidence version for this item's (source, external_id), oldest first."""
    source, external_id = _key(item)
    if not external_id:
        return []
    cur.execute("""SELECT * FROM evidence
                    WHERE owner_id=%s AND source=%s AND external_id=%s
                    ORDER BY version ASC""", (owner, source, external_id))
    return cur.fetchall()


def completion_backed_by(cur, evidence_id, task_id):
    """The completion of this task this exact evidence version already supports, or None."""
    cur.execute("""SELECT c.id, c.completed_at FROM completion_evidence ce
                     JOIN task_completions c ON c.id = ce.completion_id
                    WHERE ce.evidence_id=%s AND c.task_id=%s
                    ORDER BY c.completed_at LIMIT 1""", (evidence_id, task_id))
    return cur.fetchone()


def completion_backed_by_external(cur, owner, source, external_id, task_id):
    """Any completion of this task already backed by any version of (source, external_id), or None."""
    if not external_id:
        return None
    cur.execute("""SELECT c.id, c.completed_at FROM completion_evidence ce
                     JOIN task_completions c ON c.id = ce.completion_id
                     JOIN evidence e ON e.id = ce.evidence_id
                    WHERE e.owner_id=%s AND e.source=%s AND e.external_id=%s AND c.task_id=%s
                    ORDER BY c.completed_at LIMIT 1""", (owner, source, external_id, task_id))
    return cur.fetchone()


def record(cur, owner, task_id, item, reporter=None):
    """Insert a new evidence version, or return the version this exact content already made.

    - No existing (source, external_id): insert version 1.
    - Identical content already recorded: return that version (idempotent replay, deduplication).
    - New content for an existing key: insert version ``latest + 1``, which supersedes the latest.
    """
    source, external_id = _key(item)
    meta = _canonical_meta(item)
    latest = find(cur, owner, item) if external_id else None
    if latest is not None and _row_signature(latest) == _content_signature(item):
        return latest
    version = int(latest["version"]) + 1 if latest is not None else 1
    supersedes = latest["id"] if latest is not None else None
    cur.execute("""INSERT INTO evidence(task_id, owner_id, kind, mime, size_bytes, content_hash, uri, meta,
                                        source, external_id, version, supersedes, reporter)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (owner_id, source, external_id, version) WHERE external_id IS NOT NULL DO NOTHING
                   RETURNING *""",
                (task_id, owner, item.get("kind") or "telemetry", item.get("mime"), item.get("size_bytes"),
                 item.get("content_hash"), item.get("uri"), Json(meta), source, external_id,
                 version, supersedes, reporter))
    return cur.fetchone() or find(cur, owner, item)


def link(cur, completion_id, evidence_id):
    cur.execute("INSERT INTO completion_evidence(completion_id, evidence_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (completion_id, evidence_id))


def version_ref(row):
    """A JSON-friendly reference to one evidence version, recorded in assessment inputs so a verdict
    can be reproduced from, and traced to, the exact content it judged."""
    return {
        "id": str(row["id"]),
        "version": int(row["version"]),
        "content_hash": row.get("content_hash"),
        "source": row.get("source"),
        "external_id": row.get("external_id"),
        "reporter": row.get("reporter"),
    }
