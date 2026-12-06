"""Behavior contracts for protected gap evidence; disposable native schema only.

Run through scripts/run_tests.sh from the authorized owner-context runner. Pure
contract probes can independently call the dependency-free functions; storage
fixtures never remove an inherited delegation marker or move outside its fence.
"""
import copy
import json
import math
import sqlite3
import time

import pytest

from hermes_cli import kanban_gap_contract as contract
from hermes_cli import kanban_gap_metadata as gaps


def record(run=1, **changes):
    spec = dict(original_task="task", original_run=run, manager="manager", operation="read-export",
                resource="fixture", arguments={"nested": [{"count": 1}]}, identity="worker", channel="cli",
                gap="user_consent", evidence="fixture at epoch 10", discovery_attempted=["native discovery"],
                authority_limits="existing read permission only", smallest_remedy="human consent",
                resume_condition="native readback", review_point="host")
    spec.update(changes)
    return contract.new_record(spec, 10)


def reserved(run=1, verified=False):
    value = record(run)
    for event, data in [("route", {"owner": "manager"}), ("accept", {"explicit": True}),
                        ("resolve_start", {}), ("verification", {})]:
        value = contract.transition(value, event, "manager", 11, **data)
    value.update(state="unknown_outcome", execution={"state": "reserved", "at": 12,
                 "decision_id": "host-request", "correlation": contract.digest(contract.operation_correlation(value))})
    if verified:
        value.update(state="resolved", resolution_proof={"fixture": True})
        value["execution"]["state"] = "verified"
    return value


def metadata(value):
    return {"unrelated": {"previous": True}, gaps.NAMESPACE: {value["key"]: value}}


class ReadRow:
    """Read-only single-row test double, never used for native storage proof."""
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, parameters):
        assert sql.startswith("SELECT length(CAST(metadata AS BLOB))")
        assert parameters == (gaps.MAX_METADATA_BYTES + 1, 1)
        return self

    def fetchone(self):
        raw = self.raw.encode("utf-8") if self.raw is not None else None
        return (len(raw) if raw is not None else None, raw)


@pytest.mark.parametrize("replacement", [True, 1.0])
def test_nested_typed_json_mismatch(replacement):
    original = record()
    changed = copy.deepcopy(original)
    changed["arguments"]["nested"][0]["count"] = replacement
    assert not contract.same_json(contract.binding(original), contract.binding(changed))


@pytest.mark.parametrize("run", [True, 1.0, "f0000000-0000-0000-0000-000000000001"])
def test_original_run_requires_native_integer_not_opaque_sorting(run):
    with pytest.raises(ValueError, match="invalid-original-run"):
        record(run)


def test_merge_preserves_namespace_and_replaces_only_legacy_fields():
    old = metadata(reserved())
    result = gaps.merge_run_metadata(ReadRow(json.dumps(old)), 1, {"new": "handoff"})
    assert result == {"new": "handoff", gaps.NAMESPACE: old[gaps.NAMESPACE]}
    assert result[gaps.NAMESPACE] is not old[gaps.NAMESPACE]
    assert gaps.merge_run_metadata(ReadRow('{"old": 1}'), 1, {"new": 2}) == {"new": 2}
    assert gaps.merge_run_metadata(ReadRow('{"old": 1}'), 1, None) is None


@pytest.mark.parametrize("incoming", [{gaps.NAMESPACE: {}}, {gaps.NAMESPACE: None},
                                     {gaps.NAMESPACE: {"forged": {}}}])
def test_explicit_namespace_replacement_refuses(incoming):
    with pytest.raises(ValueError, match="namespace-replacement-refused"):
        gaps.merge_run_metadata(ReadRow(json.dumps(metadata(reserved()))), 1, incoming)


def test_namespace_injection_refuses_but_identical_roundtrip_works():
    existing = metadata(reserved())
    with pytest.raises(ValueError, match="host-writer-required"):
        gaps.merge_run_metadata(ReadRow(None), 1, existing)
    with pytest.raises(ValueError, match="host-writer-required"):
        gaps.reject_initial_namespace(existing)
    assert gaps.merge_run_metadata(ReadRow(json.dumps(existing)), 1, existing) == existing


