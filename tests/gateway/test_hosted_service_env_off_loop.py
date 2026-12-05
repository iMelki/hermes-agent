"""The room-worker watcher must not read profile ``.env`` files on the gateway loop (#2929).

``_hosted_room_worker_watcher`` calls ``ensure_hosted_service`` every second; it entered the
synchronous ``owner_scope`` for every served profile, which reads each profile's ``.env`` on the
event loop. 19 "loop blocked > 10 s" traces on 2026-12-05 sat in ``load_env_file`` under it, and
the stalled loop missed managed workers' 5 s handshakes.
"""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace


from gateway import session_hosted_service as hosted

SENTINEL = "sk-test-SENTINEL-do-not-print-0451"


def _authority(home, service=None):
    return SimpleNamespace(profile_id=str(home), hosted_room_service=service, epoch=1,
                           runner=SimpleNamespace(config=SimpleNamespace(multiplex_profiles=True)))


def test_a_ready_service_builds_no_profile_scope(tmp_path, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("profile scope built for a service with nothing to prepare")
    monkeypatch.setattr(hosted, "async_owner_scope", forbidden)
    monkeypatch.setattr("agent.secret_scope.load_env_file", forbidden)
    service = SimpleNamespace(_transport_installed=True)
    asyncio.run(hosted._ensure_hosted_service(SimpleNamespace(), _authority(tmp_path, service)))


def test_preparing_a_service_reads_the_env_off_the_loop_and_never_logs_it(tmp_path, monkeypatch, caplog, capsys):
    home = tmp_path / "profiles" / "coo"
    home.mkdir(parents=True)
    (home / ".env").write_text(f"OPENROUTER_API_KEY={SENTINEL}\n", encoding="utf-8")
    from agent import secret_scope
    real_load = secret_scope.load_env_file
    reads = []

    def recording_load(path, *a, **k):
        reads.append((str(path), threading.get_ident()))
        return real_load(path, *a, **k)
    monkeypatch.setattr(secret_scope, "load_env_file", recording_load)
    monkeypatch.setattr("gateway.hosted_rooms_gateway_import.import_standalone_rooms", lambda *a, **k: False)
    monkeypatch.setattr("persistence_assembly.store_location", lambda scope: "loc")
    monkeypatch.setattr(hosted, "authority_persistence", lambda authority: SimpleNamespace(scope=None))
    installed = []

    class Service:
        _transport_installed = False

        def __init__(self, authority, loop):
            self.attest = None
    monkeypatch.setattr(hosted, "CanonicalHostedRoomService", Service, raising=False)
    monkeypatch.setattr("gateway.session_hosted_transport.install_hosted_transport",
                        lambda server, authority, loop, attest: installed.append(authority))
    authority = _authority(home)

    async def run():
        loop_thread = threading.get_ident()
        await hosted._ensure_hosted_service(SimpleNamespace(session_control_server=None), authority)
        return loop_thread
    with caplog.at_level("DEBUG"):
        loop_thread = asyncio.run(run())
    env_reads = [t for p, t in reads if p == str(home / ".env")]
    assert env_reads, "the profile .env was never read"
    assert loop_thread not in env_reads, "the profile .env was read on the event loop"
    assert installed == [authority]
    out = capsys.readouterr()
    assert SENTINEL not in caplog.text and SENTINEL not in out.out and SENTINEL not in out.err


def test_the_watcher_path_no_longer_uses_the_synchronous_owner_scope():
    import inspect
    source = inspect.getsource(hosted._ensure_hosted_service)
    assert "with owner_scope(" not in source and "async with async_owner_scope(" in source
