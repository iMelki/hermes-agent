"""Owner-link crash booking extracted from ``kanban_db_dispatch`` (#2929).

The dispatcher file is already past the line cap, so this change's booking lives here.
The dispatcher keeps same-named wrappers. Each helper late-imports ``kanban_db`` so
``kanban_db_dispatch`` can finish loading before this module asks for it.
"""
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from hermes_cli.kanban_db_dispatch import _CrashSweep, _DeadWorker

# Owner loss reasons that name no cause: every managed worker that raised anything at all reports
# ``managed_worker_failed``. Identical generic text across cards is not evidence of one root cause.
_GENERIC_LOSS_REASONS = frozenset({"managed_worker_failed", "managed_worker_lost"})


def crash_error_class(dead: _DeadWorker) -> Optional[str]:
    """The structured class a crash is grouped by for the systemic breaker, or None (#2929).

    Only structured evidence counts: a specific owner ``worker_lost`` reason code
    (``worker_lost:<reason>``) or a terminating signal (``signal:<n>``). Generic text (a bare
    exit code, ``managed_worker_failed``) has no class and never trips the systemic breaker;
    the card's own failure budget still applies to it."""
    lost = dead.event_payload.get("worker_lost")
    if isinstance(lost, dict):
        reason = lost.get("reason")
        if isinstance(reason, str) and reason and reason not in _GENERIC_LOSS_REASONS:
            return f"worker_lost:{reason}"
    if dead.kind == "signaled" and isinstance(dead.code, int):
        return f"signal:{dead.code}"
    return None


def demote_repeat_link_death(conn: sqlite3.Connection, task_id: str, pid: int, dead: _DeadWorker) -> None:
    """After ``LINK_DEATH_LIMIT`` owner-link deaths in a row on one card, book the next as an ordinary crash.

    A card whose own request makes the owner close the link (a frame over the 8 MB limit, an
    owner-side handler bug) dies the same way every run. Booked as infrastructure each time it would
    never take a strike, and every death pauses the whole board again (#2929 review). Board-wide owner
    stalls stay strike-free: an unhealthy probe, or any other outcome on the card, starts the count over
    (``kanban_owner_link_pause.link_deaths_before``)."""
    from hermes_cli import kanban_db as _kb
    from hermes_cli.kanban_owner_link_pause import LINK_DEATH_LIMIT, link_deaths_before
    try:
        prior = link_deaths_before(conn, task_id)
    except Exception:  # health: allow BLE001 -- no history means the death stays infrastructure
        _kb._log.exception("kanban dispatch: could not read %s's owner-link death history", task_id)
        return
    if prior < LINK_DEATH_LIMIT:
        return
    code = dead.infrastructure
    dead.infrastructure = None
    for key in ("failure_class", "failure_code"):
        dead.event_payload.pop(key, None)
    dead.event_payload["link_death_demoted"] = True
    dead.event_payload["link_death_code"] = code
    dead.error_text = (f"{dead.error_text} [owner-link death #{prior + 1} in a row on this card: "
                       f"counted as an ordinary crash]")
    _kb._log.error(
        "kanban dispatch: card %s died on the gateway owner link %d times in a row with a healthy owner in "
        "between (%s, pid %s); booking this death as an ordinary crash (a strike) and not pausing the board.",
        task_id, prior + 1, code, pid)



