"""Single-row native deletion against a bound GCCP budget, with durable no-replay intent."""

from decimal import Decimal, InvalidOperation
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import time
import uuid
import zipfile

from gccp_foundation.application.native_cli import Rejected, digest, encoded, initialize_commands
from gccp_foundation.application.native_runtime import _replace, normalize_quantity, render_transport
from gccp_foundation.application.native_build import TEMPLATES, compile_bridge, profile_path
from gccp_foundation.application.native_worker_support import (
    Ledger, RuntimeProfile, SessionManager, WindowsDesktop, execution_lock, file_sha256, project_window_prefix, rows, table,
)
from gccp_foundation.application.ports import SessionContext
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


ACTIONS = {
    'temporary': ('PreDelete', '临时删除'),
    'permanent': ('Delete', '删除'),
}


def build_bridge(directory, profile, session, title, request, *, confirm_only=False):
    templates = TEMPLATES
    generated = render_transport(templates, directory, request['command_id'], session, profile, title)
    action, label = ACTIONS[request['mode']]
    constants = {
        'kParent': request['parent_id'] or '', 'kCode': request['code'], 'kName': request['name'],
        'kUnit': request['unit'], 'kAction': action, 'kActionText': label,
        'kQuantity': request.get('expected_quantity') or '',
        'kKind': request.get('kind', '定'), 'kNote': request.get('expected_note', ''),
        'kPath': request.get('path', ''),
        'kParentQuota': request.get('parent_quota', ''),
    }
    header = ''.join(f'static const QString {name} = QStringLiteral({json.dumps(value, ensure_ascii=False)});\n'
                     for name, value in constants.items())
    header += f'static constexpr bool kConfirmOnly = {str(confirm_only).lower()};\n'
    header += f'static constexpr bool kMatchNote = {str("expected_note" in request).lower()};\n'
    header += f'static constexpr bool kNavigateTarget = {str(request.get("navigate_target") is True).lower()};\n'
    sections = ', '.join(json.dumps(name, ensure_ascii=False) for name in request.get('parent_sections', []))
    header += 'static const QStringList kSections{' + sections + '};\n'
    generated['operations.h'] = header + (templates/'delete.h.in').read_text(encoding='utf-8')
    generated['bridge.cpp'] = _replace(generated['bridge.cpp'],
        'QStringList{"insert","material.confirm","note.commit","quantity.commit","name.set","quantity.set","quantity.normal.zero","quantity.normal.one","save"}.contains(op)',
        'op == "quota.delete" || op == "quota.delete.confirm"')
    directory.mkdir(parents=True, exist_ok=False)
    for name, source in generated.items():
        (directory/name).write_text(source, encoding='utf-8', newline='\n')
    compile_bridge(directory)
    return load_bridge(directory)


def load_bridge(directory):
    spec = importlib.util.spec_from_file_location('_gccp_delete_bridge', Path(directory)/'cli_bridge.py')
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    return client.NativeBridge()


