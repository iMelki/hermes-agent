"""Owner-link worker deaths are infrastructure, and the systemic breaker keys on a structured class (#2929).

At 07:25:55 and 07:32:43 IST on 2026-12-05 the crash sweep booked five cards whose managed workers
had died on the gateway owner link (5 s handshake / 20 s receipt). All five carried the same generic
text, so the text-fingerprint "systemic" breaker tripped them at limit 1 (``gave_up``, sticky) with
no alert. Pinned here:

  c  an owner-booked ``failure_class: infrastructure`` loss costs no strike (even at
     ``max_retries=1``), pauses every new spawn on the board and raises the alert;
     the pause is fail-closed and lifts only when the owner answers a health probe;
  d  identical generic crash text never trips the systemic breaker; a structured class does.
"""
from __future__ import annotations

import importlib
import json
import time
from pathlib import Path

import psutil
import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli import kanban_owner_link_pause as pause
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_seed import seed_admission, seed_session

NOW = int(time.time())
HOST = kb._claimer_id().split(":", 1)[0]
FINGERPRINT = "6a232414-2dbf-40ab-a534-d9b71db05658:116|4162240"


def _absent_pid(base: int = 3_800_000) -> int:
    pid = base
    while psutil.pid_exists(pid):
        pid += 1
    return pid


@pytest.fixture(autouse=True)
def _fresh_pause_state(monkeypatch):
    """Patch the pause module the dispatcher will import, with fresh per-board process state.

    Other kanban test files drop ``hermes_cli.*`` from ``sys.modules``; the dispatcher imports
    the pause module lazily, so rebind ours to whatever object it will actually see."""
    global pause
    pause = importlib.import_module("hermes_cli.kanban_owner_link_pause")
    monkeypatch.setattr(pause, "_memory", {})
    monkeypatch.setattr(pause, "_last_probe", {})


@pytest.fixture
def board(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_CRASH_GRACE_SECONDS", "0")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    conn = kbc.connect()
    with open_persistence(profile_scope(home=tmp_path), eager=True) as store:
        seed_session(store, "sess-1", "cli")
        yield _Board(conn, tmp_path / "state.db", store)
    conn.close()


def _infra(code="handshake_timeout"):
    return {"reason": "managed_worker_failed", "failure_class": "infrastructure", "failure_code": code}


class _Board:
    def __init__(self, conn, ledger, store):
        self.conn, self.ledger, self.store = conn, ledger, store
        self._pid_base = 3_800_000

    def running(self, tid, *, lost=None, max_retries=None, worker_pid=None) -> int:
        """A ``running`` card whose managed worker died; ``lost`` is the owner's worker_lost payload."""
        self._pid_base += 1000
        worker_pid = _absent_pid(self._pid_base) if worker_pid is None else worker_pid
        lock = f"{HOST}:{_absent_pid(self._pid_base + 500)}"
        started = NOW - 120
        run_id = int(self.conn.execute(
            "INSERT INTO task_runs (task_id, profile, status, claim_lock, claim_expires, worker_pid, started_at) "
            "VALUES (?, 'fan', 'running', ?, ?, ?, ?)", (tid, lock, NOW + 900, worker_pid, started)).lastrowid)
        self.conn.execute(
            "INSERT INTO tasks (id, title, assignee, status, created_at, claim_lock, claim_expires, worker_pid, "
            "worker_started_at, last_heartbeat_at, current_run_id, started_at, priority, max_retries) "
            "VALUES (?, ?, 'fan', 'running', ?, ?, ?, ?, ?, ?, ?, ?, 5, ?)",
            (tid, tid, NOW - 86400, lock, NOW + 900, worker_pid, FINGERPRINT, NOW - 30, run_id, started, max_retries))
        self.event(tid, run_id, "claimed", {"lock": lock, "expires": NOW + 900}, started)
        self.event(tid, run_id, "spawned", {"pid": worker_pid, "started_at": FINGERPRINT}, started)
        request_id = f'kanban:["default","{tid}",{run_id}]'
        self.event(tid, run_id, "owner_admitted", {"db": str(self.ledger), "session_id": "sess-1",
                                                   "pid": _absent_pid(3_950_000), "request_id": request_id}, started + 3)
        seed_admission(self.store, "sess-1", request_id, "terminal", "interrupted")
        if lost is not None:
            self.event(tid, run_id, "worker_lost", {"claim_lock": lock, "run_id": run_id, "pid": worker_pid,
                                                    "bound": False, **lost}, started + 24)
        self.conn.commit()
        return run_id

    def event(self, tid, run, kind, payload, ts):
        self.conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                          (tid, run, kind, json.dumps(payload), ts))

    def state(self, tid):
        return dict(self.conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())

    def events(self, tid, kind):
        return [json.loads(r["payload"] or "{}") for r in self.conn.execute(
            "SELECT payload FROM task_events WHERE task_id = ? AND kind = ? ORDER BY id", (tid, kind))]

    def run(self, run_id):
        return dict(self.conn.execute("SELECT * FROM task_runs WHERE id = ?", (run_id,)).fetchone())

    def tick(self, **kw):
        kw.setdefault("max_spawn", 0)
        return kbd.dispatch_once(self.conn, stale_timeout_seconds=0, **kw)

    def pause_file(self) -> Path:
        return Path(str(kb.kanban_db_path()) + pause.PAUSE_SUFFIX)