def test_missing_or_forged_execution_refuses():
    value = reserved()
    del value["execution"]["decision_id"]
    with pytest.raises(ValueError, match="invalid-execution-reservation"):
        gaps.decode_metadata(json.dumps(metadata(value)))
    value = reserved()
    value["execution"]["correlation"] = "forged"
    with pytest.raises(ValueError, match="invalid-execution-reservation"):
        gaps.decode_metadata(json.dumps(metadata(value)))


def test_unblock_or_agent_event_is_not_consent():
    value = record()
    value.update(state="accepted", resolver="manager")
    with pytest.raises(ValueError, match="explicit-acceptance-required"):
        contract.validate(value)
    decision = dict(id="agent-event", reviewer="manager", decision="allow", issued_at=10, expires_at=20,
                    binding=contract.binding(record()))
    with pytest.raises(ValueError, match="native-authority-not-verified"):
        contract.check_decision(record(), decision, 11, lambda *_: False)


@pytest.mark.parametrize("choice", ["deny", "declined", "cancelled", "expired"])
def test_denial_contract_never_authorizes(choice):
    decision = dict(id="host-request", reviewer="manager", decision=choice, issued_at=10, expires_at=20,
                    binding=contract.binding(record()))
    with pytest.raises(ValueError, match="scope-or-reviewer-mismatch"):
        contract.check_decision(record(), decision, 11, lambda *_: True)


def test_expiry_replay_and_wrong_binding():
    value = record()
    decision = dict(id="host-request", reviewer="manager", decision="allow", issued_at=10, expires_at=20,
                    binding=contract.binding(value))
    with pytest.raises(ValueError, match="expired-or-future"):
        contract.check_decision(value, decision, 20, lambda *_: True)
    value["used_decisions"].append("host-request")
    with pytest.raises(ValueError, match="decision-replayed"):
        contract.check_decision(value, decision, 11, lambda *_: True)
    decision["binding"]["arguments"]["nested"][0]["count"] = True
    with pytest.raises(ValueError, match="scope-or-reviewer-mismatch"):
        contract.check_decision(record(), decision, 11, lambda *_: True)


