"""Non-executing REQUEST/OWNER ACK data contract; these values confer no authority."""
import hashlib
import json
import math
import re

NAMESPACE = 'capability_requests_v1'
MAX_REPORTS = 16
MAX_REPORT_BYTES = 4096
MAX_RECEIPT_BYTES = 262144
# No authenticated capability-decision producer exists in this reporting stage.
# Do not invent accepted/denied mappings for CC's unrelated guard verdicts.
DECISIONS = frozenset({'unknown'})
DIGEST_FIELDS = ('schema', 'binding', 'request', 'created_at', 'expires_at', 'id',
                 'decision', 'reason', 'next_action', 'observation')


def encoded(value):
    def check(item):
        kind = type(item)
        if item is None or kind in (str, bool, int):
            return
        if kind is float and math.isfinite(item):
            return
        if kind is list:
            for part in item:
                check(part)
            return
        if kind is dict and all(type(key) is str for key in item):
            for part in item.values():
                check(part)
            return
        raise ValueError('unsupported-json-type')
    check(value)
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    raw.encode('utf-8')
    return raw


def digest(value):
    return hashlib.sha256(encoded(value).encode('utf-8')).hexdigest()


def text(value, limit):
    if type(value) is not str or not value or len(value.encode('utf-8')) > limit:
        raise ValueError('invalid-report-text')
    return value


def request_fields(params):
    if type(params) is not dict or set(params) != {'origin_session_id', 'request_id', 'capability', 'summary', 'ttl_seconds'}:
        raise ValueError('reporting-only-params-required')
    for key in ('origin_session_id', 'request_id'):
        if type(params[key]) is not str or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', params[key]):
            raise ValueError('invalid-report-identifier')
    text(params['capability'], 128)
    text(params['summary'], 2048)
    if type(params['ttl_seconds']) is not int or not 1 <= params['ttl_seconds'] <= 86400:
        raise ValueError('invalid-report-expiry')
    encoded(params)
    return dict(params)


def make_report(binding, request, now, *, observation=None):
    request = request_fields(request)
    record = dict(schema='capability-request/v1', binding=dict(binding), request=request,
                  created_at=now, expires_at=now + request['ttl_seconds'], execution='not_started',
                  authorization=False, version=1, state='REQUESTED', owner_ack=None,
                  decision='unknown', reason='No authenticated capability decision was observed; an owner ACK only accepts responsibility.',
                  next_action='The native owner must investigate under existing policy; do not execute or resume.',
                  observation=observation if observation is not None else {
                      'observed_at': None, 'trust': 'unobserved',
                      'coverage': {'original_task_rows': 0, 'original_ended_run_rows': 0,
                                   'capability_decision': 'not_observed', 'external_effects': 'not_observed'}})
    record['id'] = digest([binding, request['request_id']])
    record['digest'] = digest({key: record[key] for key in DIGEST_FIELDS})
    validate(record, binding, now)
    return record


def validate(record, binding, now):
    expected = {'schema', 'binding', 'request', 'created_at', 'expires_at', 'execution', 'authorization',
                'version', 'state', 'owner_ack', 'id', 'digest', 'decision', 'reason', 'next_action', 'observation'}
    if type(record) is not dict or set(record) != expected or len(encoded(record).encode('utf-8')) > MAX_REPORT_BYTES:
        raise ValueError('invalid-report')
    if encoded(record['binding']) != encoded(binding) or record['schema'] != 'capability-request/v1':
        raise ValueError('report-binding-mismatch')
    request_fields(record['request'])
    if (record['execution'] != 'not_started' or record['authorization'] is not False
            or type(record['version']) is not int or record['version'] not in (1, 2)):
        raise ValueError('execution-disabled')
    if (type(record['created_at']) is not int or type(record['expires_at']) is not int
            or record['expires_at'] != record['created_at'] + record['request']['ttl_seconds']):
        raise ValueError('invalid-report-expiry')
    if record['id'] != digest([binding, record['request']['request_id']]):
        raise ValueError('report-id-mismatch')
    if record['digest'] != digest({key: record[key] for key in DIGEST_FIELDS}):
        raise ValueError('report-digest-mismatch')
    validate_observation(record)
    ack = record['owner_ack']
    if record['version'] == 1:
        if record['state'] != 'REQUESTED' or ack is not None:
            raise ValueError('invalid-owner-ack')
    elif (record['state'] != 'OWNER_ACKNOWLEDGED' or type(ack) is not dict
          or set(ack) != {'principal', 'request_version', 'request_digest', 'at'}
          or ack['principal'] != binding['principal'] or type(ack['request_version']) is not int
          or ack['request_version'] != 1 or ack['request_digest'] != record['digest']
          or type(ack['at']) is not int or not record['created_at'] <= ack['at'] < record['expires_at']):
        raise ValueError('invalid-owner-ack')
    if not record['created_at'] <= now < record['expires_at']:
        raise ValueError('report-expired')
    return record


def validate_observation(record):
    if type(record['decision']) is not str or record['decision'] not in DECISIONS:
        raise ValueError('capability-decision-not-observed')
    text(record['reason'], 512)
    text(record['next_action'], 512)
    observation = record['observation']
    if type(observation) is not dict or set(observation) != {'observed_at', 'trust', 'coverage'}:
        raise ValueError('invalid-observation')
    stamp, trust = observation['observed_at'], observation['trust']
    if trust == 'host_storage_readback':
        if type(stamp) is not int or not 0 <= stamp <= record['created_at']:
            raise ValueError('invalid-observation-time')
        rows = 1
    elif trust == 'unobserved' and stamp is None:
        rows = 0
    else:
        raise ValueError('invalid-observation-trust')
    if encoded(observation['coverage']) != encoded({
            'original_task_rows': rows, 'original_ended_run_rows': rows,
            'capability_decision': 'not_observed', 'external_effects': 'not_observed'}):
        raise ValueError('invalid-observation-coverage')


def project(record):
    """Local RPC projection, NOT a CC#260 feed or an authority receipt.

    Validate against the private binding in storage; client IDs/digests are opaque.
    Never return a profile home, OS principal or board path as an identifier.
    """
    binding = record['binding']
    public = dict(binding, profile_id='profile-' + digest(binding['profile_id']),
                  principal='owner-' + digest(binding['principal']),
                  board='board-' + digest(binding['board']))
    task = binding['task_id']
    public['task_id'] = task if type(task) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', task) else 'task-' + digest(task)
    public['owner_request_id'] = 'admission-' + digest(binding['owner_request_id'])
    result = dict(record, schema='capability-request-projection/v1', binding=public, profile_id=public['profile_id'],
                  task_id=public['task_id'], owner_id=public['principal'])
    if record['owner_ack'] is not None:
        result['owner_ack'] = dict(record['owner_ack'], principal=public['principal'])
    return result


def acknowledge(record, binding, *, version, request_digest, now):
    validate(record, binding, now)
    if type(version) is not int or version != 1 or request_digest != record['digest']:
        raise ValueError('report-revision-conflict')
    if record['version'] == 2:
        return record  # Same authenticated principal/exact request retry, never a new approval.
    result = dict(record, version=2, state='OWNER_ACKNOWLEDGED', owner_ack={
        'principal': binding['principal'], 'request_version': 1, 'request_digest': record['digest'], 'at': now})
    return validate(result, binding, now)
