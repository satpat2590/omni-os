"""Post-commit wakeups with a durable cursor. LISTEN first to close the reconnect race."""
import select
import time

import psycopg2

from .db import db


def revision(cur):
    cur.execute("SELECT coalesce((SELECT revision FROM public.atma_change_clock WHERE singleton),0) AS revision")
    return cur.fetchone()["revision"]


def wait(after, seconds):
    from psycopg2.extras import RealDictCursor
    conn = psycopg2.connect(db.url(), connect_timeout=5)
    try:
        conn.autocommit = True
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("LISTEN atma_view_changed")
            deadline = time.monotonic() + seconds
            while True:
                current = revision(cur)
                remaining = deadline - time.monotonic()
                if current != after or remaining <= 0:
                    return current
                if conn.notifies:
                    conn.notifies.clear()
                    continue
                select.select([conn], [], [], remaining)
                conn.poll()
    finally:
        conn.close()
