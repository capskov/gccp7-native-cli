"""Dispatch and verify one native budget section insertion."""
from contextlib import closing
import json
from pathlib import Path
import re
import time
import uuid

from . import native_material_edit as native


def insertion_path(before, after, parent, *, kind="部"):
    """Identify the new blank section while preserving old subtrees."""
    candidates = []
    for path, row in after.items():
        if path.rsplit('/', 1)[0] != parent or row['values'][:5] != ['', kind, '', '', '']:
            continue
        index = int(path.rsplit('/', 1)[1])
        restored = {}
        for key, item in after.items():
            if key == path or key.startswith(path + '/'):
                continue
            if key.startswith(parent + '/'):
                head, sep, tail = key[len(parent) + 1:].partition('/')
                if int(head) > index:
                    key = f'{parent}/{int(head) - 1}' + (sep + tail)
            restored[key] = item['values']
        if restored == {key: item['values'] for key, item in before.items()}:
            descendants = [item['values'] for key, item in after.items() if key.startswith(path + '/')]
            if all(values[:5] == ['', '定', '', '', ''] and values[6:9] == ['0', '0', '0']
                   for values in descendants):
                candidates.append(path)
    if len(candidates) != 1:
        raise ValueError('Could not verify exactly one new blank section at the requested level')
    return candidates[0]


def wrapped_section_path(before, after, parent):
    candidate = parent + '/0'
    added = after.get(candidate, {}).get('values', [])
    if added[:5] != ['', '部', '', '', ''] or added[8] != before[parent]['values'][8]:
        raise ValueError('Expected a blank child carrying the original section total')
    expected = {
        candidate + path[len(parent):] if path.startswith(parent + '/') else path: row['values']
        for path, row in before.items()
    }
    actual = {path: row['values'] for path, row in after.items() if path != candidate}
    if actual != expected:
        raise ValueError('The child did not contain exactly the original subtrees')
    return candidate


