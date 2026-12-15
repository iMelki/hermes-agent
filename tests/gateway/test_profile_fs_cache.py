"""Profile filesystem sweeps never stall the gateway loop, and are bounded per minute (#2929).

The loop starved on synchronous stat/realpath/.env reads; workers then timed out on the 5 s owner
handshake. Pinned here by holding each stat on an event the test releases: a real websocket
handshake to the loop still answers well inside 5 s, a sweep that is still held when its budget
ends is ``stale``/``unknown`` and never ``fresh``, and the TTL cache bounds stat calls per minute.
"""
from __future__ import annotations

import asyncio
import itertools
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from websockets.asyncio.server import serve
from websockets.sync.client import connect

from gateway import profile_fs_cache as pfc
from gateway.profile_fs_cache import CACHED, FRESH, STALE, UNKNOWN, ProfileFsCache
from tests.waiting import async_wait_until

HANDSHAKE_BUDGET_S = 5.0  # the managed worker's owner-link handshake (runtime_session_store)


# --- slow filesystem ------------------------------------------------------------------------------------

class _SlowFs:
    """Every stat/lstat under *root* is counted and blocks until *hold* is set.

    ``hold.wait`` has a deadline so a test that forgets to release fails instead of hanging.
    The wait is the stand-in for a slow disk; the test decides when the disk answers.
    """

    def __init__(self, monkeypatch, root: Path, hold: threading.Event):
        self.root, self.hold, self.calls = str(root), hold, 0
        self._lock = threading.Lock()
        for name in ('stat', 'lstat'):
            monkeypatch.setattr(os, name, self._wrap(getattr(os, name)))

    def _wrap(self, real):
        def slow(path, *args, **kwargs):
            if not isinstance(path, int):
                text = os.fsdecode(os.fspath(path))
                if text.startswith(self.root):
                    with self._lock:
                        self.calls += 1
                    self.hold.wait(timeout=5)
            return real(path, *args, **kwargs)
        return slow


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    root = tmp_path / 'slowfs'
    homes = {name: root / 'profiles' / name for name in ('alpha', 'beta', 'gamma')}
    for home in homes.values():
        home.mkdir(parents=True)
    import hermes_cli.profiles as profiles_mod
    monkeypatch.setattr(profiles_mod, 'get_profile_dir', lambda name: root / 'profiles' / name)
    return root, homes


def _install(monkeypatch, cache):
    monkeypatch.setattr(pfc, '_CACHE', cache)
    return cache


def _handshake(port) -> float:
    start = time.monotonic()
    try:
        with connect(f'ws://127.0.0.1:{port}/', open_timeout=HANDSHAKE_BUDGET_S, close_timeout=1) as ws:
            assert ws.recv(timeout=HANDSHAKE_BUDGET_S) == 'hello'
    except TimeoutError:
        return float('inf')
    return time.monotonic() - start


async def _sweep(name, homes):
    from gateway.loop_offload import matching_profile_ids
    from persistence.core.errors import AuthorityRefusal
    try:
        await matching_profile_ids(name, [str(h) for h in homes])
    except AuthorityRefusal as exc:
        return exc.reason
    return 'answered'


def _handshake_during_sweeps(profiles, cache, slow, *, release_after_handshake: threading.Event | None):
    _root, homes = profiles

    async def hello(ws):
        await ws.send('hello')

    async def main():
        async with serve(hello, '127.0.0.1', 0) as server:
            port = next(iter(server.sockets)).getsockname()[1]
            sweeps = [asyncio.create_task(_sweep(name, homes.values())) for name in homes]
            await async_wait_until(lambda: slow.calls > 0, timeout=5, what="a profile sweep to reach a stat")
            latency = await asyncio.to_thread(_handshake, port)
            if release_after_handshake is not None:
                release_after_handshake.set()
            outcomes = await asyncio.gather(*sweeps)
        return latency, outcomes
    return asyncio.run(main())


def test_handshakes_answer_while_every_stat_costs_8ms(profiles, monkeypatch):
    release = threading.Event()
    slow = _SlowFs(monkeypatch, profiles[0], release)
    cache = _install(monkeypatch, ProfileFsCache(ttl=30.0, timeout=2.0))
    # Stats stay held through the handshake, then the test lets them finish inside the 2 s budget.
    latency, outcomes = _handshake_during_sweeps(profiles, cache, slow, release_after_handshake=release)
    assert latency < 1.0, latency
    assert outcomes == ['answered'] * 3  # a held disk that is released in budget still answers fresh
    assert slow.calls > 0