def account_crashes(conn: sqlite3.Connection, crash_details: list) -> list[str]:
    """Count each crash against the breaker; returns the task ids it tripped.

    Protocol violations get a BOUNDED violation-only budget independent of
    ``consecutive_failures`` (per-task ``max_retries`` takes precedence);
    systemic same-error crashes (>= 3 identical fingerprints this tick) and
    terminal provider errors (credential revoked, model gone — a retry cannot
    heal them) trip immediately.
    """
    from hermes_cli import kanban_db as _kb
    from hermes_cli import kanban_db_dispatch as _dispatch
    _record_task_failure = _dispatch._record_task_failure
    _protocol_violation_streak = _dispatch._protocol_violation_streak
    _PROTOCOL_VIOLATION_FAILURE_LIMIT = _dispatch._PROTOCOL_VIOLATION_FAILURE_LIMIT
    _crash_error_class = crash_error_class
    auto_blocked: list[str] = []
    class_counts: dict[str, int] = {}
    for _, _, _, dead in crash_details:
        if dead.infrastructure:
            continue
        error_class = _crash_error_class(dead)
        if error_class is not None:
            class_counts[error_class] = class_counts.get(error_class, 0) + 1
    for tid, pid, claimer, dead in crash_details:
        error_text = dead.error_text
        if dead.infrastructure:
            # The gateway owner failed the link, not the card: no strike, no trip. The board-wide
            # pause (detect_crashed_workers) holds the respawn until the owner is healthy again.
            _record_task_failure(
                conn, tid,
                error=error_text,
                outcome="crashed",
                release_claim=False,
                end_run=False,
                infrastructure=True,
                event_payload_extra={"pid": pid, "claimer": claimer, "failure_class": "infrastructure",
                                     "failure_code": dead.infrastructure},
            )
            continue
        if dead.protocol_violation:
            streak = _protocol_violation_streak(conn, tid)
            trow = conn.execute("SELECT max_retries FROM tasks WHERE id = ?", (tid,)).fetchone()
            if trow is None:
                continue  # task deleted mid-loop
            task_override = _kb._row_get(trow, "max_retries")
            violation_limit = (
                int(task_override) if task_override is not None else _PROTOCOL_VIOLATION_FAILURE_LIMIT
            )
            if streak < violation_limit:
                # Below budget: already back at ``ready`` with the error stamped.
                # No ``_record_task_failure`` — must not consume the unified budget.
                continue
            # ``force_trip``: the decision (incl. per-task ``max_retries``) was
            # already made against the violation streak above.
            tripped = _record_task_failure(
                conn, tid,
                error=error_text,
                outcome="crashed",
                failure_limit=violation_limit,
                force_trip=True,
                release_claim=False,
                end_run=False,
                event_payload_extra={
                    "pid": pid,
                    "claimer": claimer,
                    "protocol_violations": streak,
                    "protocol_violation_limit": violation_limit,
                },
            )
        elif dead.terminal_provider:
            # A retry cannot heal a revoked credential or a missing model, so
            # the whole ``failure_limit`` budget would be spent on identical
            # failures. ``force_trip`` blocks now, sticky: ``recompute_ready``
            # must not auto-resume it before the operator fixes the provider.
            tripped = _record_task_failure(
                conn, tid,
                error=error_text,
                outcome="crashed",
                force_trip=True,
                release_claim=False,
                end_run=False,
                event_payload_extra={"pid": pid, "claimer": claimer, "terminal_provider": True},
            )
        else:
            error_class = _crash_error_class(dead)
            is_systemic = error_class is not None and class_counts.get(error_class, 0) >= 3
            extra = {"pid": pid, "claimer": claimer}
            if is_systemic:
                # Trips at 1, below any ``failure_limit``: hold it for an operator.
                extra["sticky"] = True
                extra["error_class"] = error_class
            tripped = _record_task_failure(
                conn, tid,
                error=error_text,
                outcome="crashed",
                failure_limit=1 if is_systemic else None,
                release_claim=False,
                end_run=False,
                event_payload_extra=extra,
            )
        if tripped:
            auto_blocked.append(tid)
    return auto_blocked


def pause_for_owner_link(conn: sqlite3.Connection, sweep: _CrashSweep) -> None:
    """Pause the board's new spawns and raise the alert for owner-link worker deaths (#2929).

    The alert: an ERROR log line naming the code, cards and pause length, plus a durable
    ``dispatch_paused`` event on each affected card (read by board tails and the operator's
    kanban death watcher); while paused, ``DispatchResult.owner_link_paused`` feeds the
    dispatcher-stuck warning (``describe_suppression``) and the dispatch-tick hook."""
    from hermes_cli import kanban_db as _kb
    from hermes_cli import kanban_owner_link_pause as pause
    codes = sorted({dead.infrastructure for tid, _p, _c, dead in sweep.crash_details
                    if dead.infrastructure and tid in sweep.infrastructure})
    code = codes[0] if len(codes) == 1 else "mixed"
    try:
        record = pause.enter_pause(conn, code=code, task_ids=list(sweep.infrastructure))
    except Exception:  # health: allow BLE001 -- the cards are already requeued; log loudly
        _kb._log.exception("kanban dispatch: could not record the owner-link pause")
        record = {"code": code, "streak": 1, "min_seconds": pause.pause_seconds(1)}
    _kb._log.error(
        "kanban dispatch PAUSED: %d managed worker(s) lost the gateway owner link (%s): %s. "
        "Requeued without a strike; no new workers spawn on this board for at least %.0fs and "
        "until the gateway answers its handshake again (pause #%d in a row).",
        len(sweep.infrastructure), ", ".join(codes) or code, ", ".join(sweep.infrastructure),
        record.get("min_seconds", 0), int(record.get("streak") or 1),
    )
    try:
        with _kb.write_txn(conn):
            for tid in sweep.infrastructure:
                _kb._append_event(conn, tid, "dispatch_paused", {
                    "failure_class": "infrastructure", "failure_code": code,
                    "min_seconds": record.get("min_seconds"), "streak": record.get("streak"),
                })
    except Exception:  # health: allow BLE001 -- the log line above already raised the alert
        _kb._log.exception("kanban dispatch: could not append dispatch_paused events")
