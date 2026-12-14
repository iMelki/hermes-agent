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
import math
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
_MAX_STREAK = 16  # 2 ** 15 minutes is far past _MAX_PAUSE_S: the clamp keeps the power small
_CLOCK_SKEW_S = 60.0  # a pause that starts further ahead than this was stamped by a skewed clock
LINK_DEATH_LIMIT = 3  # no-strike owner-link deaths in a row one card may have (see link_deaths_before)

_lock = threading.Lock()
_memory: dict[str, dict] = {}
_last_probe: dict[str, float] = {}
_disk_failed: set[str] = set()  # keys whose last replace did not reach the pause file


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


def _fail_closed(memory: Optional[dict], record: Optional[dict] = None) -> dict:
    """A pause we could not publish, or a clear we could not publish, stays paused."""
    if memory and memory.get("state") == "paused":
        return memory
    if record and record.get("state") == "paused":
        return record
    return _unknown_record()


def _read(conn) -> Optional[dict]:
    """The board's pause record, None when there is none. Unreadable or malformed -> a pause.

    A replace that failed leaves the previous file in place. That file must not unpause a
    board whose newer record did not reach disk.
    """
    key = _key(conn)
    with _lock:
        memory = _memory.get(key)
        disk_failed = key in _disk_failed
    path = _pause_path(conn)
    if path is None:
        return memory
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return _fail_closed(memory) if disk_failed else memory
    except OSError:
        return _unknown_record()
    try:
        record = _validated(json.loads(raw))
    except (ValueError, TypeError, RecursionError):
        return _unknown_record()
    if disk_failed:
        return _fail_closed(memory, record)
    return record


def _unknown_record() -> dict:
    """What any unreadable or malformed record reads as: paused, cause unknown. It still probes
    (after the minimum pause) and clears itself once the owner answers."""
    return {"state": "paused", "code": _UNKNOWN, "since": 0.0, "streak": 1, "tasks": []}


def _finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _validated(record) -> dict:
    """*record* with every field checked and clamped, or ValueError (a malformed record).

    ``streak`` must be an int in 1.._MAX_STREAK; ``since`` / ``cleared_at`` / ``streak_reset_at``
    finite numbers. A value like ``"x"``, ``10**7`` or ``1e9`` used to raise (or burn CPU in
    ``2 ** streak``) on every dispatch tick."""
    if not isinstance(record, dict) or record.get("state") not in ("paused", "clear"):
        raise ValueError("malformed owner-link pause record")
    if not _finite_number(record.get("since")):
        raise ValueError("malformed owner-link pause record")
    streak = record.get("streak", 1)
    if isinstance(streak, bool) or not isinstance(streak, int) or not 0 <= streak <= _MAX_STREAK:
        raise ValueError("malformed owner-link pause record")
    clean = dict(record)
    clean["streak"] = max(1, streak) if record["state"] == "paused" else streak
    for field in ("cleared_at", "streak_reset_at"):
        if field in clean and not _finite_number(clean[field]):
            raise ValueError("malformed owner-link pause record")
    if "min_seconds" in clean and not _finite_number(clean["min_seconds"]):
        clean.pop("min_seconds")
    tasks = clean.get("tasks", [])
    clean["tasks"] = [t for t in tasks if isinstance(t, str)] if isinstance(tasks, list) else []
    if not isinstance(clean.get("code"), (str, type(None))):
        clean["code"] = _UNKNOWN
    return clean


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
        # Fail closed: the file still says whatever it said before, which may be "clear".
        # Remember the miss so _read does not treat that file as the pause.
        with _lock:
            _disk_failed.add(key)
        logger.error("kanban owner-link pause: could not write %s; pause held, file not updated", path)
        try:
            tmp.unlink()
        except OSError:
            pass
        return
    with _lock:
        _disk_failed.discard(key)


def pause_seconds(streak) -> float:
    """The minimum hold for the *streak*-th pause in a row; any bad streak reads as 1 and a large one
    is clamped before the power, so this never raises or burns CPU."""
    try:
        steps = min(max(int(streak), 1), _MAX_STREAK) - 1
    except (ValueError, TypeError, OverflowError):
        steps = 0
    return min(_MAX_PAUSE_S, _MIN_PAUSE_S * (2 ** steps))


