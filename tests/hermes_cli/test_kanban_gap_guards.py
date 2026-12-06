"""Guard regressions; owner-only canonical execution on disposable native DB.

No claims of runtime adoption or authenticated host consent. Short explicit
payload IDs keep Windows PYTEST_CURRENT_TEST below its environment-value limit.
"""
import json
import sqlite3
import time

import pytest

from hermes_cli import kanban_gap_metadata as gaps
from hermes_cli import kanban_gap_quarantine as quarantine
from tests.hermes_cli.test_kanban_capability_gap import native, record, seed, save_metric


def write_result(kb, conn, mode, incoming):
    if mode == "result":
        kb.edit_task(conn, "task", result="new", metadata=incoming)
    elif mode == "archive":
        kb.archive_task(conn, "task")
    else:
        with kb.write_txn(conn):
            kb._end_run(conn, "task", outcome="reclaimed" if mode == "reclaim" else "completed", metadata=incoming)


def escaped_record(escaped):
    value = record()
    value["evidence"] = "SURROGATE"
    return json.dumps({gaps.NAMESPACE: {value["key"]: value}}).replace("SURROGATE", escaped)


@pytest.mark.parametrize("escaped", [r"\ud800", r"\udc00", r"\ud83d\ude00"], ids=["high", "low", "valid-pair"])
@pytest.mark.parametrize("mode", ["result", "end", "archive", "reclaim"])
def test_escaped_surrogate_native_lifecycle(native, mode, escaped):
    kb, conn = native
    seed(kb, conn, record(), active=mode != "result")
    raw = escaped_record(escaped)
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata=? WHERE id=1", (raw,))
    write_result(kb, conn, mode, {"new": True})
    rows = conn.execute("SELECT raw_metadata,typeof(raw_metadata) FROM task_run_metadata_quarantine_v1").fetchall()
    if escaped == r"\ud83d\ude00":
        assert not rows
        saved = kb.get_run(conn, 1).metadata
        assert next(iter(saved[gaps.NAMESPACE].values()))["evidence"] == "😀"
    else:
        assert [tuple(row) for row in rows] == [(raw, "text")]
        with kb.write_txn(conn), pytest.raises(ValueError, match="quarantined-history"):
            gaps.task_history(conn, "task")


@pytest.mark.parametrize("escaped", [r"\ud800", r"\udc00"], ids=["high", "low"])
@pytest.mark.parametrize("mode", ["result", "end", "archive", "reclaim"])
def test_surrogate_quota_refusal_rolls_back_whole_lifecycle(native, monkeypatch, mode, escaped):
    kb, conn = native
    seed(kb, conn, record(), active=mode != "result")
    raw = escaped_record(escaped)
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata=? WHERE id=1", (raw,))
    before = tuple(conn.execute("SELECT status,current_run_id,result FROM tasks WHERE id='task'").fetchone())
    monkeypatch.setattr(quarantine, "MAX_SNAPSHOT_BYTES", 0)
    with pytest.raises(ValueError, match="resource-quota"):
        write_result(kb, conn, mode, {"new": True})
    assert conn.execute("SELECT metadata FROM task_runs WHERE id=1").fetchone()[0] == raw
    assert tuple(conn.execute("SELECT status,current_run_id,result FROM tasks WHERE id='task'").fetchone()) == before
    assert conn.execute("SELECT count(*) FROM task_run_metadata_quarantine_v1").fetchone()[0] == 0


class Dictionary(dict):
    pass


class Array(list):
    pass


@pytest.mark.parametrize("container", ["dict", "nested-dict", "nested-list"])
@pytest.mark.parametrize("mode", ["synthesize-result", "synthesize-end", "result", "end"])
def test_unsupported_containers_refused_before_native_mutation(native, mode, container):
    kb, conn = native
    incoming = Dictionary({gaps.NAMESPACE: {"forged": {}}}) if container == "dict" else {
        "nested": Dictionary() if container == "nested-dict" else Array()}
    if not mode.startswith("synthesize"):
        seed(kb, conn, record(), active=mode == "end")
    before = [tuple(row) for row in conn.execute("SELECT id,metadata,ended_at FROM task_runs")]
    with pytest.raises(ValueError, match="metadata-container|unsupported"):
        if mode == "synthesize-end":
            with kb.write_txn(conn):
                kb._synthesize_ended_run(conn, "task", outcome="completed", metadata=incoming)
        else:
            write_result(kb, conn, "end" if mode == "end" else "result", incoming)
    assert [tuple(row) for row in conn.execute("SELECT id,metadata,ended_at FROM task_runs")] == before
    assert kb.get_task(conn, "task").result is None
    assert conn.execute("SELECT count(*) FROM task_run_metadata_quarantine_v1").fetchone()[0] == 0


