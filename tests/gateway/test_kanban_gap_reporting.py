"""Owner-context reporting vertical slice; real native policy/admission/ticket primitives.

No live profile DB, LLM, external effect, identity callback or marker workaround.
The redeemed TicketStore grant uses the production run_api -> AuthorityConnection
mapping. OS peer / installed socket adoption remains separate runtime evidence.
"""
import asyncio
from contextlib import closing
import json
import os
from types import SimpleNamespace

import pytest
import pytest_asyncio


def attach(authority, *, subject=None, native=True):
    from gateway.owner_identity import host_owner_subject
    from gateway.runtime_bootstrap import TicketStore
    from gateway.session_controls import AuthorityConnection
    tickets = TicketStore(authority.instance_id, frozenset({authority.profile_id}))
    token = tickets.mint(profile_id=authority.profile_id, subject=subject or host_owner_subject(), purpose='interactive')
    grant = tickets.redeem(token, profile_id=authority.profile_id, purpose='interactive')
    identity = dict(user_id=grant['subject'], provider='local', profile_id=grant['profile_id'],
                    instance_id=grant['instance_id'], capabilities=grant['capabilities'])
    if native:
        identity['native_bootstrap'] = grant['purpose'] == 'interactive'
    return AuthorityConnection(authority, object(), identity, operator=grant['purpose'] == 'interactive')


@pytest_asyncio.fixture
async def owner(tmp_path, monkeypatch):
    from agent.delegation_context import is_delegated_child_process_context, kanban_path_is_fenced
    if is_delegated_child_process_context() or kanban_path_is_fenced(tmp_path / 'kanban.db') or os.environ.get('HERMES_KANBAN_DB'):
        pytest.fail('authorized-owner-context-required; no marker/path/pinned-DB workaround')
    home = tmp_path / 'owner'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path / 'kanban'))
    from gateway import run
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    from gateway.session_authority import initialize_session_authority
    config = {'model': {'default': 'fixture', 'provider': 'custom'}, 'platform_toolsets': {'cli': []},
              'kanban': {'capability_gap_reporting': True}}
    monkeypatch.setattr(run, '_load_gateway_config', lambda config_path=None: config)
    store = SessionStore(home / 'sessions', GatewayConfig())
    runner = SimpleNamespace(session_store=store, _session_db=store._db, adapters={}, _draining=False,
                             _cached_agent_for=lambda route: None)
    runner._adapter_for_source = lambda source: runner.adapters.get(source.platform)
    authority = await initialize_session_authority(runner, profile_id=str(home), instance_id='report-fixture')
    host = attach(authority)
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect
    kb.create_board('reporting')
    with closing(connect(board='reporting')) as board:
        tid = kb.create_task(board, title='report-only', assignee='default')
        kb.recompute_ready(board)
        task = kb.claim_task(board, tid)
        assert task is not None
        claim = dict(board='reporting', task_id=tid, run_id=task.current_run_id, claim_lock=task.claim_lock)
        path = kb.kanban_db_path(board='reporting').resolve()
    from gateway.session_kanban import build_kanban_policy
    policy, private = build_kanban_policy(host, claim, config)
    from gateway.session_local import create_local_session
    from hermes_state_local import local_receipt
    ref = create_local_session(authority, host.actor, {'request_id': 'kanban:' + json.dumps(
        ['reporting', tid, claim['run_id']], separators=(',', ':'))}, trusted_policy=policy, trusted_secrets=private)
    creation = local_receipt(authority.db, ref.session_id)
    from hermes_state_runtime import admit_session_input, claim_session_input, settle_session_input
    admitted = admit_session_input(authority.db, epoch=authority.epoch, principal_id=host.actor.subject,
        session_id=ref.session_id, request_id=creation['request_id'], payload={'text': 'fixture, never executed'})
    active = claim_session_input(authority.db, epoch=authority.epoch, session_id=ref.session_id)
    settle_session_input(authority.db, epoch=authority.epoch, admission_id=admitted['admission_id'],
                         generation=active['generation'], outcome='completed', result={})
    with closing(connect(board='reporting')) as board:
        assert kb.block_task(board, tid, reason='report capability only', expected_run_id=claim['run_id'])
    params = dict(origin_session_id=ref.session_id, request_id='fixture-request', capability='missing-tool',
                  summary='Internal owner investigate a missing integration; no execution', ttl_seconds=60)
    fixture = SimpleNamespace(host=host, authority=authority, params=params, path=path, tid=tid,
                              run_id=claim['run_id'], config=config)
    yield fixture
    await fixture.host.close()
    fixture.authority.db.close()


