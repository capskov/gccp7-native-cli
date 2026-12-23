"""Set up a scoped read-only inspector for an already open test workcopy."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid
from zipfile import BadZipFile, ZipFile

from .native_build import TEMPLATES, compile_bridge, profile_path, toolchain
from .native_cli import Rejected, initialize_commands, runtime_config
from .native_runtime import render_transport
from .ports import SessionContext
from .native_worker_support import (
    Cancellation, Ledger, RuntimeProfile, SessionManager, WindowsDesktop,
    execution_lock, file_sha256, project_window_prefix, table,
)
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


def doctor():
    toolchain()
    profile = RuntimeProfile.load(profile_path())
    components = profile.verify()
    return dict(profile=profile.profile_id, matched_components=len(components),
                qt='5.9.9', native_build_tools_present=True, application_dispatches=0)


def render_inspector(directory, session, profile, title):
    name = 'inspect-' + uuid.uuid4().hex
    files = render_transport(TEMPLATES, directory, name, session, profile, title)
    files['operations.h'] = '''static bool nativeOperation(const QJsonObject &req, QJsonObject &, QString &error) {
    if (req["operation"].toString() == "inspect") return true;
    error = "inspection_only";
    return false;
}
'''
    files['worker.py'] = '''import json
import sys
from cli_bridge import NativeBridge

if sys.argv[1:] != ["--inspect"]:
    raise SystemExit("Inspector only supports --inspect")
print(json.dumps(NativeBridge().call("inspect", timeout=30), ensure_ascii=False))
'''
    return files


def price_only_budget_delta(previous, current):
    """Allow monetary cells to change while preserving the complete budget structure."""
    price_columns = {'单价', '合价', '全费合价', '单位指标'}
    headers = previous['headers']
    if headers != current['headers'] or not price_columns.issubset(headers):
        raise Rejected('PRICE_BASELINE_COLUMNS_CHANGED', 'Budget columns differ from the original readback')
    if len(previous['rows']) != len(current['rows']):
        raise Rejected('PRICE_BASELINE_SCOPE_CHANGED', 'Budget row count differs from the original readback')
    changes = 0
    for old, new in zip(previous['rows'], current['rows']):
        if old == new:
            continue
        if (old['row_path_session_only'] != new['row_path_session_only'] or old['depth'] != new['depth']
                or len(old['values']) != len(headers) or len(new['values']) != len(headers)
                or any(left != right and header not in price_columns
                       for header, left, right in zip(headers, old['values'], new['values']))):
            raise Rejected('PRICE_BASELINE_SCOPE_CHANGED', 'A non-price budget field differs from the original readback')
        changes += 1
    return changes


def budget_rows_sha256(capture):
    budget = table(capture, '工程量表达式')
    # Ledger serialization sorts object keys. Preserve the native row order but ignore JSON key order.
    encoded = json.dumps([budget['headers'], budget['rows']], sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def require_writable_budget(path):
    if not path.stat().st_mode & stat.S_IWRITE:
        raise Rejected('BUDGET_FILE_READ_ONLY','Use a writable GBQ7 test copy. Keep the original unchanged.')


def verify_budget_stage(meta,ctx,runtime_root,capture,*,saving=False):
    """Require the same unit and immutable disk snapshot for a single reviewed change."""
    from .native_readonly import read_open, checked_budget
    unit = meta.get('budget_unit')
    source = meta.get('budget_source_sha256')
    expected = meta.get('budget_edited_sha256' if saving else 'budget_rows_sha256')
    if not unit or not source or not expected or (not saving and meta.get('budget_edited_sha256')):
        raise Rejected('BUDGET_STAGE_INVALID','No matching reviewed budget stage')
    if budget_rows_sha256(capture)!=expected:
        raise Rejected('BUDGET_CHANGED','Live budget no longer matches the reviewed table')
    path = Path(meta['workcopy_path'])
    require_writable_budget(path)
    check = read_open(path,source,runtime_root)['capture']
    checked_budget(check,unit)
    if (check['pid']!=ctx.pid or check['created_filetime']!=ctx.created_filetime
            or budget_rows_sha256(check)!=expected):
        raise Rejected('BUDGET_CHANGED','Budget or unit changed during preflight')


def refresh_open_identity(store, manager, row, workcopy, sha256, inspector, *,
                          accept_price_updates=False, reviewed_budget_sha256=None):
    meta = json.loads(row['metadata'])
    if meta.get('dirty') or not meta.get('session'):
        raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'The original verified business job and a clean open session are required')
    session = SessionContext(**meta['session'])
    _, worker = runtime_config(inspector)
    disk = manager.inspect_saved_open_identity(session, sha256)
    try:
        with ZipFile(workcopy) as archive:
            if archive.testzip() is not None:
                raise Rejected('PROJECT_CRC_INVALID', 'Current disk file failed archive verification')
    except BadZipFile as exc:
        raise Rejected('PROJECT_CRC_INVALID', 'Current disk file is not a complete GPB7 archive') from exc
    observed = subprocess.run([sys.executable, '-X', 'utf8', str(worker), '--inspect'],
                              capture_output=True, text=True, encoding='utf-8', check=True, timeout=50)
    capture = json.loads(observed.stdout)
    prior_id, _ = manager.reviewed_baseline_reference(row)
    kind = 'unchanged_open_budget_baseline_observed'
    evidence = dict(session=asdict(session), current_capture=capture, prior_artifact_id=prior_id,
                    disk_sha256=sha256, disk_identity=disk, old_file_id=row['file_id'],
                    prior_owner=row['owner'], disk_crc_verified=True)
    if accept_price_updates:
        prior = store.read_evidence(prior_id, row['project_id'])
        if prior['session_id'] != session.session_id:
            raise Rejected('PRICE_BASELINE_SESSION_CHANGED', 'Original verified budget must come from the current session')
        changed = price_only_budget_delta(table(prior['data']['capture'], '工程量表达式'),
                                          table(capture, '工程量表达式'))
        kind = 'user_edited_open_project_baseline_observed'
        evidence.update(user_requested_rebind=True, user_confirmed_current_baseline=True, changed_price_rows=changed)
    if reviewed_budget_sha256 is not None:
        actual_digest = budget_rows_sha256(capture)
        if actual_digest != reviewed_budget_sha256.lower():
            raise Rejected('REVIEWED_BUDGET_CHANGED', 'Open budget differs from reviewed budget SHA256')
        kind = 'user_edited_open_project_baseline_observed'
        evidence.update(user_requested_rebind=True, user_confirmed_current_baseline=True,
                        reviewed_budget_sha256=actual_digest)
    artifact = store.put_evidence(row['project_id'], session.session_id, kind, evidence)
    manager.rebind_reviewed_open_baseline(session, sha256, artifact)
    return evidence.get('changed_price_rows')


def bind_open(state, runtime_root, workcopy, expected_sha256, *, budget_unit=None, refresh_from_inspector=None,
              accept_price_updates=False, price_summary=False, reviewed_budget_sha256=None,
              expected_project_id=None):
    if reviewed_budget_sha256 is not None and (refresh_from_inspector is None or accept_price_updates
            or not re.fullmatch(r'[0-9a-fA-F]{64}', reviewed_budget_sha256)):
        raise Rejected('REVIEWED_BUDGET_INVALID', 'Use --reviewed-budget-sha256 with --refresh-from-inspector alone')
    if accept_price_updates and refresh_from_inspector is None:
        raise Rejected('PRICE_BASELINE_INSPECTOR_REQUIRED', 'Provide the original inspector to review changed prices')
    if not re.fullmatch(r'[0-9a-fA-F]{64}', expected_sha256):
        raise Rejected('DISK_DIGEST_INVALID', 'Provide the reviewed workcopy SHA256')
    expected_sha256 = expected_sha256.lower()
    workcopy = workcopy.resolve(strict=True)
    if file_sha256(workcopy) != expected_sha256:
        raise Rejected('PROJECT_IDENTITY_MISMATCH', 'Reviewed workcopy digest differs')
    review = None
    if workcopy.suffix.lower()=='.gbq7':
        from .native_build import BUDGET_PROFILE
        from .native_readonly import read_open, checked_budget
        if not budget_unit or refresh_from_inspector or price_summary or accept_price_updates or reviewed_budget_sha256:
            raise Rejected('BUDGET_BIND_SCOPE','GBQ7 requires --budget-unit, without refresh or price options')
        require_writable_budget(workcopy)
        review = read_open(workcopy,expected_sha256,runtime_root)['capture']
        reviewed = checked_budget(review,budget_unit)
        profile = profile_path(BUDGET_PROFILE,allow_budget=True)
    elif budget_unit is not None:
        raise Rejected('BUDGET_BIND_SCOPE','--budget-unit only applies to GBQ7')
    else:
        profile = profile_path()
    toolchain()
    store = Ledger(state)
    try:
        initialize_commands(store)
        manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
        registered = [p for p in store.db.execute('SELECT * FROM projects')
                      if Path(json.loads(p['metadata']).get('workcopy_path', '')).resolve() == workcopy]
        if len(registered) > 1:
            raise Rejected('PROJECT_IDENTITY_MISMATCH', 'Conflicting project registrations')
        if expected_project_id is not None and (
                len(registered)!=1 or registered[0]['project_id']!=expected_project_id
                or refresh_from_inspector is None or accept_price_updates or reviewed_budget_sha256):
            raise Rejected('PROJECT_IDENTITY_MISMATCH', 'Recovery requires the original unchanged binding')
        if review is not None and registered:
            raise Rejected('BUDGET_ALREADY_REGISTERED','Use the original session and receipt, not a new baseline')
        if refresh_from_inspector is not None and not registered:
            raise Rejected('PROJECT_NOT_BOUND', 'Refresh requires the original project ledger')
        project_id = registered[0]['project_id'] if registered else manager.adopt_open_workcopy(workcopy, expected_sha256)
        row = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        with execution_lock(store.root, row['file_id']):
            if (store.load_pending(project_id) or NativeSaveAttempts(store).active(project_id) or
                    store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                     (project_id,)).fetchone()):
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Use the original command evidence before binding again')
            changed_price_rows = None
            if refresh_from_inspector is not None:
                changed_price_rows = refresh_open_identity(store, manager, row, workcopy, expected_sha256,
                                                           refresh_from_inspector,
                                                           accept_price_updates=accept_price_updates,
                                                           reviewed_budget_sha256=reviewed_budget_sha256)
            ctx = manager.bind(project_id, time.monotonic()+8, Cancellation())
            metadata = manager.validate_session(ctx)
            if metadata.get('dirty') or file_sha256(workcopy) != expected_sha256:
                raise Rejected('PROJECT_IDENTITY_MISMATCH', 'Project changed during binding')
            directory = Path(runtime_root).resolve()/'inspectors'/uuid.uuid4().hex
            directory.mkdir(parents=True, exist_ok=False)
            files = render_inspector(directory, asdict(ctx), profile, project_window_prefix(workcopy))
            for name, content in files.items():
                (directory/name).write_text(content, encoding='utf-8', newline='\n')
            compile_bridge(directory)
            observed = subprocess.run([sys.executable, '-X', 'utf8', str(directory/'worker.py'), '--inspect'],
                capture_output=True, text=True, encoding='utf-8', timeout=50)
            if observed.returncode:
                raise Rejected('INSPECTOR_NOT_READY', 'No business action sent. Inspect the read-only IPC receipts.')
            capture = json.loads(observed.stdout)
            if price_summary:
                from .native_price import summary
                summary_rows = len(summary(capture))
                budget = {'rows': []}
            else:
                budget = table(capture, '工程量表达式')
                if review is not None and (review['pid']!=ctx.pid or review['created_filetime']!=ctx.created_filetime
                        or reviewed['headers']!=budget['headers'] or reviewed['rows']!=budget['rows']):
                    raise Rejected('BUDGET_BIND_CHANGED','Budget changed during binding')
            if capture['pid'] != ctx.pid or capture['created_filetime'] != ctx.created_filetime or not capture['callback_on_app_thread']:
                raise Rejected('SESSION_CHANGED', 'Inspector result does not match the bound session')
            manager.validate_session(ctx)
            if file_sha256(workcopy) != expected_sha256:
                raise Rejected('PROJECT_IDENTITY_MISMATCH', 'Project changed during inspection')
            artifacts = [directory/n for n in files] + [directory/'build/gccp_business.dll']
            pins = {str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in artifacts}
            worker = str(directory/'worker.py')
            manifest = directory/'runtime.json'
            manifest.write_text(json.dumps(dict(runtime_kind='inspector', channel='native_qt_business',
                live_candidate_check_required=True, worker=worker, worker_sha256=pins[worker],
                artifact_sha256=pins), ensure_ascii=False, indent=2)+'\n',encoding='utf-8')
            parents = [{'id':r['values'][-1], 'name':r['values'][2]} for r in budget['rows']
                       if r['depth'] == 1 and r['values'][1] == '部' and r['values'][-1]]
            result = dict(project_id=project_id, inspector=str(manifest), parents=parents,
                          budget_rows=len(budget['rows']), business_dispatches=0)
            if review is not None:
                metadata.update(budget_unit=budget_unit,budget_rows_sha256=budget_rows_sha256(capture),
                                budget_source_sha256=expected_sha256)
                manager._metadata(project_id,metadata)
                result.update(budget_unit=budget_unit,scope='GBQ7 single quantity pilot')
            if not price_summary and review is None:
                record_initial_budget_baseline(store, manager, ctx, metadata, capture, expected_sha256)
            if price_summary:
                result['summary_rows'] = summary_rows
            if changed_price_rows is not None:
                result['changed_price_rows'] = changed_price_rows
            return result
    finally:
        store.close()

def record_initial_budget_baseline(store, manager, ctx, metadata, capture, sha256):
    """Pin only the first complete zero-business capture of this bound session."""
    old=metadata.get('initial_bound_budget')
    if (old and old.get('session_id')==ctx.session_id):
        return False
    if (capture.get('status')!='observed' or capture.get('business_dispatches')!=0
            or capture.get('callback_on_app_thread') is not True or not capture.get('tables')
            or not all(t.get('complete') is True for t in capture['tables'])
            or capture.get('pid')!=ctx.pid or capture.get('created_filetime')!=ctx.created_filetime):
        return False
    table(capture,'工程量表达式')
    artifact=store.put_evidence(ctx.project_id,ctx.session_id,'native_initial_bound_budget',
                                dict(capture=capture,disk_sha256=sha256))
    metadata['initial_bound_budget']=dict(session_id=ctx.session_id,artifact_id=artifact)
    manager._metadata(ctx.project_id,metadata)
    return True


def recover_autosave(state, runtime_root, project_id, inspector):
    """Recover an already-bound atomic save with unchanged verified budget, without dispatch/replay."""
    from gccp_foundation.execution.session import file_identity
    from contextlib import closing
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        row=store.db.execute('SELECT * FROM projects WHERE project_id=?',(project_id,)).fetchone()
        if row is None:
            raise Rejected('PROJECT_NOT_BOUND','Use the original bound project')
        meta=json.loads(row['metadata'])
        if (meta.get('dirty') or not meta.get('session') or not meta.get('owned_workcopy')
                or not meta.get('keep_open') or meta.get('provenance')!='explicit_user_selected_open_workcopy'
                or store.load_pending(project_id) or NativeSaveAttempts(store).active(project_id)
                or store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                    (project_id,)).fetchone()):
            raise Rejected('PROJECT_NEEDS_RECONCILIATION','Reconcile the original command, not an automatic retry')
        path=Path(meta['workcopy_path']).resolve(strict=True)
        if path.suffix.lower()!='.gpb7':
            raise Rejected('RECOVERY_SCOPE','Only an existing bound GPB7 is supported')
        if file_identity(path)==row['file_id']:
            raise Rejected('RECOVERY_NOT_REPLACED','File identity has not changed; use the existing binding')
        sha256=file_sha256(path)
    # Existing bind proof re-checks path, original project ID, process and window,
    # archive CRC, latest unchanged budget and disk stability while locking old identity.
    result=bind_open(state,runtime_root,path,sha256,refresh_from_inspector=inspector,
                     expected_project_id=project_id)
    if result['project_id']!=project_id or result['business_dispatches']!=0:
        raise Rejected('PROJECT_IDENTITY_MISMATCH','Unexpected recovery result')
    return dict(**result, reviewed_file_sha256=sha256, recovered_binding_only=True,
                save_dispatches=0, replayed_commands=0)
