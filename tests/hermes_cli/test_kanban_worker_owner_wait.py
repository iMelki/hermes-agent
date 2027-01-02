"""A Kanban worker spawned while `hermes update` drains the owner waits for it instead of failing.

The dispatcher keeps spawning workers during an update window; the owner answers ``draining``
until the update releases the install. Exiting 1 there books a crash against the card, and two
of those trip the breaker and park a card that never ran (the in-flight handoff cell). The wait
must never submit the claim twice, and a non-transient refusal still fails at once.
"""

import asyncio
from contextlib import asynccontextmanager

import pytest

from hermes_cli import gateway_client, kanban_worker_client


def _owner(states, submitted):
    @asynccontextmanager
    async def connect():
        state = states.pop(0) if states else None
        if state:
            # The exact refusal connect_gateway raises for a draining/starting owner.
            unavailable = getattr(gateway_client, "GatewayUnavailableError", None)
            if unavailable is None:  # pre-fix tree: the same message as a plain client error
                raise gateway_client.GatewayClientError(f"Gateway {state}: update_paused")
            raise unavailable(f"Gateway {state}: update_paused", state)

        class _Client:
            events = asyncio.Queue()

            async def rpc(self, method, **params):
                submitted.append(method)
                return {"session_id": "s1", "receipt": {"status": "terminal", "admission_id": "a1"}}

        yield _Client()

    return connect


@pytest.mark.asyncio
async def test_worker_waits_out_a_draining_owner_and_submits_once(monkeypatch, tmp_path):
    submitted = []
    monkeypatch.setattr(gateway_client, "connect_gateway", _owner(["draining", "starting"], submitted))
    monkeypatch.setattr(kanban_worker_client.asyncio, "sleep", _no_sleep)
    from gateway import session_kanban
    monkeypatch.setattr(session_kanban, "worker_result", lambda *_: {"exit_code": 0, "last_output": "card closed"})
    monkeypatch.delenv("HERMES_TUI_GATEWAY_URL", raising=False)

    assert await kanban_worker_client.run({"task_id": "t1"}, str(tmp_path / "kanban.db")) == 0
    assert submitted == ["kanban.run"]


@pytest.mark.asyncio
async def test_worker_fails_at_once_when_the_owner_is_not_transiently_down(monkeypatch, tmp_path):
    submitted = []
    monkeypatch.setattr(gateway_client, "connect_gateway", _owner(["inaccessible"], submitted))
    monkeypatch.setattr(kanban_worker_client.asyncio, "sleep", _no_sleep)
    monkeypatch.delenv("HERMES_TUI_GATEWAY_URL", raising=False)

    with pytest.raises(gateway_client.GatewayClientError):
        await kanban_worker_client.run({"task_id": "t1"}, str(tmp_path / "kanban.db"))
    assert submitted == []


async def _no_sleep(_seconds):
    return None


# How long a silent owner is waited out. A live owner on a loaded host (RAM over 90%) stopped
# answering for 182 s mid-card and the fixed 180 s wait failed an 8-minute card with "Kanban owner
# silent for 182s". The wait comes from ``kanban.owner_wait_seconds`` 
# and an attempt's own ``max_runtime_seconds`` raises it.

LIVE_REFUSAL = "Gateway connection failed; no local fallback"


@pytest.fixture
def board_home(tmp_path, monkeypatch):
    from pathlib import Path

    from hermes_cli import kanban_db as kb
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("HERMES_TUI_GATEWAY_URL", raising=False)
    kb.init_db()
    return home


def _set_owner_wait(home, value):
    (home / "config.yaml").write_text(f"kanban:\n  owner_wait_seconds: {value}\n", encoding="utf-8")


def _claimed_attempt(max_runtime_seconds=None):
    """A real claimed attempt on the board: the worker's params and the board path."""
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    with kbc.connect() as conn:
        task_id = kb.create_task(conn, title="long card", assignee="ops",
                                 max_runtime_seconds=max_runtime_seconds)
        task = kb.claim_task(conn, task_id)
    return {"task_id": task_id, "run_id": task.current_run_id}, str(kb.kanban_db_path())


def _wait(params=None, board_db="missing.db"):
    return kanban_worker_client.owner_wait_seconds(params or {"task_id": "t1"}, board_db)


def test_the_default_wait_is_180_seconds(board_home):
    assert _wait() == 180.0
    assert _wait(*_claimed_attempt()) == 180.0


def test_the_profile_config_sets_the_wait(board_home):
    _set_owner_wait(board_home, 600)
    assert _wait() == 600.0


def test_there_is_no_env_override(board_home, monkeypatch):
    _set_owner_wait(board_home, 600)
    monkeypatch.setenv("HERMES_KANBAN_OWNER_WAIT_S", "900")
    assert _wait() == 600.0


