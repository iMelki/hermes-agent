"""Voice hand-off runs (``tool_profile: "voice"``) on the session-authority path that ``/v1/runs`` uses."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from gateway.platforms.api_server_voice import RUN_TOOL_PROFILES, check_tool_profile, profile_toolsets
from gateway.session_api_turn import admit_api_turn, api_execution, api_turn_toolsets, check_api_turn
from persistence.core.errors import AuthorityRefusal
from tests.fixtures.child_env import hermes_child_env
from tools.deferral import BRIDGE_TOOL_NAMES
from tools.toolsets import TOOLSETS, VOICE_RUN_TOOLS


def _admit(api, sid, **kwargs):
    return admit_api_turn(api, session_id=sid, user_message="hello", conversation_history=[], **kwargs)


def test_a_real_voice_run_cannot_reach_a_shell_and_an_answer_is_bound_to_what_was_shown(tmp_path):
    repo, home, state = Path(__file__).resolve().parents[2], tmp_path / "home", tmp_path / "state"
    home.mkdir()
    state.mkdir()
    env = hermes_child_env(("PATH", "LANG", "TZ", "SYSTEMROOT"))
    env.update(HOME=str(home), USERPROFILE=str(home), HERMES_HOME=str(state), PYTHONPATH=str(repo))
    result = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "fixtures" / "api_voice_peer.py")],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=100, check=False)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    receipt = json.loads((state / "receipt.json").read_text())

    capabilities = receipt["capabilities"]
    assert capabilities["approvals"] == {"mode": "manual", "enforced": True}
    assert capabilities["features"]["run_tool_profiles"] == ["voice"]
    assert capabilities["endpoints"]["run_approvals"]["path"] == "/v1/runs/{run_id}/approvals"

    # Asked for directly or through the deferred-tool bridge, the shell is not there.
    for label in ("voice", "bridge"):
        assert receipt[f"{label}_status"] == "completed"
        assert receipt[f"{label}_tools"], receipt
        assert set(receipt[f"{label}_tools"]) <= set(VOICE_RUN_TOOLS) | BRIDGE_TOOL_NAMES
        assert "'terminal'" in receipt[f"{label}_tool_result"][0]
        assert receipt[f"{label}_victim_survived"]

    # Any other run keeps its tools and waits for a person.
    assert "terminal" in receipt["plain_tools"]
    (shown,) = receipt["listing"]
    assert shown["position"] == 1 and "rm -rf" in shown["command"] and not shown["command_truncated"]
    status, body = receipt["wrong_digest"]
    assert (status, body["error"]["code"], body["current_digest"]) == (409, "approval_head_changed", shown["digest"])
    assert receipt["still_pending"] == [shown]
    assert receipt["right_digest"][0] == 200
    status, body = receipt["replayed_digest"]
    assert (status, body["error"]["code"]) == (409, "approval_not_pending")
    assert receipt["plain_status"] == "completed" and receipt["victim_survived"]


def test_the_profile_is_saved_with_the_queued_run_and_narrows_it_when_it_executes(api, owner):
    _, ref, row = _admit(api, "voice-run", tool_profile="voice")
    check_api_turn(owner, ref, row["payload"])
    settings = row["payload"]["api_turn_v1"]["settings"]
    assert settings["tool_profile"] == "voice"
    token = api_execution.set({"settings": settings})
    try:
        (name,) = api_turn_toolsets({}, ["hermes-api-server"])
    finally:
        api_execution.reset(token)
    assert set(TOOLSETS[name]["tools"]) <= set(VOICE_RUN_TOOLS)


def test_a_plain_run_is_saved_and_executed_as_before(api, owner):
    _, _, row = _admit(api, "plain-run")
    settings = row["payload"]["api_turn_v1"]["settings"]
    assert "tool_profile" not in settings
    token = api_execution.set({"settings": settings})
    try:
        assert api_turn_toolsets({}, ["hermes-api-server"]) == ["hermes-api-server"]
    finally:
        api_execution.reset(token)
    assert api_turn_toolsets({}, ["telegram-tools"]) == ["telegram-tools"]  # a turn that is not an API run


def test_a_queued_run_naming_an_unknown_profile_is_not_executed(api, owner):
    _, ref, row = _admit(api, "voice-tampered", tool_profile="voice")
    payload = json.loads(json.dumps(row["payload"]))
    payload["api_turn_v1"]["settings"]["tool_profile"] = "admin"
    with pytest.raises(AuthorityRefusal, match="invalid_params"):
        check_api_turn(owner, ref, payload)


def test_a_profile_with_nothing_left_gives_no_tools_not_all_of_them(monkeypatch):
    monkeypatch.setattr("tools.toolsets._get_platform_tools", lambda *_a, **_k: {"todo"})
    assert profile_toolsets("voice", {}, ["hermes-api-server"]) == []
    with pytest.raises(ValueError, match="unknown tool_profile"):
        profile_toolsets("admin", {}, ["hermes-api-server"])


@pytest.mark.parametrize("extra, key", [
    ({"session_id": "s1"}, None), ({"previous_response_id": "r1"}, None), ({"if_busy": "steer"}, None), ({}, "chat-1")])
def test_a_voice_run_cannot_join_a_session_that_has_the_full_tools(extra, key):
    message, code, status = check_tool_profile({"input": "hi", "tool_profile": RUN_TOOL_PROFILES[0], **extra}, key)
    assert (code, status) == ("tool_profile_needs_new_session", 400)
    assert "own session" in message
