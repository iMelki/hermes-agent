"""Voice hand-off contract of ``/v1/runs``: a read-only run, and an answer bound to the approval shown.

A voice console starts a run with ``tool_profile: "voice"``. The run gets only read-only research tools the
platform already enables, and only while dangerous commands really wait for a person. The console lists what a
run waits on (``GET /v1/runs/{run_id}/approvals``) and answers with the ``digest`` it showed
(``expected_digest``), so its answer can never land on a different approval.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

RUN_TOOL_PROFILES = ("voice",)
# Longest command / description the list returns in full. A longer command is cut for display only: its digest
# covers every character, and ``command_truncated`` tells the client to refuse to approve it.
APPROVAL_COMMAND_VIEW_CHARS = 4000
APPROVAL_DESCRIPTION_VIEW_CHARS = 1000
APPROVAL_DIGEST_MAX_CHARS = 128

FEATURE_FLAGS = {
    "run_pending_approvals": True, "approval_expected_digest": True, "run_tool_profiles": list(RUN_TOOL_PROFILES)}


# --- The narrowed run ------------------------------------------------------------------------------------------------

def approvals_enforced() -> bool:
    """True only when dangerous commands wait for a person: ``approvals.mode: manual`` and no bypass
    (``--yolo``, ``/yolo``, ``mode: off``). ``smart`` lets a model answer, so it does not count."""
    from approval.context import _get_approval_mode
    from approval.gate import is_approval_bypass_active
    return _get_approval_mode() == "manual" and not is_approval_bypass_active()


def approvals_capability() -> dict[str, Any]:
    try:
        from approval.context import _get_approval_mode
        return {"mode": _get_approval_mode(), "enforced": approvals_enforced()}
    except Exception:
        # Unknown means not enforced, so a client that needs approvals refuses to hand work over.
        logger.warning("approval state unreadable; reporting approvals as not enforced", exc_info=True)
        return {"mode": "unknown", "enforced": False}


def voice_toolset_name(user_config: dict[str, Any]) -> Optional[str]:
    """Register and return the toolset of a ``voice`` run, or None when no voice tool is enabled.

    The tools are the ``VOICE_RUN_TOOLS`` that *user_config* already enables for the API server, so the profile
    only ever removes tools. The name carries a hash of the list, because tool definitions are cached by name."""
    from tools.toolsets import VOICE_RUN_TOOLS, _get_platform_tools, create_custom_toolset, resolve_toolset
    configured = {tool for toolset in _get_platform_tools(user_config, "api_server") for tool in resolve_toolset(toolset)}
    tools = [tool for tool in VOICE_RUN_TOOLS if tool in configured]
    if not tools:
        return None
    name = "hermes-voice-" + hashlib.sha256(",".join(tools).encode("utf-8")).hexdigest()[:12]
    create_custom_toolset(name, "Voice-started run: read-only research tools only (no shell, no writes)", tools=tools)
    return name


def profile_toolsets(tool_profile: Optional[str], user_config: dict[str, Any], default: Any) -> Any:
    """The toolsets of a turn: *default*, or the narrowed ones when *tool_profile* asks for them. With nothing
    left to narrow to, the turn gets no tools; it never falls back to the full set."""
    if tool_profile is None:
        return default
    if tool_profile not in RUN_TOOL_PROFILES:
        raise ValueError(f"unknown tool_profile {tool_profile!r}")
    name = voice_toolset_name(user_config)
    return [name] if name else []


def check_tool_profile(body: dict[str, Any], gateway_session_key: Optional[str]) -> Optional[tuple[str, str, int]]:
    """``(message, code, status)`` refusing this run's ``tool_profile``, or None. Runs before anything is
    created, so a refused request leaves no run behind."""
    tool_profile = body.get("tool_profile")
    if tool_profile is None:
        return None
    if not isinstance(tool_profile, str) or tool_profile not in RUN_TOOL_PROFILES:
        return ("Unknown tool_profile; expected one of: " + ", ".join(RUN_TOOL_PROFILES), "unknown_tool_profile", 400)
    # An existing session can be busy with, or owned by, a turn that has the full tools; text sent there would
    # run with them. A narrowed run therefore always starts its own session.
    if gateway_session_key or any(body.get(key) for key in ("session_id", "previous_response_id", "if_busy")):
        return ("A run with a tool_profile starts its own session and cannot continue another one",
                "tool_profile_needs_new_session", 400)
    if not approvals_enforced():
        return ("tool_profile 'voice' needs approvals.mode 'manual' with no bypass active", "approvals_not_enforced", 409)
    from gateway.run import _load_gateway_config
    if voice_toolset_name(_load_gateway_config()) is None:
        return ("None of the voice tools are enabled for the api_server platform", "voice_toolset_unavailable", 409)
    return None


# --- Answering only the approval that was shown ----------------------------------------------------------------------

def approval_digest(data: dict[str, Any]) -> str:
    """Fingerprint of one pending approval as a client is shown it: its whole redacted command, its description
    and its own request id, so an identical command queued later has a different digest."""
    payload = json.dumps(
        [str(data.get("command") or ""), str(data.get("description") or ""),
         str(data.get("request_id") or data.get("prompt_id") or "")],
        ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def _approval_event_choices(*, smart_denied: bool, allow_session: bool, allow_permanent: bool) -> list[str]:
    if smart_denied or not allow_session:
        return ["once", "deny"]
    return ["once", "session", "always", "deny"] if allow_permanent else ["once", "session", "deny"]


def _approval_request_event(run_id: str, approval_data: Optional[dict[str, Any]], **fields: Any) -> dict[str, Any]:
    """The ``approval.request`` every surface emits (runs bridge, session stream, chat completions): display text
    redacted before egress (#48456), the ``_run_event`` envelope, and the ``choices`` ``POST .../approval`` accepts."""
    from gateway.platforms.api_server_runs import _run_event
    from gateway.run import _redact_approval_command
    from tools.connectors.effects import redact_effect
    event = dict(approval_data or {})  # consent prompts (MCP, vault) carry server/model text in the description
    event.update({k: (redact_effect if k == "effect" else _redact_approval_command)(event[k])
                  for k in ("command", "description", "effect") if k in event})
    event.update(_run_event(run_id, "approval.request", **fields, choices=_approval_event_choices(
        smart_denied=bool(event.get("smart_denied")), allow_session=event.get("allow_session") is not False,
        allow_permanent=event.get("allow_permanent") is not False)))
    event["digest"] = approval_digest(event)
    return event


def _view(prompt: dict[str, Any], position: int) -> dict[str, Any]:
    command, description = str(prompt.get("command") or ""), str(prompt.get("description") or "")
    return {
        "position": position, "digest": approval_digest(prompt),
        "command": command[:APPROVAL_COMMAND_VIEW_CHARS],
        "command_truncated": len(command) > APPROVAL_COMMAND_VIEW_CHARS,
        "description": description[:APPROVAL_DESCRIPTION_VIEW_CHARS]}


def _queued_prompts(approval_session_key: str) -> list[dict[str, Any]]:
    """The in-process queue of a run no session authority owns, redacted, oldest first."""
    from approval.gate import list_gateway_approvals
    from gateway.run import _redact_approval_command
    return [{"request_id": item["request_id"],
             "command": _redact_approval_command(str(item.get("command") or "")),
             "description": _redact_approval_command(str(item.get("description") or ""))}
            for item in list_gateway_approvals(approval_session_key)]


async def pending_prompts(self, run_id: str) -> list[dict[str, Any]]:
    """What *run_id* waits on, oldest first, with commands and descriptions already redacted."""
    if getattr(self.gateway_runner, "session_authority", None) is not None:
        from gateway.platforms.api_server_authority_runs import run_projection
        projection = run_projection(self, run_id)
        if projection is not None:
            return [p for p in projection["pending_controls"] if p.get("kind") == "approval"]
    key = self._run_approval_sessions.get(run_id)
    # Off the loop: redacting a very long command is slow, and other requests must not wait for it.
    return await asyncio.to_thread(_queued_prompts, key) if key else []


def _refusal(_openai_error, message: str, code: str, status: int, **fields: Any):
    from aiohttp import web
    return web.json_response({**_openai_error(message, code=code), **fields}, status=status)


async def handle_run_approvals(self, request, *, _api_server):
    """GET /v1/runs/{run_id}/approvals: pending approvals, oldest first. The first entry is the one a plain
    ``POST .../approval`` answers."""
    from aiohttp import web
    from gateway.platforms.api_server_runs import _load_owned_run
    run_id, _, _, _, err = _load_owned_run(
        self, request, _api_server=_api_server, permission="approve", active_fallback=False)
    if err is not None:
        return err
    try:
        prompts = await pending_prompts(self, run_id)
    except Exception as exc:
        logger.exception("[api_server] approval listing failed for run %s", run_id)
        return web.json_response(_api_server._openai_error(_api_server._redact_api_error_text(exc)), status=500)
    return web.json_response({
        "object": "list", "run_id": run_id, "data": [_view(p, i) for i, p in enumerate(prompts, start=1)]})


async def bind_expected_digest(self, run_id: str, body: dict[str, Any], *, _api_server):
    """Turn ``expected_digest`` into the exact request it names -> ``(body, None)`` or ``(body, refusal)``.

    The answer then resolves by request id, which both approval stores settle in one critical section: if the
    shown approval is settled in between, the answer finds nothing instead of the next one in the queue."""
    expected = body.get("expected_digest")
    if expected is None:
        return body, None
    _openai_error = _api_server._openai_error
    if (not isinstance(expected, str) or not expected or len(expected) > APPROVAL_DIGEST_MAX_CHARS
            or not expected.isascii()):
        return body, _refusal(
            _openai_error, f"'expected_digest' must be a non-empty ASCII string of at most {APPROVAL_DIGEST_MAX_CHARS}"
            " characters", "invalid_expected_digest", 400)
    if body.get("request_id") is not None or any(
            _api_server._coerce_request_bool(body.get(k), default=False) for k in ("all", "resolve_all")):
        return body, _refusal(
            _openai_error, "'expected_digest' answers one approval and cannot be combined with 'request_id' or 'all'",
            "invalid_expected_digest", 400)
    prompts = await pending_prompts(self, run_id)
    if not prompts:
        return body, _refusal(_openai_error, f"Run has no pending approval: {run_id}", "approval_not_pending", 409)
    head = prompts[0]
    current = approval_digest(head)
    if not hmac.compare_digest(current, expected):
        return body, _refusal(
            _openai_error, "The oldest pending approval is not the one that was shown; nothing was answered",
            "approval_head_changed", 409, current_digest=current)
    bound = {k: v for k, v in body.items() if k not in ("expected_digest", "all", "resolve_all")}
    bound["request_id"] = head.get("request_id") or head["prompt_id"]
    if "execution_generation" in head:
        bound["execution_generation"] = head["execution_generation"]
    return bound, None
