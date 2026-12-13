"""Verify a completed no-save insertion from the original ledger, without inspecting GCCP."""
from collections import Counter
from dataclasses import asdict
import json

from .native_cli import Rejected, command_resource_evidence
from .native_bootstrap import budget_rows_sha256
from .native_material_edit import verify_quantity_readback
from .native_quantity_batch import budget_snapshot, observed_rows
from .native_quantity_plan import section_path
from .native_resource_scan import RESOURCE_HEADERS, summarize
from .native_runtime import is_blank_quota, quota_trace_note
from .native_worker_support import snap
from .ports import SessionContext


def require(test, detail):
    if not test:
        raise Rejected('INSERT_AUDIT_MISMATCH', detail)


def verify_insert(ctx, before, zero, final, result, quantity, resources):
    path = result['target_path']
    base = budget_snapshot(before)
    original, inserted, updated = (observed_rows(c, ctx, base) for c in (before, zero, final))
    require(path in inserted and path in updated and
            (path not in original or is_blank_quota(original[path]['values'])), 'Expected a new or blank slot')
    def outside(data):
        return [v for k,v in data.items() if k != path and not k.startswith(path + '/')]
    require(outside(original) == outside(inserted) and list(inserted) == list(updated)
            and not any(k.startswith(path + '/') for k in original), 'Unrelated rows or row order changed')
    old = inserted[path]['values']
    require(old[1] == '定' and old[6] == old[8] == '0'
            and old[12].endswith(quota_trace_note(result['command_id'])), 'Zero-quantity insertion not verified')
    req = dict(path=path, expected=old[4], value=quantity, batch_id=result['command_id'])
    target = dict(path=path, column=4, material=old, value=quantity)
    actual = verify_quantity_readback(ctx, req, target, inserted, updated, final)
    require(actual == result['quota'], 'Final quota differs from receipt')
    detail = resources['rows']
    require(resources['headers'] == RESOURCE_HEADERS and detail and
            all(len(r['values']) == len(RESOURCE_HEADERS) for r in detail), 'Unsupported resource columns')
    materials = [r['values'] for k,r in updated.items() if k.startswith(path + '/')]
    require(Counter((v[0],v[2],v[3],v[6]) for v in materials) ==
            Counter((v[0],v[2],v[4],v[7]) for r in detail if (v := r['values'])[1] == '主'),
            'Budget materials and resource quantities disagree')
    changes = [dict(path=k, name=r['values'][2], before=r['values'][8], after=updated[k]['values'][8])
               for k,r in original.items() if path.startswith(k + '/')]
    require(changes and changes[0]['path'] == '/0' and path.rsplit('/',1)[0] in original,
            'Missing parent budget')
    return dict(section=section_path(updated, path), target_path=path, expression=actual[4],
                before_sha256=budget_rows_sha256(before), after_sha256=budget_rows_sha256(final),
                quantity=actual[6], unit=actual[3], unit_price=actual[7], budget_delta=actual[8],
                ancestors=changes, main_materials=materials, resources=resources,
                resource_review=summarize([dict(path=path, rows=detail)]))


def audit_insert(store, command_id):
    command = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
    require(command and command['phase'] == 'readback_verified', 'Completed command required')
    result = json.loads(command['result'])
    require(result.get('status') == 'native_insert_quantity_readback_verified_not_saved'
            and result['command_id'] == command_id and result['save_dispatches'] == 0,
            'Only a verified no-save quota-run receipt is supported')
    project = command['project_id']
    job_id = result['job_id']
    job = store.job(job_id)
    require(job['project_id'] == project and job['job_key'] == command_id, 'Wrong job or project')
    plan = json.loads(job['plan'])
    first, second = plan['actions']
    require([first['action_id'],second['action_id']] == ['insert','quantity'], 'Unexpected action sequence')
    key = first['payload']['quota_key']
    quantity = second['payload']['quantity']
    require([key['code'],'定',key['name'],key['unit']] == result['quota'][:4]
            and quantity['unit'] == key['unit'], 'Planned identity changed')
    contexts = {r['action_id']:json.loads(r['context']) for r in store.db.execute(
        'SELECT action_id,context FROM actions WHERE job_id=?', (job_id,))}
    ctx = SessionContext(**contexts['insert']['session'])
    require(ctx.project_id == project and contexts['quantity']['session'] == asdict(ctx), 'Wrong session')

    def evidence(ref, kind):
        item = store.read_evidence(ref, project)
        require(item['kind'] == kind and item['session_id'] == ctx.session_id, 'Unexpected evidence type or session')
        return item['data']

    pre_id, = contexts['insert']['preflight_evidence_ids']
    before = evidence(pre_id, 'new_quota_preflight')
    require(asdict(snap(budget_snapshot(before))) == contexts['insert']['expected_snapshot'] == plan['baseline_ref'],
            'Preflight differs from approved budget')
    captures = []
    for action, kind in [('insert','new_quota_zero_insert_verified'),
                         ('quantity','new_quota_quantity_and_resources_verified')]:
        observation = store.action_observation(job_id, action)
        ref, = observation.evidence_ids
        item = evidence(ref, kind)
        require(observation.data['target_path'] == item['target_path'] == result['target_path']
                and observation.snapshot == snap(budget_snapshot(item['capture'])), 'Action readback mismatch')
        if action == 'insert':
            require(contexts['quantity']['preflight_evidence_ids'] == [ref]
                    and contexts['quantity']['expected_snapshot'] == asdict(observation.snapshot),
                    'Unlinked quantity intent')
        else:
            require(ref == result['evidence_id'] and observation.data['quantity'] == quantity['value'],
                    'Quantity receipt mismatch')
        captures.append(item['capture'])
    resources = command_resource_evidence(store, dict(command, result=result))
    audit = verify_insert(ctx, before, *captures, result, quantity['value'], resources)
    return dict(status='insert_evidence_verified', command_id=command_id, historical=True,
                business_dispatches=0, save_dispatches=0, **audit)
