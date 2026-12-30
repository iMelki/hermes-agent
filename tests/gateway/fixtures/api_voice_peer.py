"""Voice hand-off through the production gateway: real HTTP, session authority and agent; only the model is a stub.

The model answers a prompt naming RUN_SHELL with a terminal call, so the probe sees what a run may really do."""
import asyncio
import json
import os
from pathlib import Path
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from api_authority_peer import _poll_run_terminal
from tests.waiting import async_wait_until

SECRET = "api-probe-owned-secret"


class ToolCallingPeer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self._reply("application/json", json.dumps({"data": [{"id": "local-wire-stub", "object": "model"}]}))

    def _reply(self, kind, text):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(text.encode())

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        messages = request.get("messages", [])
        delta, finish = {"role": "assistant", "content": "DONE"}, "stop"
        if messages and messages[-1].get("role") == "user" and "RUN_SHELL" in json.dumps(messages[-1]):
            name, arguments = "terminal", {"command": self.server.command}
            if "BRIDGE" in json.dumps(messages[-1]):
                name, arguments = "tool_call", {"name": name, "arguments": arguments}
            delta, finish = {"role": "assistant", "content": None, "tool_calls": [{
                "index": 0, "id": f"call_{len(self.server.requests)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}]}, "tool_calls"
        base = {"id": "chatcmpl-local", "model": "local-wire-stub", "created": 1}
        if not request.get("stream"):
            message = {k: v for k, v in delta.items() if k != "index"}
            self._reply("application/json", json.dumps({**base, "object": "chat.completion", "choices": [
                {"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}))
            return
        chunks = [{**base, "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": d, "finish_reason": f}]}
                  for d, f in ((delta, None), ({}, finish))]
        self._reply("text/event-stream", "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n")


def _tools(request):
    return {tool["function"]["name"] for tool in request.get("tools") or []}


async def probe(peer, victim):
    import aiohttp
    from gateway.config import Platform, PlatformConfig
    from gateway.platforms.api_server import APIServerAdapter
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority

    runner = GatewayRunner()
    await initialize_session_authority(runner, profile_id="default", instance_id="api-voice-peer")
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": SECRET, "port": 0}))
    adapter.gateway_runner = runner
    adapter.set_message_handler(runner._handle_message)
    runner.adapters[Platform.API_SERVER] = adapter
    assert await adapter.connect()
    root = f"http://127.0.0.1:{adapter._site._server.sockets[0].getsockname()[1]}/v1"
    receipt = {}
    try:
        async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=35), headers={"Authorization": f"Bearer {SECRET}"}) as client:
            async def call(method, path, **kwargs):
                async with client.request(method, root + path, **kwargs) as response:
                    return response.status, await response.json()

            async def finish(run_id):
                return await _poll_run_terminal(client, f"{root}/runs/{run_id}", {})

            receipt["capabilities"] = (await call("GET", "/capabilities"))[1]

            # The voice runs: the model asks for a shell anyway, directly and through the deferred-tool bridge.
            for label, prompt in (("voice", "RUN_SHELL by voice"), ("bridge", "RUN_SHELL by BRIDGE")):
                peer.requests.clear()
                status, voice = await call("POST", "/runs", json={"input": prompt, "tool_profile": "voice"})
                assert status == 202, voice
                receipt[f"{label}_status"] = (await finish(voice["run_id"]))["status"]
                receipt[f"{label}_tools"] = sorted(set().union(*map(_tools, peer.requests)))
                receipt[f"{label}_tool_result"] = [
                    m["content"] for r in peer.requests for m in r.get("messages") or [] if m.get("role") == "tool"]
                receipt[f"{label}_victim_survived"] = victim.exists()

            # Any other run keeps the platform's tools, so the same call waits for a person.
            peer.requests.clear()
            status, plain = await call("POST", "/runs", json={"input": "RUN_SHELL"})
            assert status == 202, plain
            run_id, listing = plain["run_id"], {}

            async def pending():
                listing.update((await call("GET", f"/runs/{run_id}/approvals"))[1])
                return bool(listing.get("data"))
            await async_wait_until(pending, timeout=20, what="the plain run's approval")
            receipt["plain_tools"] = sorted(set().union(*map(_tools, peer.requests)))
            receipt["listing"] = listing["data"]
            digest = listing["data"][0]["digest"]
            path = f"/runs/{run_id}/approval"
            receipt["wrong_digest"] = await call("POST", path, json={"choice": "once", "expected_digest": "0" * 32})
            receipt["still_pending"] = (await call("GET", f"/runs/{run_id}/approvals"))[1]["data"]
            receipt["right_digest"] = await call("POST", path, json={"choice": "deny", "expected_digest": digest})
            receipt["replayed_digest"] = await call("POST", path, json={"choice": "once", "expected_digest": digest})
            receipt["plain_status"] = (await finish(run_id))["status"]
            receipt["victim_survived"] = victim.exists()
        Path(os.environ["HERMES_HOME"], "receipt.json").write_text(json.dumps(receipt))
    finally:
        await adapter.disconnect()


if __name__ == "__main__":
    home = Path(os.environ["HERMES_HOME"])
    victim = home / "victim"
    victim.mkdir()
    peer = ThreadingHTTPServer(("127.0.0.1", 0), ToolCallingPeer)
    peer.requests, peer.command = [], f"rm -rf {victim}"
    threading.Thread(target=peer.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{peer.server_port}/v1"
    # start_gateway() sets HERMES_EXEC_ASK process-wide.
    os.environ.update(OPENAI_API_KEY="loopback-only", OPENAI_BASE_URL=base, HERMES_EXEC_ASK="1")
    (home / "config.yaml").write_text(
        f"model:\n  default: local-wire-stub\n  provider: custom\n  base_url: {base}\n"
        f"auxiliary:\n  title_generation:\n    enabled: false\nterminal:\n  cwd: {home}\napprovals:\n  mode: manual\n")
    code = 0
    try:
        asyncio.run(probe(peer, victim))
    except BaseException:
        traceback.print_exc()
        code = 1
    finally:
        peer.shutdown()
        peer.server_close()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
