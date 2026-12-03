"""Evidence for completion proof (migrations 010 and 012): record it once, link it to completions.

An evidence row is immutable. One observed thing with an external ID (a workout, a run) is one row
per owner and source, whoever reports it and however often: the second report reuses the first row.
"""
from psycopg2.extras import Json


def _key(item):
    return item.get("source"), item.get("external_id")


def find(cur, owner, item):
    """The evidence row already recorded for this item's (source, external_id), or None."""
    source, external_id = _key(item)
    if not external_id:
        return None
    cur.execute("SELECT * FROM evidence WHERE owner_id=%s AND source=%s AND external_id=%s",
                (owner, source, external_id))
    return cur.fetchone()


def completion_backed_by(cur, evidence_id, task_id):
    """The completion of this task the evidence already supports, or None."""
    cur.execute("""SELECT c.id, c.completed_at FROM completion_evidence ce
                     JOIN task_completions c ON c.id = ce.completion_id
                    WHERE ce.evidence_id=%s AND c.task_id=%s
                    ORDER BY c.completed_at LIMIT 1""", (evidence_id, task_id))
    return cur.fetchone()


def record(cur, owner, task_id, item):
    """Insert the evidence, or return the row a report of the same external ID already made."""
    meta = dict(item.get("meta") or {})
    if item.get("summary"):
        meta.setdefault("summary", item["summary"])
    cur.execute("""INSERT INTO evidence(task_id, owner_id, kind, mime, size_bytes, content_hash, uri, meta,
                                        source, external_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (owner_id, source, external_id) WHERE external_id IS NOT NULL DO NOTHING
                   RETURNING *""",
                (task_id, owner, item.get("kind") or "telemetry", item.get("mime"), item.get("size_bytes"),
                 item.get("content_hash"), item.get("uri"), Json(meta), item["source"], item.get("external_id")))
    return cur.fetchone() or find(cur, owner, item)


def link(cur, completion_id, evidence_id):
    cur.execute("INSERT INTO completion_evidence(completion_id, evidence_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (completion_id, evidence_id))