async def call(owner, action, params=None, connection=None):
    return await (connection or owner.host).dispatch({'id': 'fixture', 'method': 'kanban.gap.' + action,
                                                     'params': params if params is not None else owner.params})


def identity(owner):
    return {key: owner.params[key] for key in ('origin_session_id', 'request_id')}


@pytest.mark.asyncio
async def test_request_owner_ack_exact_saved_readback_and_retry(owner):
    first = await call(owner, 'request')
    assert 'result' in first, first
    record = first['result']['report']
    assert record['version'] == 1 and record['execution'] == 'not_started'
    assert await call(owner, 'request') == first
    ack = dict(identity(owner), expected_version=1, request_digest=record['digest'])
    acknowledged = await call(owner, 'ack', ack)
    assert acknowledged['result']['report']['state'] == 'OWNER_ACKNOWLEDGED'
    assert acknowledged['result']['report']['authorization'] is False
    assert await call(owner, 'ack', ack) == acknowledged
    assert (await call(owner, 'read', identity(owner)))['result'] == acknowledged['result']
    assert 'error' in await call(owner, 'read', dict(identity(owner), request_id='other-request'))
    assert 'error' in await call(owner, 'ack', dict(ack, origin_session_id='local-foreign'))
    from hermes_cli import kanban_db as kb
    with closing(__import__('sqlite3').connect(owner.path)) as board:
        board.row_factory = __import__('sqlite3').Row
        assert kb.get_task(board, owner.tid).status == 'blocked'
        assert kb.get_task(board, owner.tid).current_run_id is None
        assert kb.get_run(board, owner.run_id).ended_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['actor', 'principal', 'task_id', 'run_id', 'board', 'grant', 'reserve', 'resume', 'callback', 'consent',
                                 'profile_id', 'owner_id', 'decision', 'observation', 'observed_at', 'coverage'])
async def test_wrong_scope_and_effect_fields_never_actionable(owner, field):
    assert 'error' in await call(owner, 'request', dict(owner.params, **{field: 'forged'}))


@pytest.mark.asyncio
async def test_foreign_principal_and_non_native_connection_refuse(owner):
    for connection in (attach(owner.authority, subject='foreign-principal'), attach(owner.authority, native=False)):
        try:
            response = await call(owner, 'request', connection=connection)
            assert response['error']['message'] == 'permission_denied'
        finally:
            await connection.close()


@pytest.mark.asyncio
async def test_versions_digest_changed_request_and_concurrent_retries(owner):
    results = await asyncio.gather(*(call(owner, 'request') for _ in range(3)))
    assert all(row == results[0] for row in results)
    report = results[0]['result']['report']
    for params in (dict(identity(owner), expected_version=True, request_digest=report['digest']),
                   dict(identity(owner), expected_version=2, request_digest=report['digest']),
                   dict(identity(owner), expected_version=1, request_digest='0'*64)):
        assert 'error' in await call(owner, 'ack', params)
    assert 'error' in await call(owner, 'request', dict(owner.params, summary='changed'))
    ack = dict(identity(owner), expected_version=1, request_digest=report['digest'])
    results = await asyncio.gather(*(call(owner, 'ack', ack) for _ in range(3)))
    assert all(row == results[0] for row in results)


@pytest.mark.asyncio
async def test_ordinary_run_metadata_replacement_does_not_erase_report(owner):
    saved = await call(owner, 'request')
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect
    with closing(connect(owner.path)) as board:
        kb.edit_task(board, owner.tid, result='ordinary edit', metadata={'replacement': True})
    assert (await call(owner, 'read', identity(owner)))['result'] == saved['result']


