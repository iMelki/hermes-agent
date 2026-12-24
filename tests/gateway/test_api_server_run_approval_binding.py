"""Approval binding and the "voice" tool profile for /v1/runs.

A console that shows one approval must only ever answer that approval, and a
voice-started run must only get a narrow, read-mostly toolset while approvals
are really enforced. Every refusal here is checked to change nothing.
"""

import hashlib
import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import (
    APIServerAdapter,
    APPROVAL_COMMAND_VIEW_CHARS,
    _approval_digest,
)
from tools import approval as approval_mod
from toolsets import TOOLSETS, VOICE_RUN_TOOLS

FORBIDDEN_VOICE_TOOLS = {
    "terminal", "process",
    "write_file", "patch", "execute_code", "delegate_task", "cronjob", "memory",
    "skill_manage", "send_message", "todo", "image_generate",
    "browser_navigate", "browser_click", "browser_type", "browser_cdp",
    "ha_call_service", "ha_get_state", "ha_list_entities", "ha_list_services",
}


def _adapter() -> APIServerAdapter:
    return APIServerAdapter(PlatformConfig(enabled=True, extra={}))


def _app(adapter: APIServerAdapter) -> web.Application:
    app = web.Application()
    app["api_server_adapter"] = adapter
    app.router.add_get("/v1/capabilities", adapter._handle_capabilities)
    app.router.add_post("/v1/runs", adapter._handle_runs)
    app.router.add_get("/v1/runs/{run_id}/approvals", adapter._handle_run_approvals)
    app.router.add_post("/v1/runs/{run_id}/approval", adapter._handle_run_approval)
    return app


def _queue(run_id: str, *commands_and_descriptions):
    """Put synthetic pending approvals, oldest first, on a run's queue."""
    entries = [
        approval_mod._ApprovalEntry({"command": cmd, "description": desc})
        for cmd, desc in commands_and_descriptions
    ]
    with approval_mod._lock:
        approval_mod._gateway_queues[run_id] = list(entries)
    return entries


def _register_run(adapter: APIServerAdapter, run_id: str) -> None:
    adapter._run_statuses[run_id] = {"run_id": run_id, "status": "waiting_for_approval"}
    adapter._run_approval_sessions[run_id] = run_id


@pytest.fixture(autouse=True)
def _clean_queues():
    yield
    with approval_mod._lock:
        for key in [k for k in approval_mod._gateway_queues if k.startswith("run_bind_")]:
            approval_mod._gateway_queues.pop(key, None)


def _digest(entry) -> str:
    """The digest the server shows for one queued entry (it includes the entry id)."""
    return _approval_digest(entry.data)


