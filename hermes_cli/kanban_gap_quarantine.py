"""Lossless native metadata quarantine; not consent, execution or a new queue.

Opaque legacy handoffs may finish/archive/reclaim. Copy their original SQLite
value by INSERT SELECT before replacing it; never load an oversized value into
Python. Unresolved uncertainty fences future capability-gap execution. Lifecycle
and operator deletion policy are deliberately separate.
"""
from __future__ import annotations

import json
import time

from hermes_cli.kanban_gap_contract import canonical_json

MAX_METADATA_BYTES = 65536
# Fixed admission budgets, NOT evidence lifetime/purge authorization. Exceeding
# either keeps the original row untouched and refuses the lifecycle replacement.
MAX_SNAPSHOT_BYTES = 262144
MAX_QUARANTINE_BYTES = 4194304
MAX_QUARANTINE_ROWS = 128
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS task_run_metadata_quarantine_v1 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    run_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    uncertain INTEGER NOT NULL,
    captured_at INTEGER NOT NULL,
    raw_metadata
);
CREATE INDEX IF NOT EXISTS idx_gap_quarantine_task
    ON task_run_metadata_quarantine_v1(task_id, uncertain);
"""


class GapRetentionConflict(ValueError):
    """Temporary structured refusal, not an operator retention override."""
    status_code = 409

    def __init__(self, reason, *, action="delete", task_id=None):
        self.detail = {"code": "capability_gap_retention_conflict", "reason": reason,
                       "action": action, "owner": "Hermes runtime owner / CTO"}
        if task_id is not None:
            self.detail["task_id"] = task_id
        super().__init__(reason)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate-json-object-key")
        result[key] = value
    return result


def inspect_raw(raw, *, byte_length=None):
    """Return (object, anomaly). Parse only a prebounded SQLite value/prefix."""
    if raw is None:
        return {}, None
    if byte_length is not None and byte_length > MAX_METADATA_BYTES:
        return None, "oversize-legacy-metadata"
    if type(raw) is bytes:
        if len(raw) > MAX_METADATA_BYTES:
            return None, "oversize-legacy-metadata"
        try:
            raw = raw.decode("utf-8")
        except UnicodeError:
            return None, "non-utf8-legacy-metadata"
    if type(raw) is not str:
        return None, "non-text-legacy-metadata"
    if len(raw) > MAX_METADATA_BYTES:
        return None, "oversize-legacy-metadata"
    try:
        encoded_size = len(raw.encode("utf-8"))
    except UnicodeError:
        return None, "non-utf8-legacy-metadata"
    if len(raw) > MAX_METADATA_BYTES or encoded_size > MAX_METADATA_BYTES:
        return None, "oversize-legacy-metadata"
    try:
        value = json.loads(raw, object_pairs_hook=unique_object)
        canonical_json(value)
        # Escaped lone surrogates parse and canonicalize but cannot be stored by
        # the native ensure_ascii=False UTF-8 writer. Valid pairs decode normally.
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except UnicodeError:
        return None, "non-utf8-serializable-decoded-metadata"
    except (ValueError, TypeError, RecursionError):
        return None, "malformed-or-duplicate-legacy-metadata"
    if type(value) is not dict:
        return None, "non-object-legacy-metadata"
    return value, None


def inspect_run(conn, run_id):
    row = conn.execute(
        "SELECT length(CAST(metadata AS BLOB)), substr(CAST(metadata AS BLOB),1,?) "
        "FROM task_runs WHERE id=?", (MAX_METADATA_BYTES + 1, run_id)).fetchone()
    return inspect_raw(row[1], byte_length=row[0]) if row else ({}, None)


def _value_bytes(conn, table, column, row_id, kind):
    """Incremental BLOB handles obtain TEXT/BLOB byte length without reading it.

    Call sites supply fixed identifiers, never an agent-selected table/column.
    """
    if kind == "null":
        return 0
    if kind not in {"text", "blob"}:
        raise GapRetentionConflict("quarantine-source-type-unavailable", action="replace-metadata")
    with conn.blobopen(table, column, row_id, readonly=True) as blob:
        return len(blob)


def admit_snapshot(source_bytes, sizes, *, duplicate=False):
    """Bounded resource admission, not a retention or deletion policy."""
    if source_bytes > MAX_SNAPSHOT_BYTES or len(sizes) > MAX_QUARANTINE_ROWS:
        raise GapRetentionConflict("quarantine-resource-quota", action="replace-metadata")
    total = sum(sizes)
    if total > MAX_QUARANTINE_BYTES or (not duplicate and (
            len(sizes) >= MAX_QUARANTINE_ROWS or total + source_bytes > MAX_QUARANTINE_BYTES)):
        raise GapRetentionConflict("quarantine-resource-quota", action="replace-metadata")


def quarantine_run(conn, run_id, reason, *, uncertain=True):
    """Native txn only: quota before copying; rollback retains exact source.

    SQLITE_FULL and other storage errors propagate through native write_txn.
    No discard/truncate, auto-pruning, retry or alternate storage is permitted.
    """
    if not conn.in_transaction:
        raise RuntimeError("capability-gap-native-transaction-required")
    source = conn.execute("SELECT task_id,typeof(metadata) FROM task_runs WHERE id=?", (run_id,)).fetchone()
    if source is None:
        return
    size = _value_bytes(conn, "task_runs", "metadata", run_id, source[1])
    admit_snapshot(size, [])
    rows = conn.execute("SELECT id,typeof(raw_metadata) FROM task_run_metadata_quarantine_v1 LIMIT ?",
                        (MAX_QUARANTINE_ROWS + 1,)).fetchall()
    if len(rows) > MAX_QUARANTINE_ROWS:
        raise GapRetentionConflict("quarantine-resource-quota", action="replace-metadata")
    sizes = [_value_bytes(conn, "task_run_metadata_quarantine_v1", "raw_metadata", row[0], row[1])
             for row in rows]
    # Bound existing bytes BEFORE an equality comparison can touch raw payloads.
    admit_snapshot(size, sizes, duplicate=True)
    prior = conn.execute(
        "SELECT q.id,q.uncertain FROM task_run_metadata_quarantine_v1 q JOIN task_runs r "
        "ON r.id=q.run_id AND r.task_id=q.task_id WHERE r.id=? "
        "AND typeof(q.raw_metadata)=typeof(r.metadata) AND q.raw_metadata IS r.metadata LIMIT 1",
        (run_id,)).fetchone()
    admit_snapshot(size, sizes, duplicate=prior is not None)
    if prior is not None:
        if uncertain and not prior[1]:
            conn.execute("UPDATE task_run_metadata_quarantine_v1 SET uncertain=1 WHERE id=?", (prior[0],))
        return
    conn.execute(
        "INSERT INTO task_run_metadata_quarantine_v1 "
        "(task_id,run_id,reason,uncertain,captured_at,raw_metadata) "
        "SELECT task_id,id,?,?,?,metadata FROM task_runs WHERE id=?",
        (reason, int(uncertain), int(time.time()), run_id))


def quarantine_present(conn, task_id=None, *, uncertain_only=True):
    """Pre-migration read-only boards may not yet carry the new table."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='task_run_metadata_quarantine_v1'").fetchone() is None:
        return False
    where, args = ("task_id=?", (task_id,)) if task_id is not None else ("1", ())
    if uncertain_only:
        where += " AND uncertain=1"
    return conn.execute("SELECT 1 FROM task_run_metadata_quarantine_v1 WHERE " + where + " LIMIT 1",
                        args).fetchone() is not None