@pytest.mark.asyncio
async def test_missing_admission_forged_events_env_and_task_deletion_never_authorize(owner, monkeypatch):
    from hermes_state_runtime import _epoch
    def remove_admission(conn):
        _epoch(conn, owner.authority.epoch)
        conn.execute('DELETE FROM session_admissions WHERE target_session_id=?', (owner.params['origin_session_id'],))
    owner.authority.db._execute_write(remove_admission)
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect
    with closing(connect(owner.path)) as board, kb.write_txn(board):
        kb._append_event(board, owner.tid, 'capability_gap_owner_ack', {'actor': 'owner', 'accepted': True}, run_id=owner.run_id)
        kb._append_event(board, owner.tid, 'owner_admitted', {'actor': 'owner'}, run_id=owner.run_id)
    monkeypatch.setenv('HERMES_KANBAN_TASK', owner.tid)
    monkeypatch.setenv('HERMES_KANBAN_RUN_ID', str(owner.run_id))
    assert (await call(owner, 'request'))['error']['message'] == 'settled_host_admission_required'


@pytest.mark.asyncio
async def test_expiry_is_no_authority(owner, monkeypatch):
    from gateway import session_kanban_gap_reporting as adapter
    saved = (await call(owner, 'request'))['result']['report']
    monkeypatch.setattr(adapter.time, 'time', lambda: saved['expires_at'])
    assert 'error' in await call(owner, 'read', identity(owner))
    assert 'error' in await call(owner, 'ack', dict(identity(owner), expected_version=1, request_digest=saved['digest']))



@pytest.mark.asyncio
async def test_restart_cold_database_close_reopen_reads_original_persisted_report(owner):
    saved = await call(owner, 'request')
    assert 'result' in saved, saved
    old = owner.authority
    path = old.db.db_path
    await owner.host.close()
    old.retired = True
    old.db.close()  # Close writer AND read pool; do not reuse the original SessionDB.
    from hermes_state import SessionDB
    reopened = SessionDB(path)
    assert reopened is not old.db
    old.runner._session_db = reopened
    old.runner.session_store._db = reopened
    from gateway.session_authority import initialize_session_authority
    owner.authority = await initialize_session_authority(old.runner, profile_id=old.profile_id,
                                                         instance_id='cold-reopened', db=reopened)
    owner.host = attach(owner.authority)
    assert (await call(owner, 'read', identity(owner)))['result'] == saved['result']


@pytest.mark.asyncio
async def test_native_delegated_guard_not_bypassed(owner):
    from agent.delegation_context import delegated_child_context
    from gateway.session_kanban_gap_reporting import rpc
    with delegated_child_context(), pytest.raises(PermissionError):
        await rpc(owner.host, 'request', None, owner.params)


@pytest.mark.asyncio
async def test_native_path_fence_preserved(owner, monkeypatch):
    from agent.delegation_context import DELEGATED_CHILD_ENV_MARKER
    from gateway.session_kanban_gap_reporting import rpc
    monkeypatch.setenv(DELEGATED_CHILD_ENV_MARKER, str(owner.path.parent))
    with pytest.raises(PermissionError):
        await rpc(owner.host, 'request', None, owner.params)


@pytest.mark.asyncio
async def test_changed_actual_run_mapping_refuses(owner):
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect
    with closing(connect(owner.path)) as board:
        other = kb.create_task(board, title='another ordinary task', assignee='default')
        with kb.write_txn(board):
            board.execute('UPDATE task_runs SET task_id=? WHERE id=?', (other, owner.run_id))
    assert (await call(owner, 'request'))['error']['message'] == 'ended_blocked_original_run_required'


@pytest.mark.asyncio
async def test_bounded_payload_and_request_count(owner):
    from gateway.kanban_gap_reporting_contract import MAX_REPORTS
    assert 'error' in await call(owner, 'request', dict(owner.params, summary='x'*2049))
    for index in range(MAX_REPORTS):
        assert 'result' in await call(owner, 'request', dict(owner.params, request_id=f'bounded-{index}'))
    assert (await call(owner, 'request'))['error']['message'] == 'report_resource_limit'


