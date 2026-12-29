"""Reviewed numeric quota edits. A batch records progress, each row owns a durable command."""
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .native_batch_tx import cas_update_command
from .native_bootstrap import budget_rows_sha256
from .native_build import profile_path
from .native_cli import Rejected, digest, encoded, initialize_commands
from .native_delete import save_result
from .native_material_edit import (_parse_decimal, batch_quantity_dispatch, build_material_bridge, verify_batch_amounts,
                                   verify_quantity_readback)
from .native_runtime import displayed_quantity, normalize_quantity
from .native_worker_support import Ledger, RuntimeProfile, SessionManager, WindowsDesktop, execution_lock, rows, table
from .ports import SessionContext
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


HEADERS = ['编码', '类别', '名称', '单位', '工程量表达式', '含量', '工程量', '单价', '合价',
           '全费合价', '单位指标', '汇总类别', '备注']


def budget_snapshot(capture, *, post_edit=False):
    if (not isinstance(capture, dict) or capture.get('status') != 'observed'
            or capture.get('business_dispatches') != int(post_edit) or capture.get('callback_on_app_thread') is not True
            or (post_edit and (capture.get('setter_accepted') is not True
                               or capture.get('quantity_snapshot') != 'material.edit'))
            or capture.get('active_menu_actions') or not isinstance(capture.get('tables'), list)):
        raise Rejected('QUANTITY_SNAPSHOT_INVALID', 'Use the successful native-inspect result')
    budget = table(capture, '工程量表达式')
    if (budget['headers'] != HEADERS or not budget.get('model_id_session_only')
            or not budget.get('widget_id_session_only') or len(rows(budget)) != len(budget['rows'])
            or any(len(r['values']) != len(HEADERS) or not all(isinstance(v, str) for v in r['values'])
                   or r['depth'] != r['row_path_session_only'].count('/') - 1 for r in budget['rows'])):
        raise Rejected('QUANTITY_SNAPSHOT_INVALID', 'A complete budget with unique paths is required')
    return budget


def snapshot_capture(snapshot):
    if not isinstance(snapshot, dict) or snapshot.get('status') != 'ok':
        raise Rejected('QUANTITY_SNAPSHOT_INVALID', 'Use a successful full inspection')
    capture = snapshot.get('data')
    if snapshot.get('schema') == 'gccp.read-session.v1':
        if (not isinstance(capture, dict) or capture.get('source') != 'live'
                or capture.get('op') not in ('inspect', 'unit-budget') or capture.get('business_dispatches') != 0):
            raise Rejected('QUANTITY_SNAPSHOT_INVALID', 'Only full live frames are accepted')
        capture = capture.get('capture')
    return capture


def review_items(snapshot, request):
    capture = snapshot_capture(snapshot)
    budget = budget_snapshot(capture)
    original = rows(budget)
    if (not isinstance(request, dict) or set(request) != {'items'} or not isinstance(request['items'], list)
            or not 1 <= len(request['items']) <= 20):
        raise Rejected('QUANTITY_BATCH_INVALID', 'Provide 1 to 20 distinct reviewed items')
    targets = []
    seen = set()
    for index, item in enumerate(request['items'], 1):
        if (not isinstance(item, dict) or set(item) != {'path', 'quota_code', 'expected', 'value'}
                or not all(isinstance(v, str) and v for v in item.values())
                or not re.fullmatch(r'(?:/[0-9]+){3,12}', item['path']) or item['path'] in seen
                or any(not re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,4})?', item[k]) for k in ('expected', 'value'))):
            raise Rejected('QUANTITY_BATCH_INVALID', f'Item {index} requires a unique path and numeric literals')
        path = item['path']
        seen.add(path)
        old = original.get(path, {}).get('values')
        parent = original.get(path.rsplit('/', 1)[0], {}).get('values')
        value = normalize_quantity(item['value'])
        if (not old or not parent or parent[1] != '部' or old[1] not in ('定', '换')
                or old[0] != item['quota_code'] or not old[2] or not old[3] or old[4] != item['expected']
                or normalize_quantity(old[4]) == value
                or _parse_decimal(old[6]) != Decimal(displayed_quantity(old[3], old[4]))):
            raise Rejected('QUOTA_TARGET_MISMATCH', f'Item {index} differs or does not change the reviewed quota')
        displayed_quantity(old[3], value)  # Reject unsupported scales before the first dispatch.
        verify_batch_amounts(original, path)
        ancestor = path.rsplit('/', 1)[0]
        while ancestor:
            if not _parse_decimal(original[ancestor]['values'][8]).is_finite():
                raise Rejected('QUANTITY_AMOUNT_MISMATCH', 'Ancestor amount required')
            ancestor = ancestor.rsplit('/', 1)[0]
        targets.append(dict(path=path, material=old, quota=parent, column=4, value=value))
    return capture, targets


