"""Regression coverage for cache recovery after an inactivity timeout (#26)."""

import inspect
import sys
import threading
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))


def _make_runner():
    from gateway.run import GatewayRunner

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._agent_cache = {}
    runner._agent_cache_lock = threading.Lock()
    runner._running_agents = {}
    return runner


def test_inactivity_timeout_evicts_only_the_timed_out_session_cache_entry():
    """The next turn must rebuild instead of inheriting the timeout interrupt."""
    runner = _make_runner()
    timed_out_agent = object()
    unaffected_agent = object()
    runner._agent_cache["discord:timed-out"] = (timed_out_agent, "sig-a")
    runner._agent_cache["discord:unaffected"] = (unaffected_agent, "sig-b")

    runner._evict_cached_agent("discord:timed-out")

    assert "discord:timed-out" not in runner._agent_cache
    assert runner._agent_cache["discord:unaffected"][0] is unaffected_agent


def test_gateway_timeout_result_interrupts_then_evicts_only_that_session(monkeypatch):
    """The inactivity-timeout result interrupts the agent first, then evicts only its
    session's cached agent; other sessions keep theirs (#7130's failure rule untouched)."""
    import gateway.run as gateway_run
    from types import SimpleNamespace

    runner = _make_runner()
    timed_out_agent = object()
    other_agent = object()
    runner._agent_cache["discord:timed-out"] = (timed_out_agent, "sig-a")
    runner._agent_cache["discord:other"] = (other_agent, "sig-b")
    order = []

    def fake_interrupt(agent, reason, **_kwargs):
        assert agent is timed_out_agent
        assert reason == gateway_run._INTERRUPT_REASON_TIMEOUT
        # The cache entry is still present when the interrupt is requested.
        assert "discord:timed-out" in runner._agent_cache
        order.append("interrupt")

    real_evict = runner._evict_cached_agent

    def tracking_evict(session_key, *args, **kwargs):
        order.append(("evict", session_key))
        return real_evict(session_key, *args, **kwargs)

    monkeypatch.setattr(gateway_run, "request_hard_interrupt", fake_interrupt)
    monkeypatch.setattr(runner, "_evict_cached_agent", tracking_evict)
    worker = SimpleNamespace(agent_timeout=600.0, agent_warning=300.0)
    turn_ctx = SimpleNamespace(
        session_key="discord:timed-out",
        result_holder=[None],
        tools_holder=[None],
        agent_holder=[timed_out_agent],
    )

    result = runner._run_agent_timeout_result(worker, turn_ctx)

    assert result["failed"] is True
    assert order == ["interrupt", ("evict", "discord:timed-out")]
    assert "discord:timed-out" not in runner._agent_cache
    assert runner._agent_cache["discord:other"][0] is other_agent