@pytest.fixture
def native(tmp_path):
    from agent.delegation_context import is_delegated_child_process_context, kanban_path_is_fenced
    from hermes_cli import kanban_db as kb
    target = tmp_path / "gap-disposable.db"
    if is_delegated_child_process_context() or kanban_path_is_fenced(target):
        pytest.fail("owner-context-required: inherited native fence preserved; no fixture relocation")
    conn = sqlite3.connect(target, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(kb.SCHEMA_SQL)
        with kb.write_txn(conn):
            conn.execute("INSERT INTO tasks(id,title,status,created_at) VALUES('task','fixture','done',10)")
        yield kb, conn
    finally:
        conn.close()


def seed(kb, conn, value, *, active=False, count=1):
    with kb.write_txn(conn):
        for run in range(1, count + 1):
            meta = metadata(value) if run == value["original_run"] else {}
            conn.execute("INSERT INTO task_runs(id,task_id,profile,status,outcome,metadata,started_at,ended_at) "
                         "VALUES(?, 'task','worker',?,?,?,?,?)",
                         (run, "running" if active else "done", None if active else "completed",
                          json.dumps(meta), 10, None if active else 11))
        if active:
            conn.execute("UPDATE tasks SET status='running',current_run_id=? WHERE id='task'", (value["original_run"],))


def test_finished_native_result_edit_retains_reservation(native):
    kb, conn = native
    value = reserved(verified=True)
    seed(kb, conn, value)
    assert kb.edit_task(conn, "task", result="updated", metadata={"new": True})
    actual = kb.get_run(conn, 1)
    assert actual.metadata == {"new": True, gaps.NAMESPACE: {value["key"]: value}}
    with pytest.raises(ValueError, match="replacement-refused"):
        kb.edit_task(conn, "task", result="attack", metadata={gaps.NAMESPACE: {}})
    assert kb.get_task(conn, "task").result == "updated"
    assert kb.get_run(conn, 1).metadata == actual.metadata


def test_active_native_end_retains_evidence_and_identity(native):
    kb, conn = native
    value = record()
    seed(kb, conn, value, active=True)
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET worker_pid=42,worker_started_at=100,claim_lock='fixture' WHERE id=1")
        assert kb._end_run(conn, "task", outcome="blocked", metadata={"handoff": "blocked"}) == 1
    actual = kb.get_run(conn, 1)
    assert actual.metadata[gaps.NAMESPACE][value["key"]] == value
    row = conn.execute("SELECT worker_pid,worker_started_at,claim_lock FROM task_runs WHERE id=1").fetchone()
    assert tuple(row) == (42, 100, "fixture")
    assert kb.get_task(conn, "task").current_run_id is None


@pytest.mark.parametrize("verified", [False, True])
def test_permanent_all_run_all_gap_operation_fence(native, verified):
    kb, conn = native
    value = reserved(verified=verified)
    seed(kb, conn, value, count=2)
    later = record(2, gap="missing_tool")
    with kb.write_txn(conn), pytest.raises(ValueError, match="already-reserved"):
        gaps.assert_operation_available(conn, later)
    # A different run is NOT a new logical operation; a different exact argument is.
    later["arguments"]["nested"][0]["count"] = 2
    with kb.write_txn(conn):
        gaps.assert_operation_available(conn, later)


def test_evidence_blocks_both_delete_paths(native):
    kb, conn = native
    seed(kb, conn, reserved())
    with pytest.raises(ValueError, match="reservation-policy-required"):
        kb.delete_task(conn, "task")
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='archived' WHERE id='task'")
    with pytest.raises(ValueError, match="reservation-policy-required"):
        kb.delete_archived_task(conn, "task")
    assert kb.get_run(conn, 1) is not None
    assert kb.get_task(conn, "task") is not None


def save_metric(tmp_path, payload):
    """Passing-file console tails are not durable per-metric proof."""
    payload = dict(observed_at_epoch=time.time(), **payload)
    target = tmp_path / "capability-gap-metrics.json"
    target.write_text(json.dumps(payload), encoding="utf-8")
    print(json.dumps(dict(artifact=str(target), **payload)), flush=True)


def test_history_cap_and_actual_scan_samples(native, tmp_path):
    kb, conn = native
    seed(kb, conn, record(), count=gaps.MAX_RUNS)
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata=? WHERE id>1",
                     (json.dumps({"history_payload": "x" * 7000, "attempt_kind": "transient_retry"}),))
    samples = []
    for _ in range(40):
        started = time.perf_counter()
        with kb.write_txn(conn):
            assert len(gaps.task_history(conn, "task")) == gaps.MAX_RUNS
        samples.append((time.perf_counter() - started) * 1000)
    p95 = sorted(samples)[math.ceil(0.95 * len(samples)) - 1]
    save_metric(tmp_path, {"metric": "history-scan", "samples_ms": samples, "p95_ms": p95, "runs": gaps.MAX_RUNS})
    assert p95 < 2000
    with kb.write_txn(conn):
        conn.execute("INSERT INTO task_runs(id,task_id,status,started_at) VALUES(129,'task','blocked',10)")
    with kb.write_txn(conn), pytest.raises(ValueError, match="history-run-cap"):
        gaps.task_history(conn, "task")


def test_native_delegated_and_nested_fences_unchanged(native):
    kb, conn = native
    from agent.delegation_context import delegated_child_context
    with delegated_child_context(), pytest.raises(PermissionError, match="delegate_task child"):
        with kb.write_txn(conn):
            raise AssertionError("native fence not reached")
    with kb.write_txn(conn), pytest.raises(RuntimeError, match="already inside a transaction"):
        with kb.write_txn(conn):
            raise AssertionError("nested fence not reached")


def test_generic_native_synthesis_cannot_mint_evidence(native):
    kb, conn = native
    with pytest.raises(ValueError, match="host-writer-required"):
        kb.edit_task(conn, "task", result="forged", metadata=metadata(reserved()))
    assert kb.get_task(conn, "task").result is None
    assert kb.list_runs(conn, "task") == []


