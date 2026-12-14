"""Profile filesystem sweeps for gateway coroutines: off the loop, bounded, cached (#2929).

The gateway loop starved on synchronous filesystem calls (``realpath``/``Path.resolve``,
``os.path.exists``, ``os.stat`` on profile homes and ``config.yaml``, the ``.env`` read in
``agent.secret_scope.load_env_file``); while it sat there it answered no worker handshake. Here:

* every sweep runs on a small dedicated executor (``hermes-profile-fs``), so a slow filesystem
  never blocks the loop, and never fills the default executor ``dispatch_once`` uses;
* the loop waits at most ``profile_sweep_timeout_seconds`` (default 2 s, below the workers' 5 s
  handshake). A late sweep keeps running and fills the cache when it lands; the caller gets the
  previous value marked ``stale``, or ``unknown`` when there is none, never ``fresh``;
* a result is reused for ``profile_fs_cache_ttl_seconds`` (default 30 s), so each profile is
  swept at most once per TTL however often clients ask; one sweep per key is in flight at a time;
* at most ``_MAX_ENTRIES`` results are kept (least-recently used dropped). Match keys include a
  client-supplied profile name, so an unbounded map would be a memory leak;
* a known write (``hermes_cli.profile_file_events``: ``.env`` writers, ``save_config``) drops the
  home's entries at once. Edits made outside this process are seen on the next sweep, at most
  one TTL later.

Settings live in the ``gateway`` config section; an invalid value falls back to the default.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Hashable, Optional

logger = logging.getLogger(__name__)

DEFAULT_TTL_S = 30.0
DEFAULT_SWEEP_TIMEOUT_S = 2.0
_MAX_ENTRIES = 256  # owner scopes plus a bounded set of client-supplied match keys
_TTL_BOUNDS = (1.0, 600.0)
_TIMEOUT_BOUNDS = (0.05, 4.0)  # always under the 5 s owner-link handshake budget

FRESH = 'fresh'     # swept now, within the budget
CACHED = 'cached'   # a sweep younger than the TTL
STALE = 'stale'     # the sweep ran late: the previous result, older than the TTL
UNKNOWN = 'unknown' # the sweep ran late and nothing was ever swept for this key


@dataclass(frozen=True)
class Sweep:
    value: Any
    state: str

    @property
    def known(self) -> bool:
        return self.state != UNKNOWN


def _bounded(raw, default, bounds):
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return default
    try:
        value = float(raw)
    except (OverflowError, ValueError, TypeError):
        return default
    if not math.isfinite(value) or not bounds[0] <= value <= bounds[1]:
        return default
    return value


def resolve_settings(config=None) -> tuple[float, float]:
    """``(ttl_s, sweep_timeout_s)`` from the ``gateway`` config section (reads config.yaml: call it
    off the loop). Any read or parse error gives the defaults."""
    try:
        if config is None:
            from hermes_cli.config import load_config
            config = load_config()
        section = config.get('gateway') if isinstance(config, dict) else None
        if not isinstance(section, dict):
            return DEFAULT_TTL_S, DEFAULT_SWEEP_TIMEOUT_S
        return (_bounded(section.get('profile_fs_cache_ttl_seconds'), DEFAULT_TTL_S, _TTL_BOUNDS),
                _bounded(section.get('profile_sweep_timeout_seconds'), DEFAULT_SWEEP_TIMEOUT_S, _TIMEOUT_BOUNDS))
    except Exception:  # health: allow BLE001 -- a bad config never disables the bounds
        return DEFAULT_TTL_S, DEFAULT_SWEEP_TIMEOUT_S


class ProfileFsCache:
    """Keys are tuples whose second item is the profile home (``str``) when the entry belongs to one."""

    def __init__(self, *, ttl: Optional[float] = None, timeout: Optional[float] = None,
                 clock: Callable[[], float] = time.monotonic, executor=None, load_settings: bool = True):
        self.ttl = DEFAULT_TTL_S if ttl is None else ttl
        self.timeout = DEFAULT_SWEEP_TIMEOUT_S if timeout is None else timeout
        self._settings_pending = load_settings and ttl is None and timeout is None
        self._clock = clock
        self._executor = executor or concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix='hermes-profile-fs')
        self._lock = threading.Lock()
        self._entries: OrderedDict[Hashable, tuple[Any, float]] = OrderedDict()
        self._inflight: dict[Hashable, concurrent.futures.Future] = {}
        self._generation = 0
        self.sweeps = 0  # computations started (observability and tests)

    # --- invalidation -------------------------------------------------------------------------------
    def invalidate(self, home: Optional[Path] = None) -> None:
        """Drop *home*'s entries (``None``: all). A sweep already in flight for them is not stored."""
        with self._lock:
            self._generation += 1
            if home is None:
                self._entries.clear()
                self._inflight.clear()
                return
            text = str(home)
            for table in (self._entries, self._inflight):
                for key in [key for key in table if _home_of(key) == text]:
                    table.pop(key, None)

    # --- sweeps -------------------------------------------------------------------------------------
    def _start(self, key, compute):
        with self._lock:
            future = self._inflight.get(key)
            if future is not None:
                return future
            generation = self._generation
            self.sweeps += 1
            future = self._executor.submit(compute)
            self._inflight[key] = future

        def landed(done, key=key, generation=generation):
            with self._lock:
                if self._inflight.get(key) is done:
                    self._inflight.pop(key, None)
                if done.cancelled() or done.exception() is not None:
                    return
                if generation == self._generation:  # no known write since it started
                    self._entries[key] = (done.result(), self._clock())
                    self._entries.move_to_end(key)
                    while len(self._entries) > _MAX_ENTRIES:
                        self._entries.popitem(last=False)
        future.add_done_callback(landed)
        return future

    async def _load_settings(self):
        if not self._settings_pending:
            return
        self._settings_pending = False
        future = self._executor.submit(resolve_settings)
        try:
            self.ttl, self.timeout = await asyncio.wait_for(asyncio.wrap_future(future), DEFAULT_SWEEP_TIMEOUT_S)
        except TimeoutError:
            logger.warning('profile fs cache: reading its settings took over %.1fs; defaults in use',
                           DEFAULT_SWEEP_TIMEOUT_S)

    async def get(self, key: Hashable, compute: Callable[[], Any]) -> Sweep:
        """*compute*'s value for *key*: cached within the TTL, else swept off the loop within the
        budget. A sweep that raises propagates; one that runs late yields ``stale``/``unknown``."""
        await self._load_settings()
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and self._clock() - entry[1] < self.ttl:
                self._entries.move_to_end(key)
                return Sweep(entry[0], CACHED)
        future = self._start(key, compute)
        try:
            value = await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(future)), self.timeout)
        except TimeoutError:
            state = STALE if entry is not None else UNKNOWN
            logger.warning('profile fs sweep %s exceeded %.1fs; the loop keeps serving, result %s',
                           _describe(key), self.timeout, state)
            return Sweep(entry[0] if entry is not None else None, state)
        return Sweep(value, FRESH)

    async def settle(self, key: Hashable, compute: Callable[[], Any]):
        """The value once a sweep for *key* lands, however long it takes, awaited off the loop: for
        a caller that cannot act on ``unknown`` (it must not run without its profile scope)."""
        result = await self.get(key, compute)
        if result.known:
            return result
        return Sweep(await asyncio.wrap_future(self._start(key, compute)), FRESH)


def _home_of(key) -> Optional[str]:
    return key[1] if isinstance(key, tuple) and len(key) > 1 and isinstance(key[1], str) else None


def _describe(key) -> str:
    return str(key[0]) if isinstance(key, tuple) and key else type(key).__name__


_CACHE: Optional[ProfileFsCache] = None
_CACHE_LOCK = threading.Lock()


def profile_fs_cache() -> ProfileFsCache:
    """The process-wide cache, registered for known profile writes."""
    global _CACHE
    with _CACHE_LOCK:
        if _CACHE is None:
            _CACHE = ProfileFsCache()
            from hermes_cli.profile_file_events import register_profile_files_listener
            register_profile_files_listener(_CACHE.invalidate)
        return _CACHE


def reset_profile_fs_cache() -> None:
    """Forget the process-wide cache (tests, a re-served gateway)."""
    global _CACHE
    with _CACHE_LOCK:
        if _CACHE is not None:
            from hermes_cli.profile_file_events import unregister_profile_files_listener
            unregister_profile_files_listener(_CACHE.invalidate)
        _CACHE = None
