"""One shared xAI sign-in, many Hermes processes: its single-use refresh token is spent exactly once.

Profiles ("seats") without an xAI sign-in of their own borrow the root's. xAI refresh tokens are single-use, so
two seats that spend the same one lose the sign-in for everybody. These tests run real processes on real homes
(root plus ``profiles/<name>``) against a local token endpoint that rejects a token the second time it sees it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from tests.hermes_cli.test_xai_oauth_root_lock_refresh import _FakeTokenServer, _jwt, _read_store, _write_store

REPO_ROOT = Path(__file__).resolve().parents[2]

_SEAT = textwrap.dedent(
    """
    import json, sys
    from hermes_cli import auth, auth_xai
    # The local endpoint is plain http on loopback; skip the x.ai host check.
    auth_xai._xai_validate_oauth_endpoint = lambda url, field: url
    auth._xai_oauth_discovery = auth_xai._xai_oauth_discovery = lambda *a, **k: {{"token_endpoint": {endpoint!r}}}
    from agent.credential_pool import load_pool
    pool = load_pool("xai-oauth") if {through!r} == "pool" else None
    print("ready", flush=True)
    sys.stdin.readline()
    try:
        if pool is None:
            key = auth.resolve_xai_oauth_runtime_credentials()["api_key"]
        else:
            entry = pool._refresh_entry(pool._entries[0], force=False)
            key = entry.access_token if entry else None
        print(json.dumps({{"key": key}}), flush=True)
    except Exception as exc:
        print(json.dumps({{"error": type(exc).__name__ + ": " + str(exc)}}), flush=True)
    """
)


def _signed_in(form: str, access: str, refresh: str, endpoint: str) -> dict:
    """An auth store with the sign-in as ``hermes model`` saves it, or as a credential-pool row alone."""
    if form == "sign-in":
        return {"version": 1, "providers": {"xai-oauth": {
            "tokens": {"access_token": access, "refresh_token": refresh, "token_type": "Bearer"},
            "discovery": {"token_endpoint": endpoint}, "auth_mode": "oauth_device_code"}}}
    return {"version": 1, "providers": {}, "credential_pool": {"xai-oauth": [{
        "id": "xai-1", "label": "xai", "auth_type": "oauth", "priority": 0, "source": "manual:device_code",
        "access_token": access, "refresh_token": refresh}]}}


def _refresh_tokens(store: dict) -> set[str]:
    state = (store.get("providers") or {}).get("xai-oauth") or {}
    rows = (store.get("credential_pool") or {}).get("xai-oauth") or []
    return {t for t in [(state.get("tokens") or {}).get("refresh_token"), *(r.get("refresh_token") for r in rows)] if t}


def _refresh_together(homes: list[Path], tmp_path: Path, *, through: str, endpoint: str) -> list[dict]:
    env = {**os.environ, "HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
           "PYTHONPATH": str(REPO_ROOT)}
    env.pop("HERMES_XAI_REFRESH_TIMEOUT_SECONDS", None)
    env.pop("PYTEST_CURRENT_TEST", None)
    code = _SEAT.format(endpoint=endpoint, through=through)
    seats = [subprocess.Popen([sys.executable, "-c", code], env={**env, "HERMES_HOME": str(home)}, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for home in homes]
    for seat in seats:
        assert seat.stdout.readline().strip() == "ready", seat.communicate(timeout=60)[1]
    for seat in seats:
        seat.stdin.write("go\n")
        seat.stdin.flush()
    return [json.loads(seat.communicate(timeout=90)[0].strip().splitlines()[-1]) for seat in seats]


@pytest.mark.parametrize("form", ["sign-in", "pool row"])
@pytest.mark.parametrize("through", ["pool", "resolver"])
@pytest.mark.parametrize("profiles", [True, False], ids=["profiles", "one-home"])
def test_seats_spend_the_shared_refresh_token_once(tmp_path, form, through, profiles):
    root = tmp_path / "hermes"
    root.mkdir()
    (root / "config.yaml").write_text("{}\n", encoding="utf-8")  # marks a Hermes root
    homes = [root / "profiles" / f"seat{i}" if profiles else root for i in range(3)]
    with _FakeTokenServer("fake-refresh-0") as server:
        _write_store(root / "auth.json", _signed_in(form, _jwt(int(time.time()) - 60), "fake-refresh-0", server.url))
        for home in homes if profiles else ():
            _write_store(home / "auth.json", {"version": 1, "providers": {}})
        results = _refresh_together(homes, tmp_path, through=through, endpoint=server.url)
        posts = server.posts

    assert not [r for r in results if "error" in r], (results, posts)
    # Every token was spent once, in order. (The pool may renew once per seat; the resolver adopts the first renewal.)
    assert posts == [f"fake-refresh-{i}" for i in range(len(posts))]
    assert through == "pool" or len(posts) == 1
    # The root keeps the live token and no seat keeps a private copy that would go stale.
    saved = _read_store(root / "auth.json")
    if form == "sign-in":  # processes that open a pool at the same instant each add a row; the sign-in is the record
        saved = {"providers": saved["providers"]}
    assert _refresh_tokens(saved) == {f"fake-refresh-{len(posts)}"}
    if profiles:
        assert not set().union(*(_refresh_tokens(_read_store(home / "auth.json")) for home in homes))