def verified_delta(before, after, mode):
    """Compare unrelated rows after removing the target subtree and normalizing indices."""
    target = before['target']
    path = target['path']
    parent, slot = path.rsplit('/', 1)
    slot = int(slot)
    old = rows(table(before, '工程量表达式'))
    new = rows(table(after, '工程量表达式'))
    if after['target_matches'] != (1 if mode == 'temporary' else 0):
        raise ValueError('Target retention/removal did not match the requested mode')
    if mode == 'temporary':
        post = after['target']
        if post['path'] != path or not any(post['strikeout']) or post['values'][:4] != target['values'][:4]:
            raise ValueError('Retained row has no verified temporary-delete marker')
    segments = path.strip('/').split('/')
    affected = ['/' + '/'.join(segments[:depth]) for depth in range(1, len(segments))]
    old_outside = {k: r for k, r in old.items() if k != path and not k.startswith(path+'/')}
    new_outside = {}
    for k, row in new.items():
        if mode == 'temporary' and (k == path or k.startswith(path+'/')):
            continue
        if mode == 'permanent' and k.startswith(parent+'/'):
            child, _, descendants = k[len(parent)+1:].partition('/')
            if int(child) >= slot:
                k = f'{parent}/{int(child)+1}' + ('/'+descendants if descendants else '')
        new_outside[k] = {**row, 'row_path_session_only': k}
    totals = {}
    try:
        amount = Decimal(target['values'][8])
        for k in affected:
            prev, curr = old_outside[k]['values'], new_outside[k]['values']
            old_total, new_total = Decimal(prev[8]), Decimal(curr[8])
            if abs(old_total - new_total - amount) > Decimal('0.01'):
                raise ValueError('GCCP subtotal did not change by the target amount')
            totals[k] = {'before':prev[8], 'after':curr[8]}
            old_outside[k] = {**old_outside[k], 'values':prev[:8]+curr[8:9]+prev[9:]}
    except (InvalidOperation, KeyError) as exc:
        raise ValueError('GCCP subtotal readback unavailable') from exc
    if old_outside != new_outside:
        raise ValueError('Non-target budget rows changed during deletion')
    return totals