@pytest.mark.asyncio
async def test_native_policy_rewrite_preserves_report_and_session_retirement_removes_it(owner):
    saved = await call(owner, 'request')
    from hermes_state_mutation_prepared import local_snapshot, _commit_policy
    from hermes_state_local import retire_local_receipts, POLICY_PREFIX
    sid = owner.params['origin_session_id']
    def normal_policy_edit(conn):
        snapshot = local_snapshot(owner.authority.db, conn, sid)
        policy = dict(snapshot['receipt']['policy'], model='fixture-next')
        _commit_policy(owner.authority.db, conn, sid, {'snapshot': snapshot, 'policy': policy})
    owner.authority.db._execute_write(normal_policy_edit)
    assert (await call(owner, 'read', identity(owner)))['result'] == saved['result']
    owner.authority.db._execute_write(lambda conn: retire_local_receipts(conn, [sid]))
    assert (await call(owner, 'read', identity(owner)))['error']['message'] == 'not_found'
    with owner.authority.db._read_ctx() as conn:
        assert conn.execute('SELECT 1 FROM state_meta WHERE key=?', (POLICY_PREFIX + sid,)).fetchone() is None


def private_receipt(owner):
    from gateway.session_kanban_gap_reporting import _receipt
    with owner.authority.db._read_ctx() as conn:
        return _receipt(conn, owner.params['origin_session_id'])


@pytest.mark.asyncio
@pytest.mark.parametrize('selection', [None, False, 'true', 1, {}, []],
                         ids=['missing', 'off', 'string', 'integer', 'mapping', 'list'])
async def test_default_off_and_explicit_off_refuse_without_write(owner, monkeypatch, selection):
    from gateway import session_kanban_gap_reporting as adapter
    from hermes_state_runtime import RuntimeStoreError
    before = private_receipt(owner)
    if selection is None:
        owner.config.pop('kanban')
    else:
        owner.config['kanban']['capability_gap_reporting'] = selection
    def unexpected_transaction(*args):
        pytest.fail('OFF reached transaction')
    monkeypatch.setattr(adapter, '_transaction', unexpected_transaction)
    assert adapter.handlers(owner.host) == {}
    for action, params in [('request', owner.params), ('read', identity(owner)),
                           ('ack', dict(identity(owner), expected_version=1, request_digest='0'*64))]:
        with pytest.raises(RuntimeStoreError, match='capability_reporting_disabled'):
            await adapter.rpc(owner.host, action, None, params)
        assert 'error' in await call(owner, action, params)
    assert private_receipt(owner) == before


@pytest.mark.asyncio
async def test_unexpired_source_deletion_is_independent_of_expiry(owner):
    from gateway import session_kanban_gap_reporting as adapter
    saved = (await call(owner, 'request'))['result']['report']
    assert adapter.time.time() < saved['expires_at']
    assert 'result' in await call(owner, 'read', identity(owner))
    before = private_receipt(owner)
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect
    with closing(connect(owner.path)) as board:
        assert kb.delete_task(board, owner.tid)
    assert adapter.time.time() < saved['expires_at']
    for action, params in [('read', identity(owner)), ('ack', dict(identity(owner),
                           expected_version=1, request_digest=saved['digest']))]:
        assert (await call(owner, action, params))['error']['message'] == 'ended_blocked_original_run_required'
    assert private_receipt(owner) == before


@pytest.mark.asyncio
async def test_disconnected_after_save_same_key_recovers_exact_original(owner, monkeypatch):
    """Native connection lifecycle / durable commit barrier, not a live socket test."""
    import threading
    committed, release = threading.Event(), threading.Event()
    execute = owner.authority.db._execute_write
    def commit_then_pause(write):
        result = execute(write)
        committed.set()
        assert release.wait(5), 'bounded commit barrier timed out'
        return result
    with monkeypatch.context() as scoped:
        scoped.setattr(owner.authority.db, '_execute_write', commit_then_pause)
        pending = asyncio.create_task(call(owner, 'request'))
        try:
            assert await asyncio.to_thread(committed.wait, 5)
            await owner.host.close()  # Original transport no longer registered.
        finally:
            release.set()
            await asyncio.wait_for(pending, 5)  # Reply intentionally discarded, not assumed absent save.
    from gateway.kanban_gap_reporting_contract import NAMESPACE, project
    persisted = private_receipt(owner)[NAMESPACE]
    assert set(persisted) == {owner.params['request_id']}
    original = project(persisted[owner.params['request_id']])
    owner.host = attach(owner.authority)
    assert (await call(owner, 'request'))['result']['report'] == original
    assert (await call(owner, 'read', identity(owner)))['result']['report'] == original
    assert len(private_receipt(owner)[NAMESPACE]) == 1