def test_active_namespace_replacement_rolls_back_pointer(native):
    kb, conn = native
    seed(kb, conn, record(), active=True)
    with pytest.raises(ValueError, match="replacement-refused"), kb.write_txn(conn):
        kb._end_run(conn, "task", outcome="completed", metadata={gaps.NAMESPACE: {}})
    assert kb.get_task(conn, "task").current_run_id == 1
    assert kb.get_run(conn, 1).ended_at is None


def test_history_byte_cap_refuses_without_partial_result(native):
    kb, conn = native
    seed(kb, conn, record())
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata=? WHERE id=1", (json.dumps({"large": "x" * gaps.MAX_METADATA_BYTES}),))
    with kb.write_txn(conn), pytest.raises(ValueError, match="history-byte-cap"):
        gaps.task_history(conn, "task")


def test_ordinary_metadata_and_large_legacy_delete_remain_compatible(native):
    kb, conn = native
    with kb.write_txn(conn):
        for run in range(1, gaps.MAX_RUNS + 2):
            conn.execute("INSERT INTO task_runs(id,task_id,status,started_at,ended_at,outcome,metadata) "
                         "VALUES(?,'task','done',10,11,'completed',?)", (run, '{"old":1}'))
    assert kb.edit_task(conn, "task", result="new", metadata={"new": True})
    assert kb.get_run(conn, gaps.MAX_RUNS + 1).metadata == {"new": True}
    assert kb.delete_task(conn, "task")
    assert kb.list_runs(conn, "task") == []


@pytest.mark.parametrize("mode", ["result", "end"])
def test_unicode_storage_bytes_and_native_roundtrip(native, mode):
    kb, conn = native
    value = reserved()
    seed(kb, conn, value, active=mode == "end")
    incoming = {"unicode": "漢" * 12000}
    if mode == "result":
        assert kb.edit_task(conn, "task", result="unicode", metadata=incoming)
    else:
        with kb.write_txn(conn):
            kb._end_run(conn, "task", outcome="blocked", metadata=incoming)
    raw = conn.execute("SELECT metadata FROM task_runs WHERE id=1").fetchone()[0]
    expected = dict(incoming, **{gaps.NAMESPACE: {value["key"]: value}})
    assert raw == gaps.storage_json(expected)
    assert len(raw.encode("utf-8")) < gaps.MAX_METADATA_BYTES
    assert len(contract.canonical_json(expected).encode("utf-8")) > gaps.MAX_METADATA_BYTES
    assert kb.get_run(conn, 1).metadata == expected


@pytest.mark.parametrize("mode", ["result", "end"])
def test_native_expanded_whitespace_size_rejection_rolls_back(native, mode):
    kb, conn = native
    seed(kb, conn, reserved(), active=mode == "end")
    before = tuple(conn.execute("SELECT status,metadata,summary FROM task_runs WHERE id=1").fetchone())
    with pytest.raises(ValueError, match="metadata-cap"):
        if mode == "result":
            kb.edit_task(conn, "task", result="must-rollback", metadata={"many": [0] * 23000})
        else:
            with kb.write_txn(conn):
                kb._end_run(conn, "task", outcome="completed", metadata={"many": [0] * 23000})
    assert tuple(conn.execute("SELECT status,metadata,summary FROM task_runs WHERE id=1").fetchone()) == before
    assert kb.get_task(conn, "task").result is None


@pytest.mark.parametrize("raw", ['not-json', '{"dup":1,"dup":2}', '17', 'null',
                                json.dumps({"large": "x" * gaps.MAX_METADATA_BYTES}), b'\xff'],
                         ids=["malformed", "duplicate", "scalar", "null", "oversized", "invalid-utf8"])