# --- c. infrastructure: no strike, pause, alert ------------------------------------------------------

def test_an_owner_link_loss_costs_no_strike_and_pauses_the_board(board, caplog):
    run_id = board.running("t_link", lost=_infra())
    res = board.tick(failure_limit=3)
    state = board.state("t_link")
    assert state["status"] == "ready" and state["consecutive_failures"] == 0
    assert board.events("t_link", "gave_up") == []
    assert res.infrastructure_requeued == ["t_link"] and res.auto_blocked == []
    meta = json.loads(board.run(run_id)["metadata"])
    assert meta["failure_class"] == "infrastructure" and meta["failure_code"] == "handshake_timeout"
    assert board.events("t_link", "dispatch_paused")[0]["failure_class"] == "infrastructure"
    assert "kanban dispatch PAUSED" in caplog.text and "t_link" in caplog.text
    assert json.loads(board.pause_file().read_text())["state"] == "paused"
    assert res.owner_link_paused == "owner_link:handshake_timeout"


def test_max_retries_one_does_not_block_an_owner_link_loss(board):
    """t_d55c519f's shape: ``max_retries=1`` tripped on its first owner-link death."""
    board.running("t_cos", lost=_infra("receipt_timeout"), max_retries=1)
    board.tick()
    state = board.state("t_cos")
    assert state["status"] == "ready" and state["consecutive_failures"] == 0
    assert board.events("t_cos", "gave_up") == []


def test_the_incident_batch_of_owner_link_losses_blocks_nothing(board):
    for i, code in enumerate(["handshake_timeout", "handshake_timeout", "handshake_timeout", "receipt_timeout"]):
        board.running(f"t_{i}", lost=_infra(code))
    res = board.tick(failure_limit=3)
    assert res.auto_blocked == []
    assert sorted(res.infrastructure_requeued) == ["t_0", "t_1", "t_2", "t_3"]
    for i in range(4):
        assert board.state(f"t_{i}")["status"] == "ready"
        assert board.events(f"t_{i}", "gave_up") == []
    assert json.loads(board.pause_file().read_text())["code"] == "mixed"


@pytest.mark.parametrize("lost", [
    {"reason": "managed_worker_failed", "failure_class": "infrastructure", "failure_code": "worker_receipt_timeout"},
    {"reason": "managed_worker_failed", "failure_class": "task", "failure_code": "handshake_timeout"},
    {"reason": "managed_worker_failed", "failure_code": "handshake_timeout"},
    {"reason": "worker_receipt_timeout"},
])
def test_only_the_structured_infrastructure_class_skips_the_strike(board, lost):
    board.running("t_other", lost=lost)
    res = board.tick(failure_limit=3)
    assert res.infrastructure_requeued == []
    assert board.state("t_other")["consecutive_failures"] == 1
    assert not board.pause_file().exists()


def test_the_pause_holds_every_new_spawn(board, all_assignees_spawnable):
    board.running("t_link", lost=_infra())
    board.tick()
    ready = kb.create_task(board.conn, title="ready card", assignee="fan")
    spawned = []
    res = board.tick(max_spawn=None, spawn_fn=lambda task, _ws: spawned.append(task.id) or 4242)
    assert spawned == []
    assert res.owner_link_paused == "owner_link:handshake_timeout"
    assert "paused=owner_link:handshake_timeout" in kbd.describe_suppression([res])
    assert board.state(ready)["status"] != "running"


