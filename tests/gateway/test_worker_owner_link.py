"""Managed worker <-> gateway owner link (#2929): budgets, idempotent resend, structured failure, clean exit.

Five kanban workers died at 07:23-07:29 IST on 2026-12-05 because the owner did not finish a
hard-coded 5 s WebSocket handshake or answer an RPC within 20 s; the failure surfaced as a generic
``managed_worker_failed`` and the failure path aborted in ``Fatal Python error: _enter_buffered_busy``.
"""
from __future__ import annotations

import logging
import math
import queue
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import managed_worker as worker
from agent import runtime_session_store as rss
from agent.runtime_session_store import (
    DEFAULT_HANDSHAKE_TIMEOUT_S, DEFAULT_RPC_TIMEOUT_S, IDEMPOTENT_RPC_METHODS, MAX_IDEMPOTENT_RETRIES,
    OwnerLinkError, WorkerPersistenceError, WorkerRPC, owner_link_failure, resolve_owner_link_timeouts,
)

REPO = Path(__file__).resolve().parents[2]


# --- a. configurable budgets ---------------------------------------------------------------------

def test_defaults_are_todays_hard_coded_budgets():
    assert (DEFAULT_HANDSHAKE_TIMEOUT_S, DEFAULT_RPC_TIMEOUT_S) == (5.0, 20.0)
    assert resolve_owner_link_timeouts({}) == (5.0, 20.0)
    assert resolve_owner_link_timeouts({'managed_worker': None}) == (5.0, 20.0)
    assert resolve_owner_link_timeouts({'managed_worker': 'x'}) == (5.0, 20.0)


@pytest.mark.parametrize('raw', [True, False, None, 0, 0.0, -1, -0.5, 0.5, math.inf, -math.inf, math.nan,
                                 '10', '', [], {}, 10 ** 30, 1e9, 601, b'10'])
def test_an_invalid_budget_falls_back_to_the_default_never_zero_or_unbounded(raw):
    handshake, rpc = resolve_owner_link_timeouts({'managed_worker': {
        'owner_handshake_timeout_seconds': raw, 'owner_rpc_timeout_seconds': raw}})
    assert (handshake, rpc) == (5.0, 20.0)


@pytest.mark.parametrize('handshake, rpc', [(7, 45), (2.5, 30.0), (1, 1), (120, 600)])
def test_a_valid_budget_is_used(handshake, rpc):
    assert resolve_owner_link_timeouts({'managed_worker': {
        'owner_handshake_timeout_seconds': handshake, 'owner_rpc_timeout_seconds': rpc}}) == (float(handshake), float(rpc))


def test_a_config_read_failure_gives_the_defaults(monkeypatch):
    import hermes_cli.config

    def boom():
        raise OSError('config unreadable')
    monkeypatch.setattr(hermes_cli.config, 'load_config', boom)
    assert resolve_owner_link_timeouts() == (5.0, 20.0)


def test_the_config_is_read_when_none_is_given(monkeypatch):
    import hermes_cli.config
    monkeypatch.setattr(hermes_cli.config, 'load_config', lambda: {'managed_worker': {
        'owner_handshake_timeout_seconds': 9, 'owner_rpc_timeout_seconds': 40}})
    assert resolve_owner_link_timeouts() == (9.0, 40.0)


# --- a fake owner -----------------------------------------------------------------------------------

class FakeWS:
    def __init__(self, owner):
        self.owner, self.inbox, self.closed = owner, queue.Queue(), False

    def send(self, message):
        self.owner.sent.append(message)
        reply = self.owner.replies.pop(0) if self.owner.replies else None
        if isinstance(reply, BaseException):
            self.inbox.put(reply)
        elif reply is not None:
            import json
            request = json.loads(message)
            self.inbox.put(json.dumps({'id': request['id'], **reply}))

    def recv(self):
        item = self.inbox.get()
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self):
        self.closed = True
        self.inbox.put(OSError('closed'))