def delete_quota(state, runtime_root, request):
    phase_started = time.perf_counter()
    timings = {}
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', request['command_id']):
        raise Rejected('IDENTIFIER_INVALID', 'Explicit bounded command_id required')
    sections = request.get('parent_sections')
    if sections is not None:
        if (request['parent_id'] is not None or not 1 <= len(sections) <= 10
                or any(not value.strip() or len(value) > 240 or any(ord(ch) < 32 for ch in value)
                       for value in sections)
                or request.get('expected_quantity') is None):
            raise Rejected('DELETE_SCOPE_INVALID', 'Section path and exact displayed quantity required')
        request['expected_quantity'] = normalize_quantity(request['expected_quantity'], allow_zero=True)
        if 'path' in request and not re.fullmatch(r'(?:/\d+){3,12}', request['path']):
            raise Rejected('DELETE_SCOPE_INVALID', 'Use a reviewed native-inspect quota row path')
        note = request.get('expected_note', '')
        if len(note) > 2048 or any(ord(char) < 32 and char not in '\n\r\t' for char in note):
            raise Rejected('TARGET_IDENTITY_INVALID', 'Expected remark exceeds the supported size or characters')
    elif not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', request['parent_id'] or ''):
        raise Rejected('IDENTIFIER_INVALID', 'Explicit bounded parent_id required')
    for name in ('code', 'name', 'unit'):
        value = request[name]
        if request.get('kind') == '部' and name in ('code', 'unit') and not value:
            continue
        if not value.strip() or len(value) > 256 or any(ord(ch) < 32 for ch in value):
            raise Rejected('TARGET_IDENTITY_INVALID', f'Exact nonempty {name} required')
    project_id, command_id = request['project_id'], request['command_id']
    mode = request['mode']
    if mode not in ACTIONS:
        raise Rejected('DELETE_MODE_INVALID', 'Choose temporary or permanent explicitly')
    parent_quota = request.get('parent_quota')
    if ((request.get('kind') == '主') != bool(parent_quota)
            or (parent_quota and (mode != 'temporary' or not sections or len(parent_quota) > 256
                                  or any(ord(char) < 32 for char in parent_quota)))):
        raise Rejected('DELETE_SCOPE_INVALID', 'Main material temporary deletion requires its exact parent quota')
    store = Ledger(state)
    try:
        initialize_commands(store)
        saves = NativeSaveAttempts(store)
        signature = digest(request)
        prior = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
        if prior:
            if prior['request_digest'] != signature:
                raise Rejected('IDEMPOTENCY_CONFLICT', 'command_id has different business parameters')
            if prior['phase'] != 'readback_verified':
                raise Rejected('NEEDS_RECONCILIATION', 'Prior deletion outcome is unknown. Inspect command-status without redispatch.')
            return {**json.loads(prior['result']), 'idempotent_reentry': True,
                    'receipt_only': True, 'current_state_revalidated': False,
                    'new_business_dispatches': 0, 'new_confirmation_dispatches': 0}
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if not project:
            raise Rejected('PROJECT_NOT_BOUND', 'Current project must be bound first')
        with execution_lock(state, project['file_id']):
            meta = json.loads(project['metadata'])
            ctx = SessionContext(**meta['session'])
            profile = profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
            meta = manager.validate_session(ctx)
            if meta.get('dirty') or store.load_pending(project_id) or saves.active(project_id):
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve existing business or Save intent first')
            if store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'", (project_id,)).fetchone():
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve existing CLI intent first')
            scope = hashlib.sha256(command_id.encode()).hexdigest()[:20]
            directory = Path(runtime_root).resolve()/'delete'/scope/uuid.uuid4().hex[:12]
            timings['identity_and_session_ms'] = round((time.perf_counter()-phase_started)*1000)
            phase_started = time.perf_counter()
            bridge = build_bridge(directory, profile, meta['session'], project_window_prefix(meta['workcopy_path']), request)
            timings['bridge_prepare_compile_ms'] = round((time.perf_counter()-phase_started)*1000)
            phase_started = time.perf_counter()
            try:
                before = bridge.call('inspect', timeout=30)
            except TimeoutError as exc:
                raise Rejected('DELETE_PREFLIGHT_TIMEOUT_NO_DISPATCH',
                               'Read-only preflight timed out before any delete intent. Check the application and binding before retrying.') from exc
            budget = table(before, '工程量表达式')
            if before['modals']:
                raise Rejected('DELETE_WINDOW_BLOCKED', 'A modal dialog is visible. Inspect it before deleting.')
            if before.get('menu_open'):
                dismissed = bridge.call('dismiss.menu', timeout=15)
                before = bridge.call('inspect', timeout=30)
                refreshed = table(before, '工程量表达式')
                if (not dismissed.get('menu_dismissed') or before['modals'] or before.get('menu_open')
                        or refreshed['rows'] != budget['rows']):
                    raise Rejected('DELETE_MENU_DISMISS_NOT_VERIFIED', 'The budget must be unchanged after closing the menu')
                budget = refreshed
            if before['target_matches'] != 1:
                raise Rejected('DELETE_TARGET_NOT_UNIQUE', 'The exact quota must exist once under the requested budget parent')
            action, label = ACTIONS[mode]
            if sum(item['name'] == action and item['text'] == label and (item['enabled'] or request.get('navigate_target'))
                   for item in before['delete_actions']) != 1:
                raise Rejected('DELETE_ACTION_UNAVAILABLE', 'The reviewed budget action is not available')
            target = before['target']
            if sections is not None:
                current = budget['current']
                if (target['values'][6] != request['expected_quantity']
                        or (not request.get('navigate_target') and (
                            current.get('verified') is not True
                            or current.get('row_path_session_only') != target['path']
                            or current.get('values') != target['values']))):
                    raise Rejected('DELETE_TARGET_NOT_CURRENT', 'Current exact quota and its expected quantity are required')
            if mode == 'temporary' and any(target['strikeout']):
                raise Rejected('ALREADY_TEMPORARY_DELETED', 'Use a fresh readback to inspect the existing temporary deletion')
            intent = 'intent.'+uuid.uuid4().hex
            pre = store.put_evidence(project_id, ctx.session_id, 'native_quota_delete_preflight',
                                     dict(request=request, capture=before, intent_id=intent))
            timings['preflight_identity_location_read_ms'] = round((time.perf_counter()-phase_started)*1000)
            result = dict(command_id=command_id, mode=mode, action=ACTIONS[mode][0],
                          target=target['values'], parent_id=request['parent_id'], preflight_evidence_id=pre,
                          runtime=str(directory), save_dispatches=0, status='armed_unknown', timings_ms=timings)
            with store._transaction():
                if store.load_pending(project_id) or saves.active(project_id):
                    raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'A new pending action or Save blocks deletion')
                store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                    (command_id, project_id, signature, 'armed_unknown', encoded(result), int(time.time()*1000)))
            try:
                phase_started = time.perf_counter()
                dispatch = bridge.call('quota.delete', intent, timeout=30, expected_target=target['values'])
                if not dispatch.get('native_delete_queued'):
                    raise ValueError('Native deletion did not return a dispatch acknowledgement')
                result.update(business_dispatches=1, ipc_records=bridge.records)
                after = bridge.call('inspect', timeout=30,
                                    expected_target=[target['path']] if mode == 'temporary' else None)
                result.update(ipc_records=bridge.records)
                timings['delete_and_first_full_read_ms'] = round((time.perf_counter()-phase_started)*1000)
                if after['modals']:
                    pending = store.put_evidence(project_id, ctx.session_id, 'native_quota_delete_readback',
                        dict(dispatch=dispatch, capture=after, preflight_evidence_id=pre))
                    result.update(evidence_id=pending, modals=after['modals'], target_after=after.get('target'))
                    save_result(store, result)
                    if mode != 'permanent':
                        raise ValueError('Unexpected temporary-delete dialog')
                    return confirm_permanent(store, ctx, bridge, before, after, intent, result)
                return finish_delete(store, ctx, result, before, after, dispatch)
            except (ValueError, OSError, RuntimeError) as exc:
                result.update(ipc_records=bridge.records)
                stop_delete(store, result, exc)
    finally:
        store.close()


