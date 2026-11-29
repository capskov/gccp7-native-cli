"""Move one reviewed quota with native cut and paste, then verify the full budget."""
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import re
import time
import uuid

from . import native_material_edit as native


def children(budget, parent):
    return [path for path in budget if path.rsplit('/', 1)[0] == parent]


def row_values(budget, path):
    return budget.get(path, {}).get('values', [])


def tree_signature(budget, path='/0', *, omit=None, variable_totals=()):
    values = row_values(budget, path)
    if path in variable_totals:
        values = values[:8] + values[10:]
    return values, [
        tree_signature(budget, child, omit=omit, variable_totals=variable_totals)
        for child in children(budget, path) if child != omit
    ]


def related_ancestors(*paths):
    return {path[:m.start()] for path in paths for m in re.finditer('/', path) if m.start()}


def verify_move(before, after, source, destination):
    signature = tree_signature(before, source)
    matches = [path for path in children(after, destination) if tree_signature(after, path) == signature]
    old_parent = source.rsplit('/', 1)[0]
    mutable = related_ancestors(source, destination + '/0')
    if (len(matches) != 1 or tree_signature(before, omit=source, variable_totals=mutable) !=
            tree_signature(after, omit=matches[0], variable_totals=mutable)):
        raise ValueError('Expected exactly one unchanged moved subtree and the same remaining budget')
    amount = Decimal(before[source]['values'][8])
    for path, delta in (('/0', Decimal(0)), (old_parent, -amount), (destination, amount)):
        if Decimal(after[path]['values'][8]) - Decimal(before[path]['values'][8]) != delta:
            raise ValueError('Moved quota did not transfer the exact budget amount')
    return matches[0]


def move_quota(state, runtime_root, request, *, check_only=False):
    command, project_id, source = (request[k] for k in ('command_id', 'project_id', 'path'))
    if not re.fullmatch(r'[\w.:-]{1,92}', command, re.ASCII) or not re.fullmatch(r'/0/\d+/\d+', source):
        raise native.Rejected('MOVE_SCOPE_INVALID', 'Use one direct quota of a top-level section and a unique command ID')
    signature = native.digest(request)
    with closing(native.Ledger(state)) as store:
        native.initialize_commands(store)
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if project is None:
            raise native.Rejected('PROJECT_NOT_BOUND', 'Bind the selected project')
        with native.execution_lock(store.root, project['file_id']):
            prior = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command,)).fetchone()
            if prior:
                if prior['request_digest'] == signature and prior['phase'] == 'readback_verified':
                    return {**json.loads(prior['result']), 'receipt_only': True}
                raise native.Rejected('COMMAND_ALREADY_RECORDED', 'Inspect the original move without replay')
            ctx = native.SessionContext(**json.loads(project['metadata'])['session'])
            profile = native.profile_path(ctx.profile_id)
            meta = native.SessionManager(store, native.WindowsDesktop(), native.RuntimeProfile.load(profile)).validate_session(ctx)
            if (meta.get('dirty') or store.load_pending(project_id) or native.NativeSaveAttempts(store).active(project_id)
                    or store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                        (project_id,)).fetchone()):
                raise native.Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve the pending command before moving')
            directory = Path(runtime_root).resolve() / 'quota-move' / uuid.uuid4().hex
            bridge = native.build_material_bridge(directory, command, meta, profile,
                        operation=('move.cut', 'move.paste'), template='quota_move.h.in')
            before_capture = bridge.call('inspect', timeout=25)
            before = native.rows(native.table(before_capture, '工程量表达式'))
            values = row_values(before, source)
            if (len(values) != 13 or values[1] not in ('定', '换', '补')
                    or [values[i] for i in (0, 1, 2, 3, 4, 12)] != request['row']):
                raise native.Rejected('MOVE_SOURCE_MISMATCH', 'Source code, kind, name, unit, expression and note must match')
            destinations = [path for path in children(before, '/0')
                            if row_values(before, path)[:3] == ['', '部', request['destination']]]
            if len(destinations) != 1 or source.rsplit('/', 1)[0] == destinations[0]:
                raise native.Rejected('MOVE_DESTINATION_INVALID', 'Provide one different top-level destination')
            destination = destinations[0]
            anchors = [path for path in children(before, destination)
                       if row_values(before, path)[1] in ('定', '换', '补')]
            if not anchors or any(tree_signature(before, path) == tree_signature(before, source) for path in anchors):
                raise native.Rejected('MOVE_DESTINATION_INVALID', 'Destination needs a direct quota anchor and no identical row')
            anchor = anchors[-1]
            src = dict(path=source, values=values)
            dst = dict(path=anchor, values=row_values(before, anchor))
            for target in (src, dst):
                bridge.call('move.check', expected_target=target, timeout=25)
            if check_only:
                return dict(status='checked', source=source, anchor=anchor, business_dispatches=0)
            intent = 'intent.' + uuid.uuid4().hex
            proof = store.put_evidence(project_id, ctx.session_id, 'native_quota_move_preflight',
                                       dict(request=request, capture=before_capture, intent_id=intent))
            result = dict(command_id=command, status='armed_unknown', runtime=str(directory),
                          preflight_evidence_id=proof, save_dispatches=0)
            with store._transaction():
                store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                                 (command, project_id, signature, 'armed_unknown', native.encoded(result), int(time.time()*1000)))
            try:
                cut = bridge.call('move.cut', intent, expected_target=src, timeout=25)
                middle = native.rows(native.table(bridge.call('inspect', timeout=25), '工程量表达式'))
                mutable = related_ancestors(source)
                if (cut.get('business_dispatches') != 1 or cut.get('cut_clipboard_changed') is not True
                        or (before != middle and tree_signature(before, omit=source, variable_totals=mutable)
                            != tree_signature(middle, variable_totals=mutable))):
                    raise ValueError('Cut affected unexpected rows or did not stage its clipboard data')
                menu = bridge.call('move.menu', expected_target=dst, timeout=25)
                if menu.get('menu_queued') is not True:
                    raise ValueError('Could not stage the destination menu')
                deadline = time.monotonic() + 4
                while time.monotonic() < deadline:
                    active = bridge.call('inspect', timeout=5)
                    if any(action.get('text') == '粘贴' and action.get('enabled')
                           for action in active.get('active_menu_actions', [])):
                        break
                    time.sleep(0.1)
                else:
                    raise ValueError('The destination menu did not enable paste')
                paste = bridge.call('move.paste', intent, expected_target=dst, timeout=25)
                capture = bridge.call('inspect', timeout=25)
                final = native.rows(native.table(capture, '工程量表达式'))
                if paste.get('business_dispatches') != 1:
                    raise ValueError('One native paste required')
                moved = verify_move(before, final, source, destination)
                evidence = store.put_evidence(project_id, ctx.session_id, 'native_quota_move_readback',
                                              dict(capture=capture, cut=cut, paste=paste, preflight_evidence_id=proof))
                result.update(status='native_quota_move_verified_not_saved', evidence_id=evidence,
                              target_path=moved, quota=final[moved]['values'], business_dispatches=2,
                              ipc_records=bridge.records)
                native.save_result(store, result, 'readback_verified')
                return result
            except (ValueError, OSError, RuntimeError, KeyError, ArithmeticError) as exc:
                native.save_result(store, {**result, 'error': str(exc), 'ipc_records': bridge.records})
                raise native.Rejected('NEEDS_RECONCILIATION', 'Review the original cut and paste evidence before another write') from exc


