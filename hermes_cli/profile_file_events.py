"""Known writes to a profile's own files (``.env``, ``config.yaml``), for in-process caches (#2929).

A writer in this process calls ``notify_profile_files_changed(home)`` after it replaces a file; a
cache that stamps profile reads (``gateway.profile_fs_cache``) registers a listener and drops that
home's entries, so a known write is never served stale for the cache's TTL. Writes from another
process are not seen here: the TTL bounds how long those stay stale.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

_LISTENERS: list[Callable[[Optional[Path]], None]] = []
_LOCK = threading.Lock()


def register_profile_files_listener(listener: Callable[[Optional[Path]], None]) -> None:
    with _LOCK:
        if listener not in _LISTENERS:
            _LISTENERS.append(listener)


def unregister_profile_files_listener(listener: Callable[[Optional[Path]], None]) -> None:
    with _LOCK:
        if listener in _LISTENERS:
            _LISTENERS.remove(listener)


def notify_profile_files_changed(home: Optional[Path] = None) -> None:
    """*home*'s files changed (``None``: any profile's). Listener errors are logged, never raised:
    a write that already happened must not fail on a cache."""
    with _LOCK:
        listeners = list(_LISTENERS)
    for listener in listeners:
        try:
            listener(None if home is None else Path(home))
        except Exception:  # health: allow BLE001 -- a cache listener never fails the writer
            logger.debug('profile file listener failed', exc_info=True)