def test_handshakes_answer_while_every_stat_costs_2s(profiles, monkeypatch):
    release = threading.Event()
    slow = _SlowFs(monkeypatch, profiles[0], release)
    cache = _install(monkeypatch, ProfileFsCache(ttl=30.0, timeout=0.5))
    latency, outcomes = _handshake_during_sweeps(profiles, cache, slow, release_after_handshake=None)
    release.set()
    assert latency < HANDSHAKE_BUDGET_S, latency
    assert latency < 1.0, latency  # the loop never waited on a stat
    # Late sweeps never answer as fresh: with no earlier result they refuse, retryably.
    assert outcomes == ['runtime_draining'] * 3
    assert slow.calls > 0
    cache._executor.shutdown(wait=False, cancel_futures=True)


# --- the cache contract ---------------------------------------------------------------------------------

class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_a_late_sweep_is_stale_or_unknown_never_fresh():
    gate = threading.Event()
    cache = ProfileFsCache(ttl=30.0, timeout=0.05)

    def slow_compute():
        gate.wait(5)
        return 'value'

    async def main():
        first = await cache.get(('k', '/h'), slow_compute)
        gate.set()
        await async_wait_until(lambda: ('k', '/h') in cache._entries, timeout=5, what="the late sweep to fill the cache")
        second = await cache.get(('k', '/h'), slow_compute)
        return first, second
    first, second = asyncio.run(main())
    assert (first.state, first.value) == (UNKNOWN, None)
    assert (second.state, second.value) == (CACHED, 'value')


def test_a_late_resweep_serves_the_previous_value_as_stale():
    clock = _Clock()
    cache = ProfileFsCache(ttl=30.0, timeout=0.05, clock=clock)
    gate = threading.Event()

    async def main():
        fresh = await cache.get(('k', '/h'), lambda: 'old')
        clock.now = 31.0
        stale = await cache.get(('k', '/h'), lambda: (gate.wait(5), 'new')[1])
        gate.set()
        return fresh, stale
    fresh, stale = asyncio.run(main())
    assert (fresh.state, fresh.value) == (FRESH, 'old')
    assert (stale.state, stale.value) == (STALE, 'old')


def test_authorization_refuses_once_an_entry_is_past_its_ttl(monkeypatch):
    """A match older than the TTL is not an authorization, even when the refresh does not land.

    A refresh that does land inside the budget is current: the new answer is used.
    """
    from gateway.loop_offload import matching_profile_ids, profile_matches_home_off_loop
    from hermes_cli import profiles
    from persistence.core.errors import AuthorityRefusal
    clock = _Clock()
    cache = _install(monkeypatch, ProfileFsCache(ttl=30.0, timeout=0.05, clock=clock))
    gate = threading.Event()
    phase = {'stall': False, 'answer': True}

    def matches(name, home=None):
        if phase['stall']:
            gate.wait()
        return phase['answer'] and str(home).endswith('/work')
    monkeypatch.setattr(profiles, 'profile_matches_home', matches)

    async def main():
        assert await profile_matches_home_off_loop('work', Path('/h/work')) is True
        assert await matching_profile_ids('work', ['/h/work', '/h/other']) == frozenset({'/h/work'})
        clock.now = 31.0
        phase['answer'] = False  # the cached True is past its TTL; the refresh says no
        assert await profile_matches_home_off_loop('work', Path('/h/work')) is False
        phase['stall'] = True
        clock.now = 62.0
        with pytest.raises(AuthorityRefusal) as match:
            await profile_matches_home_off_loop('work', Path('/h/work'))
        with pytest.raises(AuthorityRefusal) as ids:
            await matching_profile_ids('work', ['/h/work', '/h/other'])
        gate.set()
        return match.value.reason, ids.value.reason
    try:
        match_reason, ids_reason = asyncio.run(main())
    finally:
        gate.set()
        cache._executor.shutdown(wait=False, cancel_futures=True)
        pfc.reset_profile_fs_cache()
    assert (match_reason, ids_reason) == ('runtime_draining', 'runtime_draining')


