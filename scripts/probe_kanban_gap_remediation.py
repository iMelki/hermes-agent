"""Pure review regressions. No DB/filesystem purge, host consent or native proof."""
from pathlib import Path
import copy
import json
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hermes_cli import kanban_gap_contract as c
from hermes_cli import kanban_gap_metadata as m
from hermes_cli import kanban_gap_quarantine as q


def sample_record():
    spec = {key: "fixture" for key in c.REQUIRED}
    spec.update(original_task="task", original_run=1, manager="manager", identity="worker", channel="cli",
                operation="read-export", gap="user_consent", arguments={"nested": [1]},
                discovery_attempted=["native discovery"])
    return c.new_record(spec, 10)


class Row:
    """Bounded-row contract double, not SQLite/storage proof."""
    in_transaction = True

    def __init__(self, raw):
        self.kind = "text" if type(raw) is str else "blob"
        self.raw = raw.encode("utf-8") if type(raw) is str else raw
        self.snapshots = []
        self.result = None

    def execute(self, sql, parameters=()):
        if sql.startswith("INSERT INTO task_run_metadata_quarantine_v1"):
            self.snapshots.append((self.raw, parameters))
        elif sql.startswith("SELECT task_id,typeof(metadata)"):
            self.result = ("task", self.kind)
        elif sql.startswith("SELECT id,typeof(raw_metadata)"):
            self.result = [(i + 1, self.kind) for i in range(len(self.snapshots))]
        elif sql.startswith("SELECT q.id,q.uncertain"):
            self.result = (1, self.snapshots[0][1][1]) if self.snapshots else None
        else:
            assert sql.startswith("SELECT length(CAST(metadata AS BLOB))")
            assert parameters == (m.MAX_METADATA_BYTES + 1, 1)
            self.result = (len(self.raw) if self.raw is not None else None,
                           self.raw[:m.MAX_METADATA_BYTES + 1] if self.raw is not None else None)
        return self

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.result

    def blobopen(self, *args, **kwargs):
        raw = self.raw
        class Blob:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def __len__(self):
                return len(raw)
        return Blob()


def expect_refusal(fn, reason):
    try:
        fn()
    except ValueError as error:
        assert reason in str(error), str(error)
        return
    raise AssertionError("negative control accepted: " + reason)


def size_probes():
    record = sample_record()
    stored = {m.NAMESPACE: {record["key"]: record}}
    row = Row(json.dumps(stored))
    incoming = {"many": [0] * 23000}
    merged = dict(incoming, **stored)
    canonical_bytes = len(c.canonical_json(merged).encode("utf-8"))
    native_bytes = len(json.dumps(merged, ensure_ascii=False).encode("utf-8"))
    assert canonical_bytes < m.MAX_METADATA_BYTES < native_bytes
    expect_refusal(lambda: m.merge_run_metadata(row, 1, incoming), "metadata-cap")
    assert not row.snapshots
    unicode_merged = m.merge_run_metadata(row, 1, {"unicode": "漢" * 12000})
    exact = m.storage_json(unicode_merged)
    assert len(exact.encode("utf-8")) < m.MAX_METADATA_BYTES < len(c.canonical_json(unicode_merged).encode("utf-8"))
    assert m.decode_metadata(exact) == unicode_merged
    minimal = dict(stored, pad="")
    overhead = len(m.storage_json(minimal).encode("utf-8"))
    minimal["pad"] = "x" * (m.MAX_METADATA_BYTES - overhead)
    assert len(m.storage_json(minimal).encode("utf-8")) == m.MAX_METADATA_BYTES
    minimal["pad"] += "x"
    expect_refusal(lambda: m.storage_json(minimal), "metadata-cap")
    return {"canonical_repro_bytes": canonical_bytes, "native_repro_bytes": native_bytes,
            "unicode_saved_bytes": len(exact.encode("utf-8")), "boundary_bytes": m.MAX_METADATA_BYTES}