def observed_rows(capture, ctx, reviewed, *, post_edit=False):
    budget = budget_snapshot(capture, post_edit=post_edit)
    if (capture['pid'] != ctx.pid or capture['created_filetime'] != ctx.created_filetime
            or any(budget[key] != reviewed[key] for key in ('model_id_session_only', 'widget_id_session_only'))):
        raise Rejected('QUANTITY_SESSION_CHANGED', 'Original process and budget view required')
    return rows(budget)


def record_progress(store, batch, signature, child, phase, *, expected_parent_result=None, expected_child_result=None):
    """Commit parent progress and the active child's transition together, including the final row."""
    now = time.time_ns() // 1_000_000
    with store._transaction():
        if phase == 'armed_unknown':
            request = child['request']
            store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                             (request['command_id'], batch['project_id'], digest(request), phase,
                              encoded(child['result']), now))
        else:
            cas_update_command(
                store, child['request']['command_id'], expected_phase='armed_unknown', new_phase=phase,
                new_result=child['result'], expected_result=expected_child_result, project_id=batch['project_id'],
                error_code='COMMAND_CHANGED', message='Quantity step no longer pending or changed concurrently',
            )
        complete = len(batch['verified']) == batch['count']
        parent_phase = 'readback_verified' if complete else 'batch_progress'
        if not batch['verified'] and phase == 'armed_unknown':
            store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                             (batch['command_id'], batch['project_id'], signature, parent_phase, encoded(batch), now))
        else:
            cas_update_command(
                store, batch['command_id'], expected_phase='batch_progress', new_phase=parent_phase,
                new_result=batch, expected_result=expected_parent_result, request_digest=signature,
                project_id=batch['project_id'], error_code='COMMAND_CHANGED',
                message='Quantity batch changed concurrently during execution',
            )