def verify_cut_only(before, after, source):
    """Verify the exact cut on a restarted budget, ignoring generated blank rows."""
    def populated(budget):
        return {path: row for path, row in budget.items() if row['values'][0] or row['values'][2]}

    original = populated(before)
    current = populated(after)
    ancestors = related_ancestors(source)
    if tree_signature(original, omit=source, variable_totals=ancestors) != tree_signature(
            current, variable_totals=ancestors):
        raise ValueError('Restarted budget differs from the original cut-only state')
    amount = Decimal(original[source]['values'][8])
    if any(Decimal(original[path]['values'][8]) - Decimal(current[path]['values'][8]) != amount
           for path in ancestors):
        raise ValueError('Restarted budget differs by more than the cut quota amount')
    return original[source]['values']


def reconcile_restarted_move(state, command, probe_state, inspector, expected_sha256):
    """Rebind the original ledger after proving the installed GPB7 contains only the cut."""
    import subprocess
    import sys
    from zipfile import ZipFile

    from .native_worker_support import file_sha256
    from gccp_foundation.execution.session import file_identity

    if Path(state).resolve() == Path(probe_state).resolve() or not re.fullmatch(r'[a-fA-F0-9]{64}', expected_sha256):
        raise native.Rejected('MOVE_RECOVERY_INPUT', 'Provide independent probe state and the exact current disk SHA256')
    digest = expected_sha256.lower()
    with closing(native.Ledger(state)) as store, closing(native.Ledger(probe_state)) as probe:
        entry = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command,)).fetchone()
        if not entry or entry['phase'] != 'armed_unknown':
            raise native.Rejected('MOVE_COMMAND_CHANGED', 'Use the original unresolved move command')
        project_id = entry['project_id']
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        original_meta = json.loads(project['metadata'])
        path = Path(original_meta['workcopy_path'])
        candidates = [row for row in probe.db.execute('SELECT * FROM projects')
                      if Path(json.loads(row['metadata'])['workcopy_path']).resolve() == path.resolve()]
        if len(candidates) != 1:
            raise native.Rejected('MOVE_PROBE_MISMATCH', 'Bind the same reopened workcopy in exactly one probe registration')
        candidate = candidates[0]
        probe_meta = json.loads(candidate['metadata'])
        probe_session = native.SessionContext(**probe_meta['session'])
        prior = original_meta['session']
        if (prior['pid'], prior['created_filetime']) == (probe_session.pid, probe_session.created_filetime):
            raise native.Rejected('MOVE_PROCESS_NOT_RESTARTED', 'This recovery requires a new process after reopening')
        config, worker = native.runtime_config(inspector)
        if config.get('runtime_kind') != 'inspector':
            raise native.Rejected('INSPECTOR_REQUIRED', 'Use the probe binding read-only inspector')
        manager = native.SessionManager(probe, native.WindowsDesktop(), native.RuntimeProfile.load(
            native.profile_path(probe_session.profile_id)))
        result = json.loads(entry['result'])
        proof = store.read_evidence(result['preflight_evidence_id'], project_id)
        request = proof['data']['request']
        if (proof['kind'] != 'native_quota_move_preflight' or proof['session_id'] != prior['session_id']
                or native.digest(request) != entry['request_digest'] or request['command_id'] != command):
            raise native.Rejected('MOVE_EVIDENCE_MISMATCH', 'Original preflight and request are required')
        native_records = []
        ipc = Path(result['runtime']).resolve() / 'ipc'
        paths = [Path(record).resolve(strict=True) for record in result['ipc_records']]
        if set(paths) != set(ipc.glob('*.result.json')) or any(path.parent != ipc for path in paths):
            raise native.Rejected('MOVE_EVIDENCE_MISMATCH', 'Original IPC directory and all receipts are required')
        for record_path in paths:
            record = json.loads(record_path.read_text(encoding='utf-8'))
            if record.get('operation') not in ('move.cut', 'move.paste'):
                continue
            if (record['request']['command_id'] != command or record['request']['pid'] != prior['pid']
                    or record['request']['created_filetime'] != prior['created_filetime']
                    or record['request']['outer_intent_id'] != proof['data']['intent_id']):
                raise native.Rejected('MOVE_EVIDENCE_MISMATCH', 'Cut or paste receipt differs from the original intent')
            native_records.append((record['operation'], record.get('receipt', {}).get('business_dispatches')))
        if native_records not in ([('move.cut', 1)], [('move.cut', 1), ('move.paste', 0)]):
            raise native.Rejected('MOVE_EVIDENCE_MISMATCH', 'A verified cut and no paste dispatch are required')

        with native.execution_lock(store.root, project['file_id']):
            if (original_meta.get('dirty') or store.load_pending(project_id) or native.NativeSaveAttempts(store).active(project_id)
                    or store.db.execute("SELECT count(*) FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                        (project_id,)).fetchone()[0] != 1):
                raise native.Rejected('PROJECT_NEEDS_RECONCILIATION', 'Another unresolved operation blocks move recovery')
            manager.validate_session(probe_session)
            if file_sha256(path) != digest or file_identity(path) != candidate['file_id']:
                raise native.Rejected('PROJECT_IDENTITY_MISMATCH', 'Reopened GPB7 identity changed')
            with ZipFile(path) as archive:
                if archive.testzip() is not None:
                    raise native.Rejected('PROJECT_CRC_INVALID', 'The reopened GPB7 did not pass archive verification')
            checked = subprocess.check_output([sys.executable, '-X', 'utf8', str(worker), '--inspect'],
                                              encoding='utf-8', timeout=40)
            capture = json.loads(checked)
            if (capture.get('pid') != probe_session.pid or capture.get('created_filetime') != probe_session.created_filetime
                    or capture.get('callback_on_app_thread') is not True or capture.get('status') != 'observed'):
                raise native.Rejected('MOVE_PROBE_MISMATCH', 'Probe inspector observed a different process')
            before = native.rows(native.table(proof['data']['capture'], '工程量表达式'))
            after = native.rows(native.table(capture, '工程量表达式'))
            quota = verify_cut_only(before, after, request['path'])
            evidence = store.put_evidence(project_id, probe_session.session_id, 'native_quota_move_cut_reopened',
                dict(capture=capture, original_cut=result, prior_session=prior, disk_sha256=digest, removed_quota=quota))
            final = dict(result, status='native_quota_move_cut_only_reopened', evidence_id=evidence,
                         business_dispatches=1, new_business_dispatches=0, replacement_required=True,
                         destination=request['destination'], quota=quota)
            original_meta.update(session={**probe_meta['session'], 'project_id': project_id}, business_ready=False)
            with store._transaction():
                if (dict(store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()) != dict(project)
                        or dict(store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command,)).fetchone()) != dict(entry)
                        or file_sha256(path) != digest or file_identity(path) != candidate['file_id']):
                    raise native.Rejected('MOVE_RECOVERY_CHANGED', 'Original ledger or reopened disk changed during verification')
                store.db.execute('UPDATE projects SET file_id=?,metadata=? WHERE project_id=?',
                                 (candidate['file_id'], native.encoded(original_meta), project_id))
                store.db.execute("UPDATE native_cli_commands SET phase='readback_verified',result=? WHERE command_id=?",
                                 (native.encoded(final), command))
                store._event(project['owner'], 'native_quota_move_cut_reopened', dict(evidence_id=evidence))
            return final
