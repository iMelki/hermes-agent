"""Protected gap records, exact storage bytes and bounded task-wide history.

These invariants are not authority. Real v1 records survive generic replacements;
null/empty collisions do not impose permanent deletion policy. Opaque legacy
values are quarantined losslessly while legitimate lifecycle writes continue.
"""
from __future__ import annotations

import copy
import json
import time

from hermes_cli.kanban_gap_contract import canonical_json, digest, operation_correlation, same_json, validate
from hermes_cli.kanban_gap_quarantine import (
    MAX_METADATA_BYTES, GapRetentionConflict, inspect_raw, inspect_run,
    quarantine_present, quarantine_run,
)

NAMESPACE = "capability_gaps_v1"
MAX_RUNS = 128
MAX_TASK_BYTES = 1048576
MAX_GAPS_PER_RUN = 32
HISTORY_SQL = ("SELECT id,COALESCE(length(CAST(metadata AS BLOB)),0) FROM task_runs "
               "WHERE task_id=? ORDER BY started_at,id LIMIT ?")
INSPECTION_SECONDS = 2.0


def gap_records(metadata):
    value = metadata.get(NAMESPACE, {})
    return {} if value is None else value


def _validate_namespace(metadata):
    gaps = gap_records(metadata)
    if type(gaps) is not dict or len(gaps) > MAX_GAPS_PER_RUN:
        raise ValueError("capability-gap-record-cap-or-invalid-namespace")
    for key, record in gaps.items():
        validate(record)
        if key != record["key"]:
            raise ValueError("stored-gap-key-mismatch")
        execution = record.get("execution")
        if type(execution) is not dict or execution.get("state") not in {"not_started", "reserved", "verified"}:
            raise ValueError("invalid-execution-reservation")
        if execution["state"] != "not_started" and (
                not execution.get("decision_id")
                or execution.get("correlation") != digest(operation_correlation(record))
                or type(execution.get("at")) not in (int, float)
                or record["state"] != {"reserved": "unknown_outcome", "verified": "resolved"}[execution["state"]]):
            raise ValueError("invalid-execution-reservation")


def decode_metadata(raw):
    metadata, anomaly = inspect_raw(raw)
    if anomaly:
        reason = "capability-gap-metadata-cap" if anomaly.startswith("oversize") else "invalid-run-metadata"
        raise ValueError(reason)
    _validate_namespace(metadata)
    return metadata


def _validate_incoming(metadata):
    if metadata is not None and type(metadata) is not dict:
        raise ValueError("invalid-run-metadata-container")
    # Reject container subclasses recursively before deepcopy/serialization can
    # normalize away the type used to evade a namespace guard.
    canonical_json(metadata)
    try:
        json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("non-utf8-run-metadata") from exc


def storage_json(metadata, *, null_if_empty=False):
    """EXACT native writer bytes: default spaces, ensure_ascii=False, UTF-8.

    Canonical JSON is identity only. End-run's legacy falsy-to-NULL is explicit.
    """
    _validate_incoming(metadata)
    raw = None if null_if_empty and not metadata else json.dumps(metadata, ensure_ascii=False)
    if type(metadata) is dict and metadata.get(NAMESPACE):
        decode_metadata(raw)
    return raw


def merge_run_metadata(conn, run_id, incoming):
    """Preserve the protected namespace while keeping legacy replacement semantics.

    Called under the native writer's existing transaction. Normal metadata is
    still replaced, not deep-merged. Gap omission means retain; explicit mismatch
    means reject and roll back the entire task transition/result edit.
    """
    _validate_incoming(incoming)
    old, anomaly = inspect_run(conn, run_id)
    if not old or not old.get(NAMESPACE):
        reject_initial_namespace(incoming)
    if anomaly:
        quarantine_run(conn, run_id, anomaly)
        return incoming
    if NAMESPACE not in old:
        return incoming
    if old[NAMESPACE] is None or old[NAMESPACE] == {}:
        quarantine_run(conn, run_id, "empty-namespace-collision", uncertain=False)
        return incoming
    try:
        _validate_namespace(old)
    except (ValueError, TypeError, KeyError, RecursionError):
        quarantine_run(conn, run_id, "invalid-gap-namespace")
        reject_initial_namespace(incoming)
        return incoming
    if incoming is not None and type(incoming) is not dict:
        raise ValueError("invalid-run-metadata")
    if NAMESPACE in (incoming or {}) and not same_json(old[NAMESPACE], incoming[NAMESPACE]):
        raise ValueError("capability-gap-namespace-replacement-refused")
    merged = copy.deepcopy(incoming or {})
    merged[NAMESPACE] = copy.deepcopy(old[NAMESPACE])
    storage_json(merged)
    return merged