def quantity_batch(state, runtime_root, project_id, command_id, snapshot, request, expected_sha256, *,
                   check_only=False, projection=None, audit=False):
    if audit and (check_only or projection is None):
        raise Rejected('QUANTITY_AUDIT_INVALID', 'Use --audit only with execution of a reviewed plan')
    if not re.fullmatch('[a-fA-F0-9]{64}', expected_sha256):
        raise Rejected('DISK_DIGEST_INVALID', 'Provide the reviewed current GPB7 SHA-256')
    expected_sha256 = expected_sha256.lower()
    if not re.fullmatch('[A-Za-z0-9_.:-]{1,92}', command_id):
        raise Rejected('IDENTIFIER_INVALID', 'Provide a bounded quantity batch command ID')
    extra = {}
    if projection is not None:
        from .native_quantity_plan import reviewed_plan
        if request is not None:
            raise Rejected('QUANTITY_PLAN_INVALID', 'Select one input')
        projection = reviewed_plan(snapshot, projection, project_id, expected_sha256)
        request = projection['request']
        extra['projection_sha256'] = digest(projection)
    try:
        capture, targets = review_items(snapshot, request)
    except (ArithmeticError, TypeError, KeyError, IndexError, AttributeError) as exc:
        raise Rejected('QUANTITY_SNAPSHOT_INVALID', 'Invalid reviewed budget or quantity') from exc
    reviewed = budget_snapshot(capture)
    signature = digest(dict(operation='quota-quantity-batch', project_id=project_id, request=request, disk=expected_sha256,
                            budget=budget_rows_sha256(capture), model=reviewed['model_id_session_only'],
                            widget=reviewed['widget_id_session_only'], pid=capture['pid'], birth=capture['created_filetime'],
                            **extra))
    ids = [f'{command_id}.q{i:02}' for i in range(1, len(targets)+1)]
    started = time.perf_counter()
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if not project:
            raise Rejected('PROJECT_NOT_BOUND', 'Bind the current test project first')
        with execution_lock(store.root, project['file_id']):
            prior = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
            if prior:
                if prior['request_digest'] == signature and prior['phase'] == 'readback_verified':
                    return dict(json.loads(prior['result']), receipt_only=True, new_business_dispatches=0,
                                current_state_revalidated=False)
                raise Rejected('COMMAND_ALREADY_RECORDED', 'Check the batch and its original row commands. No replay')
            if any(store.db.execute('SELECT 1 FROM native_cli_commands WHERE command_id=?', (key,)).fetchone()
                   for key in ids):
                raise Rejected('COMMAND_ALREADY_RECORDED', 'One or more child command IDs already exist')
            meta = json.loads(project['metadata'])
            ctx = SessionContext(**meta['session'])
            if (ctx.project_id != project_id or capture['pid'] != ctx.pid or capture['created_filetime'] != ctx.created_filetime
                    or meta.get('dirty') or store.load_pending(project_id) or NativeSaveAttempts(store).active(project_id)
                    or store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                        (project_id,)).fetchone()):
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Require the reviewed session with no pending actions')
            profile = profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))

            def validate_session():
                disk = manager.inspect_saved_open_identity(ctx, expected_sha256)
                if disk['file_id'] != project['file_id'] or ctx.project_file_id != disk['file_id']:
                    raise Rejected('PROJECT_IDENTITY_MISMATCH', 'The bound workcopy was replaced')

            validate_session()
            directory = Path(runtime_root).resolve() / 'material-edit' / uuid.uuid4().hex
            plan = [dict(target=t, intent='' if check_only else 'intent.' + uuid.uuid4().hex,
                         model=reviewed['model_id_session_only']) for t in targets]
            bridge = build_material_bridge(directory, command_id, meta, profile, quantity_plan=plan)
            prepared = time.perf_counter()
            check = bridge.call('quantity.check-batch', timeout=25)
            if (check.get('checked_count') != len(plan) or check.get('business_dispatches') != 0
                    or check.get('quantity_snapshot') != 'quantity.check-batch'
                    or check.get('callback_on_app_thread') is not True):
                raise Rejected('QUANTITY_CHECK_FAILED', 'Native verification required for every target')
            before, original = check, observed_rows(check, ctx, reviewed)
            if budget_rows_sha256(before) != budget_rows_sha256(capture):
                raise Rejected('QUANTITY_BUDGET_CHANGED', 'Reviewed budget no longer matches. No writes sent')
            validate_session()
            batch = dict(command_id=command_id, project_id=project_id, count=len(plan), child_ids=ids,
                         status='quantity_batch_incomplete', verified=[], save_dispatches=0,
                         runtime=str(directory), prepare_ms=round((prepared-started)*1000),
                         preflight_ms=round((time.perf_counter()-prepared)*1000), **extra)
            if check_only:
                return dict(batch, status='checked', business_dispatches=0, ipc_records=bridge.records)
            batch['plan_evidence_id'] = store.put_evidence(project_id, ctx.session_id, 'quantity_batch_review',
                dict(request=request, command_id=command_id, reviewed_sha256=budget_rows_sha256(capture), disk=expected_sha256,
                     child_ids=ids, preflight_records=bridge.records, plan=plan, projection=projection))
            for index, (key, step) in enumerate(zip(ids, plan, strict=True), 1):
                row_start = time.perf_counter()
                path = step['target']['path']
                old = step['target']['material']
                target = dict(step['target'], quota=original[path.rsplit('/', 1)[0]]['values'])
                row_request = dict(command_id=key, project_id=project_id, field='quantity', path=path,
                                   quota_code=old[0], quota_name=old[2], quota_unit=old[3], quota_note=old[12],
                                   expected=old[4], value=target['value'], batch_id=command_id)
                proof = store.put_evidence(project_id, ctx.session_id, 'native_material_edit_preflight',
                    dict(request=row_request, capture=before, intent_id=step['intent'], plan_evidence_id=batch['plan_evidence_id']))
                result = dict(command_id=key, status='armed_unknown', runtime=str(directory), batch_id=command_id,
                              preflight_evidence_id=proof, save_dispatches=0)
                child = dict(request=row_request, result=result)
                batch['active_command_id'] = key
                record_progress(store, batch, signature, child, 'armed_unknown')
                first = len(bridge.records)
                try:
                    action = bridge.call('material.edit', step['intent'], expected_target=target, timeout=25)
                    if (action.get('business_dispatches') != 1 or action.get('setter_accepted') is not True
                            or action.get('callback_on_app_thread') is not True):
                        raise ValueError('Expected exactly one accepted quantity change')
                    after = action
                    current = observed_rows(after, ctx, reviewed, post_edit=True)
                    actual = verify_quantity_readback(ctx, row_request, target, original, current, after)
                    if projection and budget_rows_sha256(after) != projection['steps'][index-1]['budget_sha256']:
                        raise Rejected('QUANTITY_PROJECTION_MISMATCH', 'Step differs from the projected budget')
                    # Cross the event loop once at completion to detect deferred recalculation.
                    if index == len(plan):
                        after = bridge.call('inspect', timeout=25)
                        observed_rows(after, ctx, reviewed)
                        if budget_rows_sha256(after) != budget_rows_sha256(action):
                            raise Rejected('QUANTITY_FINAL_DRIFT', 'Final independent budget differs')
                    validate_session()
                    evidence = store.put_evidence(project_id, ctx.session_id, 'native_material_edit_readback',
                        dict(capture=after, dispatch=action, preflight_evidence_id=proof))
                except (ValueError, OSError, ArithmeticError, RuntimeError, KeyError, IndexError, TypeError) as exc:
                    result.update(error=str(exc), ipc_records=bridge.records[first:])
                    save_result(store, result)
                    raise Rejected('NEEDS_RECONCILIATION', f'Stopped at {index}/{len(plan)}. Inspect {key}. No replay') from exc
                result.update(status='native_quota_quantity_verified_not_saved', business_dispatches=1,
                              target_path=path, quota=actual, evidence_id=evidence, ipc_records=bridge.records[first:])
                batch['verified'].append(dict(command_id=key, path=path, old=old[4], expression=actual[4],
                                              quantity=actual[6], total=actual[8], evidence_id=evidence,
                                              elapsed_ms=round((time.perf_counter()-row_start)*1000),
                                              readback='inline+inspect' if index == len(plan) else 'inline'))
                batch['active_command_id'] = None
                if index == len(plan):
                    batch.update(status='native_quantity_batch_verified_not_saved', business_dispatches=index,
                                 evidence_id=evidence, budget_sha256=budget_rows_sha256(after),
                                 elapsed_ms=round((time.perf_counter()-started)*1000))
                record_progress(store, batch, signature, child, 'readback_verified')
                before, original = after, current
            if audit:
                # A committed write cannot be reported as an unsubmitted request on audit failure.
                try:
                    proof = audit_quantity_batch(state, project_id, command_id, dict(status='ok', data=after))
                    return dict(batch, audit=proof, audit_source='final_independent_readback',
                                audited_elapsed_ms=round((time.perf_counter()-started)*1000))
                except (ValueError, KeyError, TypeError, ArithmeticError, OSError, RuntimeError, sqlite3.Error) as exc:
                    raise Rejected('QUANTITY_COMMITTED_AUDIT_FAILED',
                                   f'Batch {command_id} already committed. Do not replay. Check command-status '
                                   f'and quota-quantity-audit. {exc}') from exc
            return batch


