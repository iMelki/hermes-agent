"""Host-only, non-executing reporting on the existing canonical owner socket.

Authority comes from the redeemed native interactive connection and its private
local-policy/admission ledger, never Kanban event labels, actor params or env.
Reports live INSIDE that existing local receipt: normal policy edits preserve
its fields; ordinary session deletion removes the receipt. No new schema/queue.
"""
from contextlib import closing
from functools import partial
import json
from pathlib import Path
import sqlite3
import time

from gateway import kanban_gap_reporting_contract as contract
from hermes_state_runtime import RuntimeStoreError, _epoch


def selected(connection):
    """Opt-in selection, not authority; use the existing effective HOST config loader.

    Missing, malformed and explicit false all select OFF. No environment override,
    caller parameter or creation-receipt field can select this service.
    """
    from gateway.run import _load_gateway_config
    home = Path(connection.authority.profile_id)
    if not home.is_absolute():
        return False
    config = _load_gateway_config(home / 'config.yaml')
    kanban = config.get('kanban') if type(config) is dict else None
    return type(kanban) is dict and kanban.get('capability_gap_reporting') is True


def require_selected(connection):
    if not selected(connection):
        raise RuntimeStoreError('capability_reporting_disabled')


def handlers(connection):
    if not selected(connection):
        return {}  # Not admitted on the host socket, including explicit OFF.
    return {'kanban.gap.' + action: partial(rpc, connection, action) for action in ('request', 'ack', 'read')}


def _host(connection):
    from gateway.session_controls import AuthorityConnection
    from gateway.owner_identity import host_owner_subject
    if (type(connection) is not AuthorityConnection or not connection.native_owner
            or connection._operator is not True
            or not {'session:read', 'session:control'} <= connection.actor.capabilities
            or connection.actor.subject != host_owner_subject()
            or connection.actor.profile_id != connection.authority.profile_id
            or connection.authority.events.get(connection.actor.transport_id) is not connection.transport):
        raise RuntimeStoreError('permission_denied')
    from gateway.session_authorities import require_serving
    require_serving(connection.authority)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate-key')
        result[key] = value
    return result


def _receipt(conn, session_id):
    from hermes_state_local import POLICY_PREFIX
    row = conn.execute('SELECT length(CAST(value AS BLOB)),substr(CAST(value AS BLOB),1,?) '
                       'FROM state_meta WHERE key=?', (contract.MAX_RECEIPT_BYTES + 1, POLICY_PREFIX + session_id)).fetchone()
    if row is None:
        raise RuntimeStoreError('not_found')
    if row[0] > contract.MAX_RECEIPT_BYTES:
        raise RuntimeStoreError('report_resource_limit')
    value = json.loads(row[1], object_pairs_hook=_unique)
    if type(value) is not dict:
        raise RuntimeStoreError('storage_unavailable')
    return value


def _lineage(conn, connection, sid):
    from gateway.owner_identity import same_owner
    from hermes_state_local_lineage import validate_local_lineage
    receipt = _receipt(conn, sid)
    if (receipt.get('session_id') != sid or receipt.get('profile_id') != connection.actor.profile_id
            or not same_owner(receipt.get('principal_id'), connection.actor.subject)):
        raise RuntimeStoreError('permission_denied')
    lineage = receipt.get('lineage', [sid])
    if type(lineage) is not list or len(lineage) > 64:
        raise RuntimeStoreError('report_resource_limit')
    target = validate_local_lineage(conn, receipt)
    if conn.execute('SELECT 1 FROM sessions WHERE id=?', (target,)).fetchone() is None:
        raise RuntimeStoreError('not_found')
    policy = receipt['policy']
    if policy.get('source') != 'kanban':
        raise RuntimeStoreError('kanban_host_lineage_required')
    context = json.loads(policy['kanban_json'], object_pairs_hook=_unique)
    request = json.loads(policy['request_json'], object_pairs_hook=_unique)
    run_id = context.get('run_id')
    if type(run_id) is not int or run_id < 1:
        raise RuntimeStoreError('kanban_host_lineage_required')
    admission_id = 'kanban:' + json.dumps([context['board'], context['task_id'], run_id], separators=(',', ':'))
    if (receipt.get('request_id') != admission_id or request.get('source') != 'kanban'
            or any(request.get(key) != context[key] for key in ('board', 'task_id', 'run_id'))):
        raise RuntimeStoreError('kanban_host_lineage_required')
    admitted = conn.execute('SELECT status FROM session_admissions WHERE target_session_id=? '
                           'AND principal_id=? AND request_id=?',
                           (sid, receipt['principal_id'], admission_id)).fetchone()
    if admitted is None or admitted[0] != 'terminal':
        raise RuntimeStoreError('settled_host_admission_required')
    binding = dict(profile_id=connection.actor.profile_id, principal=connection.actor.subject,
                   session_id=sid, board=context['board'], task_id=context['task_id'],
                   run_id=run_id, owner_request_id=admission_id,
                   board_path_digest=contract.digest(str(Path(context['db']).resolve())))
    return receipt, binding, context