@pytest.mark.asyncio
async def test_exact_key_conflict_race_and_ack_retry_leave_one_record(owner):
    rows = await asyncio.gather(call(owner, 'request'), call(owner, 'request', dict(owner.params, summary='different bytes')))
    winners = [row['result']['report'] for row in rows if 'result' in row]
    losers = [row for row in rows if 'error' in row]
    assert len(winners) == len(losers) == 1
    assert losers[0]['error']['message'] == 'report_revision_conflict'
    saved = winners[0]
    ack = dict(identity(owner), expected_version=1, request_digest=saved['digest'])
    rows = await asyncio.gather(*(call(owner, 'ack', ack) for _ in range(3)))
    assert all('result' in row and row['result'] == rows[0]['result'] for row in rows)
    assert await call(owner, 'ack', ack) == rows[0]
    from gateway.kanban_gap_reporting_contract import NAMESPACE
    assert len(private_receipt(owner)[NAMESPACE]) == 1


@pytest.mark.asyncio
async def test_unexpired_receipt_retirement_cannot_recreate_same_key(owner):
    saved = (await call(owner, 'request'))['result']['report']
    from gateway import session_kanban_gap_reporting as adapter
    from hermes_state_local import retire_local_receipts
    assert adapter.time.time() < saved['expires_at']
    owner.authority.db._execute_write(lambda conn: retire_local_receipts(conn, [owner.params['origin_session_id']]))
    for action, params in [('read', identity(owner)), ('request', owner.params),
                           ('ack', dict(identity(owner), expected_version=1, request_digest=saved['digest']))]:
        assert (await call(owner, action, params))['error']['message'] == 'not_found'


@pytest.mark.asyncio
async def test_foreign_profile_and_retired_authority_refuse_without_write(owner):
    from dataclasses import replace
    from gateway.session_kanban_gap_reporting import rpc
    from hermes_state_runtime import RuntimeStoreError
    before = private_receipt(owner)
    actor = owner.host.actor
    try:
        owner.host.actor = replace(actor, profile_id='foreign-profile')
        with pytest.raises(RuntimeStoreError, match='permission_denied'):
            await rpc(owner.host, 'request', None, owner.params)
        assert 'error' in await call(owner, 'request')  # Dispatcher may refuse profile routing earlier.
    finally:
        owner.host.actor = actor
    owner.authority.retired = True
    try:
        assert (await call(owner, 'request'))['error']['message'] == 'runtime_retired'
    finally:
        owner.authority.retired = False
    assert private_receipt(owner) == before


@pytest.mark.asyncio
async def test_stale_epoch_refuses_and_preserves_receipt(owner):
    from hermes_state_runtime import begin_runtime_epoch
    before = private_receipt(owner)
    begin_runtime_epoch(owner.authority.db, instance_id='successor-epoch-fixture')
    response = await call(owner, 'request')
    assert response['error']['message'] == 'stale_epoch'
    assert private_receipt(owner) == before


@pytest.mark.asyncio
async def test_native_projection_is_sanitized_unknown_and_observation_is_not_save_time(owner):
    first = await call(owner, 'request')
    public = first['result']['report']
    from gateway.kanban_gap_reporting_contract import NAMESPACE
    raw = private_receipt(owner)[NAMESPACE][owner.params['request_id']]
    assert raw['binding']['profile_id'] == owner.authority.profile_id
    assert public['profile_id'].startswith('profile-')
    assert public['owner_id'].startswith('owner-') and public['task_id'] == owner.tid
    assert owner.authority.profile_id not in json.dumps(public)
    assert owner.host.actor.subject not in json.dumps(public)
    assert public['decision'] == 'unknown' and public['reason'] and public['next_action']
    observation = public['observation']
    assert observation['trust'] == 'host_storage_readback'
    assert type(observation['observed_at']) is int and observation['observed_at'] <= public['created_at']
    assert observation['coverage']['capability_decision'] == 'not_observed'
    ack = dict(identity(owner), expected_version=1, request_digest=public['digest'])
    acknowledged = (await call(owner, 'ack', ack))['result']['report']
    assert acknowledged['decision'] == 'unknown'
    assert acknowledged['observation'] == observation  # Retry/ACK must never relabel persistence as observation.