class FakeOwner:
    """Patches the imports ``WorkerRPC._connection`` makes; ``connects`` is a script of outcomes."""

    def __init__(self, monkeypatch, *, connects=(), replies=(), ready=True):
        self.sent, self.replies, self.connects = [], list(replies), list(connects)
        self.calls = []
        owner = self
        endpoint = SimpleNamespace(control_home=None)
        monkeypatch.setattr('hermes_cli.gateway_runtime.discover_gateway_endpoint',
                            lambda home, timeout: (owner.calls.append(('discover', timeout)),
                                                   SimpleNamespace(state='ready' if ready else 'stopped',
                                                                   endpoint=endpoint if ready else None))[1])
        monkeypatch.setattr('hermes_cli.gateway_runtime_discovery.query_identify',
                            lambda home, timeout: (owner.calls.append(('identify', timeout)), {'pid': -1})[1])
        monkeypatch.setattr('hermes_cli.gateway_client._session_ticket', lambda *a, **k: 'ticket')
        monkeypatch.setattr('hermes_cli.gateway_client.gateway_ws_target', lambda endpoint, ticket: ('ws://owner', ['p']))

        def connect(url, **kwargs):
            owner.calls.append(('connect', kwargs['open_timeout']))
            outcome = owner.connects.pop(0) if owner.connects else None
            if isinstance(outcome, BaseException):
                raise outcome
            return FakeWS(owner)
        monkeypatch.setattr('websockets.sync.client.connect', connect)


@pytest.fixture
def no_sleep(monkeypatch):
    delays = []
    monkeypatch.setattr(rss.time, 'sleep', delays.append)
    return delays


def test_the_rpc_uses_and_logs_its_effective_budgets(monkeypatch, tmp_path, caplog, no_sleep):
    owner = FakeOwner(monkeypatch, replies=[{'result': {'ok': 1}}])
    with caplog.at_level(logging.INFO, logger='agent.runtime_session_store'):
        rpc = WorkerRPC(tmp_path, timeouts=(7.0, 33.0))
    assert 'handshake_timeout=7.0s rpc_timeout=33.0s' in caplog.text
    received = []
    original = rss._OwnerLink.receive
    monkeypatch.setattr(rss._OwnerLink, 'receive', lambda self, timeout: (received.append(timeout), original(self, timeout))[1])
    assert rpc('worker.persist', pid=-1) == {'ok': 1}
    assert ('discover', 7.0) in owner.calls and ('identify', 7.0) in owner.calls and ('connect', 7.0) in owner.calls
    assert received == [33.0]


def test_the_rpc_reads_its_budgets_from_config_by_default(monkeypatch, tmp_path):
    import hermes_cli.config
    monkeypatch.setattr(hermes_cli.config, 'load_config', lambda: {'managed_worker': {
        'owner_handshake_timeout_seconds': 0, 'owner_rpc_timeout_seconds': 'later'}})
    rpc = WorkerRPC(tmp_path)
    assert (rpc.handshake_timeout, rpc.rpc_timeout) == (5.0, 20.0)


# --- b. idempotent resend only ---------------------------------------------------------------------

def test_the_idempotent_allowlist_is_explicit():
    assert IDEMPOTENT_RPC_METHODS == frozenset({'worker.register', 'worker.adopt'})
    assert MAX_IDEMPOTENT_RETRIES == 2


def test_adopt_is_resent_after_handshake_timeouts_with_bounded_backoff(monkeypatch, tmp_path, no_sleep):
    owner = FakeOwner(monkeypatch, connects=[TimeoutError('handshake'), TimeoutError('handshake')],
                      replies=[{'result': {'owner_epoch': 3}}])
    rpc = WorkerRPC(tmp_path, timeouts=(5.0, 20.0))
    assert rpc('worker.adopt', pid=-1) == {'owner_epoch': 3}
    assert [c for c in owner.calls if c[0] == 'connect'] == [('connect', 5.0)] * 3
    assert len(no_sleep) == 2 and all(0 < d <= 2.0 for d in no_sleep)


def test_adopt_gives_up_after_two_resends(monkeypatch, tmp_path, no_sleep):
    owner = FakeOwner(monkeypatch, connects=[TimeoutError('handshake')] * 5)
    rpc = WorkerRPC(tmp_path, timeouts=(5.0, 20.0))
    with pytest.raises(OwnerLinkError) as caught:
        rpc('worker.adopt', pid=-1)
    assert caught.value.code == 'handshake_timeout'
    assert len([c for c in owner.calls if c[0] == 'connect']) == 1 + MAX_IDEMPOTENT_RETRIES
    assert len(no_sleep) == MAX_IDEMPOTENT_RETRIES