def test_one_sweep_per_key_is_in_flight():
    gate = threading.Event()
    cache = ProfileFsCache(ttl=30.0, timeout=0.05)
    calls = []

    def compute():
        calls.append(1)
        gate.wait(5)
        return 1

    async def main():
        await asyncio.gather(*(cache.get(('k', '/h'), compute) for _ in range(20)))
        gate.set()
    asyncio.run(main())
    assert len(calls) == 1


def test_the_cache_bounds_stat_calls_per_minute(profiles, monkeypatch):
    """A client polling every 100 ms for a minute, for three profiles: each is swept once per TTL."""
    root, homes = profiles
    slow = _SlowFs(monkeypatch, root, 0.0)
    clock = _Clock()
    cache = _install(monkeypatch, ProfileFsCache(ttl=30.0, timeout=2.0, clock=clock))

    async def poll():
        while clock.now < 60.0:
            for name in homes:
                assert await _sweep(name, homes.values()) == 'answered'
            clock.now += 0.1
    asyncio.run(poll())
    per_sweep = slow.calls / cache.sweeps
    # 1800 requests in a minute; each profile is swept at most once per 30 s TTL (t=0, t=30).
    assert 3 * 2 <= cache.sweeps <= 3 * (60 // 30 + 1)
    assert slow.calls <= cache.sweeps * per_sweep
    uncached = 3 * 600 * per_sweep
    assert slow.calls * 100 <= uncached  # at least 100x fewer stats than sweeping every request


def test_a_known_write_drops_the_home_at_once(profiles, monkeypatch):
    _root, homes = profiles
    clock = _Clock()
    cache = _install(monkeypatch, ProfileFsCache(ttl=30.0, timeout=2.0, clock=clock))
    from hermes_cli.profile_file_events import register_profile_files_listener, unregister_profile_files_listener
    register_profile_files_listener(cache.invalidate)
    try:
        values = iter(['before', 'after'])

        async def main():
            first = await cache.get(('owner_scope', str(homes['alpha'])), lambda: next(values))
            other = await cache.get(('owner_scope', str(homes['beta'])), lambda: 'beta')
            from agent.secret_scope import invalidate_env_file_cache
            invalidate_env_file_cache(homes['alpha'] / '.env')  # what Hermes's .env writers call
            second = await cache.get(('owner_scope', str(homes['alpha'])), lambda: next(values))
            beta = await cache.get(('owner_scope', str(homes['beta'])), lambda: 'resweep')
            return first, second, other, beta
        first, second, _other, beta = asyncio.run(main())
    finally:
        unregister_profile_files_listener(cache.invalidate)
    assert (first.value, second.value, second.state) == ('before', 'after', FRESH)
    assert (beta.value, beta.state) == ('beta', CACHED)  # only the written home is dropped


def test_save_config_notifies_a_known_write(tmp_path, monkeypatch):
    seen = []
    from hermes_cli import profile_file_events
    monkeypatch.setattr(profile_file_events, '_LISTENERS', [seen.append])
    home = tmp_path / '.hermes'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    from hermes_cli.config import save_config
    save_config({'model': {'default': 'x'}})
    assert Path(home) in [Path(p) for p in seen if p is not None]


@pytest.mark.parametrize('raw', [True, False, 0, -1, 0.5, float('inf'), float('nan'), '30', None, 10**30, 601])
def test_an_invalid_ttl_falls_back_to_30s(raw):
    ttl, timeout = pfc.resolve_settings({'gateway': {'profile_fs_cache_ttl_seconds': raw}})
    assert (ttl, timeout) == (30.0, 2.0)


@pytest.mark.parametrize('raw', [True, 0, -1, 0.01, 4.5, 5, float('nan'), '1'])
def test_an_invalid_sweep_timeout_falls_back_and_never_reaches_the_handshake_budget(raw):
    assert pfc.resolve_settings({'gateway': {'profile_sweep_timeout_seconds': raw}}) == (30.0, 2.0)


def test_valid_settings_are_used():
    assert pfc.resolve_settings({'gateway': {'profile_fs_cache_ttl_seconds': 5,
                                             'profile_sweep_timeout_seconds': 0.5}}) == (5.0, 0.5)


def test_client_supplied_keys_cannot_grow_the_cache_without_bound():
    """Match keys include a profile name the client sends. Past the cap, the least-recent entry goes."""
    cache = ProfileFsCache(ttl=30.0, timeout=2.0)
    cap = pfc._MAX_ENTRIES

    async def fill():
        for i in range(cap + 1):
            got = await cache.get(('profile_match', None, f'name-{i}', '/h'), lambda i=i: i)
            assert (got.state, got.value) == (FRESH, i)
        oldest = ('profile_match', None, 'name-0', '/h')
        newest = ('profile_match', None, f'name-{cap}', '/h')
        assert oldest not in cache._entries and newest in cache._entries
        assert len(cache._entries) == cap
        # A hit is recent: touching the current oldest keeps it when one more name arrives.
        survivor = ('profile_match', None, 'name-1', '/h')
        assert (await cache.get(survivor, lambda: pytest.fail('evicted while inside the cap'))).value == 1
        await cache.get(('profile_match', None, 'name-extra', '/h'), lambda: 'extra')
        assert survivor in cache._entries
        assert ('profile_match', None, 'name-2', '/h') not in cache._entries
        assert len(cache._entries) == cap
    asyncio.run(fill())
    cache._executor.shutdown(wait=False, cancel_futures=True)


def test_an_unreadable_config_gives_the_defaults(monkeypatch):
    from hermes_cli import config
    monkeypatch.setattr(config, 'load_config', lambda: (_ for _ in ()).throw(OSError('locked')))
    assert pfc.resolve_settings() == (30.0, 2.0)


# --- the owner scope (.env / config.yaml) -------------------------------------------------------------

def test_the_owner_scope_is_swept_off_the_loop_once_per_ttl_and_copied_per_request(tmp_path, monkeypatch):
    from gateway import session_authorities as sa
    home = tmp_path / 'p'
    home.mkdir()
    calls = []
    secrets = {'K': 'SENTINEL-NOT-LOGGED'}

    def prepare(h):
        calls.append(threading.get_ident())
        return secrets, {'TERMINAL_ENV': 'local'}
    monkeypatch.setattr(sa, '_prepare_owner_scope', prepare)
    bound = []
    from gateway import run
    from contextlib import contextmanager

    @contextmanager
    def scope(h, s=None, **kw):
        bound.append(s)
        yield
    monkeypatch.setattr(run, '_profile_runtime_scope', scope)
    clock = _Clock()
    _install(monkeypatch, ProfileFsCache(ttl=30.0, timeout=2.0, clock=clock))
    authority = SimpleNamespace(profile_id=str(home), runner=SimpleNamespace(config=SimpleNamespace(multiplex_profiles=True)))

    async def main():
        for _ in range(50):
            async with sa.async_owner_scope(authority):
                pass
            clock.now += 1.0  # 50 requests over 50 s
        return threading.get_ident()
    loop_thread = asyncio.run(main())
    assert len(calls) == 2 and loop_thread not in calls  # t=0 and t=30, never on the loop
    assert all(b == secrets and b is not secrets for b in bound)


def test_a_slow_owner_scope_keeps_the_loop_serving(tmp_path, monkeypatch):
    from gateway import session_authorities as sa
    home = tmp_path / 'p'
    home.mkdir()
    release = threading.Event()
    monkeypatch.setattr(sa, '_prepare_owner_scope', lambda h: (release.wait(timeout=5), ({}, None))[1])
    from gateway import run
    from contextlib import nullcontext
    monkeypatch.setattr(run, '_profile_runtime_scope', lambda *a, **k: nullcontext())
    _install(monkeypatch, ProfileFsCache(ttl=30.0, timeout=0.2))
    authority = SimpleNamespace(profile_id=str(home), runner=SimpleNamespace(config=SimpleNamespace(multiplex_profiles=True)))

    async def main():
        ticks = []
        start = time.monotonic()

        async def heartbeat():
            while True:
                now = time.monotonic()
                ticks.append(now)
                # Hold the scope for a real 1.5s sweep, and long enough to see the loop tick.
                if len(ticks) > 10 and now - start >= 1.5:
                    release.set()
                await asyncio.sleep(0)
        beat = asyncio.create_task(heartbeat())
        async with sa.async_owner_scope(authority):
            pass
        beat.cancel()
        return ticks, start
    ticks, start = asyncio.run(main())
    gaps = [b - a for a, b in itertools.pairwise(ticks)]
    assert len(ticks) > 10 and max(gaps) < 0.5  # the loop kept ticking through the 1.5 s sweep
    assert ticks[-1] - start >= 1.5