def reject_initial_namespace(metadata):
    """A generic synthesized run cannot mint evidence or approval authority."""
    _validate_incoming(metadata)
    if metadata is not None and metadata.get(NAMESPACE) not in (None, {}):
        raise ValueError("capability-gap-host-writer-required")


def task_history(conn, task_id):
    """At most 128 runs, 64 KiB each, 1 MiB per task; caller owns write_txn.

    Bound the SQL result before retrieving JSON. A row beyond the cap, oversized
    value, invalid record or task/run misbinding refuses the WHOLE scan. No tail
    window, pruned reservation or omitted older row may authorize an execution.
    """
    if not conn.in_transaction:
        raise RuntimeError("capability-gap-native-transaction-required")
    if quarantine_present(conn, task_id):
        raise GapRetentionConflict("capability-gap-quarantined-history", action="execute", task_id=task_id)
    sizes = conn.execute(HISTORY_SQL, (task_id, MAX_RUNS + 1)).fetchall()
    if len(sizes) > MAX_RUNS:
        raise ValueError("capability-gap-history-run-cap")
    if any(size > MAX_METADATA_BYTES for _, size in sizes) or sum(size for _, size in sizes) > MAX_TASK_BYTES:
        raise ValueError("capability-gap-history-byte-cap")
    history = []
    for run_id, _ in sizes:
        metadata, anomaly = inspect_run(conn, run_id)
        if anomaly:
            raise ValueError("invalid-run-metadata")
        _validate_namespace(metadata)
        for record in gap_records(metadata).values():
            if record["original_run"] != run_id or record["original_task"] != task_id:
                raise ValueError("stored-task-run-mismatch")
        history.append((run_id, metadata))
    return history


def assert_operation_available(conn, record):
    """Permanent identical-op fence, across all runs and gap classifications."""
    validate(record)
    for _, metadata in task_history(conn, record["original_task"]):
        for other in gap_records(metadata).values():
            if (same_json(operation_correlation(record), operation_correlation(other))
                    and other["execution"]["state"] != "not_started"):
                raise ValueError("original-operation-already-reserved")


def retention_reason(metadata):
    """No permanent deletion ban for valid unreserved/null/empty namespaces."""
    try:
        _validate_namespace(metadata)
    except (ValueError, TypeError, KeyError, RecursionError):
        return "gap-namespace-inspection-required"
    if any(record["execution"]["state"] in {"reserved", "verified"}
           for record in gap_records(metadata).values()):
        return "capability-gap-reservation-policy-required"
    return None


def assert_task_deletable(conn, task_id):
    """Explicit legacy deletion may proceed; opaque snapshots remain in this DB.

    Quarantined uncertainty fences execution on a reused task id. Whole-board
    purge checks these snapshots. CTO owns their eventual exception/lifecycle.
    """
    deadline = time.monotonic() + INSPECTION_SECONDS
    rows = conn.execute("SELECT id FROM task_runs WHERE task_id=? ORDER BY started_at,id", (task_id,))
    for (run_id,) in rows:
        if time.monotonic() >= deadline:
            raise GapRetentionConflict("metadata-inspection-deadline", task_id=task_id)
        metadata, anomaly = inspect_run(conn, run_id)
        if anomaly:
            quarantine_run(conn, run_id, anomaly)
            continue
        reason = retention_reason(metadata)
        if reason:
            raise GapRetentionConflict(reason, task_id=task_id)


def end_run(conn, task_id, *, outcome, summary, error, metadata, status):
    """Native run-end writer, with protected metadata merged before any update.

    Preserve closed-row worker_pid/worker_started_at/claim_lock: terminal worker
    reaping depends on those process identities even after the task is wiped.
    """
    from hermes_cli import kanban_db as kb
    now = int(kb.time.time())
    run_id = kb._current_run_id(conn, task_id)
    if run_id is None:
        return None
    metadata = merge_run_metadata(conn, run_id, metadata)
    conn.execute(
        "UPDATE task_runs SET status=?, outcome=?, summary=?, error=?, metadata=?, "
        "ended_at=?, claim_expires=NULL WHERE id=? AND ended_at IS NULL",
        (status or outcome, outcome, summary, error, storage_json(metadata, null_if_empty=True), now, run_id))
    conn.execute("UPDATE tasks SET current_run_id=NULL WHERE id=?", (task_id,))
    return run_id