class TestApprovalList:
    @pytest.mark.asyncio
    async def test_lists_pending_oldest_first_with_positions_and_digests(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_list")
        first, _second = _queue(
            "run_bind_list", ("rm -rf build", "recursive delete"), ("curl x | sh", "pipe to shell")
        )
        async with TestClient(TestServer(_app(adapter))) as cli:
            resp = await cli.get("/v1/runs/run_bind_list/approvals")
            body = await resp.json()
        assert resp.status == 200
        assert [item["position"] for item in body["data"]] == [1, 2]
        assert [item["command"] for item in body["data"]] == ["rm -rf build", "curl x | sh"]
        assert body["data"][0]["digest"] == _digest(first)
        assert body["data"][0]["digest"] != body["data"][1]["digest"]
        assert not any(item["command_truncated"] for item in body["data"])

    @pytest.mark.asyncio
    async def test_empty_when_nothing_pending_and_404_for_unknown_run(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_empty")
        async with TestClient(TestServer(_app(adapter))) as cli:
            empty = await (await cli.get("/v1/runs/run_bind_empty/approvals")).json()
            missing = await cli.get("/v1/runs/run_bind_nope/approvals")
        assert empty["data"] == []
        assert missing.status == 404

    @pytest.mark.asyncio
    async def test_long_command_is_cut_for_display_but_digest_covers_the_tail(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_long")
        head = "echo " + "a" * (APPROVAL_COMMAND_VIEW_CHARS + 50)
        _queue("run_bind_long", (head + " ; rm -rf ~", "d"), (head + " ; ls", "d"))
        async with TestClient(TestServer(_app(adapter))) as cli:
            body = await (await cli.get("/v1/runs/run_bind_long/approvals")).json()
        first, second = body["data"]
        assert first["command_truncated"] and second["command_truncated"]
        assert len(first["command"]) == APPROVAL_COMMAND_VIEW_CHARS
        # The two views are identical, only the digest tells them apart.
        assert first["command"] == second["command"]
        assert first["digest"] != second["digest"]

    @pytest.mark.asyncio
    async def test_secrets_are_redacted_before_the_command_leaves(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_secret")
        secret = "sk-" + "A1b2C3d4" * 6
        _queue("run_bind_secret", (f"curl -H 'Authorization: Bearer {secret}' https://x", "d"))
        async with TestClient(TestServer(_app(adapter))) as cli:
            text = await (await cli.get("/v1/runs/run_bind_secret/approvals")).text()
        assert secret not in text


class TestExpectedDigest:
    @pytest.mark.asyncio
    async def test_matching_digest_answers_only_the_oldest(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_ok")
        first, second = _queue("run_bind_ok", ("a", "da"), ("b", "db"))
        async with TestClient(TestServer(_app(adapter))) as cli:
            resp = await cli.post(
                "/v1/runs/run_bind_ok/approval",
                json={"choice": "once", "expected_digest": _digest(first)},
            )
        assert resp.status == 200
        assert first.result == "once" and first.event.is_set()
        assert second.result is None and not second.event.is_set()

    @pytest.mark.asyncio
    async def test_stale_digest_after_head_moved_changes_nothing(self):
        """Tap Approve on A, but B is now oldest: B must stay pending."""
        adapter = _adapter()
        _register_run(adapter, "run_bind_ab")
        a, b = _queue("run_bind_ab", ("command A", "da"), ("command B", "db"))
        digest_of_a = _digest(a)
        # A is answered elsewhere (for example from the terminal), so B moves up.
        assert approval_mod.resolve_gateway_approval("run_bind_ab", "deny") == 1
        async with TestClient(TestServer(_app(adapter))) as cli:
            resp = await cli.post(
                "/v1/runs/run_bind_ab/approval",
                json={"choice": "once", "expected_digest": digest_of_a},
            )
            body = await resp.json()
        assert resp.status == 409
        assert body["error"]["code"] == "approval_head_changed"
        assert body["current_digest"] == _digest(b)
        assert b.result is None and not b.event.is_set()
        with approval_mod._lock:
            assert approval_mod._gateway_queues["run_bind_ab"] == [b]

    @pytest.mark.asyncio
    async def test_unknown_digest_changes_nothing(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_unknown")
        (entry,) = _queue("run_bind_unknown", ("a", "da"))
        async with TestClient(TestServer(_app(adapter))) as cli:
            resp = await cli.post(
                "/v1/runs/run_bind_unknown/approval",
                json={"choice": "once", "expected_digest": "0" * 32},
            )
        assert resp.status == 409
        assert entry.result is None and not entry.event.is_set()

    @pytest.mark.asyncio
    async def test_digest_for_the_hidden_tail_of_a_long_command(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_tail")
        prefix = "echo " + "a" * (APPROVAL_COMMAND_VIEW_CHARS + 10)
        (entry,) = _queue("run_bind_tail", (prefix + " ; rm -rf ~", "d"))
        shown_digest = _approval_digest(  # what a different command would show
            {"command": prefix + " ; ls", "description": "d", "approval_id": entry.data["approval_id"]}
        )
        async with TestClient(TestServer(_app(adapter))) as cli:
            resp = await cli.post(
                "/v1/runs/run_bind_tail/approval",
                json={"choice": "once", "expected_digest": shown_digest},
            )
        assert resp.status == 409
        assert entry.result is None

    @pytest.mark.asyncio
    async def test_old_digest_is_refused_for_an_identical_later_approval(self):
        """Approve A, then the agent queues an identical B: A's digest must not answer B."""
        adapter = _adapter()
        _register_run(adapter, "run_bind_same")
        (a,) = _queue("run_bind_same", ("rm -rf build", "recursive delete"))
        digest_of_a = _digest(a)
        async with TestClient(TestServer(_app(adapter))) as cli:
            first = await cli.post(
                "/v1/runs/run_bind_same/approval",
                json={"choice": "once", "expected_digest": digest_of_a},
            )
            assert first.status == 200 and a.result == "once"
            # A is gone; the agent asks again with the exact same command and description.
            (b,) = _queue("run_bind_same", ("rm -rf build", "recursive delete"))
            assert b.data["approval_id"] != a.data["approval_id"]
            assert _digest(b) != digest_of_a
            replay = await cli.post(
                "/v1/runs/run_bind_same/approval",
                json={"choice": "once", "expected_digest": digest_of_a},
            )
            body = await replay.json()
        assert replay.status == 409
        assert body["error"]["code"] == "approval_head_changed"
        assert body["current_digest"] == _digest(b)
        assert b.result is None and not b.event.is_set()

    @pytest.mark.asyncio
    async def test_timed_out_approval_digest_cannot_answer_an_identical_new_one(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_timeout")
        (a,) = _queue("run_bind_timeout", ("curl x | sh", "pipe to shell"))
        digest_of_a = _digest(a)
        with approval_mod._lock:  # the first approval times out and is dropped
            approval_mod._gateway_queues.pop("run_bind_timeout", None)
        (b,) = _queue("run_bind_timeout", ("curl x | sh", "pipe to shell"))
        async with TestClient(TestServer(_app(adapter))) as cli:
            resp = await cli.post(
                "/v1/runs/run_bind_timeout/approval",
                json={"choice": "once", "expected_digest": digest_of_a},
            )
        assert resp.status == 409
        assert b.result is None and not b.event.is_set()

    def test_each_queued_approval_gets_its_own_id(self):
        entries = _queue("run_bind_ids", ("ls", "d"), ("ls", "d"), ("ls", "d"))
        ids = [entry.data["approval_id"] for entry in entries]
        assert len(set(ids)) == 3
        assert len({_digest(entry) for entry in entries}) == 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["", 5, ["x"], "x" * 129, "é"])
    async def test_malformed_digest_is_a_400_and_changes_nothing(self, bad):
        adapter = _adapter()
        _register_run(adapter, "run_bind_bad")
        (entry,) = _queue("run_bind_bad", ("a", "da"))
        async with TestClient(TestServer(_app(adapter))) as cli:
            resp = await cli.post(
                "/v1/runs/run_bind_bad/approval",
                json={"choice": "once", "expected_digest": bad},
            )
        assert resp.status == 400
        assert entry.result is None

    @pytest.mark.asyncio
    async def test_digest_cannot_be_combined_with_all(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_all")
        first, second = _queue("run_bind_all", ("a", "da"), ("b", "db"))
        async with TestClient(TestServer(_app(adapter))) as cli:
            resp = await cli.post(
                "/v1/runs/run_bind_all/approval",
                json={"choice": "once", "all": True, "expected_digest": _digest(first)},
            )
        assert resp.status == 400
        assert first.result is None and second.result is None

    @pytest.mark.asyncio
    async def test_without_digest_behaviour_is_unchanged(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_plain")
        first, second = _queue("run_bind_plain", ("a", "da"), ("b", "db"))
        async with TestClient(TestServer(_app(adapter))) as cli:
            resp = await cli.post("/v1/runs/run_bind_plain/approval", json={"choice": "deny"})
        assert resp.status == 200
        assert first.result == "deny" and second.result is None

    def test_head_check_and_answer_share_one_lock(self):
        """The check sees the same queue the answer then changes."""
        seen = []
        entry = approval_mod._ApprovalEntry({"command": "x", "description": "y"})
        with approval_mod._lock:
            approval_mod._gateway_queues["run_bind_lock"] = [entry]

        def head_matches(data):
            seen.append(data["command"])
            return False

        result = approval_mod.resolve_gateway_approval("run_bind_lock", "once", head_matches=head_matches)
        assert result == approval_mod.APPROVAL_HEAD_MISMATCH
        assert seen == ["x"]
        assert entry.result is None


def _redactor_that_refuses_the_pending_command(command_text: str):
    """A redactor stand-in that fails if it is ever handed the pending command.

    Redaction of the fixed error text in a response body is fine and still runs;
    what must never happen is redacting or hashing the command while answering.
    """
    from agent.redact import redact_sensitive_text as real

    def spy(value, *args, **kwargs):
        if command_text in str(value):
            raise AssertionError("the pending command was redacted while an approval was answered")
        return real(value, *args, **kwargs)

    return spy


class TestDigestComputedOnce:
    def test_digest_is_stored_when_the_entry_is_created(self):
        (entry,) = _queue("run_bind_stored", ("echo hi", "d"))
        stored = entry.data["approval_digest"]
        assert stored == _approval_digest({"command": "echo hi", "description": "d", "approval_id": entry.data["approval_id"]})
        assert _approval_digest(entry.data) == stored

    @pytest.mark.asyncio
    async def test_resolving_does_no_redaction_work(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_noredact")
        (entry,) = _queue("run_bind_noredact", ("rm -rf build", "recursive delete"))
        digest = _digest(entry)

        forbidden = _redactor_that_refuses_the_pending_command("rm -rf build")

        async with TestClient(TestServer(_app(adapter))) as cli:
            with patch("agent.redact.redact_sensitive_text", forbidden), \
                    patch("gateway.platforms.api_server.redact_sensitive_text", forbidden):
                resp = await cli.post(
                    "/v1/runs/run_bind_noredact/approval",
                    json={"choice": "once", "expected_digest": digest},
                )
        assert resp.status == 200
        assert entry.result == "once"

    @pytest.mark.asyncio
    async def test_mismatch_path_does_no_redaction_work_either(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_noredact2")
        (entry,) = _queue("run_bind_noredact2", ("secret-command-text", "da"))
        forbidden = _redactor_that_refuses_the_pending_command("secret-command-text")

        async with TestClient(TestServer(_app(adapter))) as cli:
            with patch("agent.redact.redact_sensitive_text", forbidden), \
                    patch("gateway.platforms.api_server.redact_sensitive_text", forbidden):
                resp = await cli.post(
                    "/v1/runs/run_bind_noredact2/approval",
                    json={"choice": "once", "expected_digest": "0" * 32},
                )
        assert resp.status == 409
        assert entry.result is None

    @pytest.mark.asyncio
    async def test_a_200000_character_command_is_answered_promptly_and_holds_the_lock_briefly(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_huge")
        huge = "echo " + "x" * 200_000
        (entry,) = _queue("run_bind_huge", (huge, "very long"))  # redaction happens here, once
        digest = _digest(entry)
        # The queue lock is held only for a stored-value comparison.
        started = time.perf_counter()
        seen = []
        result = approval_mod.resolve_gateway_approval(
            "run_bind_huge", "once", head_matches=lambda data: seen.append(1) or data["approval_digest"] == "nope"
        )
        assert result == approval_mod.APPROVAL_HEAD_MISMATCH and seen == [1]
        assert time.perf_counter() - started < 0.05
        async with TestClient(TestServer(_app(adapter))) as cli:
            started = time.perf_counter()
            resp = await cli.post(
                "/v1/runs/run_bind_huge/approval",
                json={"choice": "once", "expected_digest": digest},
            )
            elapsed = time.perf_counter() - started
        assert resp.status == 200 and entry.result == "once"
        assert elapsed < 1.0


class TestListingDoesNoRedaction:
    """GET /approvals returns the redacted command stored at enqueue; it redacts nothing itself."""

    def test_redacted_command_is_stored_when_the_entry_is_created(self):
        (entry,) = _queue("run_bind_stored_cmd", ("curl -H 'Authorization: Bearer sk-abcdefghijklmnopqrstuvwxyz0123456789' x", "d"))
        stored = entry.data["approval_command"]
        assert "sk-abcdefghijklmnopqrstuvwxyz0123456789" not in stored
        assert stored != entry.data["command"]
        # The digest covers the stored (redacted) text.
        assert entry.data["approval_digest"] == approval_mod.compute_approval_digest(
            entry.data, redacted_command=stored
        )

    @pytest.mark.asyncio
    async def test_listing_calls_no_redactor(self):
        adapter = _adapter()
        _register_run(adapter, "run_bind_list_spy")
        (entry,) = _queue("run_bind_list_spy", ("rm -rf listed-command-text", "recursive delete"))
        forbidden = _redactor_that_refuses_the_pending_command("rm -rf listed-command-text")

        async with TestClient(TestServer(_app(adapter))) as cli:
            with patch("agent.redact.redact_sensitive_text", forbidden), \
                    patch("gateway.platforms.api_server.redact_sensitive_text", forbidden):
                resp = await cli.get("/v1/runs/run_bind_list_spy/approvals")
                body = await resp.json()
        assert resp.status == 200
        assert body["data"][0]["command"] == "rm -rf listed-command-text"
        assert body["data"][0]["digest"] == _digest(entry)

    @pytest.mark.asyncio
    async def test_a_long_token_followed_by_a_credential_keyword_is_listed_promptly(self):
        """The shape that makes a credential regex slow must cost the list call nothing."""
        adapter = _adapter()
        _register_run(adapter, "run_bind_list_slow")
        slow = "echo " + "a" * 20_000 + " password="
        # The real redactor takes many seconds on this text. That cost belongs
        # to the agent thread when the entry is created, so the queue is built
        # with a cheap stand-in; the listing below runs with the real redactor
        # and must still answer at once because it only reads the stored copy.
        with patch("agent.redact.redact_sensitive_text", lambda value, *a, **k: str(value)):
            (entry,) = _queue("run_bind_list_slow", (slow, "long token"))
        async with TestClient(TestServer(_app(adapter))) as cli:
            started = time.perf_counter()
            resp = await cli.get("/v1/runs/run_bind_list_slow/approvals")
            body = await resp.json()
            elapsed = time.perf_counter() - started
        assert resp.status == 200
        assert elapsed < 0.5
        assert body["data"][0]["command_truncated"] is True
        assert body["data"][0]["digest"] == _digest(entry)


class TestApprovalEventDigest:
    def test_digest_is_stable_and_covers_command_and_description(self):
        base = {"command": "ls", "description": "list", "approval_id": 7}
        assert _approval_digest(base) == _approval_digest(dict(base))
        assert _approval_digest(base) != _approval_digest({**base, "command": "ls -a"})
        assert _approval_digest(base) != _approval_digest({**base, "description": "other"})
        assert _approval_digest(base) != _approval_digest({**base, "approval_id": 8})
        payload = json.dumps(["ls", "list", 7], ensure_ascii=False, separators=(",", ":"))
        assert _approval_digest(base) == hashlib.sha256(payload.encode()).hexdigest()[:32]


class TestVoiceProfile:
    @pytest.mark.asyncio
    async def test_unknown_profile_is_refused_and_starts_no_run(self):
        adapter = _adapter()
        async with TestClient(TestServer(_app(adapter))) as cli:
            for bad in ("admin", "", 7, ["voice"]):
                resp = await cli.post("/v1/runs", json={"input": "hi", "tool_profile": bad})
                body = await resp.json()
                assert resp.status == 400
                assert body["error"]["code"] == "unknown_tool_profile"
        assert adapter._run_statuses == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "mode, bypass",
        [("off", False), ("smart", False), ("manual", True)],
    )
    async def test_refused_unless_approvals_are_enforced(self, mode, bypass):
        adapter = _adapter()
        with patch("tools.approval._get_approval_mode", return_value=mode), \
                patch("tools.approval.is_approval_bypass_active", return_value=bypass), \
                patch.object(adapter, "_create_agent") as create:
            async with TestClient(TestServer(_app(adapter))) as cli:
                resp = await cli.post("/v1/runs", json={"input": "hi", "tool_profile": "voice"})
                body = await resp.json()
        assert resp.status == 409
        assert body["error"]["code"] == "approvals_not_enforced"
        create.assert_not_called()
        assert adapter._run_statuses == {}

    @pytest.mark.asyncio
    async def test_empty_toolset_is_refused(self):
        adapter = _adapter()
        with patch("tools.approval._get_approval_mode", return_value="manual"), \
                patch("tools.approval.is_approval_bypass_active", return_value=False), \
                patch.object(adapter, "_voice_toolset_name", return_value=None), \
                patch.object(adapter, "_create_agent") as create:
            async with TestClient(TestServer(_app(adapter))) as cli:
                resp = await cli.post("/v1/runs", json={"input": "hi", "tool_profile": "voice"})
                body = await resp.json()
        assert resp.status == 409
        assert body["error"]["code"] == "voice_toolset_unavailable"
        create.assert_not_called()

    @pytest.mark.asyncio
    async def test_enforced_voice_run_gets_only_the_narrowed_toolset(self):
        adapter = _adapter()
        ready = threading.Event()
        agent = MagicMock()
        agent.run_conversation.side_effect = lambda **_: (ready.set(), {"final_response": "ok"})[1]
        agent.session_prompt_tokens = agent.session_completion_tokens = agent.session_total_tokens = 0
        with patch("tools.approval._get_approval_mode", return_value="manual"), \
                patch("tools.approval.is_approval_bypass_active", return_value=False), \
                patch.object(adapter, "_voice_toolset_name", return_value="hermes-voice-test"), \
                patch.object(adapter, "_create_agent", return_value=agent) as create:
            async with TestClient(TestServer(_app(adapter))) as cli:
                resp = await cli.post("/v1/runs", json={"input": "hi", "tool_profile": "voice"})
                assert resp.status == 202
                assert await _wait(ready)
        assert create.call_args.kwargs["enabled_toolsets_override"] == ["hermes-voice-test"]

    @pytest.mark.asyncio
    async def test_plain_run_keeps_platform_toolsets(self):
        adapter = _adapter()
        ready = threading.Event()
        agent = MagicMock()
        agent.run_conversation.side_effect = lambda **_: (ready.set(), {"final_response": "ok"})[1]
        agent.session_prompt_tokens = agent.session_completion_tokens = agent.session_total_tokens = 0
        with patch.object(adapter, "_create_agent", return_value=agent) as create:
            async with TestClient(TestServer(_app(adapter))) as cli:
                resp = await cli.post("/v1/runs", json={"input": "hi"})
                assert resp.status == 202
                assert await _wait(ready)
        assert create.call_args.kwargs["enabled_toolsets_override"] is None

    def test_voice_toolset_excludes_writes_browser_jobs_and_home_assistant(self):
        assert not FORBIDDEN_VOICE_TOOLS & set(VOICE_RUN_TOOLS)
        assert not FORBIDDEN_VOICE_TOOLS & set(TOOLSETS["hermes-voice"]["tools"])
        assert TOOLSETS["hermes-voice"]["includes"] == []

    def test_resolved_voice_tool_list_has_no_shell_or_process_tool(self):
        """What the agent is actually given under the voice profile, resolved the way it is at start."""
        from model_tools import get_tool_definitions

        adapter = _adapter()
        with patch("gateway.run._load_gateway_config", return_value={}), \
                patch("hermes_cli.tools_config._get_platform_tools", return_value={"hermes-api-server"}):
            name = adapter._voice_toolset_name()
        assert name
        given = {
            tool["function"]["name"]
            for tool in get_tool_definitions(enabled_toolsets=[name], quiet_mode=True)
        }
        assert given  # the file and skill tools are really there
        assert not given & {"terminal", "process"}
        assert not given & FORBIDDEN_VOICE_TOOLS
        assert given <= set(VOICE_RUN_TOOLS)

    def test_a_terminal_call_is_refused_under_the_voice_profile(self):
        """The agent loop refuses any call whose name is not in the tools it was given."""
        from types import SimpleNamespace

        from model_tools import get_tool_definitions
        from run_agent import AIAgent

        adapter = _adapter()
        with patch("gateway.run._load_gateway_config", return_value={}), \
                patch("hermes_cli.tools_config._get_platform_tools", return_value={"hermes-api-server"}):
            name = adapter._voice_toolset_name()
        # Same derivation as agent init: the names of the tool definitions it was given.
        valid = {tool["function"]["name"] for tool in get_tool_definitions(enabled_toolsets=[name], quiet_mode=True)}
        repair = AIAgent._repair_tool_call.__get__(SimpleNamespace(valid_tool_names=valid), AIAgent)
        for called in ("terminal", "process", "Terminal_tool", "ProcessTool"):
            assert called not in valid
            # The loop treats a name that is neither valid nor repairable as an invalid call.
            assert repair(called) is None, called

    @pytest.mark.asyncio
    async def test_the_real_create_agent_applies_the_voice_toolset(self):
        """POST /v1/runs with the voice profile reaches AIAgent with only the voice toolset.

        Nothing about the agent factory is mocked except the agent class and the
        config readers, so a change that stops ``_create_agent`` applying the
        narrowed toolset (or stops the handler passing it) fails here.
        """
        from model_tools import get_tool_definitions

        adapter = _adapter()
        ready = threading.Event()
        built = {}

        class FakeAgent:
            def __init__(self, **kwargs):
                built.update(kwargs)
                self.session_prompt_tokens = self.session_completion_tokens = self.session_total_tokens = 0

            def run_conversation(self, **_):
                ready.set()
                return {"final_response": "ok"}

        with patch("tools.approval._get_approval_mode", return_value="manual"), \
                patch("tools.approval.is_approval_bypass_active", return_value=False), \
                patch("gateway.run._load_gateway_config", return_value={}), \
                patch("hermes_cli.tools_config._get_platform_tools", return_value={"hermes-api-server"}), \
                patch("gateway.run._resolve_runtime_agent_kwargs", return_value={}), \
                patch("gateway.run._resolve_gateway_model", return_value="m"), \
                patch("gateway.run._current_max_iterations", return_value=3), \
                patch("gateway.run.GatewayRunner._load_reasoning_config", return_value=None), \
                patch("gateway.run.GatewayRunner._load_fallback_model", return_value=None), \
                patch.object(adapter, "_ensure_session_db", return_value=None), \
                patch("run_agent.AIAgent", FakeAgent):
            async with TestClient(TestServer(_app(adapter))) as cli:
                resp = await cli.post("/v1/runs", json={"input": "hi", "tool_profile": "voice"})
                assert resp.status == 202
                assert await _wait(ready)

        toolsets = built["enabled_toolsets"]
        assert len(toolsets) == 1 and toolsets[0].startswith("hermes-voice-")
        given = {t["function"]["name"] for t in get_tool_definitions(enabled_toolsets=toolsets, quiet_mode=True)}
        assert given and given <= set(VOICE_RUN_TOOLS)
        assert not given & ({"terminal", "process"} | FORBIDDEN_VOICE_TOOLS)

    @pytest.mark.asyncio
    async def test_a_plain_run_through_the_real_create_agent_keeps_platform_toolsets(self):
        adapter = _adapter()
        ready = threading.Event()
        built = {}

        class FakeAgent:
            def __init__(self, **kwargs):
                built.update(kwargs)
                self.session_prompt_tokens = self.session_completion_tokens = self.session_total_tokens = 0

            def run_conversation(self, **_):
                ready.set()
                return {"final_response": "ok"}

        with patch("gateway.run._load_gateway_config", return_value={}), \
                patch("hermes_cli.tools_config._get_platform_tools", return_value={"hermes-api-server", "web"}), \
                patch("gateway.run._resolve_runtime_agent_kwargs", return_value={}), \
                patch("gateway.run._resolve_gateway_model", return_value="m"), \
                patch("gateway.run._current_max_iterations", return_value=3), \
                patch("gateway.run.GatewayRunner._load_reasoning_config", return_value=None), \
                patch("gateway.run.GatewayRunner._load_fallback_model", return_value=None), \
                patch.object(adapter, "_ensure_session_db", return_value=None), \
                patch("run_agent.AIAgent", FakeAgent):
            async with TestClient(TestServer(_app(adapter))) as cli:
                resp = await cli.post("/v1/runs", json={"input": "hi"})
                assert resp.status == 202
                assert await _wait(ready)
        assert built["enabled_toolsets"] == ["hermes-api-server", "web"]

    def test_registered_toolset_only_removes_tools_never_adds(self):
        adapter = _adapter()
        platform_tools = {"hermes-api-server"}
        with patch("gateway.run._load_gateway_config", return_value={}), \
                patch("hermes_cli.tools_config._get_platform_tools", return_value=platform_tools):
            name = adapter._voice_toolset_name()
        assert name and name.startswith("hermes-voice-")
        assert set(TOOLSETS[name]["tools"]) == set(VOICE_RUN_TOOLS)

        # A platform that only enables web tools yields only web tools.
        with patch("gateway.run._load_gateway_config", return_value={}), \
                patch("hermes_cli.tools_config._get_platform_tools", return_value={"web"}):
            narrowed = adapter._voice_toolset_name()
        assert narrowed != name  # different list, different cache key
        assert set(TOOLSETS[narrowed]["tools"]) == {"web_search", "web_extract"}

        # Nothing enabled that the profile allows -> no toolset.
        with patch("gateway.run._load_gateway_config", return_value={}), \
                patch("hermes_cli.tools_config._get_platform_tools", return_value={"todo"}):
            assert adapter._voice_toolset_name() is None


class TestCapabilities:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "mode, bypass, enforced",
        [("manual", False, True), ("manual", True, False), ("smart", False, False), ("off", False, False)],
    )
    async def test_advertises_the_contract_and_the_real_approval_state(self, mode, bypass, enforced):
        adapter = _adapter()
        with patch("tools.approval._get_approval_mode", return_value=mode), \
                patch("tools.approval.is_approval_bypass_active", return_value=bypass):
            async with TestClient(TestServer(_app(adapter))) as cli:
                body = await (await cli.get("/v1/capabilities")).json()
        assert body["approvals"] == {"mode": mode, "enforced": enforced}
        features = body["features"]
        assert features["run_pending_approvals"] is True
        assert features["approval_expected_digest"] is True
        assert features["run_tool_profiles"] == ["voice"]


async def _wait(event: threading.Event, seconds: float = 3.0) -> bool:
    import asyncio

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, event.wait, seconds)