def test_snapshot_duplicate_and_cumulative_admission(native, monkeypatch, tmp_path):
    kb, conn = native
    seed(kb, conn, record(), count=2)
    raw = "not-json"
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata=?", (raw,))
        quarantine.quarantine_run(conn, 1, "fixture")
        monkeypatch.setattr(quarantine, "MAX_QUARANTINE_BYTES", len(raw))
        quarantine.quarantine_run(conn, 1, "duplicate")
    assert conn.execute("SELECT count(*) FROM task_run_metadata_quarantine_v1").fetchone()[0] == 1
    started = time.perf_counter()
    with pytest.raises(ValueError, match="resource-quota"), kb.write_txn(conn):
        quarantine.quarantine_run(conn, 2, "would-exceed")
    save_metric(tmp_path, {"metric": "quarantine-cumulative-refusal", "elapsed_ms": (time.perf_counter()-started)*1000,
                          "row_limit": quarantine.MAX_QUARANTINE_ROWS, "byte_limit": len(raw)})
    assert conn.execute("SELECT count(*) FROM task_run_metadata_quarantine_v1").fetchone()[0] == 1
    assert conn.execute("SELECT metadata FROM task_runs WHERE id=2").fetchone()[0] == raw


def test_snapshot_overcap_refuses_without_copy(native, tmp_path):
    kb, conn = native
    seed(kb, conn, record())
    raw = b"x" * (quarantine.MAX_SNAPSHOT_BYTES + 1)
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata=? WHERE id=1", (raw,))
    started = time.perf_counter()
    with pytest.raises(ValueError, match="resource-quota"):
        write_result(kb, conn, "result", {"new": True})
    save_metric(tmp_path, {"metric": "quarantine-per-value-refusal", "bytes": len(raw),
                          "elapsed_ms": (time.perf_counter()-started)*1000})
    assert conn.execute("SELECT metadata FROM task_runs WHERE id=1").fetchone()[0] == raw
    assert conn.execute("SELECT count(*) FROM task_run_metadata_quarantine_v1").fetchone()[0] == 0


def test_default_cumulative_quota_actual_payloads(native, tmp_path):
    kb, conn = native
    seed(kb, conn, record(), count=17)
    size = quarantine.MAX_SNAPSHOT_BYTES
    with kb.write_txn(conn):
        for run_id in range(1, 18):
            conn.execute("UPDATE task_runs SET metadata=? WHERE id=?", (str(run_id).zfill(size), run_id))
        started = time.perf_counter()
        for run_id in range(1, 17):
            quarantine.quarantine_run(conn, run_id, "default-quota-fixture")
    copy_ms = (time.perf_counter() - started) * 1000
    with pytest.raises(ValueError, match="resource-quota"), kb.write_txn(conn):
        quarantine.quarantine_run(conn, 17, "must-refuse")
    count, total = conn.execute("SELECT count(*),sum(length(CAST(raw_metadata AS BLOB))) "
                                "FROM task_run_metadata_quarantine_v1").fetchone()
    assert count == 16 and total == quarantine.MAX_QUARANTINE_BYTES
    assert conn.execute("SELECT length(metadata) FROM task_runs WHERE id=17").fetchone()[0] == size
    save_metric(tmp_path, {"metric": "quarantine-default-byte-budget", "snapshot_count": count,
                          "snapshot_bytes": total, "copy_and_commit_ms": copy_ms})


def test_real_sqlite_full_snapshot_copy_rolls_back(native):
    kb, conn = native
    seed(kb, conn, record())
    raw = "x" * (quarantine.MAX_SNAPSHOT_BYTES // 2)
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata=? WHERE id=1", (raw,))
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    conn.execute(f"PRAGMA max_page_count={pages}").fetchone()
    with pytest.raises(sqlite3.OperationalError) as error:
        write_result(kb, conn, "result", {"new": True})
    assert error.value.sqlite_errorcode == sqlite3.SQLITE_FULL
    assert conn.execute("SELECT metadata FROM task_runs WHERE id=1").fetchone()[0] == raw
    assert kb.get_task(conn, "task").result is None
    assert conn.execute("SELECT count(*) FROM task_run_metadata_quarantine_v1").fetchone()[0] == 0