def reconcile_batch_step(store, ctx, result, pre, dispatch, after, actual, *, expected_child_result=None):
    """Promote the active row and its parent together, without dispatching the next row."""
    req = pre['request']
    key = req['batch_id']
    row = store.db.execute("SELECT * FROM native_cli_commands WHERE command_id=? AND project_id=? "
                           "AND phase='batch_progress'", (key, ctx.project_id)).fetchone()
    if not row:
        raise Rejected('QUANTITY_RECONCILE_INVALID', 'Original incomplete batch required')
    parent = json.loads(row['result'])
    raw = store.read_evidence(pre['plan_evidence_id'], ctx.project_id)
    plan = raw['data']
    i = len(parent['verified'])
    budget = budget_snapshot(after)
    original = pre['capture']
    observed_rows(original, ctx, budget, post_edit=original.get('business_dispatches') == 1)
    observed_rows(after, ctx, budget)
    projected = plan.get('projection')
    extra = dict(projection_sha256=digest(projected)) if projected is not None else {}
    signature = digest(dict(operation='quota-quantity-batch', project_id=ctx.project_id, request=plan['request'],
                            disk=plan['disk'], budget=plan['reviewed_sha256'], model=budget['model_id_session_only'],
                            widget=budget['widget_id_session_only'], pid=ctx.pid, birth=ctx.created_filetime, **extra))
    if (row['request_digest'] != signature or raw['kind'] != 'quantity_batch_review'
            or raw['session_id'] != ctx.session_id or parent['plan_evidence_id'] != pre['plan_evidence_id']
            or parent['command_id'] != key or plan['command_id'] != key or result['batch_id'] != key
            or parent['project_id'] != ctx.project_id or parent['runtime'] != result['runtime']
            or parent['child_ids'] != plan['child_ids'] or parent['count'] != len(plan['plan'])
            or i >= parent['count'] or parent['active_command_id'] != req['command_id']
            or parent['child_ids'][i] != req['command_id'] or plan['plan'][i]['intent'] != pre['intent_id']
            or parent.get('projection_sha256') != extra.get('projection_sha256')):
        raise Rejected('QUANTITY_RECONCILE_INVALID', 'Batch signature, position or evidence changed')
    if i:
        prior = store.read_evidence(parent['verified'][-1]['evidence_id'], ctx.project_id)
        if prior['session_id'] != ctx.session_id or prior['data']['capture'] != original:
            raise Rejected('QUANTITY_RECONCILE_INVALID', 'Missing continuous prior budget')
    elif budget_rows_sha256(original) != plan['reviewed_sha256']:
        raise Rejected('QUANTITY_RECONCILE_INVALID', 'Initial budget changed')
    current_hash = budget_rows_sha256(after)
    if projected is not None and current_hash != projected['steps'][i]['budget_sha256']:
        raise Rejected('QUANTITY_PROJECTION_MISMATCH', 'Readback differs from the projected step')
    receipt = dispatch['receipt']
    if receipt.get('quantity_snapshot'):
        observed_rows(receipt, ctx, budget, post_edit=True)
        if budget_rows_sha256(receipt) != current_hash:
            raise Rejected('QUANTITY_FINAL_DRIFT', 'Accepted edit and fresh readback differ')
    evidence = store.put_evidence(ctx.project_id, ctx.session_id, 'native_material_edit_readback',
        dict(capture=after, dispatch=receipt, preflight_evidence_id=result['preflight_evidence_id']))
    result.update(status='native_quota_quantity_verified_not_saved', evidence_id=evidence, quota=actual,
                  target_path=req['path'], business_dispatches=1, readonly_reconciled=True, new_business_dispatches=0)
    result.pop('error', None)
    parent['verified'].append(dict(command_id=req['command_id'], path=req['path'], old=req['expected'],
                                   expression=actual[4], quantity=actual[6], total=actual[8],
                                   evidence_id=evidence, elapsed_ms=None, readback='reconciled'))
    parent['active_command_id'] = None
    if i+1 == parent['count']:
        parent.update(status='native_quantity_batch_verified_not_saved', business_dispatches=i+1,
                      budget_sha256=current_hash, evidence_id=evidence, elapsed_ms=None)
    record_progress(
        store, parent, signature, dict(request=req, result=result), 'readback_verified',
        expected_parent_result=row['result'], expected_child_result=expected_child_result,
    )
    return result


