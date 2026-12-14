"""The gateway loop never waits on the filesystem, and timers keep wall time when it is late (#2929).

Root cause of the 2026-12-05 worker deaths (31 owner-link handshake timeouts, 18 receipt timeouts) and
the 218-816 s dispatcher tick gaps: the gateway event loop was starved. Every sampled stall stack was
the loop thread in a synchronous filesystem call (``Path.resolve``/``realpath``, ``os.path.exists``,
``os.stat``, a ``.env`` read). Pinned here:

  * profile path checks and owner scopes reached from coroutines run in a worker thread;
  * ``_sleep_between_ticks`` sleeps the interval in wall time, so late wakeups do not stretch it.
"""
from __future__ import annotations

import asyncio
import threading
import time
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway import kanban_watchers as kw
from gateway.kanban_watchers import GatewayKanbanWatchersMixin


# --- dispatcher interval is wall time ------------------------------------------------------------------

class _Clock:
    def __init__(self, late):
        self.now = 1000.0
        self.late = late
        self.slices = []

    def monotonic(self):
        return self.now

    async def sleep(self, delay):
        self.slices.append(delay)
        self.now += delay + self.late  # a starved loop wakes this much late


def _sleeper(running=True):
    return SimpleNamespace(_running=running)


def _run_sleep(monkeypatch, clock, interval, owner):
    monkeypatch.setattr(kw.time, 'monotonic', clock.monotonic)
    monkeypatch.setattr(kw.asyncio, 'sleep', clock.sleep)
    start = clock.now
    real_run = asyncio.run
    real_run(GatewayKanbanWatchersMixin._sleep_between_ticks(owner, interval))
    return clock.now - start


def test_late_wakeups_do_not_stretch_the_interval(monkeypatch):
    clock = _Clock(late=10.0)
    waited = _run_sleep(monkeypatch, clock, 60, _sleeper())
    assert 60 <= waited <= 71, waited  # was ~600 s: 60 slices counted as 1 s each, each 11 s long
    assert len(clock.slices) <= 6


def test_an_on_time_loop_still_waits_the_full_interval(monkeypatch):
    clock = _Clock(late=0.0)
    waited = _run_sleep(monkeypatch, clock, 60, _sleeper())
    assert waited == pytest.approx(60)
    assert max(clock.slices) <= 1.0  # stop() is still noticed within a second


def test_a_slightly_late_loop_stays_close_to_the_interval(monkeypatch):
    clock = _Clock(late=0.3)
    waited = _run_sleep(monkeypatch, clock, 60, _sleeper())
    assert 60 <= waited <= 61.5, waited


def test_the_interval_is_floored_to_one_second(monkeypatch):
    clock = _Clock(late=0.0)
    assert _run_sleep(monkeypatch, clock, 0, _sleeper()) == pytest.approx(1.0)


def test_stop_ends_the_wait_at_the_next_slice(monkeypatch):
    owner = _sleeper()
    clock = _Clock(late=0.0)

    async def sleep(delay):
        clock.slices.append(delay)
        clock.now += delay
        if len(clock.slices) == 3:
            owner._running = False
    clock.sleep = sleep
    waited = _run_sleep(monkeypatch, clock, 60, owner)
    assert waited == pytest.approx(3.0) and len(clock.slices) == 3


def test_a_stopped_owner_does_not_sleep(monkeypatch):
    clock = _Clock(late=0.0)
    assert _run_sleep(monkeypatch, clock, 60, _sleeper(running=False)) == 0
    assert clock.slices == []


# --- profile path checks run off the loop --------------------------------------------------------------

def _recording_matcher(monkeypatch, answer):
    calls = []

    def matches(name, home=None):
        calls.append((name, str(home), threading.get_ident()))
        return answer(name, str(home))
    from hermes_cli import profiles
    monkeypatch.setattr(profiles, 'profile_matches_home', matches)
    return calls


def test_profile_matches_home_off_loop_resolves_in_a_worker_thread(monkeypatch):
    from gateway.loop_offload import profile_matches_home_off_loop
    calls = _recording_matcher(monkeypatch, lambda name, home: home == '/h/work')

    async def main():
        loop_thread = threading.get_ident()
        yes = await profile_matches_home_off_loop('work', Path('/h/work'))
        no = await profile_matches_home_off_loop('work', Path('/h/other'))
        return loop_thread, yes, no
    loop_thread, yes, no = asyncio.run(main())
    assert (yes, no) == (True, False)
    assert calls and all(ident != loop_thread for *_, ident in calls)


def test_matching_profile_ids_resolves_every_candidate_in_one_worker_thread(monkeypatch):
    from gateway.loop_offload import matching_profile_ids
    calls = _recording_matcher(monkeypatch, lambda name, home: home.endswith('/work'))

    async def main():
        return threading.get_ident(), await matching_profile_ids('work', ['/h/default', '/p/work', '/h/default'])
    loop_thread, found = asyncio.run(main())
    assert found == frozenset({'/p/work'})
    assert [home for _, home, _ in calls] == ['/h/default', '/p/work']  # deduplicated
    assert len({ident for *_, ident in calls}) == 1 and calls[0][2] != loop_thread