def legacy_probes():
    cases = ['not-json', '{"duplicate":1,"duplicate":2}', '17', 'null',
             '{"large":"' + "x" * m.MAX_METADATA_BYTES + '"}']
    for raw in cases:
        row = Row(raw)
        assert m.merge_run_metadata(row, 1, {"handoff": "completed"}) == {"handoff": "completed"}
        assert row.snapshots and row.snapshots[0][0] == raw.encode("utf-8")
    # Oversize input must never reach json.loads, including bytes/prefix inspection.
    with patch.object(q.json, "loads", side_effect=AssertionError("unbounded parse")):
        assert q.inspect_raw("x" * (m.MAX_METADATA_BYTES + 1))[1].startswith("oversize")
        assert q.inspect_raw(b"x" * (m.MAX_METADATA_BYTES + 1))[1].startswith("oversize")
    spaced = " \n" + json.dumps({"old": 1}) + " \n"
    assert q.inspect_raw(spaced) == ({"old": 1}, None)
    for collision in (None, {}):
        row = Row(json.dumps({m.NAMESPACE: collision}))
        assert m.merge_run_metadata(row, 1, {"new": True}) == {"new": True}
        assert row.snapshots[0][1][1] == 0


def policy_probes():
    value = sample_record()
    for namespace in (None, {}, {value["key"]: value}):
        assert m.retention_reason({m.NAMESPACE: namespace}) is None
    for event, kwargs in [("route", {"owner": "manager"}), ("accept", {"explicit": True}),
                          ("resolve_start", {}), ("verification", {})]:
        value = c.transition(value, event, "manager", 11, **kwargs)
    value.update(state="unknown_outcome", execution={"state": "reserved", "at": 12,
                 "decision_id": "host-request", "correlation": c.digest(c.operation_correlation(value))})
    assert m.retention_reason({m.NAMESPACE: {value["key"]: value}}).endswith("reservation-policy-required")
    verified = copy.deepcopy(value)
    verified.update(state="resolved", resolution_proof={"fixture": True})
    verified["execution"]["state"] = "verified"
    assert m.retention_reason({m.NAMESPACE: {verified["key"]: verified}}).endswith("reservation-policy-required")
    for collision in ([], False, 0, "legacy-name-collision", {"not-v1": {}}):
        assert m.retention_reason({m.NAMESPACE: collision}) == "gap-namespace-inspection-required"
    conflict = q.GapRetentionConflict("capability-gap-reservation-policy-required", action="purge-board")
    assert conflict.status_code == 409 and conflict.detail["code"] == "capability_gap_retention_conflict"


def edge_probes():
    for escaped in (r"\ud800", r"\udc00"):
        value = sample_record()
        value["evidence"] = "SURROGATE"
        raw = json.dumps({m.NAMESPACE: {value["key"]: value}}).replace("SURROGATE", escaped)
        assert q.inspect_raw(raw)[1] == "non-utf8-serializable-decoded-metadata"
        row = Row(raw)
        assert m.merge_run_metadata(row, 1, {"new": True}) == {"new": True}
        assert row.snapshots[0][0] == raw.encode("utf-8")
        m.merge_run_metadata(row, 1, {"new": True})
        assert len(row.snapshots) == 1
    assert q.inspect_raw(r'{"pair":"\ud83d\ude00"}')[1] is None
    class Dictionary(dict):
        pass
    class Array(list):
        pass
    for value in (Dictionary({m.NAMESPACE: {"forged": {}}}), {"nested": Dictionary()}, {"nested": Array()}):
        for action in (lambda: m.reject_initial_namespace(value), lambda: m.storage_json(value),
                       lambda: m.merge_run_metadata(Row("{}"), 1, value)):
            expect_refusal(action, "metadata-container" if type(value) is Dictionary else "unsupported")
    q.admit_snapshot(q.MAX_SNAPSHOT_BYTES, [])
    expect_refusal(lambda: q.admit_snapshot(q.MAX_SNAPSHOT_BYTES + 1, []), "resource-quota")
    q.admit_snapshot(1, [q.MAX_SNAPSHOT_BYTES] * 16, duplicate=True)
    expect_refusal(lambda: q.admit_snapshot(1, [q.MAX_SNAPSHOT_BYTES] * 16), "resource-quota")
    q.admit_snapshot(1, [1] * q.MAX_QUARANTINE_ROWS, duplicate=True)
    expect_refusal(lambda: q.admit_snapshot(1, [1] * q.MAX_QUARANTINE_ROWS), "resource-quota")
    from hermes_cli.kanban_gap_purge import assert_board_deletable
    expect_refusal(lambda: assert_board_deletable("never-opened.db"), "protection-unimplemented")


if __name__ == "__main__":
    metrics = size_probes()
    legacy_probes()
    policy_probes()
    edge_probes()
    print(json.dumps({"status": "PASS", "scope": "pure-review-regressions-row-doubles-only", **metrics,
                      "opens_database": False, "native_readback": False, "purge_or_lock_proof": False}))