def reconcile_batch_no_dispatch(store, ctx, result, pre, dispatch, after, *, expected_child_result=None):
    """Close a blocked pre-write batch step as no_dispatch_verified and clear the active lock."""
    req = pre['request']
    key = req['batch_id']
    row = store.db.execute("SELECT * FROM native_cli_commands WHERE command_id=? AND project_id=? "
                           "AND phase='batch_progress'", (key, ctx.project_id)).fetchone()
    if not row:
        raise Rejected('QUANTITY_RECONCILE_INVALID', 'Original incomplete batch required')
    parent = json.loads(row['result'])
    raw = store.read_evidence(pre['plan_evidence_id'], ctx.project_id)
    plan = raw['data']
    i = len(parent['verified'])
    budget = budget_snapshot(after)
    original = pre['capture']
    observed_rows(original, ctx, budget, post_edit=original.get('business_dispatches') == 1)
    observed_rows(after, ctx, budget)
    projected = plan.get('projection')
    extra = dict(projection_sha256=digest(projected)) if projected is not None else {}
    signature = digest(dict(operation='quota-quantity-batch', project_id=ctx.project_id, request=plan['request'],
                            disk=plan['disk'], budget=plan['reviewed_sha256'], model=budget['model_id_session_only'],
                            widget=budget['widget_id_session_only'], pid=ctx.pid, birth=ctx.created_filetime, **extra))
    if (row['request_digest'] != signature or raw['kind'] != 'quantity_batch_review'
            or raw['session_id'] != ctx.session_id or parent['plan_evidence_id'] != pre['plan_evidence_id']
            or parent['command_id'] != key or plan['command_id'] != key or result['batch_id'] != key
            or parent['project_id'] != ctx.project_id or parent['runtime'] != result['runtime']
            or parent['child_ids'] != plan['child_ids'] or parent['count'] != len(plan['plan'])
            or i >= parent['count'] or parent['active_command_id'] != req['command_id']
            or parent['child_ids'][i] != req['command_id'] or plan['plan'][i]['intent'] != pre['intent_id']
            or parent.get('projection_sha256') != extra.get('projection_sha256')):
        raise Rejected('QUANTITY_RECONCILE_INVALID', 'Batch signature, position or evidence changed')
    if i:
        prior = store.read_evidence(parent['verified'][-1]['evidence_id'], ctx.project_id)
        if prior['session_id'] != ctx.session_id or prior['data']['capture'] != original:
            raise Rejected('QUANTITY_RECONCILE_INVALID', 'Missing continuous prior budget')
    elif budget_rows_sha256(original) != plan['reviewed_sha256']:
        raise Rejected('QUANTITY_RECONCILE_INVALID', 'Initial budget changed')
    if budget_rows_sha256(after) != budget_rows_sha256(original):
        raise Rejected('QUANTITY_READBACK_MISMATCH', 'Budget changed despite blocked batch step')
    evidence = store.put_evidence(ctx.project_id, ctx.session_id, 'native_material_edit_no_dispatch_readback',
        dict(capture=after, dispatch=dispatch['receipt'], preflight_evidence_id=result['preflight_evidence_id']))
    result.update(status='native_quota_quantity_no_dispatch_verified', evidence_id=evidence,
                  target_path=req['path'], business_dispatches=0, readonly_reconciled=True, new_business_dispatches=0)
    result.pop('error', None)
    parent['active_command_id'] = None
    parent['last_stopped_no_dispatch'] = req['command_id']
    record_progress(
        store, parent, signature, dict(request=req, result=result), 'no_dispatch_verified',
        expected_parent_result=row['result'], expected_child_result=expected_child_result,
    )
    return result


