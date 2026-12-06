"""Dependency-free capability-gap contract probe; never opens a database.

This is not native storage, host authorization or continuation acceptance.
"""
from pathlib import Path
import copy
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hermes_cli import kanban_gap_contract as c
from hermes_cli import kanban_gap_metadata as m


def refusal(fn, reason):
    try:
        fn()
    except ValueError as error:
        assert reason in str(error), (reason, str(error))
        return
    raise AssertionError("negative control did not refuse: " + reason)


def scan_probes(record):
    class ReadOnlyHistory:
        in_transaction = True

        def __init__(self, sizes):
            self.sizes = sizes

        def execute(self, sql, parameters=()):
            self.no_quarantine = "sqlite_master" in sql
            if sql.startswith("SELECT length(CAST"):
                self.run = parameters[1]
            return self

        def fetchall(self):
            return self.sizes

        def fetchone(self):
            if self.no_quarantine:
                return None
            raw = json.dumps({m.NAMESPACE: {record["key"]: record}}) if self.run == 1 else '{}'
            return (len(raw.encode("utf-8")), raw.encode("utf-8"))

    later = copy.deepcopy(record)
    later.update(original_run=2, gap="missing_tool", execution={"state": "not_started"})
    later["key"] = c.dedup_key(later)
    refusal(lambda: m.assert_operation_available(ReadOnlyHistory([(1, 1000), (2, 2)]), later),
            "original-operation-already-reserved")
    refusal(lambda: m.task_history(ReadOnlyHistory([(n, 2) for n in range(m.MAX_RUNS + 1)]), "task"),
            "history-run-cap")
    refusal(lambda: m.task_history(ReadOnlyHistory([(1, m.MAX_METADATA_BYTES + 1)]), "task"),
            "history-byte-cap")
    refusal(lambda: m.task_history(ReadOnlyHistory([(n, m.MAX_METADATA_BYTES) for n in range(17)]), "task"),
            "history-byte-cap")


def main():
    spec = dict(original_task="task", original_run=1, manager="manager", operation="read-export",
                resource="fixture", arguments={"nested": [{"count": 1}]}, identity="worker", channel="cli",
                gap="user_consent", evidence="fixture epoch 10", discovery_attempted=["native discovery"],
                authority_limits="existing permissions only", smallest_remedy="host consent",
                resume_condition="native readback", review_point="host")
    record = c.new_record(spec, 10)
    for replacement in (True, 1.0):
        changed = copy.deepcopy(record)
        changed["arguments"]["nested"][0]["count"] = replacement
        assert not c.same_json(c.binding(record), c.binding(changed))
    record = c.transition(record, "route", "manager", 11, owner="manager")
    record = c.transition(record, "accept", "manager", 12, explicit=True)
    record = c.transition(record, "resolve_start", "manager", 13)
    record = c.transition(record, "verification", "manager", 14)
    record.update(state="unknown_outcome", execution={"state": "reserved", "at": 15,
                  "decision_id": "host-request", "correlation": c.digest(c.operation_correlation(record))})
    stored = {m.NAMESPACE: {record["key"]: record}, "old": "handoff"}
    scan_probes(record)

    class ReadOnlyRow:
        def execute(self, sql, parameters):
            assert sql.startswith("SELECT length(CAST") and parameters == (m.MAX_METADATA_BYTES + 1, 1)
            return self

        def fetchone(self):
            raw = json.dumps(stored).encode("utf-8")
            return (len(raw), raw)

    merged = m.merge_run_metadata(ReadOnlyRow(), 1, {"new": "handoff"})
    assert merged == {"new": "handoff", m.NAMESPACE: stored[m.NAMESPACE]}
    assert m.merge_run_metadata(ReadOnlyRow(), 1, None) == {m.NAMESPACE: stored[m.NAMESPACE]}
    refusal(lambda: m.merge_run_metadata(ReadOnlyRow(), 1, {m.NAMESPACE: {}}), "namespace-replacement-refused")
    refusal(lambda: m.reject_initial_namespace(stored), "host-writer-required")
    refusal(lambda: m.decode_metadata('{"duplicate":1,"duplicate":2}'), "invalid-run-metadata")
    refusal(lambda: m.decode_metadata(json.dumps({m.NAMESPACE: {"wrong": record}})), "stored-gap-key-mismatch")
    assert m.decode_metadata(json.dumps(stored)) == stored
    decision = dict(id="agent-event", reviewer="manager", decision="allow", issued_at=10, expires_at=20,
                    binding=c.binding(record))
    refusal(lambda: c.check_decision(record, decision, 16, lambda *_: False), "native-authority-not-verified")
    refusal(lambda: c.check_decision(record, decision, 20, lambda *_: True), "expired-or-future")
    record["used_decisions"].append(decision["id"])
    refusal(lambda: c.check_decision(record, decision, 16, lambda *_: True), "decision-replayed")
    assert c.heavy_allowed(89) and not c.heavy_allowed(90) and not c.heavy_allowed(None)
    print(json.dumps({"status": "PASS", "scope": "pure-contract-and-read-only-row-double",
                      "opens_database": False, "host_authorization_proved": False,
                      "native_storage_proved": False, "continuation_proved": False}))


if __name__ == "__main__":
    main()