@pytest.mark.parametrize("config, expected", [
    ('"soon"', 180.0),        # non-numeric -> default
    ("true", 180.0),          # YAML bool is not a duration
    ("1" + "0" * 400, 180.0),  # an int too large for a float is invalid, not a crash
    (".inf", 180.0),          # not finite
    ("5", 30.0),              # floored
    ("99999", 3600.0),        # capped
])
def test_an_invalid_wait_falls_back_with_a_warning(board_home, caplog, config, expected):
    _set_owner_wait(board_home, config)
    assert _wait() == expected
    assert "Kanban owner wait:" in caplog.text


@pytest.mark.parametrize("kind", ["oserror", "backend_unavailable"])
def test_an_unreadable_config_falls_back_to_the_default(board_home, monkeypatch, caplog, kind):
    from hermes_cli import config as hermes_config
    from hermes_cli.config_backend import ConfigBackendUnavailable

    def _fail():
        # ConfigBackendUnavailable is a SystemExit: it must not end the worker either.
        raise OSError("boom") if kind == "oserror" else ConfigBackendUnavailable("nope")
    monkeypatch.setattr(hermes_config, "load_config_readonly", _fail)
    assert _wait() == 180.0
    assert "config unreadable" in caplog.text


@pytest.mark.parametrize("max_runtime, expected", [(900, 900.0), (7200, 3600.0), (60, 180.0)])
def test_the_attempts_max_runtime_raises_the_wait(board_home, max_runtime, expected):
    assert _wait(*_claimed_attempt(max_runtime)) == expected


class _StallingOwner:
    """Admits the claim, then stops answering (every dial refused, as on the loaded host) until
    ``recovers_at`` on the worker's clock, when it serves the settled receipt."""

    def __init__(self, clock, recovers_at=None):
        self.clock, self.recovers_at, self.submits = clock, recovers_at, 0

    def _silent(self):
        return self.recovers_at is None or self.clock.now < self.recovers_at

    def connect(self):
        owner = self

        @asynccontextmanager
        async def _connect():
            if owner.submits and owner._silent():
                raise gateway_client.GatewayClientError(LIVE_REFUSAL)

            class _Client:
                events = asyncio.Queue()

                async def rpc(self, method, **params):
                    if method == "kanban.run":
                        owner.submits += 1
                        return {"session_id": "s1", "receipt": {"status": "pending", "admission_id": "a1"}}
                    if owner._silent():
                        raise gateway_client.GatewayClientError("Gateway disconnected; turn outcome is unknown")
                    return {"status": "terminal"}

            yield _Client()

        return _connect


class _Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now


async def _run_against(owner_recovers_at, params, board_db, monkeypatch):
    clock = _Clock()

    async def _sleep(seconds):
        clock.now += seconds
    monkeypatch.setattr(kanban_worker_client, "time", clock)
    monkeypatch.setattr(kanban_worker_client.asyncio, "sleep", _sleep)
    from gateway import session_kanban
    monkeypatch.setattr(session_kanban, "worker_result", lambda *_: {"exit_code": 0, "last_output": "done"})
    owner = _StallingOwner(clock, owner_recovers_at)
    monkeypatch.setattr(gateway_client, "connect_gateway", owner.connect())
    try:
        return await kanban_worker_client.run(params, board_db), clock, owner
    finally:
        assert owner.submits == 1  # the wait never resubmits the claim


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["config", "max_runtime"])
async def test_an_owner_that_answers_just_before_the_wait_keeps_the_worker(board_home, monkeypatch, source):
    # 570 s of silence: past the old fixed 180 s, inside a 600 s wait. Redials back off at most
    # 16 s, so one lands between 570 s and 600 s.
    if source == "config":
        _set_owner_wait(board_home, 600)
    params, board_db = _claimed_attempt(600 if source == "max_runtime" else None)
    rc, clock, _owner = await _run_against(570.0, params, board_db, monkeypatch)
    assert rc == 0 and 570.0 <= clock.now < 600.0


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["config", "max_runtime"])
async def test_an_owner_silent_past_the_wait_fails_with_the_same_message(board_home, monkeypatch, source):
    import re
    if source == "config":
        _set_owner_wait(board_home, 600)
    params, board_db = _claimed_attempt(600 if source == "max_runtime" else None)
    with pytest.raises(gateway_client.GatewayClientError, match=rf"^Kanban owner silent for \d+s: {LIVE_REFUSAL}$") as exc:
        await _run_against(None, params, board_db, monkeypatch)
    silent = int(re.search(r"silent for (\d+)s", str(exc.value)).group(1))
    assert 600 <= silent < 620