def test_adopt_is_resent_after_a_receipt_timeout(monkeypatch, tmp_path, no_sleep):
    owner = FakeOwner(monkeypatch, replies=[None, {'result': {'owner_epoch': 3}}])
    rpc = WorkerRPC(tmp_path, timeouts=(5.0, 1.0))
    monkeypatch.setattr(rss._OwnerLink, 'receive', _fast_receive(rss._OwnerLink.receive))
    assert rpc('worker.adopt', pid=-1) == {'owner_epoch': 3}
    assert len(owner.sent) == 2


def _fast_receive(original):
    def receive(self, timeout):
        return original(self, 0.05)
    return receive


@pytest.mark.parametrize('method', ['worker.persist', 'session.resume', 'prompt.submit'])
def test_a_non_idempotent_call_is_never_resent(monkeypatch, tmp_path, no_sleep, method):
    owner = FakeOwner(monkeypatch, replies=[None, {'result': 'second'}])
    rpc = WorkerRPC(tmp_path, timeouts=(5.0, 1.0))
    monkeypatch.setattr(rss._OwnerLink, 'receive', _fast_receive(rss._OwnerLink.receive))
    with pytest.raises(OwnerLinkError) as caught:
        rpc(method, pid=-1)
    assert caught.value.code == 'receipt_timeout'
    assert len(owner.sent) == 1 and no_sleep == []


def test_a_non_idempotent_call_is_not_resent_after_a_handshake_timeout(monkeypatch, tmp_path, no_sleep):
    owner = FakeOwner(monkeypatch, connects=[TimeoutError('handshake'), None], replies=[{'result': 1}])
    rpc = WorkerRPC(tmp_path, timeouts=(5.0, 20.0))
    with pytest.raises(OwnerLinkError):
        rpc('worker.persist', pid=-1)
    assert len([c for c in owner.calls if c[0] == 'connect']) == 1 and no_sleep == []


def test_an_owner_refusal_is_never_resent(monkeypatch, tmp_path, no_sleep):
    owner = FakeOwner(monkeypatch, replies=[{'error': {'message': 'permission_denied'}}, {'result': 1}])
    rpc = WorkerRPC(tmp_path, timeouts=(5.0, 20.0))
    with pytest.raises(WorkerPersistenceError) as caught:
        rpc('worker.adopt', pid=-1)
    assert not isinstance(caught.value, OwnerLinkError)
    assert len(owner.sent) == 1 and no_sleep == []


def test_the_backoff_is_bounded():
    for attempt in range(1, 12):
        delay = rss._retry_delay(attempt)
        assert 0.375 <= delay <= 2.0


# --- c. structured owner-link failures --------------------------------------------------------------

def test_a_receipt_timeout_is_a_structured_owner_link_failure(monkeypatch, tmp_path, no_sleep):
    FakeOwner(monkeypatch, replies=[None])
    rpc = WorkerRPC(tmp_path, timeouts=(5.0, 1.0))
    monkeypatch.setattr(rss._OwnerLink, 'receive', _fast_receive(rss._OwnerLink.receive))
    with pytest.raises(OwnerLinkError) as caught:
        rpc('worker.persist', pid=-1)
    assert isinstance(caught.value, WorkerPersistenceError)
    assert caught.value.code == 'receipt_timeout' and caught.value.failure_class == 'infrastructure'


@pytest.mark.parametrize('connect_error, code', [(TimeoutError('t'), 'handshake_timeout'),
                                                 (ConnectionRefusedError('r'), 'owner_unavailable')])
def test_a_failed_dial_is_a_structured_owner_link_failure(monkeypatch, tmp_path, no_sleep, connect_error, code):
    FakeOwner(monkeypatch, connects=[connect_error])
    with pytest.raises(OwnerLinkError) as caught:
        WorkerRPC(tmp_path, timeouts=(5.0, 20.0))('worker.persist', pid=-1)
    assert caught.value.code == code


def test_an_owner_that_is_not_ready_is_a_structured_owner_link_failure(monkeypatch, tmp_path, no_sleep):
    FakeOwner(monkeypatch, ready=False)
    with pytest.raises(OwnerLinkError) as caught:
        WorkerRPC(tmp_path, timeouts=(5.0, 20.0))('worker.persist', pid=-1)
    assert caught.value.code == 'owner_unavailable'


def test_a_link_closed_under_a_call_is_a_structured_owner_link_failure(monkeypatch, tmp_path, no_sleep):
    from websockets.exceptions import ConnectionClosed
    FakeOwner(monkeypatch, replies=[ConnectionClosed(None, None)])
    # The transport error callers already catch is re-raised unchanged; its class rides on it.
    with pytest.raises(ConnectionClosed) as caught:
        WorkerRPC(tmp_path, timeouts=(5.0, 20.0))('worker.persist', pid=-1)
    assert owner_link_failure(caught.value).code == 'link_closed'


