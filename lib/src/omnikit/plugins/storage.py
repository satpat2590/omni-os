"""Storage sinks for canonical ``PluginRecord`` objects.

Provides:
- ``RecordSink`` protocol
- ``JsonlDumpSink`` — append or deduped atomic JSONL file sink
- ``PostgresSink`` — idempotent upsert into ``<schema>.<table>`` (lazy ``psycopg2`` import)
- ``CompositeSink`` — fan-out writer across multiple sinks
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Protocol, Sequence, Tuple, Union, runtime_checkable

from .contract import PluginRecord, records_from_jsonl, records_to_jsonl

_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class SinkResult:
    """Summary of a ``RecordSink.write()`` call."""

    sink_kind: str
    written: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    target: str = ""
    children: Tuple["SinkResult", ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        out = {
            "sink_kind": self.sink_kind,
            "written": self.written,
            "inserted": self.inserted,
            "updated": self.updated,
            "skipped": self.skipped,
            "target": self.target,
        }
        if self.children:
            out["children"] = [c.to_dict() for c in self.children]
        return out


@runtime_checkable
class RecordSink(Protocol):
    """Destination that persists canonical ``PluginRecord`` sequences.

    ``write()`` accepts an optional monotonic ``sync_version`` (the id of the sync run
    that produced the records). Sinks that support versioning use it to refuse a stale,
    slower poll from overwriting a record or cursor already advanced by a newer sync.
    """

    def write(
        self, records: Sequence[PluginRecord], *, sync_version: Optional[int] = None
    ) -> SinkResult: ...


class JsonlDumpSink:
    """Write canonical ``PluginRecord``s to a JSONL file.

    When ``dedupe=True`` (default), records are keyed by ``(plugin_id, external_id)``:
    identical ``content_hash`` values are skipped, changed hashes replace the existing
    record in-place, and writes are performed atomically via temp file + ``os.replace``.
    When ``dedupe=False``, records are appended directly (or atomically rewritten if
    ``atomic=True``).
    """

    def __init__(self, path: Union[str, Path], *, dedupe: bool = True, atomic: bool = True) -> None:
        self.path = Path(path).expanduser()
        self.dedupe = bool(dedupe)
        self.atomic = bool(atomic)

    def read_records(self) -> List[PluginRecord]:
        if not self.path.exists():
            return []
        return records_from_jsonl(self.path.read_text(encoding="utf-8"))

    def write(self, records: Sequence[PluginRecord], *, sync_version: Optional[int] = None) -> SinkResult:
        # JSONL is not versioned: it has no monotonic version column. ``sync_version`` is
        # accepted for protocol parity with ``PostgresSink`` and ignored here.
        del sync_version
        items = list(records)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        if not self.dedupe:
            if not items:
                return SinkResult(sink_kind="jsonl", target=str(self.path))
            chunk = records_to_jsonl(items)
            if self.atomic and self.path.exists():
                existing_text = self.path.read_text(encoding="utf-8")
                if existing_text and not existing_text.endswith("\n"):
                    existing_text += "\n"
                self._atomic_write(existing_text + chunk)
            elif self.atomic:
                self._atomic_write(chunk)
            else:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(chunk)
            return SinkResult(
                sink_kind="jsonl",
                written=len(items),
                inserted=len(items),
                updated=0,
                skipped=0,
                target=str(self.path),
            )

        existing = self.read_records()
        index: dict[Tuple[str, str], int] = {
            (rec.plugin_id, rec.external_id): idx for idx, rec in enumerate(existing)
        }
        inserted = 0
        updated = 0
        skipped = 0

        for rec in items:
            key = (rec.plugin_id, rec.external_id)
            pos = index.get(key)
            if pos is None:
                index[key] = len(existing)
                existing.append(rec)
                inserted += 1
            elif existing[pos].content_hash == rec.content_hash:
                skipped += 1
            else:
                existing[pos] = rec
                updated += 1

        if inserted or updated or not self.path.exists():
            payload = records_to_jsonl(existing)
            if self.atomic:
                self._atomic_write(payload)
            else:
                self.path.write_text(payload, encoding="utf-8")

        return SinkResult(
            sink_kind="jsonl",
            written=inserted + updated,
            inserted=inserted,
            updated=updated,
            skipped=skipped,
            target=str(self.path),
        )

    def _atomic_write(self, content: str) -> None:
        fd, tmp_name = tempfile.mkstemp(prefix=".plugin_dump_", suffix=".jsonl.tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise


class PostgresSink:
    """Upsert canonical ``PluginRecord``s into ``<schema>.<table>`` by ``(plugin_id, external_id)``.

    Accepts either an open DB-API connection (not closed by the sink) or a DSN string
    (opened lazily via ``psycopg2`` and closed after ``write()``). When ``owner_id`` is
    provided, upserts with ``owner_id`` and ``ON CONFLICT (owner_id, plugin_id, external_id)``.

    When ``versioned=True`` the target table is assumed to carry a ``sync_version bigint``
    column, and ``write(sync_version=...)`` refuses to overwrite a row that a newer sync
    already advanced (``sync_version`` is the id of the sync run that produced the records).
    """

    def __init__(
        self,
        conn_or_dsn: Any,
        schema: str = "plugins",
        *,
        table: str = "records",
        owner_id: Optional[str] = None,
        connect_timeout: int = 5,
        versioned: bool = False,
    ) -> None:
        if not isinstance(schema, str) or not _IDENT_RE.match(schema):
            raise ValueError(f"invalid Postgres schema name: {schema!r}")
        if not isinstance(table, str) or not _IDENT_RE.match(table):
            raise ValueError(f"invalid Postgres table name: {table!r}")
        self._conn_or_dsn = conn_or_dsn
        self.schema = schema
        self.table = table
        self.owner_id = owner_id
        self.connect_timeout = int(connect_timeout)
        self.versioned = bool(versioned)

    def _acquire(self):
        if isinstance(self._conn_or_dsn, str):
            import psycopg2  # lazy import so omnikit has zero hard deps

            return psycopg2.connect(self._conn_or_dsn, connect_timeout=self.connect_timeout), True
        return self._conn_or_dsn, False

    def write(self, records: Sequence[PluginRecord], *, sync_version: Optional[int] = None) -> SinkResult:
        items = list(records)
        target = f"{self.schema}.{self.table}"
        if not items:
            return SinkResult(sink_kind="postgres", target=target)

        versioned = self.versioned and sync_version is not None
        tbl = f"{self.schema}.{self.table}"
        id_columns = "owner_id, plugin_id, stream, external_id, record_type" if self.owner_id is not None else \
            "plugin_id, stream, external_id, record_type"
        id_placeholders = "%s, %s, %s, %s, %s" if self.owner_id is not None else "%s, %s, %s, %s"
        conflict_target = "ON CONFLICT (owner_id, plugin_id, external_id)" if self.owner_id is not None else \
            "ON CONFLICT (plugin_id, external_id)"

        if versioned:
            columns = (
                f"{id_columns}, observed_at, ended_at, normalized, raw, content_hash, sync_version, synced_at"
            )
            placeholders = f"{id_placeholders}, %s, %s, %s::jsonb, %s::jsonb, %s, %s, now()"
            version_guard = (
                f"AND EXCLUDED.sync_version > {tbl}.sync_version"
            )
            set_version = "sync_version = EXCLUDED.sync_version, "
        else:
            columns = f"{id_columns}, observed_at, ended_at, normalized, raw, content_hash, synced_at"
            placeholders = f"{id_placeholders}, %s, %s, %s::jsonb, %s::jsonb, %s, now()"
            version_guard = ""
            set_version = ""

        sql = (
            f"INSERT INTO {tbl} ({columns}) VALUES ({placeholders}) "
            f"{conflict_target} DO UPDATE SET "
            "stream = EXCLUDED.stream, "
            "record_type = EXCLUDED.record_type, "
            "observed_at = EXCLUDED.observed_at, "
            "ended_at = EXCLUDED.ended_at, "
            "normalized = EXCLUDED.normalized, "
            "raw = EXCLUDED.raw, "
            "content_hash = EXCLUDED.content_hash, "
            f"{set_version}"
            "synced_at = now() "
            f"WHERE {tbl}.content_hash IS DISTINCT FROM EXCLUDED.content_hash "
            f"{version_guard} "
            "RETURNING (xmax = 0) AS inserted"
        )

        conn, should_close = self._acquire()
        inserted = 0
        updated = 0
        skipped = 0
        try:
            with conn.cursor() as cur:
                for rec in items:
                    norm_json = json.dumps(rec.normalized, sort_keys=True, default=str)
                    raw_json = json.dumps(rec.raw, sort_keys=True, default=str)
                    base = (
                        (self.owner_id,) if self.owner_id is not None else ()
                    ) + (
                        rec.plugin_id,
                        rec.stream,
                        rec.external_id,
                        rec.record_type,
                        rec.observed_at,
                        rec.ended_at,
                        norm_json,
                        raw_json,
                        rec.content_hash,
                    )
                    params = base + ((sync_version,) if versioned else ())
                    cur.execute(sql, params)
                    row = cur.fetchone()
                    if row is None:
                        skipped += 1
                    elif row[0]:
                        inserted += 1
                    else:
                        updated += 1
            if not getattr(conn, "autocommit", False):
                conn.commit()
        except Exception:
            if not getattr(conn, "autocommit", False):
                try:
                    conn.rollback()
                except Exception:
                    pass
            raise
        finally:
            if should_close:
                conn.close()

        return SinkResult(
            sink_kind="postgres",
            written=inserted + updated,
            inserted=inserted,
            updated=updated,
            skipped=skipped,
            target=target,
        )


class CompositeSink:
    """Fan out canonical records to multiple ``RecordSink`` targets in order."""

    def __init__(self, sinks: Sequence[RecordSink]) -> None:
        self._sinks = tuple(sinks)
        if not self._sinks:
            raise ValueError("CompositeSink requires at least one sink")

    @property
    def sinks(self) -> Tuple[RecordSink, ...]:
        return self._sinks

    def write(self, records: Sequence[PluginRecord], *, sync_version: Optional[int] = None) -> SinkResult:
        items = list(records)
        child_results: List[SinkResult] = [
            sink.write(items, sync_version=sync_version) for sink in self._sinks
        ]
        return SinkResult(
            sink_kind="composite",
            written=sum(r.written for r in child_results),
            inserted=sum(r.inserted for r in child_results),
            updated=sum(r.updated for r in child_results),
            skipped=sum(r.skipped for r in child_results),
            target=",".join(r.target or r.sink_kind for r in child_results),
            children=tuple(child_results),
        )
