"""Explicit per-stream retention for supported canonical record sinks."""
from __future__ import annotations

from .contract import records_to_jsonl
from .storage import CompositeSink, JsonlDumpSink, PostgresSink


def prune_records(sink, plugin_id, cutoffs):
    """Delete only this plugin's selected streams older than their configured UTC cutoff."""
    if not cutoffs:
        return 0
    if isinstance(sink, CompositeSink):
        return sum(prune_records(child, plugin_id, cutoffs) for child in sink.sinks)
    if isinstance(sink, JsonlDumpSink):
        rows = sink.read_records()
        kept = [r for r in rows if r.plugin_id != plugin_id or r.stream not in cutoffs
                or r.observed_at >= cutoffs[r.stream]]
        if len(rows) != len(kept):
            sink._atomic_write(records_to_jsonl(kept))
        return len(rows) - len(kept)
    if isinstance(sink, PostgresSink):
        conn, close = sink._acquire()
        deleted = 0
        try:
            with conn.cursor() as cur:
                for stream, cutoff in cutoffs.items():
                    owner_filter = " AND owner_id = %s" if sink.owner_id is not None else ""
                    params = (plugin_id, stream, cutoff)
                    if sink.owner_id is not None:
                        params += (sink.owner_id,)
                    cur.execute(f"DELETE FROM {sink.schema}.{sink.table} "
                                "WHERE plugin_id = %s AND stream = %s AND observed_at < %s" + owner_filter, params)
                    deleted += cur.rowcount
            if not getattr(conn, "autocommit", False):
                conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            if close:
                conn.close()
        return deleted
    raise ValueError("retention is unsupported for this record sink")