@pytest.mark.parametrize("mode", ["result", "end", "archive", "reclaim"])
def test_opaque_legacy_lifecycle_quarantines_exact_sqlite_value(native, raw, mode):
    kb, conn = native
    seed(kb, conn, record(), active=mode != "result")
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata=? WHERE id=1", (raw,))
    if mode == "result":
        assert kb.edit_task(conn, "task", result="new", metadata={"new": True})
    elif mode == "archive":
        assert kb.archive_task(conn, "task")
    else:
        with kb.write_txn(conn):
            kb._end_run(conn, "task", outcome="reclaimed" if mode == "reclaim" else "completed")
    saved = conn.execute("SELECT raw_metadata,typeof(raw_metadata),uncertain FROM task_run_metadata_quarantine_v1").fetchone()
    assert saved[0] == raw
    assert saved[1] == ("blob" if type(raw) is bytes else "text") and saved[2] == 1
    assert kb.get_run(conn, 1).ended_at is not None
    with kb.write_txn(conn), pytest.raises(ValueError, match="quarantined-history"):
        gaps.task_history(conn, "task")


@pytest.mark.parametrize("state", ["null", "empty", "detected", "reserved", "verified"])
def test_narrow_task_delete_policy_matrix(native, state):
    kb, conn = native
    value = reserved(verified=state == "verified") if state in {"reserved", "verified"} else record()
    seed(kb, conn, value)
    if state in {"null", "empty"}:
        with kb.write_txn(conn):
            conn.execute("UPDATE task_runs SET metadata=? WHERE id=1",
                         (json.dumps({gaps.NAMESPACE: None if state == "null" else {}}),))
    if state in {"reserved", "verified"}:
        with pytest.raises(ValueError, match="reservation-policy-required") as error:
            kb.delete_task(conn, "task")
        assert error.value.status_code == 409
        assert error.value.detail["code"] == "capability_gap_retention_conflict"
        assert kb.get_task(conn, "task") is not None
    else:
        assert kb.delete_task(conn, "task")


@pytest.mark.parametrize("state", ["null", "empty", "detected", "reserved", "verified"])
def test_board_purge_policy_precedes_selection_or_filesystem_mutation(native, tmp_path, monkeypatch, state):
    kb, conn = native
    from hermes_cli.kanban_gap_purge import assert_board_deletable
    value = reserved(verified=state == "verified") if state in {"reserved", "verified"} else record()
    seed(kb, conn, value)
    if state in {"null", "empty"}:
        with kb.write_txn(conn):
            conn.execute("UPDATE task_runs SET metadata=? WHERE id=1",
                         (json.dumps({gaps.NAMESPACE: None if state == "null" else {}}),))
    # The test's original native DB stays in its mandated scratch fixture.
    source = tmp_path / "gap-disposable.db"
    # The gap boundary refuses all purge requests until an exclusive native
    # ownership contract exists; an inspection result can never authorize rmtree.
    with pytest.raises(ValueError, match="protection-unimplemented"):
        assert_board_deletable(source)
    assert source.exists()


def test_ordinary_native_board_delete_not_globally_disabled(native, tmp_path, monkeypatch):
    kb, conn = native
    conn.close()
    (tmp_path / "gap-disposable.db").rename(tmp_path / "kanban.db")
    cleared = []
    monkeypatch.setattr(kb, "board_dir", lambda _: tmp_path)
    monkeypatch.setattr(kb, "get_current_board", lambda: "fixture")
    monkeypatch.setattr(kb, "clear_current_board", lambda: cleared.append(True))
    assert kb.remove_board("fixture", archive=False)["action"] == "deleted"
    assert cleared and not tmp_path.exists()


def test_board_archive_preserves_reserved_and_quarantined_data(native, tmp_path, monkeypatch):
    kb, conn = native
    value = reserved()
    seed(kb, conn, value)
    original = conn.execute("SELECT metadata FROM task_runs WHERE id=1").fetchone()[0]
    from hermes_cli.kanban_gap_quarantine import quarantine_run
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata='not-json' WHERE id=1")
        quarantine_run(conn, 1, "malformed-legacy-fixture")
        conn.execute("UPDATE task_runs SET metadata=? WHERE id=1", (original,))
    conn.close()
    (tmp_path / "gap-disposable.db").rename(tmp_path / "kanban.db")
    monkeypatch.setattr(kb, "board_dir", lambda _: tmp_path)
    monkeypatch.setattr(kb, "boards_root", lambda: tmp_path.parent / "archive-fixture")
    monkeypatch.setattr(kb, "get_current_board", lambda: "default")
    result = kb.remove_board("fixture", archive=True)
    from pathlib import Path
    target = Path(result["new_path"]) / "kanban.db"
    from contextlib import closing
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as restored:
        assert restored.execute("SELECT metadata FROM task_runs WHERE id=1").fetchone()[0] == original
        assert restored.execute("SELECT raw_metadata FROM task_run_metadata_quarantine_v1").fetchone()[0] == 'not-json'


