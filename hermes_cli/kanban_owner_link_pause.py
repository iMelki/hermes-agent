"""Board-wide spawn pause after a managed worker loses its link to the gateway owner (#2929).

A worker that dies because the owner did not finish its handshake or answer an RPC in budget
(``agent.runtime_session_store.OwnerLinkError``) says nothing about its card: the next worker
would meet the same stalled owner. The crash sweep therefore books it as infrastructure (no
strike) and calls :func:`enter_pause`; every later tick calls :func:`check_pause`, which holds
ALL new spawns on the board until the owner answers a bounded health probe again.

Fail closed: a pause file that exists but cannot be read or parsed is a pause; a probe that
raises is unhealthy; a pause that cannot be cleared from disk stays in force. Never a retry
loop: each pause lasts at least ``_MIN_PAUSE_S`` and doubles (to ``_MAX_PAUSE_S``) while pauses
keep recurring within ``_STREAK_RESET_S`` of the last clear; the probe runs at most once per
``_PROBE_INTERVAL_S``.

State lives beside the board's ``kanban.db`` (``<db>.owner-link-pause.json``) so the gateway's
embedded dispatcher and a per-tick ``hermes kanban dispatch`` share it; an in-memory board gets
a process-local entry. No secret or ``.env`` value is ever read or written here.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

PAUSE_SUFFIX = ".owner-link-pause.json"
_MIN_PAUSE_S = 60.0
_MAX_PAUSE_S = 1800.0
_STREAK_RESET_S = 3600.0
_PROBE_INTERVAL_S = 15.0
_UNKNOWN = "unknown"

_lock = threading.Lock()
_memory: dict[str, dict] = {}
_last_probe: dict[str, float] = {}


def _db_file(conn) -> str:
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if row[1] == "main":
                return str(row[2] or "")
    except Exception:  # health: allow BLE001 -- no file name means a process-local pause
        return ""
    return ""


def _pause_path(conn) -> Optional[Path]:
    db = _db_file(conn)
    return Path(db + PAUSE_SUFFIX) if db else None


def _key(conn) -> str:
    return _db_file(conn) or f"memory:{id(conn)}"


def _read(conn) -> Optional[dict]:
    """The board's pause record, None when there is none. Unreadable or malformed -> a pause."""
    key = _key(conn)
    with _lock:
        memory = _memory.get(key)
    path = _pause_path(conn)
    if path is None:
        return memory
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return memory
    except OSError:
        return {"state": "paused", "code": _UNKNOWN, "since": 0.0, "streak": 1, "tasks": []}
    try:
        record = json.loads(raw)
        if (not isinstance(record, dict) or record.get("state") not in ("paused", "clear")
                or not isinstance(record.get("since"), (int, float)) or isinstance(record.get("since"), bool)):
            raise ValueError("malformed owner-link pause record")
    except ValueError:
        return {"state": "paused", "code": _UNKNOWN, "since": 0.0, "streak": 1, "tasks": []}
    return record


def _write(conn, record: dict) -> None:
    key = _key(conn)
    with _lock:
        _memory[key] = dict(record)
    path = _pause_path(conn)
    if path is None:
        return
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        # The in-memory record still pauses this process; the next write retries the file.
        logger.error("kanban owner-link pause: could not write %s; pause held in memory only", path)
        try:
            tmp.unlink()
        except OSError:
            pass


def pause_seconds(streak: int) -> float:
    return min(_MAX_PAUSE_S, _MIN_PAUSE_S * (2 ** max(0, int(streak) - 1)))


def enter_pause(conn, *, code: str, task_ids: list[str], now: Optional[float] = None) -> dict:
    """Start (or extend) the board's pause after owner-link failures; returns the record."""
    now = time.time() if now is None else now
    previous = _read(conn)
    streak = 1
    if previous is not None:
        if previous.get("state") == "paused":
            streak = int(previous.get("streak") or 1)
        elif now - float(previous.get("cleared_at") or 0.0) < _STREAK_RESET_S:
            streak = int(previous.get("streak") or 0) + 1
    tasks = sorted(set(task_ids) | (set(previous.get("tasks") or []) if previous and previous.get("state") == "paused" else set()))
    record = {"state": "paused", "code": str(code), "since": now, "streak": streak, "tasks": tasks,
              "min_seconds": pause_seconds(streak)}
    _write(conn, record)
    return record


def owner_link_healthy() -> bool:
    """True when the gateway owner answers discovery and identify within the handshake budget."""
    from agent.runtime_session_store import resolve_owner_link_timeouts
    from hermes_constants import get_hermes_home
    from hermes_cli.gateway_runtime import control_home_for, discover_gateway_endpoint
    from hermes_cli.gateway_runtime_discovery import query_identify
    handshake, _rpc = resolve_owner_link_timeouts()
    home = get_hermes_home()
    started = time.monotonic()
    discovery = discover_gateway_endpoint(home, timeout=handshake)
    if discovery.state != "ready" or discovery.endpoint is None:
        return False
    remaining = handshake - (time.monotonic() - started)
    if remaining <= 0:
        return False
    descriptor = query_identify(control_home_for(Path(home), discovery.endpoint), timeout=remaining)
    return isinstance(descriptor, dict) and bool(descriptor.get("pid"))


def check_pause(conn, *, probe: Optional[Callable[[], bool]] = None, now: Optional[float] = None,
                dry_run: bool = False) -> Optional[str]:
    """``"owner_link:<code>"`` while new spawns must wait, else None (also after a clear)."""
    now = time.time() if now is None else now
    try:
        record = _read(conn)
    except Exception:  # health: allow BLE001 -- unknown state holds the spawns
        return f"owner_link:{_UNKNOWN}"
    if record is None or record.get("state") != "paused":
        return None
    held = f"owner_link:{record.get('code') or _UNKNOWN}"
    since = float(record.get("since") or 0.0)
    if now - since < pause_seconds(int(record.get("streak") or 1)):
        return held
    key = _key(conn)
    with _lock:
        if now - _last_probe.get(key, 0.0) < _PROBE_INTERVAL_S:
            return held
        _last_probe[key] = now
    try:
        healthy = bool((probe or owner_link_healthy)())
    except Exception:  # health: allow BLE001 -- a probe that raises is an unhealthy owner
        healthy = False
    if not healthy:
        logger.warning("kanban dispatch still paused: gateway owner link unhealthy (%s); no new workers", held)
        return held
    if dry_run:
        return None
    cleared = {"state": "clear", "since": since, "code": record.get("code"), "streak": int(record.get("streak") or 1),
               "tasks": [], "cleared_at": now}
    _write(conn, cleared)
    path = _pause_path(conn)
    if path is not None:
        confirm = _read(conn)
        if confirm is None or confirm.get("state") != "clear":
            logger.error("kanban owner-link pause: could not clear %s; spawns stay paused", path)
            return held
    logger.warning("kanban dispatch resumed: gateway owner link healthy again after %s (paused %.0fs)",
                   held, now - since)
    return None