def insert_section(state, runtime_root, request, *, check_only=False):
    command, project_id, path = (request[key] for key in ('command_id', 'project_id', 'path'))
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', command) or not re.fullmatch(r'/0/\d+', path):
        raise native.Rejected('SECTION_ANCHOR_INVALID', 'Use an exact top-level section path and a unique command ID')
    signature = native.digest(request)
    with closing(native.Ledger(state)) as store:
        native.initialize_commands(store)
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if project is None:
            raise native.Rejected('PROJECT_NOT_BOUND', 'Bind the current project first')
        with native.execution_lock(store.root, project['file_id']):
            prior = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command,)).fetchone()
            if prior:
                if prior['request_digest'] == signature and prior['phase'] == 'readback_verified':
                    return {**json.loads(prior['result']), 'receipt_only': True}
                raise native.Rejected('COMMAND_ALREADY_RECORDED', 'Check the original command receipt')
            ctx = native.SessionContext(**json.loads(project['metadata'])['session'])
            profile = native.profile_path(ctx.profile_id)
            meta = native.SessionManager(store, native.WindowsDesktop(), native.RuntimeProfile.load(profile)).validate_session(ctx)
            if (meta.get('dirty') or store.load_pending(project_id) or native.NativeSaveAttempts(store).active(project_id)
                    or store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                        (project_id,)).fetchone()):
                raise native.Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve the pending command before inserting')
            directory = Path(runtime_root).resolve() / 'section-insert' / uuid.uuid4().hex
            bridge = native.build_material_bridge(directory, command, meta, profile,
                                                  operation='section.insert', template='section_insert.h.in')
            before = bridge.call('inspect', timeout=25)
            original = native.rows(native.table(before, '工程量表达式'))
            values = original.get(path, {}).get('values', [])
            if values[:3] != ['', '部', request['expected']] or not request['expected']:
                raise native.Rejected('SECTION_TARGET_MISMATCH', 'Anchor does not match the reviewed section')
            parent = path if request['child'] or request['quota_anchor'] else '/0'
            has_existing_children = any(key.startswith(path + '/') for key in original)
            wrap_existing = request.get('wrap_existing', False)
            if wrap_existing and not request['child']:
                raise native.Rejected('SECTION_WRAP_REQUIRES_CHILD', 'Use --wrap-existing only with --child')
            if request['child'] and has_existing_children and not wrap_existing:
                raise native.Rejected('SECTION_WRAP_REVIEW_REQUIRED',
                                      'Native first-child insertion wraps existing rows; use --wrap-existing to authorize that layout')
            if wrap_existing and any(key.rsplit('/', 1)[0] == path and row['values'][1] == '部'
                                     for key, row in original.items()):
                raise native.Rejected('SECTION_WRAP_HAS_CHILD_SECTION', 'Wrap applies only to direct quota rows')
            if request['quota_anchor'] and any(key.startswith(path + '/') for key in original):
                raise native.Rejected('QUOTA_ANCHOR_SECTION_NOT_EMPTY', 'An anchor may only be added to an empty section')
            if any(key.rsplit('/', 1)[0] == parent and row['values'][:3] == ['', '部', '']
                   for key, row in original.items()):
                raise native.Rejected('SECTION_ALREADY_BLANK', 'Name the existing blank section before inserting')
            target = dict(path=path, values=values, child=request['child'], quota_anchor=request['quota_anchor'])
            check = bridge.call('section.check', expected_target=target, timeout=25)
            if check_only:
                return dict(status='checked', action=check['action_name'], runtime=str(directory), business_dispatches=0)
            bridge.call('section.menu', expected_target=target, timeout=25)
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                menu = bridge.call('inspect', timeout=5).get('active_menu_actions', [])
                if any(item.get('object_name') == check['action_name'] and item.get('enabled') for item in menu):
                    break
                time.sleep(0.1)
            else:
                raise native.Rejected('SECTION_MENU_NOT_READY', 'The exact native section action is not enabled')
            intent = 'intent.' + uuid.uuid4().hex
            proof = store.put_evidence(project_id, ctx.session_id, 'native_section_insert_preflight',
                                       dict(request=request, capture=before, intent_id=intent))
            result = dict(command_id=command, status='armed_unknown', runtime=str(directory),
                          preflight_evidence_id=proof, save_dispatches=0)
            with store._transaction():
                store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                                 (command, project_id, signature, 'armed_unknown', native.encoded(result), int(time.time()*1000)))
            try:
                action = bridge.call('section.insert', intent, expected_target=target, timeout=25)
                after = bridge.call('inspect', timeout=25)
                revised = native.rows(native.table(after, '工程量表达式'))
                if wrap_existing and has_existing_children:
                    created = wrapped_section_path(original, revised, path)
                else:
                    created = insertion_path(original, revised, parent, kind='定' if request['quota_anchor'] else '部')
                if action.get('business_dispatches') != 1:
                    raise ValueError('Section insertion dispatch count differs')
                evidence = store.put_evidence(project_id, ctx.session_id, 'native_section_insert_readback',
                                              dict(capture=after, dispatch=action, preflight_evidence_id=proof))
                result.update(status='native_section_insert_verified_not_saved', evidence_id=evidence,
                              target_path=created, business_dispatches=1, ipc_records=bridge.records)
                native.save_result(store, result, 'readback_verified')
                return result
            except (ValueError, OSError, RuntimeError, KeyError) as exc:
                native.save_result(store, {**result, 'error': str(exc), 'ipc_records': bridge.records})
                raise native.Rejected('NEEDS_RECONCILIATION', 'Read back the original section insertion before any retry') from exc

