"""A cap on the provider requests one agent may send, for bounded proof runs (``hermes_cli.oneshot``)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ProviderAttempts:
    """The requests ``agent`` sent (``events``) and those stopped before dispatch (``blocked``)."""

    agent: Any
    limit: int
    blocked: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)


_active: ProviderAttempts | None = None


@contextmanager
def limit_provider_attempts(agent: Any, limit: int) -> Iterator[ProviderAttempts]:
    """Hold ``agent`` to ``limit`` provider requests inside the block."""
    global _active
    if _active is not None:
        raise RuntimeError("a bounded proof is already running in this process")
    _active = ProviderAttempts(agent, limit)
    try:
        yield _active
    finally:
        _active = None


def record_provider_attempt(agent: Any) -> None:
    """Record one request right before dispatch, or fail closed once the limit is spent. Does nothing
    for an agent without a limit."""
    attempts = _active
    if attempts is None or attempts.agent is not agent:
        return
    if len(attempts.events) >= attempts.limit:
        attempts.blocked += 1
        raise RuntimeError("bounded proof provider-attempt limit reached before request dispatch")
    attempts.events.append({
        "sequence": len(attempts.events) + 1,
        "type": "provider_attempt",
        "provider": agent.provider,
        "model": agent.model,
        "api_mode": agent.api_mode,
    })