def save_result(store, result, phase='armed_unknown'):
    with store._transaction():
        changed = store.db.execute(
            "UPDATE native_cli_commands SET phase=?,result=? WHERE command_id=? AND phase='armed_unknown'",
            (phase, encoded(result), result['command_id']))
        if changed.rowcount != 1:
            raise Rejected('COMMAND_CHANGED', 'The recorded command intent changed during execution')


def stop_delete(store, result, exc):
    result['error'] = str(exc)
    save_result(store, result)
    raise Rejected('NEEDS_RECONCILIATION', str(exc) + ' Inspect command-status. Do not repeat the deletion.') from exc


def finish_delete(store, ctx, result, before, after, dispatch):
    proof = store.put_evidence(ctx.project_id, ctx.session_id, 'native_quota_delete_readback',
        dict(dispatch=dispatch, capture=after, preflight_evidence_id=result['preflight_evidence_id'],
             pending_confirmation_evidence_id=result.get('pending_confirmation_evidence_id')))
    result.update(evidence_id=proof, modals=after['modals'], target_after=after.get('target'))
    if after['modals']:
        raise ValueError('An unresolved dialog remains after deletion')
    if (after.get('target_matches') == 1
            and after.get('target') == before['target']
            and table(after, '工程量表达式')['rows'] == table(before, '工程量表达式')['rows']):
        result.pop('error', None)
        result.update(status='native_delete_no_effect_verified')
        save_result(store, result, 'readback_verified')
        return result
    totals = verified_delta(before, after, result['mode'])
    result.pop('error', None)
    result.update(status='native_delete_readback_verified_not_saved', totals=totals)
    save_result(store, result, 'readback_verified')
    return result


def require_confirmation(before, pending):
    dialogs = pending['modals']
    if len(dialogs) != 1:
        raise ValueError('Exactly one native deletion dialog is required')
    dialog = dialogs[0]
    if (dialog['class'] != 'GCCPMessageBox' or dialog['title'] != '确认' or
            sorted(t for t in dialog['buttons'] if t) != ['否', '是'] or
            dialog['labels'].count("<p style='line-height:23px;'>确认要删除当前选中行吗？</p>") != 1):
        raise ValueError('Unrecognized deletion confirmation. Inspect the recorded dialog.')
    model = table(pending, '工程量表达式')
    if (pending['target_matches'] != 1 or pending['target'] != before['target'] or
            model['current']['row_path_session_only'] != before['target']['path'] or
            model['rows'] != table(before, '工程量表达式')['rows']):
        raise ValueError('The pending deletion target or budget changed before confirmation')