def test_a_socket_error_under_a_call_is_a_link_closure(monkeypatch, tmp_path, no_sleep):
    FakeOwner(monkeypatch, replies=[ConnectionResetError('reset')])
    with pytest.raises(ConnectionResetError) as caught:
        WorkerRPC(tmp_path, timeouts=(5.0, 20.0))('worker.persist', pid=-1)
    assert owner_link_failure(caught.value).code == 'link_closed'
    # socket.timeout is TimeoutError on 3.10+; a receipt that times out at the socket is a link closure.
    FakeOwner(monkeypatch, replies=[TimeoutError('timed out')])
    with pytest.raises(TimeoutError) as timed:
        WorkerRPC(tmp_path, timeouts=(5.0, 20.0))('worker.persist', pid=-1)
    assert owner_link_failure(timed.value).code == 'link_closed'


def test_a_non_socket_oserror_propagates_and_is_not_resent(monkeypatch, tmp_path, no_sleep):
    """PermissionError is an OSError. It must not be stamped link_closed, or an idempotent
    RPC would resend it as infrastructure."""
    owner = FakeOwner(monkeypatch, replies=[PermissionError('denied'), {'result': {'ok': 1}}])
    with pytest.raises(PermissionError):
        WorkerRPC(tmp_path, timeouts=(5.0, 20.0))('worker.adopt', pid=-1)
    assert len(owner.sent) == 1 and no_sleep == []


def test_owner_link_codes_are_closed():
    with pytest.raises(ValueError):
        OwnerLinkError('worker_receipt_timeout')


def test_the_error_frame_carries_the_class_and_code_not_the_text():
    try:
        try:
            raise OwnerLinkError('receipt_timeout')
        except OwnerLinkError as exc:
            raise RuntimeError('turn failed') from exc
    except RuntimeError as wrapped:
        frame = worker.failure_frame(wrapped)
    assert frame == {'reason': 'managed_worker_failed', 'failure_class': 'infrastructure', 'code': 'receipt_timeout'}
    # Text that merely looks like an owner-link failure is not classed: only the type counts.
    assert worker.failure_frame(WorkerPersistenceError('worker_receipt_timeout')) == {'reason': 'managed_worker_failed'}
    assert worker.failure_frame(TimeoutError('timed out while waiting for handshake response')) == {
        'reason': 'managed_worker_failed'}
    assert owner_link_failure(None) is None


def test_the_store_keeps_the_class_through_its_sticky_failure():
    store = rss.RuntimeSessionStore.__new__(rss.RuntimeSessionStore)
    store._set_failure(OwnerLinkError('receipt_timeout'))
    error = store._failure_error()
    assert isinstance(error, OwnerLinkError) and error.code == 'receipt_timeout'
    store._set_failure(WorkerPersistenceError('outbox_full'))
    error = store._failure_error()
    assert type(error) is WorkerPersistenceError and str(error) == 'outbox_full'


def test_the_store_raises_the_classed_failure_on_its_next_write(tmp_path):
    calls = []

    def rpc(method, **params):
        calls.append(method)
        raise OwnerLinkError('receipt_timeout')
    scope = {'profile_id': str(tmp_path), 'session_id': 's', 'execution_id': 'e', 'generation': 1,
             'pid': 1, 'birth': 'b', 'secret': 'x', 'epoch': 1}
    store = rss.RuntimeSessionStore(rpc, scope, tmp_path / 'outbox')
    with pytest.raises(OwnerLinkError):
        store.queue_token_counts('s', input_tokens=1)
    with pytest.raises(OwnerLinkError) as caught:
        store.flush_token_counts()
    assert caught.value.code == 'receipt_timeout'
    with pytest.raises(OwnerLinkError):  # close flushes, so it re-raises the same classed failure
        store.close()


def test_the_owner_accepts_only_the_exact_structured_frame():
    from gateway.session_managed_worker import owner_link_failure_frame
    good = {'type': 'error', 'reason': 'managed_worker_failed', 'failure_class': 'infrastructure',
            'code': 'handshake_timeout'}
    assert owner_link_failure_frame(good) == 'handshake_timeout'
    assert owner_link_failure_frame({'type': 'error', 'reason': 'managed_worker_failed'}) is None
    assert owner_link_failure_frame({**good, 'code': 'worker_receipt_timeout'}) is None
    assert owner_link_failure_frame({**good, 'failure_class': 'task'}) is None
    assert owner_link_failure_frame({**good, 'extra': 1}) is None
    assert owner_link_failure_frame({**good, 'code': ['handshake_timeout']}) is None