def enter_pause(conn, *, code: str, task_ids: list[str], now: Optional[float] = None) -> dict:
    """Start (or extend) the board's pause after owner-link failures; returns the record."""
    now = time.time() if now is None else now
    try:
        previous = _read(conn)
    except Exception:  # health: allow BLE001 -- a bad previous record never stops the new pause
        previous = _unknown_record()
    streak = 1
    if previous is not None:
        if previous.get("state") == "paused":
            streak = previous["streak"]
        elif now - float(previous.get("cleared_at") or 0.0) < _STREAK_RESET_S:
            streak = min(previous["streak"] + 1, _MAX_STREAK)
    tasks = sorted(set(task_ids) | (set(previous.get("tasks") or []) if previous and previous.get("state") == "paused" else set()))
    record = {"state": "paused", "code": str(code), "since": now, "streak": streak, "tasks": tasks,
              "min_seconds": pause_seconds(streak)}
    if previous is not None and _finite_number(previous.get("streak_reset_at")):
        record["streak_reset_at"] = previous["streak_reset_at"]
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
    since = float(record["since"])
    hold = pause_seconds(record["streak"])  # never above _MAX_PAUSE_S
    skewed = since > now + _CLOCK_SKEW_S
    if skewed:
        # Stamped by a clock that was ahead: a hold measured from it would last until the clock
        # catches up (a year, or forever). Count from now, and go straight to the probe, which is
        # the only thing that resumes spawns.
        since = now
        if not dry_run:
            _write(conn, {**record, "since": now})
    elif now - since < hold:
        return held
    key = _key(conn)
    # The hold above is wall time (`since` is persisted). The probe rate is not: a step of the
    # wall clock must not suppress the probe or fire it on every tick.
    probed = time.monotonic()
    with _lock:
        last = _last_probe.get(key)
        if last is not None and probed - last < _PROBE_INTERVAL_S:
            return held
        _last_probe[key] = probed
    try:
        healthy = bool((probe or owner_link_healthy)())
    except Exception:  # health: allow BLE001 -- a probe that raises is an unhealthy owner
        healthy = False
    if not healthy:
        logger.warning("kanban dispatch still paused: gateway owner link unhealthy (%s); no new workers", held)
        if not dry_run:
            # A stalled owner, not a bad card: every card's run of link deaths starts over.
            _write(conn, {**record, "since": since, "streak_reset_at": now})
        return held
    if dry_run:
        return None
    cleared = {"state": "clear", "since": since, "code": record.get("code"), "streak": record["streak"],
               "tasks": [], "cleared_at": now}
    if _finite_number(record.get("streak_reset_at")):
        cleared["streak_reset_at"] = record["streak_reset_at"]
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


def link_death_reset_at(conn) -> float:
    """Run history before this time no longer counts toward a card's link-death streak: the last
    time a health probe found the owner unhealthy (0.0: never; a malformed record: never)."""
    try:
        record = _read(conn)
    except Exception:  # health: allow BLE001 -- unknown history counts in full
        return 0.0
    value = record.get("streak_reset_at") if record else None
    return float(value) if _finite_number(value) else 0.0


def link_deaths_before(conn, task_id: str) -> int:
    """How many of *task_id*'s most recent finished runs, back to the last success or other outcome,
    were owner-link deaths booked without a strike. Counted from the card's own run history, so a
    success (or any non-link outcome) resets it, as does an unhealthy probe (``streak_reset_at``).
    Between two such deaths the board was paused and then cleared by a healthy probe: spawns cannot
    resume otherwise."""
    reset_at = link_death_reset_at(conn)
    count = 0
    rows = conn.execute(
        "SELECT outcome, metadata, ended_at FROM task_runs WHERE task_id = ? AND ended_at IS NOT NULL "
        "ORDER BY id DESC LIMIT ?", (task_id, LINK_DEATH_LIMIT + 1)).fetchall()
    for row in rows:
        try:
            meta = json.loads(row["metadata"] or "{}")
        except (ValueError, TypeError):
            meta = {}
        link_death = isinstance(meta, dict) and (
            meta.get("failure_class") == "infrastructure" or meta.get("link_death_demoted") is True)
        if row["outcome"] != "crashed" or not link_death or float(row["ended_at"] or 0) < reset_at:
            break
        count += 1
    return count
