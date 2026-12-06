"""Pure reporting contract checks only: no DB, native identity proof or effects."""
import copy
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gateway import kanban_gap_reporting_contract as c


def denied(fn):
    try:
        fn()
    except (ValueError, TypeError):
        return
    raise AssertionError('negative control was accepted')


def main():
    binding = dict(profile_id='fixture-home', principal='fixture-principal', session_id='local-fixture',
                   board='board', task_id='task', run_id=1, owner_request_id='kanban-fixture')
    params = dict(origin_session_id='local-fixture', request_id='stable-1', capability='missing-tool',
                  summary='Internal owner must investigate missing capability', ttl_seconds=60)
    report = c.make_report(binding, params, 10)
    assert report['decision'] == 'unknown' and report['reason'] and report['next_action']
    assert report['observation']['observed_at'] is None
    assert report['observation']['trust'] == 'unobserved'
    public = c.project(report)
    assert public['profile_id'].startswith('profile-') and public['owner_id'].startswith('owner-')
    assert public['task_id'] == binding['task_id']
    observed = {'observed_at': 8, 'trust': 'host_storage_readback',
                'coverage': {'original_task_rows': 1, 'original_ended_run_rows': 1,
                             'capability_decision': 'not_observed', 'external_effects': 'not_observed'}}
    explicit = c.make_report(binding, params, 10, observation=observed)
    assert explicit['observation']['observed_at'] != explicit['created_at']
    for decision in ('accepted', 'declined', True, None):
        modified = copy.deepcopy(explicit)
        modified['decision'] = decision
        modified['digest'] = c.digest({key: modified[key] for key in c.DIGEST_FIELDS})
        denied(lambda: c.validate(modified, binding, 10))
    wrong_coverage = copy.deepcopy(observed)
    wrong_coverage['coverage']['original_task_rows'] = True
    denied(lambda: c.make_report(binding, params, 10, observation=wrong_coverage))
    denied(lambda: c.make_report(binding, params, 10, observation=dict(observed, observed_at=11)))
    ack = c.acknowledge(report, binding, version=1, request_digest=report['digest'], now=11)
    assert ack['version'] == 2 and ack['execution'] == 'not_started' and ack['authorization'] is False
    assert c.acknowledge(ack, binding, version=1, request_digest=report['digest'], now=12) == ack
    for version in (True, 1.0, 2, '1'):
        denied(lambda: c.acknowledge(report, binding, version=version, request_digest=report['digest'], now=11))
    denied(lambda: c.acknowledge(report, binding, version=1, request_digest='0'*64, now=11))
    denied(lambda: c.validate(report, dict(binding, run_id=True), 11))
    denied(lambda: c.validate(report, dict(binding, task_id='other'), 11))
    denied(lambda: c.validate(report, binding, 70))
    for field in ('grant', 'reserve', 'resume', 'callback', 'actor', 'consent', 'execution'):
        denied(lambda: c.request_fields(dict(params, **{field: True})))
    denied(lambda: c.request_fields(dict(params, ttl_seconds=True)))
    denied(lambda: c.request_fields(dict(params, summary='x'*2049)))
    denied(lambda: c.request_fields(dict(params, summary='\ud800')))
    tampered = copy.deepcopy(report)
    tampered['state'] = 'OWNER_ACKNOWLEDGED'
    denied(lambda: c.validate(tampered, binding, 11))
    from gateway.session_kanban_gap_reporting import _host
    from hermes_state_runtime import RuntimeStoreError
    try:
        _host(SimpleNamespace(native_owner=True, actor='owner', _operator=True))
    except RuntimeStoreError as exc:
        assert exc.reason == 'permission_denied'
    else:
        raise AssertionError('caller strings manufactured native identity')
    print('PASS pure-report-contract-and-forged-object-refusal; DB=false native-auth-proof=false effects=false')


if __name__ == '__main__':
    main()