def confirm_permanent(store, ctx, bridge, before, pending, intent, result):
    confirmation_started = time.perf_counter()
    if result.get('confirmation_armed'):
        raise ValueError('Confirmation may have been dispatched. Do not send it again.')
    require_confirmation(before, pending)
    result.update(confirmation_armed=True, pending_confirmation_evidence_id=result['evidence_id'])
    save_result(store, result)
    try:
        confirmed = bridge.call('quota.delete.confirm', intent, timeout=30, expected_target=before['target']['values'])
        if confirmed.get('native_delete_confirmation_clicked') is not True:
            raise ValueError('No receipt for the native confirmation')
        result['confirmation_dispatches'] = 1
        after = bridge.call('inspect', timeout=30)
    finally:
        result['ipc_records'] = list(dict.fromkeys(result['ipc_records'] + bridge.records))
        result.setdefault('timings_ms', {})['confirmation_and_final_full_read_ms'] = round((time.perf_counter()-confirmation_started)*1000)
    return finish_delete(store, ctx, result, before, after, confirmed)


def confirm_pending_delete(state, command_id, *, reviewed_file_sha256=None):
    """Finish the already dispatched permanent action without invoking Delete again."""
    store = Ledger(state)
    try:
        initialize_commands(store)
        row = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
        if not row:
            raise Rejected('COMMAND_NOT_FOUND', 'An original deletion command is required')
        result = json.loads(row['result'] or '{}')
        if result.get('mode') != 'permanent':
            raise Rejected('CONFIRMATION_NOT_AVAILABLE', 'Only a permanent deletion has this confirmation')
        if row['phase'] == 'readback_verified':
            return {**result, 'idempotent_reentry': True, 'receipt_only': True,
                    'new_business_dispatches': 0, 'new_confirmation_dispatches': 0}
        if result.get('confirmation_armed') or not result.get('evidence_id') or result.get('business_dispatches') != 1:
            raise Rejected('CONFIRMATION_NOT_AVAILABLE', 'No unconfirmed, recorded native dialog for this command')
        project_id = row['project_id']
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        with execution_lock(state, project['file_id']):
            current = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
            if dict(current) != dict(row):
                raise Rejected('COMMAND_CHANGED', 'Deletion state changed before confirmation')
            meta = json.loads(project['metadata'])
            ctx = SessionContext(**meta['session'])
            profile = profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
            disk_identity = None
            if reviewed_file_sha256 is None:
                manager.validate_session(ctx)
            else:
                if not re.fullmatch(r'[0-9a-f]{64}', reviewed_file_sha256):
                    raise Rejected('DISK_DIGEST_INVALID', 'A reviewed current-file SHA256 is required')
                disk_identity = manager.inspect_saved_open_identity(ctx, reviewed_file_sha256, allow_disabled_window=True)
                try:
                    with zipfile.ZipFile(disk_identity['path']) as archive:
                        if archive.testzip() is not None:
                            raise Rejected('DISK_CRC_MISMATCH', 'Current project file has a failed CRC')
                except zipfile.BadZipFile as exc:
                    raise Rejected('DISK_CRC_MISMATCH', 'Current project file is not a readable archive') from exc
            request, before, recorded, dispatch, intent = pending_delete_evidence(store, row, ctx, result)
            require_confirmation(before, recorded)
            directory = Path(result['runtime'])/('confirm-'+uuid.uuid4().hex[:12])
            bridge = build_bridge(directory, profile, meta['session'], project_window_prefix(meta['workcopy_path']),
                                  request, confirm_only=True)
            fresh = bridge.call('inspect', timeout=30)
            if fresh['modals'] != recorded['modals']:
                raise Rejected('CONFIRMATION_NOT_AVAILABLE', 'Recorded native dialog changed')
            if disk_identity is not None:
                current_disk = manager.inspect_saved_open_identity(ctx, reviewed_file_sha256, allow_disabled_window=True)
                if current_disk != disk_identity:
                    raise Rejected('SESSION_CHANGED', 'Reviewed disk identity changed during modal inspection')
                result['reviewed_confirmation_disk_identity'] = disk_identity
            try:
                final = confirm_permanent(store, ctx, bridge, before, fresh, intent, result)
                return {**final, 'new_business_dispatches': 0, 'new_confirmation_dispatches': 1}
            except (ValueError, OSError, RuntimeError) as exc:
                stop_delete(store, result, exc)
    finally:
        store.close()