def test_the_pause_lifts_only_after_a_healthy_probe(board, all_assignees_spawnable, monkeypatch):
    board.running("t_link", lost=_infra())
    board.tick()
    monkeypatch.setattr(pause, "_MIN_PAUSE_S", 0.0)
    monkeypatch.setattr(pause, "_PROBE_INTERVAL_S", 0.0)
    probes = []
    monkeypatch.setattr(pause, "owner_link_healthy", lambda: probes.append("sick") or False)
    spawned = []
    spawn = lambda task, _ws: spawned.append(task.id) or 4242
    assert board.tick(max_spawn=None, spawn_fn=spawn).owner_link_paused and spawned == []

    def raising():
        probes.append("raise")
        raise TimeoutError("owner stalled")
    monkeypatch.setattr(pause, "owner_link_healthy", raising)
    assert board.tick(max_spawn=None, spawn_fn=spawn).owner_link_paused and spawned == []

    monkeypatch.setattr(pause, "owner_link_healthy", lambda: probes.append("ok") or True)
    res = board.tick(max_spawn=None, spawn_fn=spawn)
    assert res.owner_link_paused is None and spawned == ["t_link"]
    assert probes == ["sick", "raise", "ok"]
    assert json.loads(board.pause_file().read_text())["state"] == "clear"


def test_the_probe_runs_at_most_once_per_interval(board, monkeypatch):
    board.running("t_link", lost=_infra())
    board.tick()
    monkeypatch.setattr(pause, "_MIN_PAUSE_S", 0.0)
    probes = []
    monkeypatch.setattr(pause, "owner_link_healthy", lambda: probes.append(1) or False)
    for _ in range(5):
        assert board.tick().owner_link_paused
    assert probes == [1]


@pytest.mark.parametrize("content", [b"{not json", b"[]", b'{"state": "maybe", "since": 1}',
                                     b'{"state": "paused"}', b'{"state": "paused", "since": true}'])
def test_an_unreadable_pause_record_holds_the_spawns(board, monkeypatch, content):
    board.pause_file().write_bytes(content)
    monkeypatch.setattr(pause, "owner_link_healthy", lambda: False)
    assert board.tick().owner_link_paused == "owner_link:unknown"


def test_a_pause_file_that_cannot_be_read_holds_the_spawns(board, monkeypatch):
    board.pause_file().write_text("{}")
    real = Path.read_bytes

    def denied(self):
        if self == board.pause_file():
            raise PermissionError("denied")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", denied)
    assert board.tick().owner_link_paused == "owner_link:unknown"


def test_a_pause_that_cannot_be_cleared_stays_in_force(board, monkeypatch):
    board.running("t_link", lost=_infra())
    board.tick()
    monkeypatch.setattr(pause, "_MIN_PAUSE_S", 0.0)
    monkeypatch.setattr(pause, "_PROBE_INTERVAL_S", 0.0)
    monkeypatch.setattr(pause, "owner_link_healthy", lambda: True)

    def no_replace(src, dst):
        raise PermissionError("read-only")
    monkeypatch.setattr(pause.os, "replace", no_replace)
    assert board.tick().owner_link_paused == "owner_link:handshake_timeout"


def test_recurring_pauses_back_off_and_are_capped(board, monkeypatch):
    t0 = 1_000_000.0
    first = pause.enter_pause(board.conn, code="handshake_timeout", task_ids=["a"], now=t0)
    assert first["streak"] == 1 and first["min_seconds"] == 60
    assert pause.check_pause(board.conn, probe=lambda: True, now=t0 + 61) is None
    second = pause.enter_pause(board.conn, code="handshake_timeout", task_ids=["a"], now=t0 + 100)
    assert second["streak"] == 2 and second["min_seconds"] == 120
    assert pause.check_pause(board.conn, probe=lambda: True, now=t0 + 150) == "owner_link:handshake_timeout"
    assert [pause.pause_seconds(n) for n in (1, 2, 3, 6, 50)] == [60, 120, 240, 1800, 1800]
    assert pause.check_pause(board.conn, probe=lambda: True, now=t0 + 221) is None
    later = pause.enter_pause(board.conn, code="receipt_timeout", task_ids=["b"], now=t0 + 221 + 3601)
    assert later["streak"] == 1


def test_a_dry_run_never_clears_the_pause(board):
    pause.enter_pause(board.conn, code="handshake_timeout", task_ids=["a"], now=1.0)
    assert pause.check_pause(board.conn, probe=lambda: True, now=1000.0, dry_run=True) is None
    assert json.loads(board.pause_file().read_text())["state"] == "paused"


