"""Filesystem checks a gateway coroutine needs, run in a worker thread (#2929).

Every sampled ``loop stalled >10 s`` / ``heartbeat blocked >10s`` stack on the gateway was the loop
thread inside a synchronous filesystem call: ``Path.resolve`` (``ntpath.realpath``, which stats each
component), ``os.path.exists``, ``os.stat`` or a ``.env`` read. While the loop sits there it answers
nothing: managed workers time out on the owner-link handshake (5 s) or receipt (20 s) and die, and
every timer on the loop wakes late. The profile checks below resolve paths, so a coroutine awaits
them here instead of calling ``hermes_cli.profiles.profile_matches_home`` inline.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable


def _pending(name):
    from persistence.core.errors import AuthorityRefusal
    # Retryable, never a verdict: the lookup is late, not negative (a stale "no" must not refuse).
    return AuthorityRefusal('runtime_draining', field='profile', detail='the profile lookup is slow; retry')


def _authorized(result, name):
    """A profile-match answer is an authorization. Fresh or within the TTL only: a value past
    the TTL (the refresh did not land in time) is a retryable refusal, never the stale bool."""
    from gateway.profile_fs_cache import CACHED, FRESH
    if result.state not in (FRESH, CACHED):
        raise _pending(name)
    return result.value


async def profile_matches_home_off_loop(name, home) -> bool:
    """``profile_matches_home(name, home)``: swept off the loop, cached for the TTL
    (``gateway.profile_fs_cache``). A late sweep, or an entry past its TTL whose refresh did
    not land in time, raises a retryable ``runtime_draining`` refusal instead of guessing."""
    from gateway.profile_fs_cache import profile_fs_cache
    from hermes_cli.profiles import profile_matches_home
    home = Path(home)
    result = await profile_fs_cache().get(('profile_match', None, str(name), str(home)),
                                          lambda: profile_matches_home(name, home))
    return bool(_authorized(result, name))


def _matching_ids(name, profile_ids) -> frozenset:
    from hermes_cli.profiles import profile_matches_home
    return frozenset(pid for pid in profile_ids if profile_matches_home(name, Path(pid)))


async def matching_profile_ids(name, profile_ids: Iterable[str]) -> frozenset:
    """The ids among *profile_ids* whose home *name* refers to, resolved in ONE off-loop sweep
    (cached for the TTL). A late sweep, or an entry past its TTL, raises a retryable refusal."""
    from gateway.profile_fs_cache import profile_fs_cache
    ids = tuple(dict.fromkeys(str(pid) for pid in profile_ids))
    result = await profile_fs_cache().get(('profile_match_set', None, str(name), ids),
                                          lambda: _matching_ids(name, ids))
    return _authorized(result, name)