def _board(conn, context):
    # Never decode unrelated task bodies or run metadata to validate lineage.
    task = conn.execute('SELECT status,assignee FROM tasks WHERE id=?', (context['task_id'],)).fetchone()
    run = conn.execute('SELECT task_id,status,ended_at,profile,claim_lock FROM task_runs WHERE id=?', (context['run_id'],)).fetchone()
    if (task is None or run is None or task[0] != 'blocked' or run[0] != context['task_id']
            or run[1] != 'blocked' or run[2] is None or task[1] != context['profile'] or run[3] != context['profile']
            or not context.get('claim_lock') or run[4] != context['claim_lock']):
        raise RuntimeStoreError('ended_blocked_original_run_required')
    return {'observed_at': int(time.time()), 'trust': 'host_storage_readback',
            'coverage': {'original_task_rows': 1, 'original_ended_run_rows': 1,
                         'capability_decision': 'not_observed', 'external_effects': 'not_observed'}}


def _apply(receipt, binding, action, params, now, observation):
    reports = receipt.get(contract.NAMESPACE, {})
    if type(reports) is not dict or len(reports) > contract.MAX_REPORTS:
        raise RuntimeStoreError('report_resource_limit')
    key = params['request_id']
    saved = reports.get(key)
    if saved is not None:
        contract.validate(saved, binding, now)
    if action == 'request':
        request = contract.request_fields(params)
        if saved is not None:
            if contract.encoded(saved['request']) != contract.encoded(request):
                raise RuntimeStoreError('report_revision_conflict')
            return saved
        if len(reports) >= contract.MAX_REPORTS:
            raise RuntimeStoreError('report_resource_limit')
        saved = contract.make_report(binding, request, now, observation=observation)
    elif saved is None:
        raise RuntimeStoreError('not_found')
    elif action == 'ack':
        saved = contract.acknowledge(saved, binding, version=params['expected_version'],
                                     request_digest=params['request_digest'], now=now)
    reports[key] = saved
    receipt[contract.NAMESPACE] = reports
    return saved


def _transaction(connection, action, params):
    require_selected(connection)  # Recheck OFF before opening either store in the worker.
    authority, sid = connection.authority, params['origin_session_id']
    with authority.db._read_ctx() as initial:
        _, binding, context = _lineage(initial, connection, sid)
    path = Path(context['db']).resolve(strict=True)  # Private frozen path, never a caller-selected DB.
    from hermes_cli import kanban_db as kb
    from hermes_state_local import POLICY_PREFIX
    # Existing native guard/nesting/rollback boundary. A DB write lock stabilizes
    # row checks while the report commits in the owner store; NOT filesystem
    # exclusivity or a cross-DB effect transaction. Missing source later refuses.
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=0.1, isolation_level=None)) as board:
        board.row_factory = sqlite3.Row
        with kb.write_txn(board):
            observation = _board(board, context)
            def write(conn):
                _epoch(conn, authority.epoch)
                receipt, checked, current = _lineage(conn, connection, sid)
                if contract.encoded(checked) != contract.encoded(binding) or current['db'] != context['db']:
                    raise RuntimeStoreError('report_revision_conflict')
                report = _apply(receipt, checked, action, params, int(time.time()), observation)
                if action != 'read':
                    raw = contract.encoded(receipt)
                    if len(raw.encode('utf-8')) > contract.MAX_RECEIPT_BYTES:
                        raise RuntimeStoreError('report_resource_limit')
                    conn.execute('UPDATE state_meta SET value=? WHERE key=?', (raw, POLICY_PREFIX + sid))
                return report
            result = authority.db._execute_write(write)
            # Exact saved record readback; uncertainty never creates a new id.
            with authority.db._read_ctx() as readback:
                stored = _receipt(readback, sid).get(contract.NAMESPACE, {}).get(params['request_id'])
                if contract.encoded(stored) != contract.encoded(result):
                    raise RuntimeStoreError('storage_unavailable')
            return {'report': contract.project(result)}


async def rpc(connection, action, ref, params):
    _host(connection)
    require_selected(connection)  # No tracked write or lineage/store access when OFF.
    if action not in {'request', 'ack', 'read'}:
        raise RuntimeStoreError('execution_disabled')
    try:
        if action == 'request':
            contract.request_fields(params)
        else:
            keys = {'origin_session_id', 'request_id'} | ({'expected_version', 'request_digest'} if action == 'ack' else set())
            if type(params) is not dict or set(params) != keys:
                raise ValueError('reporting-only-params-required')
            contract.request_fields(dict(origin_session_id=params['origin_session_id'], request_id=params['request_id'],
                                         capability='check', summary='check', ttl_seconds=1))
            if action == 'ack' and (type(params['expected_version']) is not int
                                   or type(params['request_digest']) is not str or len(params['request_digest']) != 64):
                raise ValueError('report-revision-conflict')
        from gateway.session_runtime_workers import tracked_write
        return await tracked_write(connection.authority, lambda: _transaction(connection, action, params))
    except PermissionError:
        raise  # Preserve the native delegated/path refusal, never reinterpret it as input.
    except (ValueError, TypeError, KeyError, UnicodeError, OSError, RecursionError) as exc:
        raise RuntimeStoreError('invalid_capability_report', detail=type(exc).__name__) from exc