# --- f. clean exit ------------------------------------------------------------------------------------

_CHILD = textwrap.dedent('''
    import sys, threading, time
    sys.path.insert(0, {repo!r})
    from agent import managed_worker
    import atexit
    atexit.register(lambda: print('atexit-ran', file=sys.stderr, flush=True))
    threading.Thread(target=lambda: sys.stdin.buffer.readline(), daemon=True).start()
    time.sleep(0.2)
    print('logged-before-exit', file=sys.stderr)
    managed_worker.exit_cleanly({code})
''')


@pytest.mark.parametrize('code', [1, 0])
def test_exit_cleanly_survives_a_daemon_thread_blocked_on_stdin(tmp_path, code):
    script = tmp_path / 'child.py'
    script.write_text(_CHILD.format(repo=str(REPO), code=code))
    # stdin stays open (no communicate()) so the child's reader is still blocked in readline when
    # it exits: that is the state the interpreter's finalization aborted on.
    proc = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    try:
        proc.wait(timeout=60)
        err = proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdin.close()
        proc.stderr.close()
    text = err.decode(errors='replace')
    assert 'Fatal Python error' not in text and '_enter_buffered_busy' not in text
    assert 'logged-before-exit' in text and 'atexit-ran' in text
    assert proc.returncode == code


def test_the_module_entry_exits_through_exit_cleanly():
    source = (REPO / 'agent' / 'managed_worker.py').read_text()
    assert "if __name__ == '__main__':\n    exit_cleanly(main())" in source


def test_main_sends_the_structured_frame_and_returns_1(monkeypatch):
    sent = []
    # main() configures its own logger; keep that from leaking into later tests.
    monkeypatch.setattr(worker.logger, 'handlers', [logging.NullHandler()])
    monkeypatch.setattr(worker.logger, 'propagate', True)
    monkeypatch.setattr(worker.logger, 'level', worker.logger.level)

    class Channel:
        def __init__(self, stream):
            self.stream = SimpleNamespace(close=lambda: None)

        def send(self, kind, **payload):
            sent.append((kind, payload))
    monkeypatch.setattr(worker, 'WorkerChannel', Channel)
    monkeypatch.setattr(worker.os, 'fdopen', lambda *a, **k: None)
    monkeypatch.setattr(worker.os, 'dup', lambda fd: fd)
    monkeypatch.setattr(worker.os, 'dup2', lambda a, b: None)
    monkeypatch.setattr(worker, 'hello', lambda: {'pid': 1})
    monkeypatch.setattr(worker, 'read_frame', lambda stream: {})
    monkeypatch.setattr(worker, 'validate_bootstrap', lambda frame: frame)

    def execute(frame, channel):
        raise OwnerLinkError('handshake_timeout')
    monkeypatch.setattr(worker, 'execute', execute)
    monkeypatch.setattr(worker.sys, 'stdout', SimpleNamespace(fileno=lambda: 1))
    assert worker.main() == 1
    assert sent[-1] == ('error', {'reason': 'managed_worker_failed', 'failure_class': 'infrastructure',
                                  'code': 'handshake_timeout'})


def test_execute_logs_the_effective_budgets_before_adopting(monkeypatch, caplog):
    class RPC:
        def __init__(self, home):
            self.handshake_timeout, self.rpc_timeout = 6.0, 25.0

        def __call__(self, method, **params):
            raise OwnerLinkError('handshake_timeout')

        def close(self):
            pass
    monkeypatch.setattr(worker, 'bind_worker_policy', lambda frame: None)
    monkeypatch.setattr('agent.runtime_session_store.WorkerRPC', RPC)
    monkeypatch.setattr('hermes_scope.push_state', lambda **k: None)
    frame = {'home': '/h', 'scope': {'session_id': 's', 'execution_id': 'e', 'epoch': 1, 'generation': 1}}
    with caplog.at_level(logging.INFO, logger='agent.managed_worker'), pytest.raises(OwnerLinkError):
        worker.execute(frame, SimpleNamespace(send=lambda *a, **k: None))
    assert 'handshake_timeout=6.0s rpc_timeout=25.0s' in caplog.text