def _connection(profile_id, siblings=(), host_scoped=False):
    from gateway.session_controls import AuthorityConnection
    conn = object.__new__(AuthorityConnection)
    runner = SimpleNamespace(session_authorities=list(siblings))
    conn.authority = SimpleNamespace(profile_id=profile_id, runner=runner)
    conn.actor = SimpleNamespace(profile_id=profile_id)
    conn._operator = None
    conn._identity = {'profile_scope': 'host' if host_scoped else 'profile'}
    conn._siblings = {}
    return conn


def test_dispatch_resolves_the_profile_param_off_the_loop(monkeypatch):
    """The sampled 09:44:30 stall: ws.py -> dispatch -> _sibling_for -> profile_matches_home -> realpath."""
    calls = _recording_matcher(monkeypatch, lambda name, home: False)
    conn = _connection('/h/default', siblings=[SimpleNamespace(profile_id='/p/work')])

    async def main():
        loop_thread = threading.get_ident()
        resp = await conn.dispatch({'jsonrpc': '2.0', 'id': 7, 'method': 'session.list',
                                    'params': {'profile': 'nobody'}})
        return loop_thread, resp
    loop_thread, resp = asyncio.run(main())
    assert resp['error']['message'] == 'profile_mismatch'
    assert {home for _, home, _ in calls} == {'/h/default', '/p/work'}
    assert all(ident != loop_thread for *_, ident in calls)


def test_sibling_for_routes_on_the_precomputed_match_without_touching_the_filesystem(monkeypatch):
    from gateway.session_controls import _PRECOMPUTED_MATCHES
    calls = _recording_matcher(monkeypatch, lambda name, home: pytest.fail('resolved on the caller'))
    conn = _connection('/h/default')
    from persistence.core.errors import AuthorityRefusal
    token = _PRECOMPUTED_MATCHES.set(('default', frozenset({'/h/default'})))
    try:
        assert conn._sibling_for('default') is None
    finally:
        _PRECOMPUTED_MATCHES.reset(token)
    token = _PRECOMPUTED_MATCHES.set(('work', frozenset()))
    try:
        with pytest.raises(AuthorityRefusal):
            conn._sibling_for('work')
    finally:
        _PRECOMPUTED_MATCHES.reset(token)
    assert calls == []


def test_sibling_for_without_a_match_set_still_resolves_for_sync_callers(monkeypatch):
    calls = _recording_matcher(monkeypatch, lambda name, home: home == '/h/default')
    assert _connection('/h/default')._sibling_for('default') is None
    assert calls


# --- a stalling profile lookup does not stop the loop ---------------------------------------------------

def test_a_stalling_profile_lookup_keeps_the_gateway_loop_ticking(monkeypatch):
    """Dispatch's profile match is a filesystem walk. While that walk is stuck the loop must
    keep ticking, and the walk must not be the loop thread."""
    import gateway.profile_fs_cache as pfc
    from gateway.profile_fs_cache import ProfileFsCache, reset_profile_fs_cache
    stalled = threading.Event()
    threads = []

    def matches(name, home=None):
        threads.append(threading.get_ident())
        if not stalled.is_set():
            stalled.set()
            time.sleep(3.0)  # health: allow HX013 -- the filesystem stall under test
        return False
    from hermes_cli import profiles
    monkeypatch.setattr(profiles, 'profile_matches_home', matches)
    reset_profile_fs_cache()
    # The stall is longer than the default 2s sweep budget. A longer budget lets the
    # lookup finish, so the gap below is measured across the whole stall.
    pfc._CACHE = ProfileFsCache(ttl=30.0, timeout=15.0, load_settings=False)
    conn = _connection('/h/stall-default', siblings=[SimpleNamespace(profile_id='/p/stall-work')])

    async def main():
        loop_thread = threading.get_ident()
        ticks = []

        async def heartbeat():
            while True:
                ticks.append(time.monotonic())
                await asyncio.sleep(0.05)  # health: allow HX013 -- the loop heartbeat probe; its gaps are the measurement
        beat = asyncio.create_task(heartbeat())
        await asyncio.sleep(0.05)  # health: allow HX013 -- the ticker runs before the lookup starts
        try:
            resp = await conn.dispatch({'jsonrpc': '2.0', 'id': 7, 'method': 'session.list',
                                        'params': {'profile': 'stall-nobody'}})
        finally:
            beat.cancel()
        ticks.append(time.monotonic())
        return loop_thread, resp, ticks
    try:
        loop_thread, resp, ticks = asyncio.run(main())
    finally:
        reset_profile_fs_cache()
    gaps = [b - a for a, b in pairwise(ticks)]
    assert resp['error']['message'] == 'profile_mismatch'
    assert threads and loop_thread not in threads
    assert stalled.is_set()
    assert len(ticks) > 10 and max(gaps) < 0.4, gaps