def pending_delete_evidence(store, row, ctx, result):
    pre = store.read_evidence(result['preflight_evidence_id'], ctx.project_id)
    pending_id = result.get('pending_confirmation_evidence_id') or result['evidence_id']
    pending = store.read_evidence(pending_id, ctx.project_id)
    request = pre['data']['request']
    dispatch = pending['data']['dispatch']
    if (pre['kind'] != 'native_quota_delete_preflight' or pending['kind'] != 'native_quota_delete_readback' or
            pre['session_id'] != ctx.session_id or pending['session_id'] != ctx.session_id or
            pending['data']['preflight_evidence_id'] != result['preflight_evidence_id'] or
            digest(request) != row['request_digest'] or dispatch.get('native_delete_queued') is not True):
        raise Rejected('CONFIRMATION_NOT_AVAILABLE', 'Original action and native session proof required')
    return request, pre['data']['capture'], pending['data']['capture'], dispatch, pre['data']['intent_id']


def reconcile_pending_delete(state, command_id):
    """Verify an original deletion with no new business dispatch."""
    store = Ledger(state)
    try:
        initialize_commands(store)
        row = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
        if not row:
            raise Rejected('COMMAND_NOT_FOUND', 'An original deletion command is required')
        result = json.loads(row['result'] or '{}')
        if result.get('mode') not in ACTIONS:
            raise Rejected('RECONCILIATION_NOT_AVAILABLE', 'A recorded deletion is required')
        if row['phase'] == 'readback_verified':
            return {**result, 'idempotent_reentry': True, 'receipt_only': True, 'new_business_dispatches': 0}
        if row['phase'] == 'no_dispatch_verified':
            return {**result, 'receipt_only': True, 'new_business_dispatches': 0}
        if row['phase'] == 'armed_unknown' and not result.get('evidence_id'):
            return reconcile_blocked_delete(store, row, result)
        if not result.get('evidence_id') or result.get('business_dispatches') != 1:
            raise Rejected('RECONCILIATION_NOT_AVAILABLE', 'Original dispatch and dialog evidence required')
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (row['project_id'],)).fetchone()
        with execution_lock(state, project['file_id']):
            current = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
            if dict(current) != dict(row):
                raise Rejected('COMMAND_CHANGED', 'Deletion state changed before reconciliation')
            meta = json.loads(project['metadata'])
            ctx = SessionContext(**meta['session'])
            profile = profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
            request, before, recorded, dispatch, _ = pending_delete_evidence(store, row, ctx, result)
            if result['mode'] == 'permanent':
                if recorded['modals']:
                    require_confirmation(before, recorded)
                elif (result.get('confirmation_armed') or recorded.get('target') != before['target']
                        or table(recorded, '工程量表达式')['rows'] != table(before, '工程量表达式')['rows']):
                    raise Rejected('DELETE_EVIDENCE_MISMATCH', 'The original no-effect deletion readback is required')
                bridge = load_bridge(result['runtime'])
            else:
                directory = Path(result['runtime']).parents[2] / ('drec-' + uuid.uuid4().hex[:12])
                bridge = build_bridge(directory, profile, meta['session'],
                                      project_window_prefix(meta['workcopy_path']), request, confirm_only=True)
            after = bridge.call('inspect', timeout=30,
                                expected_target=[before['target']['path']] if result['mode'] == 'temporary' else None)
            if after['modals']:
                raise Rejected('CONFIRMATION_STILL_OPEN', 'Original deletion still awaits confirmation')
            if (after['pid'] != ctx.pid or after['created_filetime'] != ctx.created_filetime or
                    after['callback_on_app_thread'] is not True):
                raise Rejected('SESSION_CHANGED', 'Original bound process required')
            disk = manager.inspect_saved_open_identity(ctx, file_sha256(Path(meta['workcopy_path'])))
            result.update(readonly_reconciled=True, new_business_dispatches=0, new_confirmation_dispatches=0,
                          observed_disk_identity=disk, pending_confirmation_evidence_id=result['evidence_id'],
                          ipc_records=list(dict.fromkeys(result['ipc_records'] + bridge.records)))
            return finish_delete(store, ctx, result, before, after, dispatch)
    finally:
        store.close()