def test_large_overcap_history_explain_and_bounded_discovery(native, tmp_path):
    kb, conn = native
    seed(kb, conn, record(), count=10000)
    plan = [tuple(row) for row in conn.execute("EXPLAIN QUERY PLAN " + gaps.HISTORY_SQL, ("task", gaps.MAX_RUNS + 1))]
    assert not any("TEMP B-TREE" in str(row).upper() for row in plan)
    assert any("idx_runs_task" in str(row) for row in plan)
    callbacks = []
    with kb.write_txn(conn):
        conn.set_progress_handler(lambda: callbacks.append(1) or 0, 100)
        try:
            with pytest.raises(ValueError, match="history-run-cap"):
                gaps.task_history(conn, "task")
        finally:
            conn.set_progress_handler(None, 0)
    save_metric(tmp_path, {"metric": "history-plan", "query_plan": plan, "history_rows": 10000,
                           "vm_steps_upper_bound": (len(callbacks) + 1) * 100})
    assert len(callbacks) * 100 < 10000


def test_native_lock_contention_has_bounded_failure_evidence(native, tmp_path):
    kb, conn = native
    other = sqlite3.connect(tmp_path / "gap-disposable.db", isolation_level=None, timeout=0.025)
    other.execute("PRAGMA busy_timeout=25")
    try:
        with kb.write_txn(conn):
            started = time.perf_counter()
            with pytest.raises(sqlite3.OperationalError, match="locked|busy"):
                with kb.write_txn(other):
                    raise AssertionError("second writer unexpectedly admitted")
            elapsed = (time.perf_counter() - started) * 1000
            save_metric(tmp_path, {"metric": "contention", "contention_failure_ms": elapsed, "busy_timeout_ms": 25})
            assert elapsed < 2000
    finally:
        other.close()


def test_corrupt_sqlite_board_is_structured_refusal_and_preserves_file(native, tmp_path):
    _, conn = native
    from hermes_cli.kanban_gap_purge import assert_board_deletable
    conn.close()
    source = tmp_path / "gap-disposable.db"
    source.write_bytes(b'not-a-sqlite-file')
    with pytest.raises(ValueError, match="protection-unimplemented") as error:
        assert_board_deletable(source)
    assert error.value.status_code == 409
    assert source.read_bytes() == b'not-a-sqlite-file'


def test_explicit_legacy_task_delete_retains_raw_quarantine_without_global_ban(native):
    kb, conn = native
    seed(kb, conn, record())
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata='not-json' WHERE id=1")
    assert kb.delete_task(conn, "task")
    assert kb.get_task(conn, "task") is None
    assert conn.execute("SELECT raw_metadata FROM task_run_metadata_quarantine_v1").fetchone()[0] == 'not-json'
    with kb.write_txn(conn), pytest.raises(ValueError, match="quarantined-history"):
        gaps.task_history(conn, "task")


@pytest.mark.parametrize("collision", [False, 0, [], "legacy-name-collision", {"not-v1": {}}])
def test_ambiguous_namespace_gets_structured_inspection_conflict(native, collision):
    kb, conn = native
    seed(kb, conn, record())
    with kb.write_txn(conn):
        conn.execute("UPDATE task_runs SET metadata=? WHERE id=1", (json.dumps({gaps.NAMESPACE: collision}),))
    with pytest.raises(ValueError, match="namespace-inspection-required") as error:
        kb.delete_task(conn, "task")
    assert error.value.detail["code"] == "capability_gap_retention_conflict"
    assert kb.get_task(conn, "task") is not None