def test_the_health_probe_is_bounded_by_the_handshake_budget(monkeypatch, tmp_path):
    from types import SimpleNamespace
    seen = []
    monkeypatch.setattr("agent.runtime_session_store.resolve_owner_link_timeouts", lambda: (3.0, 20.0))
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr("hermes_cli.gateway_runtime.discover_gateway_endpoint",
                        lambda home, timeout: seen.append(timeout) or SimpleNamespace(
                            state="ready", endpoint=SimpleNamespace(control_home=None)))
    monkeypatch.setattr("hermes_cli.gateway_runtime_discovery.query_identify",
                        lambda home, timeout: seen.append(timeout) or {"pid": 51520})
    assert pause.owner_link_healthy() is True
    assert seen[0] == 3.0 and 0 < seen[1] <= 3.0
    monkeypatch.setattr("hermes_cli.gateway_runtime.discover_gateway_endpoint",
                        lambda home, timeout: SimpleNamespace(state="stopped", endpoint=None))
    assert pause.owner_link_healthy() is False


def test_record_worker_loss_writes_the_structured_class(board):
    from types import SimpleNamespace
    from gateway.session_kanban import record_worker_loss
    run_id = board.running("t_rec")
    lock = board.state("t_rec")["claim_lock"]
    policy = SimpleNamespace(kanban_json=json.dumps({"db": str(kb.kanban_db_path()), "task_id": "t_rec",
                                                     "run_id": run_id, "claim_lock": lock}))
    record_worker_loss(policy, "managed_worker_failed", pid=7, infrastructure="receipt_timeout")
    record_worker_loss(policy, "managed_worker_failed", pid=7, infrastructure="worker_receipt_timeout")
    record_worker_loss(policy, "managed_worker_failed", pid=7)
    lost = board.events("t_rec", "worker_lost")
    assert lost[0]["failure_class"] == "infrastructure" and lost[0]["failure_code"] == "receipt_timeout"
    assert "failure_class" not in lost[1] and "failure_class" not in lost[2]


# --- d. the systemic breaker keys on a structured class ------------------------------------------------

def test_identical_generic_crash_text_never_trips_the_systemic_breaker(board):
    for i in range(4):
        board.running(f"t_g{i}", lost={"reason": "managed_worker_failed"})
    res = board.tick(failure_limit=3)
    assert res.auto_blocked == []
    for i in range(4):
        state = board.state(f"t_g{i}")
        assert state["status"] == "ready" and state["consecutive_failures"] == 1


def test_three_crashes_of_one_structured_class_trip_the_systemic_breaker(board):
    for i in range(3):
        board.running(f"t_s{i}", lost={"reason": "invalid_worker_result"})
    res = board.tick(failure_limit=3)
    assert sorted(res.auto_blocked) == ["t_s0", "t_s1", "t_s2"]
    gave_up = board.events("t_s0", "gave_up")[0]
    assert gave_up["sticky"] is True and gave_up["error_class"] == "worker_lost:invalid_worker_result"


def test_mixed_structured_classes_do_not_trip(board):
    board.running("t_m0", lost={"reason": "invalid_worker_result"})
    board.running("t_m1", lost={"reason": "invalid_worker_result"})
    board.running("t_m2", lost={"reason": "invalid_worker_frame"})
    assert board.tick(failure_limit=3).auto_blocked == []


def test_the_crash_class_reads_only_structured_evidence():
    dead = kbd._DeadWorker("nonzero_exit", 1, "pid 1 exited with code 1", "crashed", {})
    assert kbd._crash_error_class(dead) is None
    dead.event_payload["worker_lost"] = {"reason": "managed_worker_failed"}
    assert kbd._crash_error_class(dead) is None
    dead.event_payload["worker_lost"] = {"reason": "invalid_worker_result"}
    assert kbd._crash_error_class(dead) == "worker_lost:invalid_worker_result"
    assert kbd._crash_error_class(kbd._DeadWorker("signaled", 9, "pid 1 killed by signal 9", "crashed", {})) == "signal:9"


# --- owner silent (#2929 run 511): the worker client's exit code is the class -----------------------------

def test_the_owner_silent_exit_code_is_its_own_kind():
    assert kb.KANBAN_OWNER_LINK_EXIT_CODE == 69
    assert kbd._exit_code_kind(69) == ("owner_link", 69)
    assert kbd._exit_code_kind(1) == ("nonzero_exit", 1)