def reconcile_blocked_delete(store, row, result):
    """Close a deletion intent only when the native guard proved it stopped before queueing."""
    project_id = row['project_id']
    project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
    with execution_lock(store.root, project['file_id']):
        current = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (row['command_id'],)).fetchone()
        if dict(current) != dict(row):
            raise Rejected('COMMAND_CHANGED', 'Deletion state changed before reconciliation')
        meta = json.loads(project['metadata'])
        ctx = SessionContext(**meta['session'])
        profile = profile_path(ctx.profile_id)
        manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
        file = Path(meta['workcopy_path'])
        disk = manager.inspect_saved_open_identity(ctx, file_sha256(file))
        pre = store.read_evidence(result['preflight_evidence_id'], project_id)
        data = pre['data']
        if (pre['kind'] != 'native_quota_delete_preflight' or pre['session_id'] != ctx.session_id
                or digest(data['request']) != row['request_digest']):
            raise Rejected('DELETE_EVIDENCE_MISMATCH', 'The original deletion preflight is required')
        runtime = Path(result['runtime'])
        paths = list((runtime / 'ipc').glob('*.result.json'))
        dispatches = []
        for path in paths:
            record = json.loads(path.read_text(encoding='utf-8'))
            if record['operation'] == 'quota.delete':
                dispatches.append(record)
        if len(dispatches) != 1:
            raise Rejected('DELETE_EVIDENCE_MISMATCH', 'One original native deletion request is required')
        dispatch = dispatches[0]
        intent = dispatch['request']
        receipt = dispatch.get('receipt') or {}
        error = receipt.get('error')
        pre_dispatch_errors = {'delete_single_selection_not_verified', 'modal_or_popup_blocks_delete'}
        if (intent.get('outer_intent_id') != data['intent_id'] or intent.get('expected_target') != result['target']
                or receipt.get('pid') != ctx.pid or receipt.get('created_filetime') != ctx.created_filetime
                or receipt.get('status') != 'blocked' or error not in pre_dispatch_errors
                or result['error'] != 'Native request blocked: ' + error
                or receipt.get('business_dispatches') != 0 or receipt.get('native_delete_queued')):
            raise Rejected('DELETE_EVIDENCE_MISMATCH', 'The original native request did not prove a pre-dispatch stop')
        bridge = load_bridge(runtime)
        after = bridge.call('inspect', timeout=30)
        if (after['pid'] != ctx.pid or after['created_filetime'] != ctx.created_filetime or after['modals']
                or manager.inspect_saved_open_identity(ctx, disk['sha256']) != disk
                or table(after, '工程量表达式')['rows'] != table(data['capture'], '工程量表达式')['rows']):
            raise Rejected('DELETE_READBACK_CHANGED', 'The original budget must match before and after')
        proof = store.put_evidence(project_id, ctx.session_id, 'native_delete_blocked_readback',
            dict(capture=after, original=dispatch, preflight_evidence_id=result['preflight_evidence_id']))
        result.update(status='native_delete_blocked_no_dispatch', evidence_id=proof,
                      new_business_dispatches=0, business_dispatches=0, readonly_reconciled=True,
                      observed_disk_identity=disk,
                      ipc_records=list(dict.fromkeys([str(path) for path in paths] + bridge.records)))
        save_result(store, result, 'no_dispatch_verified')
        return result