def audit_quantity_batch(state, project_id, command_id, snapshot, *, allow_partial=False):
    """Audit a complete batch or an explicitly requested settled prefix without calling a worker."""
    current = snapshot_capture(snapshot)
    model = budget_snapshot(current)

    def require(ok):
        if not ok:
            raise Rejected('QUANTITY_AUDIT_MISMATCH', 'Expected one verified, continuous batch and matching snapshot')

    if not (Path(state) / 'ledger.sqlite3').is_file():
        raise Rejected('PROJECT_NOT_BOUND', 'Use the original ledger')
    with closing(Ledger(state, read_only=True)) as store:
        store.db.execute('BEGIN')
        def command(key, *, parent_record=False):
            row = store.db.execute('SELECT * FROM native_cli_commands WHERE project_id=? AND command_id=?',
                                   (project_id, key)).fetchone()
            require(row and (row['phase'] == 'readback_verified'
                             or (parent_record and allow_partial and row['phase'] == 'batch_progress')))
            result = json.loads(row['result'])
            if parent_record:
                require((row['phase'] == 'batch_progress') == (result.get('status') == 'quantity_batch_incomplete'))
            require(result['command_id'] == key and result['save_dispatches'] == 0)
            return result, row['request_digest']

        def evidence(key, kind):
            item = store.read_evidence(key, project_id)
            require(item['session_id'] == ctx.session_id and item['kind'] == kind)
            return item['data']

        project = store.db.execute('SELECT metadata FROM projects WHERE project_id=?', (project_id,)).fetchone()
        require(project)
        ctx = SessionContext(**json.loads(project['metadata'])['session'])
        parent, signature = command(command_id, parent_record=True)
        require(parent.get('status') in ('native_quantity_batch_verified_not_saved', 'quantity_batch_incomplete'))
        partial = parent.get('status') == 'quantity_batch_incomplete'
        require(parent.get('project_id') == project_id and parent.get('active_command_id') is None)
        completed = len(parent['verified'])
        final_hash = budget_rows_sha256(current)
        if partial:
            require(0 < completed < parent['count'] and not store.db.execute(
                "SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'", (project_id,)).fetchone())
            for offset, key in enumerate(parent['child_ids'][completed:]):
                tail = store.db.execute('SELECT project_id, phase FROM native_cli_commands WHERE command_id=?',
                                        (key,)).fetchone()
                if offset == 0 and tail is not None:
                    require(tail['project_id'] == project_id and tail['phase'] == 'no_dispatch_verified')
                else:
                    require(tail is None)
        else:
            require(parent.get('status') == 'native_quantity_batch_verified_not_saved'
                    and parent['business_dispatches'] == parent['count'] == completed
                    and parent['budget_sha256'] == final_hash)
        observed_rows(current, ctx, model)
        plan = evidence(parent['plan_evidence_id'], 'quantity_batch_review')
        projection = plan.get('projection')
        extra = dict(projection_sha256=digest(projection)) if projection is not None else {}
        require(parent.get('projection_sha256') == extra.get('projection_sha256'))
        if projection is not None and (projection['model'] != model['model_id_session_only']
                                       or projection['widget'] != model['widget_id_session_only']):
            raise Rejected('QUANTITY_VIEW_CHANGED',
                           'Budget view identity changed, possibly after switching units. '
                           'Keep the original receipt, inspect the current project and do not replay the batch.')
        require(plan['command_id'] == command_id and plan['child_ids'] == parent['child_ids']
                and signature == digest(dict(operation='quota-quantity-batch', project_id=project_id,
                    request=plan['request'], disk=plan['disk'], budget=plan['reviewed_sha256'],
                    model=model['model_id_session_only'], widget=model['widget_id_session_only'],
                    pid=ctx.pid, birth=ctx.created_filetime, **extra)))
        previous = None
        inverse = []
        require(parent['count'] == len(plan['child_ids']) == len(plan['plan'])
                and plan['child_ids'] == [f'{command_id}.q{i+1:02}' for i in range(parent['count'])])
        for i, (key, step, summary) in enumerate(zip(plan['child_ids'][:completed], plan['plan'][:completed],
                                                       parent['verified'], strict=True)):
            child, checksum = command(key)
            require(key == f'{command_id}.q{i+1:02}' and child['batch_id'] == command_id
                    and child['status'] == 'native_quota_quantity_verified_not_saved'
                    and child['business_dispatches'] == 1 and child['evidence_id'] == summary['evidence_id']
                    and child['runtime'] == parent['runtime'] and summary['command_id'] == key)
            pre = evidence(child['preflight_evidence_id'], 'native_material_edit_preflight')
            post = evidence(child['evidence_id'], 'native_material_edit_readback')
            req, before, after = pre['request'], pre['capture'], post['capture']
            require(digest(req) == checksum and req['command_id'] == key and req['batch_id'] == command_id
                    and req['project_id'] == project_id and pre['intent_id'] == step['intent']
                    and pre['plan_evidence_id'] == parent['plan_evidence_id']
                    and post['preflight_evidence_id'] == child['preflight_evidence_id']
                    and post['dispatch'] == batch_quantity_dispatch(child, pre, ctx)['receipt'])
            if previous is None:
                require(budget_rows_sha256(before) == plan['reviewed_sha256'])
                _, targets = review_items(dict(status='ok', data=before), plan['request'])
                require(targets == [item['target'] for item in plan['plan']])
                if projection is not None:
                    from .native_quantity_plan import reviewed_plan
                    reviewed_plan(dict(status='ok', data=before), dict(status='ok', data=projection),
                                  project_id, plan['disk'])
                    require(projection['request'] == plan['request'])
            else:
                require(previous == before)
            original = observed_rows(before, ctx, model, post_edit=before.get('business_dispatches') == 1)
            updated = observed_rows(after, ctx, model, post_edit=after.get('business_dispatches') == 1)
            if post['dispatch'].get('quantity_snapshot'):
                observed_rows(post['dispatch'], ctx, model, post_edit=True)
                require((after == post['dispatch']) if i+1 < parent['count'] and not child.get('readonly_reconciled') else
                        (after['business_dispatches'] == 0 and
                         budget_rows_sha256(after) == budget_rows_sha256(post['dispatch'])))
            actual = verify_quantity_readback(ctx, req, step['target'], original, updated, after)
            if projection is not None:
                require(budget_rows_sha256(after) == projection['steps'][i]['budget_sha256'])
            require(actual == child['quota'] and summary['path'] == req['path'] and summary['old'] == req['expected']
                    and summary['expression'] == actual[4] and summary['quantity'] == actual[6]
                    and summary['total'] == actual[8])
            inverse.append(dict(path=req['path'], quota_code=actual[0], expected=actual[4], value=req['expected']))
            previous = after
        require(previous and budget_rows_sha256(previous) == final_hash)
        # Literal formatting is significant. Do not propose a reversal that would normalize the old expression.
        exact = all(normalize_quantity(item['value']) == item['value'] for item in inverse)
        proposal = dict(items=inverse) if exact else None
        if exact:
            review_items(snapshot, proposal)
        remaining = dict(items=plan['request']['items'][completed:]) if partial else None
        if remaining:
            review_items(snapshot, remaining)
        return dict(status='quantity_prefix_verified' if partial else 'quantity_evidence_verified',
                    command_id=command_id, verified_steps=len(inverse), remaining_request=remaining,
                    reviewed_sha256=plan['reviewed_sha256'], final_sha256=final_hash, disk_sha256=plan['disk'],
                    reverse_request=proposal, exact_literals=exact, live_revalidated=False,
                    business_dispatches=0, save_dispatches=0, **extra)