def test_an_owner_silent_exit_books_infrastructure_not_a_crash():
    dead = kbd._classify_dead_worker_exit(4242, "host:1", 69)
    assert dead.infrastructure == "owner_silent" and dead.kind == "owner_link"
    assert dead.event_payload["failure_class"] == "infrastructure"
    assert dead.event_payload["failure_code"] == "owner_silent"
    assert not dead.rate_limited and not dead.terminal_provider


def test_an_owner_silent_worker_costs_no_strike_pauses_and_alerts(board, caplog):
    run_id = board.running("t_silent", max_retries=1)
    pid = board.state("t_silent")["worker_pid"]
    kbd._recent_worker_exits[pid] = (69 << 8, time.time())
    try:
        res = board.tick(failure_limit=1)
    finally:
        kbd._recent_worker_exits.pop(pid, None)
    state = board.state("t_silent")
    assert state["status"] == "ready" and state["consecutive_failures"] == 0
    assert board.events("t_silent", "gave_up") == [] and res.auto_blocked == []
    assert res.infrastructure_requeued == ["t_silent"]
    meta = json.loads(board.run(run_id)["metadata"])
    assert meta["failure_class"] == "infrastructure" and meta["failure_code"] == "owner_silent"
    assert res.owner_link_paused == "owner_link:owner_silent"
    assert "kanban dispatch PAUSED" in caplog.text and "owner_silent" in caplog.text


def test_three_owner_silent_cards_never_trip_the_systemic_breaker(board):
    pids = []
    for tid in ("t_s1", "t_s2", "t_s3"):
        board.running(tid, max_retries=1)
        pid = board.state(tid)["worker_pid"]
        pids.append(pid)
        kbd._recent_worker_exits[pid] = (69 << 8, time.time())
    try:
        res = board.tick(failure_limit=3)
    finally:
        for pid in pids:
            kbd._recent_worker_exits.pop(pid, None)
    assert sorted(res.infrastructure_requeued) == ["t_s1", "t_s2", "t_s3"] and res.auto_blocked == []
    assert all(board.state(t)["consecutive_failures"] == 0 for t in ("t_s1", "t_s2", "t_s3"))


@pytest.mark.asyncio
async def test_the_worker_client_marks_an_owner_silent_failure_structurally(monkeypatch, tmp_path):
    from contextlib import asynccontextmanager

    from hermes_cli import gateway_client, kanban_worker_client

    @asynccontextmanager
    async def never_answers():
        raise gateway_client.GatewayClientError("Gateway connection failed; no local fallback")
        yield  # pragma: no cover

    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(gateway_client, "connect_gateway", never_answers)
    monkeypatch.setattr(kanban_worker_client.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(kanban_worker_client, "OWNER_WAIT_S", 0.0)
    import hermes_cli.gateway_owner_restart as restart
    monkeypatch.setattr(restart, "restartable", lambda exc: True)
    monkeypatch.delenv("HERMES_TUI_GATEWAY_URL", raising=False)
    with pytest.raises(gateway_client.GatewayClientError) as raised:
        await kanban_worker_client.run({"task_id": "t1"}, str(tmp_path / "kanban.db"))
    assert getattr(raised.value, "owner_link_code", None) == kanban_worker_client.OWNER_SILENT
    assert str(raised.value).startswith("Kanban owner silent for")


def _submit_env(monkeypatch, tmp_path):
    for key, value in {"HERMES_KANBAN_BOARD": "default", "HERMES_KANBAN_TASK": "t1", "HERMES_KANBAN_RUN_ID": "1",
                       "HERMES_KANBAN_CLAIM_LOCK": "h:1", "HERMES_KANBAN_DB": str(tmp_path / "k.db")}.items():
        monkeypatch.setenv(key, value)


def test_the_worker_client_exits_69_for_owner_silent_and_1_otherwise(monkeypatch, tmp_path):
    from hermes_cli import gateway_client, kanban_worker_client

    async def silent(params, board_db):
        err = gateway_client.GatewayClientError("Kanban owner silent for 181s: Gateway connection failed; no local fallback")
        err.owner_link_code = kanban_worker_client.OWNER_SILENT
        raise err

    async def refused(params, board_db):
        raise gateway_client.GatewayClientError("Kanban owner silent for 181s: same text, no structured mark")
    _submit_env(monkeypatch, tmp_path)
    monkeypatch.setattr(kanban_worker_client, "run", silent)
    assert kanban_worker_client._submit() == 69
    _submit_env(monkeypatch, tmp_path)
    monkeypatch.setattr(kanban_worker_client, "run", refused)
    assert kanban_worker_client._submit() == 1  # the text alone never classifies