def verify_reconciled_insertion(ctx, proof, record, ipc, fresh):
    """Verify the original dispatch and one strictly bounded change in a fresh whole-budget view."""
    request = proof['data']['request']
    try:
        before, dispatched = (item['receipt'] for item in ipc)
        if ([item['operation'] for item in ipc] != ['inspect', 'section.insert']
                or ipc[1]['request'].get('outer_intent_id') != proof['data']['intent_id']
                or proof['kind'] != 'native_section_insert_preflight'
                or proof['session_id'] != ctx.session_id
                or request['command_id'] != record['command_id']
                or request['project_id'] != record['project_id']
                or native.digest(request) != record['request_digest']
                or any(item.get('status') != 'observed' or item.get('pid') != ctx.pid
                       or item.get('created_filetime') != ctx.created_filetime
                       for item in (before, dispatched, fresh))
                or [item.get('business_dispatches') for item in (before, dispatched, fresh)] != [0, 1, 0]):
            raise ValueError('Mismatched original insert evidence or process')
        original = native.rows(native.table(proof['data']['capture'], '工程量表达式'))
        if original != native.rows(native.table(before, '工程量表达式')):
            raise ValueError('Stored preflight and original observation differ')
        observed = native.rows(native.table(fresh, '工程量表达式'))
        if any(items.get('/0', {}).get('values', [None] * 3)[2] != '整个项目'
               for items in (original, observed)):
            raise ValueError('Select the whole budget before readback')
        path = request['path']
        if request.get('wrap_existing') and any(key.startswith(path + '/') for key in original):
            return wrapped_section_path(original, observed, path)
        return insertion_path(original, observed, path if request['child'] or request['quota_anchor'] else '/0',
                              kind='定' if request['quota_anchor'] else '部')
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise native.Rejected('SECTION_RECONCILIATION_EVIDENCE_MISMATCH', str(exc)) from exc


def reconcile_section_insertion(state, command_id):
    with closing(native.Ledger(state)) as store:
        native.initialize_commands(store)
        record = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
        if record is None:
            raise native.Rejected('COMMAND_CHANGED', 'The original section insert command is required')
        project_id = record['project_id']
        result = json.loads(record['result'] or '{}')
        if record['phase'] == 'readback_verified' and result.get('status') == 'native_section_insert_verified_not_saved':
            return {**result, 'receipt_only': True, 'new_business_dispatches': 0}
        if record['phase'] != 'armed_unknown' or not result.get('preflight_evidence_id'):
            raise native.Rejected('SECTION_RECONCILIATION_UNAVAILABLE', 'No pending section insertion to verify')
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        with native.execution_lock(store.root, project['file_id']):
            latest = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
            if latest is None or dict(latest) != dict(record):
                raise native.Rejected('COMMAND_CHANGED', 'The original command changed')
            ctx = native.SessionContext(**json.loads(project['metadata'])['session'])
            profile = native.profile_path(ctx.profile_id)
            native.SessionManager(store, native.WindowsDesktop(), native.RuntimeProfile.load(profile)).validate_session(ctx)
            proof = store.read_evidence(result['preflight_evidence_id'], project_id)
            runtime = Path(result['runtime']).resolve()
            if proof['kind'] != 'native_section_insert_preflight' or runtime.parent.name != 'section-insert':
                raise native.Rejected('SECTION_RECONCILIATION_UNAVAILABLE', 'Not a section insertion receipt')
            try:
                paths = [Path(x).resolve(strict=True) for x in result['ipc_records']]
                if not paths or any(p.parent != runtime / 'ipc' for p in paths):
                    raise ValueError('Original IPC records are outside their runtime')
                records = [json.loads(p.read_text(encoding='utf-8')) for p in paths]
                dispatched = [item for item in records if item['operation'] == 'section.insert']
                if len(dispatched) != 1:
                    raise ValueError('Expected exactly one original insert dispatch')
                inputs = [records[0], dispatched[0]]
            except (ValueError, OSError, KeyError) as exc:
                raise native.Rejected('SECTION_RECONCILIATION_EVIDENCE_MISMATCH', str(exc)) from exc
            bridge = native.load_bridge(runtime)
            fresh = bridge.call('inspect', timeout=25)
            created = verify_reconciled_insertion(ctx, proof, record, inputs, fresh)
            evidence = store.put_evidence(project_id, ctx.session_id, 'native_section_insert_readback',
                dict(capture=fresh, dispatch=dispatched[0]['receipt'], preflight_evidence_id=result['preflight_evidence_id']))
            result.update(status='native_section_insert_verified_not_saved', evidence_id=evidence,
                          target_path=created, business_dispatches=1, new_business_dispatches=0,
                          ipc_records=result['ipc_records'] + bridge.records)
            result.pop('error', None)
            native.save_result(store, result, 'readback_verified')
            return result
