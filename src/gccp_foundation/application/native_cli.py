"""Native GCCP7 CLI entry point. Reviewed native workers share the existing Ledger.

SQLite catalogs are evidence for discovery, never authority to auto-select a quota.
Workers are explicitly pinned runtime configurations, not shell command strings.
"""
import argparse
import hashlib
import re
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from gccp_foundation.storage import Ledger
from gccp_foundation.storage.ledger import encoded
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts
from gccp_foundation import __version__
from gccp_foundation.domain.errors import FoundationError


class Rejected(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise Rejected('ARGUMENT_INVALID', message)


DEFAULT_SAVE_TIMEOUT = 300


def save_timeout_seconds(value):
    if type(value) is not int or not 30 <= value <= 1800:
        raise Rejected('SAVE_TIMEOUT_INVALID', 'Save timeout must be between 30 and 1800 seconds')
    return value


def digest(value):
    return hashlib.sha256(encoded(value).encode('utf-8')).hexdigest()


class Catalog:
    def __init__(self, path):
        self.path = Path(path).resolve(strict=True)
        self.db = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA query_only=ON')
        self.db.execute('SELECT id,source_id,code,name,spec,unit,confidence FROM quota_entries LIMIT 0')
        self.db.execute('SELECT source_id,filename,sha256,status FROM sources LIMIT 0')

    def close(self):
        self.db.close()

    def search(self, *, code=None, text=None, source_id=None, spec=None, specialty=None, limit=20):
        if not 1 <= limit <= 100:
            raise Rejected('LIMIT_INVALID', 'limit must be between 1 and 100')
        clauses, values = [], []
        if specialty is not None:
            # Only the professionally identified sources used by the live POC.
            sources = {'管网': ('04市政第四册上.pdf', '04市政第四册下.pdf')}.get(specialty)
            if sources is None:
                raise Rejected('SPECIALTY_MAPPING_UNREVIEWED', 'Use --source-id until this specialty mapping is reviewed')
            clauses.append('s.filename IN (?,?)'); values.extend(sources)
        for column, value in [('q.code', code), ('q.source_id', source_id), ('q.spec', spec)]:
            if value is not None:
                clauses.append(column + '=?'); values.append(value)
        if text:
            for token in text.split():
                token = {'球墨管件':'球墨铸铁管管件安装'}.get(token, token)
                clauses.append("instr(coalesce(q.name,'')||' '||coalesce(q.spec,''),?)>0")
                values.append(token)
        query = ('SELECT q.*,s.filename AS source_filename,s.sha256 AS source_sha256,'
                 's.status AS source_status FROM quota_entries q JOIN sources s USING(source_id)')
        if clauses:
            query += ' WHERE ' + ' AND '.join(clauses)
        return [self._record(dict(r)) for r in self.db.execute(query + ' ORDER BY q.source_id,q.id LIMIT ?', values + [limit])]

    @staticmethod
    def _record(row):
        row['automatic_insertion_approved'] = False
        row['live_candidate_check_required'] = True
        row['identity_digest'] = digest(row)
        return row

    def entry(self, entry_id):
        row = self.db.execute('SELECT q.*,s.filename AS source_filename,s.sha256 AS source_sha256,'
            's.status AS source_status FROM quota_entries q JOIN sources s USING(source_id) WHERE q.id=?', (entry_id,)).fetchone()
        if row is None:
            raise Rejected('ENTRY_NOT_FOUND', 'Catalog entry not found')
        return self._record(dict(row))

    def summary(self):
        return dict(path=str(self.path), entries=self.db.execute('SELECT count(*) FROM quota_entries').fetchone()[0],
            sources=self.db.execute('SELECT count(*) FROM sources').fetchone()[0],
            confidence_counts=dict(self.db.execute('SELECT confidence,count(*) FROM quota_entries GROUP BY confidence')),
            automatic_insertion_approved=False, mode='read_only')


def request_catalog_entry(catalog_path, request):
    entry_id = request.get('entry_id')
    if entry_id is None:
        if catalog_path is not None:
            raise Rejected('CATALOG_ARGUMENTS', 'Use --db with --entry-id, or supply an exact live candidate')
        return dict(id=None, identity_digest=None, code=request.get('candidate_code'), unit=request.get('candidate_unit'))
    if catalog_path is None:
        raise Rejected('CATALOG_ARGUMENTS', '--entry-id requires --db')
    catalog = Catalog(catalog_path)
    try:
        return catalog.entry(entry_id)
    finally:
        catalog.close()


def runtime_config(path):
    config = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    worker = Path(config['worker']).resolve(strict=True)
    if hashlib.sha256(worker.read_bytes()).hexdigest() != config['worker_sha256']:
        raise Rejected('RUNTIME_CHANGED', 'Reviewed worker hash changed')
    for name, expected in config.get('artifact_sha256', {}).items():
        artifact = Path(name).resolve(strict=True)
        if artifact.parent not in (worker.parent, worker.parent/'build') or hashlib.sha256(artifact.read_bytes()).hexdigest() != expected:
            raise Rejected('RUNTIME_CHANGED', 'Prepared native artifact changed')
    if config.get('channel') != 'native_qt_business' or config.get('live_candidate_check_required') is not True:
        raise Rejected('RUNTIME_UNREVIEWED', 'A reviewed native worker with live candidate checks is required')
    return config, worker


def initialize_commands(store):
    with store._transaction():
        store.db.execute('''CREATE TABLE IF NOT EXISTS native_cli_commands(
            command_id TEXT PRIMARY KEY,project_id TEXT NOT NULL,request_digest TEXT NOT NULL,
            phase TEXT NOT NULL,result TEXT,created_ms INTEGER NOT NULL)''')
        store.db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS native_cli_one_inflight_project
            ON native_cli_commands(project_id) WHERE phase='armed_unknown' ''')


def command_resource_evidence(store, command):
    from .native_worker_support import table

    result = command['result'] or {}
    evidence_id = result.get('evidence_id')
    if command['phase'] != 'readback_verified' or not evidence_id:
        raise Rejected('RESOURCE_EVIDENCE_UNAVAILABLE', 'A completed command with resource readback is required')
    evidence = store.read_evidence(evidence_id, command['project_id'])
    if evidence['kind'] not in ('new_quota_quantity_and_resources_verified', 'native_cli_open_save_readback'):
        raise Rejected('RESOURCE_EVIDENCE_UNAVAILABLE', 'This receipt does not certify resource readback')
    capture = evidence['data']['capture']
    current = table(capture, '工程量表达式')['current']
    if (current.get('verified') is not True or current.get('row_path_session_only') != result['target_path']
            or current.get('values') != result['quota']):
        raise Rejected('RESOURCE_EVIDENCE_MISMATCH', 'Archived resources must belong to the exact inserted quota')
    resources = table(capture, '单位')
    if len(resources['rows']) != result['resource_rows'] or not resources['rows']:
        raise Rejected('RESOURCE_EVIDENCE_MISMATCH', 'Archived resource count differs from the command receipt')
    return dict(evidence_id=evidence_id, historical=True, headers=resources['headers'], rows=resources['rows'])


def require_quota_execution_scope(parent_sections, *, selected_anchor=False, save=True):
    if selected_anchor and (parent_sections is None or save):
        raise Rejected('SECTION_ANCHOR_ARGUMENTS', 'The selected anchor requires a section path in no-save mode')
    if parent_sections is not None and not selected_anchor:
        raise Rejected('SECTION_PATH_WRITE_SUSPENDED',
                       'Section-path execution requires the explicitly selected anchor and no-save mode')


def execute(state, catalog_path, runtime_path, request, *, section_plan=None):
    config, worker = runtime_config(runtime_path)
    if request != config['approved_request']:
        raise Rejected('REQUEST_NOT_REVIEWED', 'Request differs from the reviewed native runtime contract')
    if ('section_guard' in request or section_plan is not None) and (
            not section_plan or request.get('section_guard',{}).get('plan_sha256') != section_plan):
        raise Rejected('SECTION_PLAN_INVALID', 'A section step cannot be dispatched separately')
    selected_anchor = request.get('selected_anchor') is True
    require_quota_execution_scope(request.get('parent_sections'), selected_anchor=selected_anchor,
                                  save=request.get('save', True))
    if selected_anchor and config.get('selected_anchor_contract') != 1:
        raise Rejected('SECTION_ANCHOR_RUNTIME_UNREVIEWED', 'Prepare a runtime with the selected-anchor safeguards')
    save_timeout = save_timeout_seconds(request.get('save_timeout', DEFAULT_SAVE_TIMEOUT))
    entry = request_catalog_entry(catalog_path, request)
    exact = config.get('catalog_match') == 'live_exact_candidate'
    if not all(entry.get(field) for field in (('unit', 'code') if exact else ('spec', 'unit', 'name', 'code'))):
        raise Rejected('CATALOG_REVIEW_REQUIRED', 'Incomplete extraction cannot identify the software candidate')
    live_family = config.get('catalog_match') == 'live_reviewed_family'
    if not (live_family or exact) and entry['confidence'] not in ('high', 'manual_checked'):
        raise Rejected('CATALOG_REVIEW_REQUIRED', 'This fixed legacy runtime requires a reviewed catalog record')
    if entry['identity_digest'] != config['catalog_identity_digest']:
        raise Rejected('CATALOG_IDENTITY_CHANGED', 'Catalog record differs from the reviewed identity')
    expected = config['expected_live_identity']
    if live_family or exact:
        from .native_runtime import candidate_identity
        identity, quantity = candidate_identity(entry, request['quantity'], name=request.get('candidate_name'), specialty=request.get('candidate_specialty'))
        if identity != expected or quantity != request['quantity']:
            raise Rejected('CATALOG_NATIVE_IDENTITY_MISMATCH', 'Runtime contract differs from the supported family')
    if expected['code'] != entry['code'] or expected['unit'] != entry['unit'] or (not exact and entry['name'] not in expected['name']):
        raise Rejected('CATALOG_NATIVE_IDENTITY_MISMATCH', 'Reviewed software candidate does not match the local record')
    store = Ledger(state)
    try:
        initialize_commands(store)
        saves = NativeSaveAttempts(store)
        with store._transaction():
            prior = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (request['command_id'],)).fetchone()
            if prior:
                if prior['request_digest'] != digest(request):
                    raise Rejected('IDEMPOTENCY_CONFLICT', 'command_id has different business parameters')
                if prior['phase'] == 'no_dispatch_verified':
                    raise Rejected('COMMAND_CLOSED_WITHOUT_DISPATCH', 'The original command was closed without a write')
                if prior['phase'] != 'readback_verified':
                    raise Rejected('NEEDS_RECONCILIATION', 'Prior dispatch may have executed; read back before retry')
                return {**json.loads(prior['result']), 'idempotent_reentry': True,
                        'receipt_only': True, 'current_state_revalidated': False, 'new_business_dispatches': 0}
            if not store.db.execute('SELECT 1 FROM projects WHERE project_id=?', (request['project_id'],)).fetchone():
                raise Rejected('PROJECT_NOT_BOUND', 'Bind the current project before execution')
            if store.load_pending(request['project_id']):
                raise Rejected('PENDING_ACTION', 'Resolve existing business intent first')
            if saves.active(request['project_id']):
                raise Rejected('PENDING_SAVE', 'Reconcile the existing native Save attempt before any new business action')
            busy = store.db.execute("SELECT command_id FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                    (request['project_id'],)).fetchone()
            if busy:
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'An unresolved CLI command owns this project: ' + busy['command_id'])
            if 'candidate_evidence' in request:
                from .native_lookup import evidence_candidate
                from .vendor_catalog import vendor_entry
                vendor = vendor_entry(None, request['vendor_entry']['vendor_id'])
                unit, _ = evidence_candidate(store, request['project_id'], request['candidate_evidence'], vendor)
                if (vendor != request['vendor_entry'] or unit != identity['unit']
                        or any(vendor[k] != identity[k] for k in ('code','name','specialty'))):
                    raise Rejected('CANDIDATE_EVIDENCE_MISMATCH', 'Prepared candidate differs from batch evidence')
            if section_plan:
                parent = store.db.execute("SELECT result FROM native_cli_commands WHERE command_id=? AND "
                                          "project_id=? AND phase='batch_progress' AND request_digest=?",
                                          (request['section_guard']['parent'],request['project_id'],section_plan)).fetchone()
                if not parent or json.loads(parent['result'])['active_command_id'] != request['command_id']:
                    raise Rejected('SECTION_PLAN_INVALID', 'This section step is not active')
            from .native_wave_cli import assert_tx_continuation_guard
            assert_tx_continuation_guard(
                store,
                request['project_id'],
                request['command_id'],
                section_parent=request['section_guard']['parent'] if section_plan else None,
            )
            store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,NULL,?)',
                (request['command_id'], request['project_id'], digest(request), 'armed_unknown', int(time.time()*1000)))
        # No shell, automatic retries, alternate GUI route, or process launch for GCCP.
        completed = subprocess.run([sys.executable, '-X', 'utf8', str(worker)], capture_output=True,
            text=True, encoding='utf-8', timeout=600 + save_timeout)
        try:
            result = json.loads(completed.stdout)
        except ValueError as exc:
            raise Rejected('NEEDS_RECONCILIATION', 'Worker returned no structured result; do not replay') from exc
        save_requested = request.get('save', True)
        success_status = ('native_insert_quantity_saved_readback_verified' if save_requested
                          else 'native_insert_quantity_readback_verified_not_saved')
        display = config.get('expected_display_quantity', request['quantity'])
        if (completed.returncode or result.get('command_id') != config.get('native_command_id', request['command_id'])
                or result.get('status') != success_status
                or (not save_requested and result.get('save_dispatches') != 0)
                or result.get('quota', [])[:1] != [entry['code']]
                or len(result.get('quota', [])) < 7
                or result['quota'][3] != entry['unit']
                or result['quota'][6] != display
                or (display != request['quantity'] and result['quota'][4] != request['quantity'])):
            with store._transaction():
                store.db.execute('UPDATE native_cli_commands SET result=? WHERE command_id=?',
                    (encoded(result), request['command_id']))
            raise Rejected('NEEDS_RECONCILIATION', 'Worker stopped; inspect command-status and native evidence without replay')
        result.update(native_command_id=result['command_id'], command_id=request['command_id'],
                      catalog_entry_id=entry['id'], catalog_identity_digest=entry['identity_digest'],
                      native_channel=config['channel'], reopen_verified=False)
        if 'vendor_entry' in request:
            result['vendor_entry'] = request['vendor_entry']
        if 'candidate_evidence' in request:
            result['candidate_evidence'] = request['candidate_evidence']
        if section_plan:
            result['section_plan_sha256'] = section_plan
        with store._transaction():
            store.db.execute("UPDATE native_cli_commands SET phase='readback_verified',result=? WHERE command_id=?",
                (encoded(result), request['command_id']))
        return result
    finally:
        store.close()


def run_section(args):
    """Drive only the existing one-command worker. Never resubmit a partial run."""
    from contextlib import closing, ExitStack
    from .native_build import batch_headers
    from .native_runtime import prepare_entry
    from .native_section_run import checked_step, prepare_section, section_summary, verify_live, view_key
    with closing(Ledger(args.state)) as store, ExitStack() as build:
        initialize_commands(store)
        plan, capture, manager, ctx = prepare_section(store,args)
        signature = digest(plan)
        if args.command == 'runtime-prepare':
            return dict(plan=plan,plan_sha256=signature,business_dispatches=0,save_dispatches=0)
        if args.review_sha256 != signature:
            raise Rejected('SECTION_REVIEW_CHANGED', 'Recheck the section plan, current budget and approved SHA256')
        headers = build.enter_context(batch_headers()) if len(plan['items'])>1 else None
        parent = plan['command_id']
        proof = store.put_evidence(args.project_id,ctx.session_id,'section_insert_plan',dict(plan=plan,capture=capture))
        batch = dict(kind='section_insert',command_id=parent,project_id=args.project_id,
                     status='section_insert_incomplete',plan_evidence_id=proof,plan_sha256=signature,
                     child_ids=[item['command_id'] for item in plan['items']],verified=[],save_dispatches=0)
        resources = []
        for index,item in enumerate(plan['items']):
            key = item['command_id']
            guard = dict(plan['scope'],parent=parent,plan_sha256=signature,view=view_key(capture))
            batch['active_command_id'] = key
            try:
                verify_live(manager,ctx,guard,capture)
                if not index:
                    from .native_wave_cli import verify_continuation_preflight
                    with store._transaction():
                        verify_continuation_preflight(store, args.project_id, parent, plan)
                        store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                                         (parent,args.project_id,signature,'batch_progress',encoded(batch),int(time.time()*1000)))
                manifest, _, request = prepare_entry(None,args.state,args.inspector,args.project_id,None,
                    item['quantity'],key,None,args.runtime_root,parent_sections=item['section'],save=False,
                    selected_anchor=True,navigate_anchor=True,vendor_id=item['vendor_id'],
                    expect_unit=item['candidate']['unit'],item_label=item['item_label'],
                    candidate_evidence=plan['candidate_evidence'],
                    section_step=dict(guard=guard,capture=capture,headers=headers))
                result = execute(args.state,None,manifest,request,section_plan=signature)
                if result.get('receipt_only'):
                    raise Rejected('COMMAND_ALREADY_RECORDED', 'Unexpected historical receipt')
                step, capture, detail = checked_step(store,plan,item,guard['view']['budget_sha256'])
                verify_live(manager,ctx,dict(guard,view=dict(guard['view'],budget_sha256=step['after_sha256'])),capture)
                batch['verified'].append(step)
                resources.append(detail)
                done = index+1 == len(plan['items'])
                batch['active_command_id'] = None if done else batch['child_ids'][index+1]
                if done:
                    batch.update(section_summary(batch['verified'],resources),
                                 status='native_section_insert_verified_not_saved',budget_sha256=step['after_sha256'],
                                 evidence_id=step['evidence_id'])
                with store._transaction():
                    updated = store.db.execute("UPDATE native_cli_commands SET phase=?,result=? WHERE command_id=? "
                        "AND request_digest=? AND phase='batch_progress'",
                        ('readback_verified' if done else 'batch_progress',encoded(batch),parent,signature))
                    if updated.rowcount != 1:
                        raise Rejected('COMMAND_CHANGED','Parent command changed during execution')
            except (ValueError,TypeError,KeyError,IndexError,ArithmeticError,OSError,RuntimeError,
                    sqlite3.Error,subprocess.SubprocessError) as exc:
                raise Rejected('SECTION_RUN_STOPPED', f'Stopped at {key}. Check command-status for {parent} and '
                               f'{key}. Do not replay. {exc}') from exc
        return batch


def _attach_request_context(final, request):
    if 'vendor_entry' in request:
        final['vendor_entry'] = request['vendor_entry']
    if 'candidate_evidence' in request:
        final['candidate_evidence'] = request['candidate_evidence']
    if 'section_guard' in request:
        final['section_plan_sha256'] = request['section_guard']['plan_sha256']
    return final


def reconcile_pre_dispatch_stop(store, worker, request, original, result, *, candidate_stop=False):
    from .native_worker_support import table

    project_id = request['project_id']
    command_id = request['command_id']
    job = store.job(result['job_id'])
    job_id = job['job_id']
    project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
    meta = json.loads(project['metadata'])
    actions = tuple(store.action_state(job_id, action) for action in ('insert', 'quantity'))
    if (job['project_id'] != project_id or job['job_key'] != command_id
            or (project['owner'], actions) not in ((job_id, ('planned', 'planned')), (None, ('cancelled', 'cancelled')))
            or meta.get('dirty') or store.load_pending(project_id) or NativeSaveAttempts(store).active(project_id)):
        raise Rejected('BUSINESS_RECEIPT_MISMATCH', 'The original job cannot be verified as stopped before dispatch')
    records = [Path(p).resolve(strict=True) for p in result['ipc_records']]
    operations = ('inspect', 'prepare')
    if candidate_stop:
        if not 6 <= len(records) <= 21:
            raise Rejected('EVIDENCE_INCOMPLETE', 'Expected 1 to 16 search observations')
        operations += ('open', 'search') + ('inspect',)*(len(records)-5) + ('select',)
    if len(records) != len(operations) or any(p.parent != worker.parent/'ipc' for p in records):
        raise Rejected('EVIDENCE_INCOMPLETE', 'Expected only the original pre-dispatch IPC records')
    evidence = [json.loads(p.read_text(encoding='utf-8')) for p in records]
    session = meta['session']
    for index, (item, operation) in enumerate(zip(evidence, operations)):
        status = 'blocked' if index == len(operations) - 1 else 'observed'
        native = item.get('receipt', {})
        if (item.get('operation') != operation or item.get('request', {}).get('command_id') != command_id
                or native.get('status') != status or native.get('business_dispatches') != 0
                or native.get('callback_on_app_thread') is not True or native.get('pid') != session['pid']
                or native.get('created_filetime') != session['created_filetime']):
            raise Rejected('EVIDENCE_INCOMPLETE', 'Original native IPC records do not establish a pre-dispatch stop')
    if result['error'] != 'Native request blocked: ' + evidence[-1]['receipt'].get('error', ''):
        raise Rejected('EVIDENCE_INCOMPLETE', 'The stopped operation does not match its native receipt')
    baseline = table(evidence[0]['receipt'], '工程量表达式')['rows']

    def verify_budget(capture):
        if (capture.get('status') != 'observed' or capture.get('callback_on_app_thread') is not True
                or capture.get('pid') != session['pid'] or capture.get('created_filetime') != session['created_filetime']
                or table(capture, '工程量表达式')['rows'] != baseline):
            raise Rejected('NATIVE_READBACK_CHANGED', 'Original process and unchanged full budget are required')

    if candidate_stop:
        from .native_delete import load_bridge

        bridge = load_bridge(worker.parent)
        capture = bridge.call('inspect', timeout=30)
        verify_budget(capture)
        original_models = [t for t in evidence[-2]['receipt']['tables'] if t['headers'] == ['编码','名称','单位','单价','专业']]
        current_models = [t for t in capture['tables'] if t['headers'] == ['编码','名称','单位','单价','专业']]
        if current_models:
            if (len(original_models) != 1 or len(current_models) != 1
                    or original_models[0] != current_models[0] or not current_models[0]['complete']):
                raise Rejected('QUERY_CONTEXT_CHANGED', 'The original candidate panel could not be verified')
            bridge.call('close', timeout=30)
            capture = bridge.call('inspect', timeout=30)
            verify_budget(capture)
            if any(t['headers'] == ['编码','名称','单位','单价','专业'] for t in capture['tables']):
                raise Rejected('QUERY_CONTEXT_CHANGED', 'The original candidate panel did not close')
    else:
        checked = subprocess.run([sys.executable, '-X', 'utf8', str(worker), '--inspect'], capture_output=True,
                                 text=True, encoding='utf-8', timeout=120, check=True)
        verify_budget(json.loads(checked.stdout))
    final = _attach_request_context(
        {**result, 'status':('native_candidate_blocked_no_dispatch' if candidate_stop else 'native_navigation_blocked_no_dispatch'),
         'readonly_reconciled':True,
         'business_dispatches':0, 'new_business_dispatches':0},
        request,
    )
    store.cancel(job_id)
    with store._transaction():
        current = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
        if dict(current) != dict(original):
            raise Rejected('COMMAND_CHANGED', 'Command state changed during readback')
        store.db.execute("UPDATE native_cli_commands SET phase='no_dispatch_verified',result=? WHERE command_id=?",
                         (encoded(final), command_id))
        store._event(job_id, 'native_cli_candidate_block_no_dispatch_verified' if candidate_stop else 'native_cli_anchor_block_no_dispatch_verified',
                     dict(command_id=command_id, same_process=True, budget_rows_unchanged=True))
    return final


def reconcile_rounded_quantity(store, worker, config, request, result, *, reviewed_expression=None, scale_assertion=False):
    from .native_build import profile_path
    from .native_runtime import displayed_quantity, is_blank_quota, quota_trace_note
    from .native_worker_support import RuntimeProfile, SessionManager, WindowsDesktop, execution_lock, rows, snap, table
    from .ports import DispatchReceipt, Observation, SessionContext
    from gccp_foundation.domain.errors import DispatchState

    project_id, command_id = request['project_id'], request['command_id']
    job = store.job(result['job_id'])
    project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
    expected = config['expected_live_identity']
    from .native_runtime import normalize_quantity

    expression = normalize_quantity(reviewed_expression) if reviewed_expression is not None else request['quantity']
    display = displayed_quantity(expected['unit'], expression)
    if reviewed_expression is not None and (
            expected['unit'] not in ('10m2', '100m2') or result.get('error_type') != 'AssertionError'
            or displayed_quantity(expected['unit'], expression) != request['quantity']):
        raise Rejected('EVIDENCE_INCOMPLETE', 'The reviewed expression must reverse the original extra area conversion')
    if (request.get('save', True) or display == expression or job['project_id'] != project_id
            or job['job_key'] != command_id or project['owner'] != job['job_id']):
        raise Rejected('EVIDENCE_INCOMPLETE', 'A no-save owned command with a reviewed display difference is required')
    with execution_lock(store.root, project['file_id']):
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if project['owner'] != job['job_id'] or NativeSaveAttempts(store).active(project_id):
            raise Rejected('EVIDENCE_INCOMPLETE', 'Original job must still own the project without a pending Save')
        session = SessionContext(**json.loads(project['metadata'])['session'])
        manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile_path(session.profile_id)))
        action = store.db.execute("SELECT * FROM actions WHERE job_id=? AND action_id='quantity'", (job['job_id'],)).fetchone()
        pending = store.load_pending(project_id)
        intent = action['intent_id']
        replacement = None
        try:
            meta = manager.validate_session(session)
        except FoundationError as exc:
            if exc.detail.code != 'WORKCOPY_FILE_REPLACED':
                raise
            from .native_worker_support import file_sha256
            from zipfile import ZipFile

            meta = json.loads(project['metadata'])
            workcopy = Path(meta['workcopy_path'])
            if reviewed_expression is None or not intent:
                raise
            saved_sha = file_sha256(workcopy)
            replacement = manager.inspect_saved_open_identity(session, saved_sha, reviewed_pending_intent=intent)
            if replacement['file_id'] == project['file_id']:
                raise
            with ZipFile(workcopy) as archive:
                if archive.testzip() is not None:
                    raise Rejected('PROJECT_CRC_INVALID', 'The replacement archive failed CRC verification')
        if (store.action_state(job['job_id'], 'insert') != 'readback_verified'
                or action['state'] not in ('intent_durable', 'needs_reconciliation', 'readback_verified')
                or any(row['intent_id'] != intent for row in pending)
                or meta.get('pending_one_command') not in (None, intent)
                or (pending and meta.get('pending_one_command') != intent)):
            raise Rejected('EVIDENCE_INCOMPLETE', 'The original quantity action must be the only pending write')
        records = [Path(p).resolve(strict=True) for p in result['ipc_records']]
        if len(records) < 3 or any(p.parent != worker.parent/'ipc' for p in records):
            raise Rejected('EVIDENCE_INCOMPLETE', 'Original IPC files required')
        if reviewed_expression is None and not scale_assertion:
            sent, observed, blocked = (json.loads(p.read_text(encoding='utf-8')) for p in records[-3:])
            valid_sequence = ([item['operation'] for item in (sent, observed, blocked)] ==
                              ['quantity.normal.one', 'inspect', 'resources.key.up']
                              and blocked['receipt'].get('error') == 'normal_up_context_guard')
        else:
            ipc = [json.loads(p.read_text(encoding='utf-8')) for p in records]
            indices = [i for i, item in enumerate(ipc) if item['operation'] == 'quantity.normal.one']
            if len(indices) != 1 or any(item['operation'] == 'save' for item in ipc):
                raise Rejected('EVIDENCE_INCOMPLETE', 'Exactly one original quantity dispatch and no Save are required')
            sent = ipc[indices[0]]
            observed = next((item for item in reversed(ipc[indices[0] + 1:])
                             if item['operation'] == 'inspect' and item.get('receipt')), None)
            valid_sequence = observed is not None
        if (not valid_sequence or any(item['request']['command_id'] != command_id for item in (sent, observed))
                or sent['request'].get('outer_intent_id') != intent
                or sent['receipt'].get('quantity_field_write_dispatches') != 1):
            raise Rejected('EVIDENCE_INCOMPLETE', 'One quantity write and its blocked follow-up must be recorded')
        before = store.read_evidence(json.loads(action['context'])['preflight_evidence_ids'][0], project_id)
        path = before['data']['target_path']
        if before['kind'] != 'new_quota_zero_insert_verified' or before['session_id'] != session.session_id:
            raise Rejected('EVIDENCE_INCOMPLETE', 'Verified zero-quantity insertion evidence required')
        fresh = subprocess.run([sys.executable, '-X', 'utf8', str(worker), '--inspect'], capture_output=True,
                               text=True, encoding='utf-8', timeout=120, check=True)
        capture = json.loads(fresh.stdout)
        budget = table(capture, '工程量表达式')
        original_observed = table(observed['receipt'], '工程量表达式')
        if (capture.get('status') != 'observed' or capture.get('callback_on_app_thread') is not True
                or capture.get('pid') != session.pid or capture.get('created_filetime') != session.created_filetime
                or (reviewed_expression is None and budget['rows'] != original_observed['rows'])):
            raise Rejected('NATIVE_READBACK_CHANGED', 'Fresh budget differs from the original post-write observation')
        previous, current = rows(table(before['data']['capture'], '工程量表达式')), rows(budget)
        quota = current[path]['values']
        parent, slot = path.rsplit('/', 1)
        blank = f'{parent}/{int(slot)+1}'
        if reviewed_expression is not None:
            from decimal import Decimal, ROUND_HALF_UP

            observed_rows = rows(original_observed)
            reparsed = observed_rows[path]['values']
            if (observed['receipt'].get('pid') != session.pid
                    or observed['receipt'].get('created_filetime') != session.created_filetime
                    or reparsed[4] != request['quantity']
                    or Decimal(reparsed[6]) != Decimal(displayed_quantity(expected['unit'], request['quantity']))
                    or set(observed_rows) - set(current)
                    or set(current) - set(observed_rows) not in (set(), {blank})
                    or Decimal(quota[8]) != (Decimal(quota[6]) * Decimal(quota[7])).quantize(Decimal('0.01'), ROUND_HALF_UP)):
                raise Rejected('NATIVE_READBACK_CHANGED', 'Original dispatch or corrected amount could not be verified')
            for row_path, old in observed_rows.items():
                allowed = {4, 6, 8} if row_path == path else {8} if path.startswith(row_path + '/') else set()
                if any(a != b and col not in allowed
                       for col, (a, b) in enumerate(zip(old['values'], current[row_path]['values'], strict=True))):
                    raise Rejected('NATIVE_READBACK_CHANGED', 'A field outside the corrected quantity changed')
        original_quota = previous[path]['values']
        note = quota_trace_note(command_id, request.get('item_label'))
        identity = (quota[2], quota[12])
        valid_identities = {(expected['name'], note), (f"{expected['name']} {note}", '')}
        if (identity not in valid_identities or identity != (original_quota[2], original_quota[12])
                or quota[:2] != [expected['code'], '定'] or quota[3:5] != [expected['unit'], expression]
                or quota[6] != display or original_quota[6] != '0'):
            raise Rejected('NATIVE_READBACK_CHANGED', 'The exact inserted item and quantity expression must match')
        if (set(previous) - set(current) or set(current) - set(previous) != {blank}
                or not is_blank_quota(current[blank]['values'])):
            raise Rejected('NATIVE_READBACK_CHANGED', 'Unexpected budget rows changed')
        for row_path, old in previous.items():
            allowed = {4, 6, 8} if row_path == path else {8} if path.startswith(row_path + '/') else set()
            if any(a != b and col not in allowed
                   for col, (a, b) in enumerate(zip(old['values'], current[row_path]['values'], strict=True))):
                raise Rejected('NATIVE_READBACK_CHANGED', 'A non-target budget field changed')
        if replacement is not None and manager.inspect_saved_open_identity(
                session, replacement['sha256'], reviewed_pending_intent=intent) != replacement:
            raise Rejected('WORKCOPY_FILE_REPLACED', 'Replacement changed during reviewed readback')
        if pending:
            ref = store.put_evidence(project_id, session.session_id, 'native_rounded_quantity_readback',
                                     dict(capture=capture, target_path=path, quantity=expression, display=display))
            store.append_receipt(intent, DispatchReceipt('quantity', DispatchState.SENT,
                Observation(snap(budget), True, 'native_rounded_quantity_readback',
                            dict(target_path=path, quantity=expression, display=display), (ref,)), (ref,)))
        else:
            ref, = json.loads(action['receipt'])['evidence_ids']
            if store.read_evidence(ref, project_id)['kind'] != 'native_rounded_quantity_readback':
                raise Rejected('EVIDENCE_INCOMPLETE', 'The original action lacks a rounded readback receipt')
        meta['dirty'] = False
        meta['pending_one_command'] = None
        manager._metadata(project_id, meta)
        store.checkpoint(job['job_id'], dict(status='readback_verified_not_saved', evidence_id=ref, no_save=True))
        final = _attach_request_context(
            {**result, 'status':'native_insert_quantity_budget_readback_verified_not_saved',
             'readonly_reconciled':True, 'new_business_dispatches':0, 'target_path':path,
             'quota':quota, 'resource_readback_verified':False, 'evidence_id':ref},
            request,
        )
        final.pop('error', None)
        final.pop('error_type', None)
        from .native_batch_tx import cas_update_command
        cas_update_command(
            store, command_id, expected_phase='armed_unknown', new_phase='readback_verified',
            new_result=final, project_id=project_id, error_code='COMMAND_CHANGED',
            message='Rounded quantity command state changed concurrently',
        )
        return final


def require_quota_schema():
    # Contract validation normally imports this lazily, after the ledger is armed.
    try:
        from jsonschema import Draft202012Validator
        Draft202012Validator({})
    except ImportError as exc:
        raise Rejected('QUOTA_SCHEMA_MISSING','Use the CLI environment with the packaged jsonschema dependency before preparing quotas') from exc


def inspect_dependency_stop(result):
    return (result.get('status')=='stopped_no_replay'
            and result.get('error_type')=='ModuleNotFoundError'
            and result.get('error')=="No module named 'jsonschema'"
            and result.get('mouse_keyboard_inputs')==0 and result.get('save_dispatches')==0
            and len(result.get('ipc_records', []))==1 and not result.get('job_id'))


def inspect_replacement_stop(result):
    return (result.get('status') == 'stopped_no_replay'
            and result.get('error_type') == 'FoundationError'
            and result.get('error') == 'The workcopy file was replaced. Check the original command status before refreshing the binding.'
            and result.get('mouse_keyboard_inputs') == 0 and result.get('save_dispatches') == 0
            and len(result.get('ipc_records', [])) == 1 and not result.get('job_id'))


def reconcile_inspection_timeout(store, worker, request, original, result, inspector):
    from .native_worker_support import execution_lock, table

    if inspector is None:
        raise Rejected('INSPECTOR_REQUIRED', 'Provide the bound read-only inspector for pre-dispatch reconciliation')
    config, observer = runtime_config(inspector)
    if config.get('runtime_kind') != 'inspector' or observer == worker:
        raise Rejected('INSPECTOR_REQUIRED', 'A separate verified read-only inspector is required')
    project_id, command_id = request['project_id'], request['command_id']
    project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
    with execution_lock(store.root, project['file_id']):
        meta = json.loads(project['metadata'])
        if (result.get('job_id') or meta.get('dirty') or store.load_pending(project_id)
                or NativeSaveAttempts(store).active(project_id)
                or store.db.execute('SELECT 1 FROM jobs WHERE project_id=? AND job_key=?', (project_id, command_id)).fetchone()):
            raise Rejected('BUSINESS_RECEIPT_MISMATCH', 'Inspection timeout is recoverable only before any job or intent')
        record_path = Path(result['ipc_records'][0]).resolve(strict=True)
        ipc = worker.parent/'ipc'
        if (record_path.parent != ipc or set(ipc.glob('*.result.json')) != {record_path}
                or len(list(ipc.glob('*.intent.json'))) != 1):
            raise Rejected('EVIDENCE_INCOMPLETE', 'Expected a single original inspect request and receipt')
        record = json.loads(record_path.read_text(encoding='utf-8'))
        intent = json.loads(record_path.with_name(record_path.name.replace('.result.json', '.intent.json')).read_text(encoding='utf-8'))
        session = meta['session']
        native = record['request']
        if (record.get('operation') != 'inspect' or record.get('replay_allowed') is not False
                or native != intent.get('request') or native.get('operation') != 'inspect'
                or native.get('command_id') != command_id or native.get('pid') != session['pid']
                or native.get('created_filetime') != session['created_filetime']):
            raise Rejected('EVIDENCE_INCOMPLETE', 'Original request is not the bound read-only inspection')
        prepared = json.loads((worker.parent/'preparation.json').read_text(encoding='utf-8'))['capture']
        checked = subprocess.run([sys.executable, '-X', 'utf8', str(observer), '--inspect'], capture_output=True,
                                 text=True, encoding='utf-8', timeout=120, check=True)
        capture = json.loads(checked.stdout)
        snapshots = [prepared, capture]
        status = 'native_inspection_timeout_no_dispatch'
        if inspect_replacement_stop(result) or inspect_dependency_stop(result):
            receipt = record.get('receipt') or {}
            nonce = native.get('nonce')
            if (not nonce or receipt.get('nonce') != nonce or record_path.name != nonce+'.result.json'
                    or receipt.get('error') != '' or original['phase'] != 'armed_unknown'
                    or json.loads((worker.parent/'command-result.json').read_text(encoding='utf-8')) != result
                    or set(ipc.iterdir()) != {record_path, ipc/(nonce+'.intent.json')}
                    or list((worker.parent/'build').glob('*.native.intent'))):
                raise Rejected('EVIDENCE_INCOMPLETE', 'Only the original completed inspection is allowed')
            snapshots.append(receipt)
            status = ('native_inspection_dependency_missing_no_dispatch' if inspect_dependency_stop(result)
                      else 'native_inspection_file_replaced_no_dispatch')
            budget = table(prepared, '工程量表达式')
            for snap in snapshots:
                view = table(snap, '工程量表达式')
                if (view.get('complete') is not True or view['rows'] != budget['rows']
                        or view['model_id_session_only'] != budget['model_id_session_only']):
                    raise Rejected('NATIVE_READBACK_CHANGED', 'Budget changed after initial inspection')
        for snapshot in snapshots:
            if (snapshot.get('status') != 'observed' or snapshot.get('callback_on_app_thread') is not True
                    or snapshot.get('pid') != session['pid'] or snapshot.get('created_filetime') != session['created_filetime']
                    or snapshot.get('business_dispatches') != 0):
                raise Rejected('NATIVE_READBACK_CHANGED', 'Original process and read-only observations required')
        if table(capture, '工程量表达式')['rows'] != table(prepared, '工程量表达式')['rows']:
            raise Rejected('NATIVE_READBACK_CHANGED', 'Original full budget and current readback differ')
        final = _attach_request_context(
            {**result, 'status':status, 'readonly_reconciled':True,
             'business_dispatches':0, 'new_business_dispatches':0},
            request,
        )
        with store._transaction():
            current = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
            if dict(current) != dict(original):
                raise Rejected('COMMAND_CHANGED', 'Command state changed during readback')
            store.db.execute("UPDATE native_cli_commands SET phase='no_dispatch_verified',result=? WHERE command_id=?",
                             (encoded(final), command_id))
        return final


def reconcile_query_open_timeout(store, worker, request, original, inspector):
    from .native_worker_support import execution_lock, table

    config, observer = runtime_config(inspector) if inspector else ({}, None)
    if config.get('runtime_kind') != 'inspector' or observer == worker:
        raise Rejected('INSPECTOR_REQUIRED', 'Provide the independent bound read-only inspector')
    project_id, command_id = request['project_id'], request['command_id']
    project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
    with execution_lock(store.root, project['file_id']):
        meta = json.loads(project['metadata'])
        session = meta['session']
        result = json.loads((worker.parent/'command-result.json').read_text(encoding='utf-8'))
        job = store.job(result['job_id'])
        if (result.get('command_id') != command_id or result.get('error_type') != 'TimeoutError'
                or result.get('status') != 'stopped_no_replay' or result.get('save_dispatches') != 0
                or job['job_key'] != command_id or job['project_id'] != project_id
                or project['owner'] != job['job_id'] or meta.get('dirty')
                or store.load_pending(project_id) or NativeSaveAttempts(store).active(project_id)
                or any(store.action_state(job['job_id'], action) != 'planned' for action in ('insert', 'quantity'))):
            raise Rejected('BUSINESS_RECEIPT_MISMATCH', 'Expected an original stopped job before any business dispatch')
        ipc = worker.parent/'ipc'
        records = [Path(p).resolve(strict=True) for p in result['ipc_records']]
        intents = [p.with_name(p.name.replace('.result.json', '.intent.json')) for p in records]
        if (len(records) != 3 or any(p.parent != ipc for p in records)
                or set(ipc.glob('*.result.json')) != set(records) or set(ipc.glob('*.intent.json')) != set(intents)):
            raise Rejected('EVIDENCE_INCOMPLETE', 'Expected exactly inspect, prepare and open IPC records')
        captures = []
        for operation, path, intent_path in zip(('inspect', 'prepare', 'open'), records, intents):
            record = json.loads(path.read_text(encoding='utf-8'))
            intent = json.loads(intent_path.read_text(encoding='utf-8'))
            native = record['request']
            if (native != intent.get('request') or record.get('operation') != operation
                    or native.get('operation') != operation or record.get('replay_allowed') is not False
                    or native.get('pid') != session['pid'] or native.get('created_filetime') != session['created_filetime']
                    or native.get('command_id') != command_id):
                raise Rejected('EVIDENCE_INCOMPLETE', 'IPC context differs from the original bound command')
            if operation != 'open':
                captures.append(record['receipt'])
            elif ('receipt' in record or not record.get('error') or native['expires_ms'] >= int(time.time()*1000)):
                raise Rejected('EVIDENCE_INCOMPLETE', 'Expected an expired query-open request with a transport error')
        checked = subprocess.run([sys.executable, '-X', 'utf8', str(observer), '--inspect'], capture_output=True,
                                 text=True, encoding='utf-8', timeout=50, check=True)
        captures.append(json.loads(checked.stdout))
        baseline = table(captures[0], '工程量表达式')['rows']
        if (any(c.get('status') != 'observed' or c.get('callback_on_app_thread') is not True
                or c.get('business_dispatches') != 0 or c.get('pid') != session['pid']
                or c.get('created_filetime') != session['created_filetime'] for c in captures)
                or table(captures[-1], '工程量表达式')['rows'] != baseline):
            raise Rejected('NATIVE_READBACK_CHANGED', 'Original and current complete budgets must agree')
        if any(t['headers'] == ['编码', '名称', '单位', '单价', '专业'] for t in captures[-1]['tables']):
            raise Rejected('QUERY_CONTEXT_CHANGED', 'Close the original query panel before reconciliation')
        proof = store.put_evidence(project_id, session['session_id'], 'native_query_open_timeout_readback',
                                   dict(capture=captures[-1], records=result['ipc_records']))
        final = _attach_request_context(
            {**result, 'status': 'native_query_open_timeout_no_dispatch', 'evidence_id': proof,
             'readonly_reconciled': True, 'business_dispatches': 0, 'new_business_dispatches': 0},
            request,
        )
        store.cancel(job['job_id'])
        with store._transaction():
            current = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
            if dict(current) != dict(original):
                raise Rejected('COMMAND_CHANGED', 'Command state changed during readback')
            store.db.execute("UPDATE native_cli_commands SET phase='no_dispatch_verified',result=? WHERE command_id=?",
                             (encoded(final), command_id))
        return final


def stopped_before_insert(result):
    return (result.get('error_type')=='FoundationError' and result.get('job_id')
            and result.get('error')=='The workcopy file was replaced. Check the original command status before refreshing the binding.'
            and result.get('status')=='stopped_no_replay' and result.get('save_dispatches')==0
            and result.get('mouse_keyboard_inputs')==0 and 7<=len(result.get('ipc_records', []))<=22)


def verify_guard_records(root, result, session, intent_id, *, replaced_before_call=False):
    """Only a synchronous, explicit refusal before queuing InsertNorm is conclusive."""
    def read(p):
        return json.loads(p.read_text(encoding='utf-8'))
    def reject():
        raise Rejected('EVIDENCE_INCOMPLETE', 'Expected the entire original unqueued insert and no other intent')
    ipc, build = root/'ipc', root/'build'
    records = [Path(p).resolve(strict=True) for p in result['ipc_records']]
    if not 7 <= len(records) <= 23 or read(root/'command-result.json') != result:
        reject()
    operations = []
    captures = []
    files = set()
    for path in records:
        record = read(path)
        native, receipt = record['request'], record['receipt']
        op, nonce = native['operation'], native['nonce']
        if not re.fullmatch('[0-9a-f]{32}',nonce) or path != ipc/(nonce+'.result.json') or path in files:
            reject()
        marker = ipc/(nonce+'.intent.json')
        files.update((path,marker))
        if (record.get('operation') != op or record.get('replay_allowed') is not False
                or read(marker)['request'] != native or read(build/(nonce+'.json')) != receipt
                or native.get('command_id') != result['command_id'] or receipt.get('nonce') != nonce
                or any(d.get(k) != session[k] for d in (native,receipt) for k in ('pid','created_filetime'))
                or receipt.get('callback_on_app_thread') is not True or receipt.get('business_dispatches') != 0
                or receipt.get('status') != ('blocked' if op=='insert' else 'observed')
                or receipt.get('native_insert_queued') is not None):
            reject()
        operations.append(op)
        if op=='inspect':
            captures.append(receipt)
    if replaced_before_call:
        # Autosave may replace the disk file between begin_intent and validate_session.
        # No transport intent for insert may exist. Require every original request/response pair.
        received={p.name for p in build.glob('*.json')} - {'request.json','build-provenance.json','operations-provenance.json'}
        if (not stopped_before_insert(result) or operations[:4]!=['inspect','prepare','open','search']
                or operations[-2:]!=['select','inspect'] or not 1<=len(operations[4:-2])<=16
                or any(op!='inspect' for op in operations[4:-2]) or set(ipc.iterdir())!=files
                or received!={p.name.replace('.result.json','.json') for p in records}
                or any(build.glob('*.native.intent')) or read(build/'request.json')!=native
                or any(read(p)['request'].get('outer_intent_id') or read(p)['receipt'].get('error')!='' for p in records)):
            reject()
        return captures, dict(stopped_before_insert=True,observations=len(records))
    if (operations[:4] != ['inspect','prepare','open','search'] or operations[-1] != 'insert'
            or operations.count('select') != 1 or operations[-3:-1] not in (['select','inspect'],['inspect','select'])
            or not 1 <= operations.index('select')-4 <= 16
            or any(op!='inspect' for op in operations[4:operations.index('select')])
            or set(ipc.iterdir()) != files or set(build.glob('*.native.intent')) != {build/(nonce+'.native.intent')}
            or read(build/(nonce+'.native.intent')) != native or read(build/'request.json') != native
            or native.get('outer_intent_id') != intent_id or receipt.get('error') != 'insert_once_or_selection_guard'
            or native['expires_ms'] >= int(time.time()*1000)):
        reject()
    return captures, receipt


def reconcile_insert_guard(store, worker, request, original, result, inspector):
    from dataclasses import asdict
    from .native_worker_support import execution_lock, table, snap
    config, observer = runtime_config(inspector) if inspector else ({}, None)
    if config.get('runtime_kind') != 'inspector' or observer == worker:
        raise Rejected('INSPECTOR_REQUIRED', 'Separate bound read-only inspector required')
    pid, cid = request['project_id'], request['command_id']
    def project_row():
        return dict(store.db.execute('SELECT * FROM projects WHERE project_id=?',(pid,)).fetchone())
    project = project_row()
    saves = NativeSaveAttempts(store)
    with execution_lock(store.root, project['file_id']):
        job = store.job(result['job_id'])
        jid = job['job_id']
        meta = json.loads(project['metadata'])
        session = meta['session']
        pending = store.load_pending(pid)
        replaced = stopped_before_insert(result)
        if (original['phase'] != 'armed_unknown' or result.get('command_id') != cid
                or result.get('status') != 'stopped_no_replay' or result.get('save_dispatches') != 0
                or result.get('mouse_keyboard_inputs') != 0 or job['job_key'] != cid or job['project_id'] != pid
                or project['owner'] != jid or meta.get('dirty') is not (not replaced) or len(pending)!=1
                or saves.active(pid) or store.action_state(jid,'quantity') != 'planned'):
            raise Rejected('BUSINESS_RECEIPT_MISMATCH','Expected a single owned insert with no quantity or save')
        action, = pending
        iid = action['intent_id']
        ctx, body = json.loads(action['context']), json.loads(action['body'])
        if (action['job_id'] != jid or action['action_id'] != 'insert' or action['state']!='intent_durable'
                or not iid or (None if replaced else iid)!=meta.get('pending_one_command') or action['receipt'] is not None
                or ctx['session']!=session or body['kind']!='ensure_quota'
                or body['payload']['parent_ref']!='division.'+request['parent_id']
                or any(body['payload']['quota_key'][k]!=request['candidate_'+v]
                       for k,v in [('code','code'),('name','name'),('unit','unit'),('trade','specialty')])):
            raise Rejected('BUSINESS_RECEIPT_MISMATCH','The durable intent does not match the original quota')
        captures, refusal = verify_guard_records(worker.parent,result,session,iid,replaced_before_call=replaced)
        ref, = ctx['preflight_evidence_ids']
        pre = store.read_evidence(ref,pid)
        baseline = table(captures[0],'工程量表达式')
        if (pre['kind']!='new_quota_preflight' or pre['session_id']!=session['session_id']
                or pre['data']!=captures[0] or asdict(snap(baseline))!=ctx['expected_snapshot']):
            raise Rejected('EVIDENCE_INCOMPLETE','Original ledger preflight required')
        fresh = subprocess.run([sys.executable,'-X','utf8',str(observer),'--inspect'],
                               capture_output=True,text=True,encoding='utf-8',timeout=90,check=True)
        current = json.loads(fresh.stdout)
        for capture in captures+[current]:
            budget = table(capture,'工程量表达式')
            if (capture.get('status')!='observed' or capture.get('business_dispatches')!=0
                    or capture.get('callback_on_app_thread') is not True
                    or any(capture.get(k)!=session[k] for k in ('pid','created_filetime'))
                    or budget['model_id_session_only']!=baseline['model_id_session_only']
                    or snap(budget)!=snap(baseline)):
                raise Rejected('NATIVE_READBACK_CHANGED','The complete budget must still match preflight')
        if replaced:
            verify_guard_records(worker.parent,result,session,iid,replaced_before_call=True)
        kind='native_insert_autosave_preflight' if replaced else 'native_insert_guard_refused'
        proof = store.put_evidence(pid,session['session_id'],kind,
                 dict(intent_id=iid,preflight=ref,refusal=refusal,readback=current,records=result['ipc_records']))
        final = _attach_request_context(
            dict(result,status=('native_autosave_before_insert_no_dispatch' if replaced else 'native_insert_guard_no_dispatch'),evidence_id=proof,readonly_reconciled=True,
                 business_dispatches=0,new_business_dispatches=0),
            request,
        )
        with store._transaction():
            live = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?',(cid,)).fetchone()
            if (dict(live)!=dict(original) or project_row()!=project or store.load_pending(pid)!=pending
                    or store.action_state(jid,'quantity')!='planned' or saves.active(pid)):
                raise Rejected('COMMAND_CHANGED','State changed during verification')
            receipt = dict(action_id='insert',dispatch_state='none',evidence_ids=[proof],observation=None)
            store.db.execute("UPDATE actions SET state='failed',receipt=? WHERE intent_id=?",(encoded(receipt),iid))
            store.db.execute("UPDATE actions SET state='cancelled' WHERE job_id=? AND state='planned'",(jid,))
            store.db.execute("UPDATE jobs SET state='failed' WHERE job_id=?",(jid,))
            meta.update(dirty=False,pending_one_command=None)
            store.db.execute('UPDATE projects SET metadata=?,owner=NULL WHERE project_id=?',(encoded(meta),pid))
            store.db.execute("UPDATE native_cli_commands SET phase='no_dispatch_verified',result=? WHERE command_id=?",
                             (encoded(final),cid))
            store._event(jid,'insert_autosave_no_dispatch' if replaced else 'insert_guard_refusal_verified',dict(intent_id=iid,evidence_id=proof))
        return final


def reconcile(state, catalog_path, runtime_path, request, *, inspector=None, reviewed_expression=None):
    """Read-only native verification of an unknown outer dispatch, never run the worker business path."""
    config, worker = runtime_config(runtime_path)
    if config['approved_request'] != request:
        raise Rejected('REQUEST_NOT_REVIEWED', 'Exact original request required for reconciliation')
    entry = request_catalog_entry(catalog_path, request)
    if entry['identity_digest'] != config['catalog_identity_digest']:
        raise Rejected('CATALOG_IDENTITY_CHANGED', 'Original catalog identity changed')
    store = Ledger(state)
    try:
        initialize_commands(store)
        original = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (request['command_id'],)).fetchone()
        if (not original or original['project_id'] != request['project_id']
                or original['request_digest'] != digest(request)):
            raise Rejected('COMMAND_NOT_FOUND', 'Exact original durable command required')
        if original['phase'] in ('readback_verified', 'no_dispatch_verified'):
            if not original['result']:
                raise Rejected('COMMAND_NOT_FOUND', 'Terminal command receipt is missing')
            receipt = {**json.loads(original['result']), 'idempotent_reentry': True, 'new_business_dispatches': 0}
            if original['phase'] == 'readback_verified' and 'section_guard' in request:
                from .native_section_run import reconcile_section_child
                parent_update = reconcile_section_child(store, request, 'readback_verified')
                if parent_update is not None:
                    receipt['section_parent'] = parent_update
            return receipt
        result = json.loads(original['result'] or '{}')
        if (config.get('selected_anchor_contract')==1 and request.get('selected_anchor') is True
                and request.get('save') is False and stopped_before_insert(result)):
            return reconcile_insert_guard(store,worker,request,original,result,inspector)
        if (config.get('selected_anchor_contract')==1 and request.get('selected_anchor') is True
                and request.get('save') is False and result.get('error_type')=='ValueError'
                and result.get('error')=='Native request blocked: insert_once_or_selection_guard'):
            return reconcile_insert_guard(store, worker, request, original, result, inspector)
        if reviewed_expression is not None:
            if result.get('save_dispatches') != 0 or result.get('command_id') != request['command_id']:
                raise Rejected('EVIDENCE_INCOMPLETE', 'Original unsaved command receipt is required')
            return reconcile_rounded_quantity(store, worker, config, request, result,
                                              reviewed_expression=reviewed_expression)
        if (config.get('selected_anchor_contract') == 1 and result.get('command_id') == request['command_id']
                and result.get('save_dispatches') == 0
                and (result.get('error_type') == 'TimeoutError' or inspect_replacement_stop(result) or inspect_dependency_stop(result))
                and len(result.get('ipc_records', [])) == 1 and not result.get('job_id')):
            return reconcile_inspection_timeout(store, worker, request, original, result, inspector)
        if (request.get('selected_anchor') is True and config.get('selected_anchor_contract') == 1
                and result.get('command_id') == request['command_id'] and result.get('save_dispatches') == 0
                and (result.get('error') == 'Native request blocked: section_anchor_not_selected'
                     or request.get('navigate_anchor') is True
                     and result.get('error') == 'Native request blocked: anchor_navigation_step_mismatch')):
            from .native_worker_support import execution_lock
            project = store.db.execute('SELECT file_id FROM projects WHERE project_id=?', (request['project_id'],)).fetchone()
            with execution_lock(store.root, project['file_id']):
                return reconcile_pre_dispatch_stop(store, worker, request, original, result)
        if (config.get('selected_anchor_contract') == 1 and request.get('save') is False
                and result.get('command_id') == request['command_id'] and result.get('save_dispatches') == 0
                and result.get('error_type') == 'AssertionError'
                and config.get('expected_live_identity', {}).get('unit') == '10m'):
            # Verify the original formula, one original quantity dispatch and full unchanged context.
            # This only closes the old receipt; it never repeats insertion or quantity entry.
            return reconcile_rounded_quantity(store, worker, config, request, result, scale_assertion=True)
        if (config.get('selected_anchor_contract') == 1 and result.get('command_id') == request['command_id']
                and result.get('save_dispatches') == 0 and result.get('error') in (
                    'Native request blocked: candidate_model_not_unique', 'Native request blocked: candidate_row_bound_rejected',
                    'Native request blocked: candidate_unit_changed')):
            from .native_worker_support import execution_lock
            project = store.db.execute('SELECT file_id FROM projects WHERE project_id=?', (request['project_id'],)).fetchone()
            with execution_lock(store.root, project['file_id']):
                return reconcile_pre_dispatch_stop(store, worker, request, original, result, candidate_stop=True)
        if (config.get('selected_anchor_contract') == 1 and result.get('command_id') == request['command_id']
                and result.get('save_dispatches') == 0
                and result.get('error') == 'Native request blocked: normal_up_context_guard'):
            return reconcile_rounded_quantity(store, worker, config, request, result)
        if config.get('selected_anchor_contract') == 1 and inspector is not None:
            stopped_path = worker.parent/'command-result.json'
            if stopped_path.is_file():
                stopped = json.loads(stopped_path.read_text(encoding='utf-8'))
                if (stopped.get('error_type') == 'TimeoutError' and stopped.get('job_id')
                        and len(stopped.get('ipc_records', [])) == 3):
                    return reconcile_query_open_timeout(store, worker, request, original, inspector)
        if (result.get('status') != 'native_insert_quantity_saved_readback_verified'
                or result.get('command_id') != config.get('native_command_id', request['command_id'])):
            raise Rejected('EVIDENCE_INCOMPLETE', 'No complete saved native worker receipt; keep unknown')
        job = store.job(result['job_id'])
        plan = json.loads(job['plan'])
        insert = next(a for a in plan['actions'] if a['kind'] == 'ensure_quota')
        quantity = next(a for a in plan['actions'] if a['kind'] == 'set_quantity')
        expected = config['expected_live_identity']
        key = insert['payload']['quota_key']
        if (job['project_id'] != request['project_id'] or job['job_key'] != result['command_id']
                or key['code'] != expected['code'] or key['name'] != expected['name']
                or key['unit'] != expected['unit'] or key['trade'] != expected['specialty']
                or insert['payload']['parent_ref'] != 'division.' + request['parent_id']
                or quantity['payload']['quantity']['value'] != request['quantity']
                or store.load_pending(request['project_id'])
                or any(store.action_state(job['job_id'], a['action_id']) != 'readback_verified' for a in plan['actions'])):
            raise Rejected('BUSINESS_RECEIPT_MISMATCH', 'Native job differs from the original approved business command')
        evidence = store.read_evidence(result['evidence_id'], request['project_id'])
        data = evidence['data']
        if (evidence['kind'] != 'native_cli_open_save_readback' or data.get('sha256') != result['save_sha256']
                or data.get('native_save_dispatched') is not True
                or data.get('before_after_models_equal') is not True
                or data.get('crc_verified') is not True
                or data.get('stable_file_verified') is not True):
            raise Rejected('SAVE_EVIDENCE_MISMATCH', 'Original native Save proof required')
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (request['project_id'],)).fetchone()
        meta = json.loads(project['metadata'])
        from gccp_foundation.execution.profiles import file_sha256
        if file_sha256(Path(meta['workcopy_path'])) != data['sha256'] or project['file_id'] != data['saved_file_id']:
            raise Rejected('SAVED_FILE_CHANGED', 'Current saved checkpoint differs; keep unknown')
        inspected = subprocess.run([sys.executable, '-X', 'utf8', str(worker), '--inspect'], capture_output=True,
            text=True, encoding='utf-8', timeout=120, check=True)
        capture = json.loads(inspected.stdout)
        if (capture.get('status') != 'observed' or not capture.get('callback_on_app_thread')
                or capture.get('pid') != meta['session']['pid']
                or capture.get('created_filetime') != meta['session']['created_filetime']):
            raise Rejected('SESSION_CHANGED', 'Fresh original-process native observation required')
        for old in data['capture']['tables']:
            matches = [t for t in capture['tables'] if t['headers'] == old['headers']]
            if len(matches) != 1 or not matches[0]['complete'] or matches[0]['rows'] != old['rows']:
                raise Rejected('NATIVE_READBACK_CHANGED', 'Current native model differs from the saved receipt')
        final = _attach_request_context(
            {**result, 'native_command_id':result['command_id'], 'command_id':request['command_id'],
             'readonly_reconciled':True, 'new_business_dispatches':0, 'catalog_entry_id':entry['id'],
             'catalog_identity_digest':entry['identity_digest'], 'reopen_verified':False},
            request,
        )
        with store._transaction():
            current = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (request['command_id'],)).fetchone()
            if dict(current) != dict(original):
                raise Rejected('COMMAND_CHANGED', 'Command state changed during readback')
            store.db.execute("UPDATE native_cli_commands SET phase='readback_verified',result=? WHERE command_id=?",
                             (encoded(final), request['command_id']))
            store._event(job['job_id'], 'native_cli_unknown_readonly_reconciled',
                dict(command_id=request['command_id'], original_native_command_id=result['command_id'],
                     save_evidence_id=result['evidence_id'], new_dispatches=0))
        if 'section_guard' in request:
            from .native_section_run import reconcile_section_child
            parent_update = reconcile_section_child(store, request, 'readback_verified')
            if parent_update is not None:
                final = {**final, 'section_parent': parent_update}
        return final
    finally:
        store.close()


def price_package_paths(args, *, copy_to=None):
    from os import environ
    from .information_prices import monthly_packages

    if args.period:
        if args.package or args.association:
            raise Rejected('PRICE_PACKAGE_INPUT', 'Use a period or explicit package paths')
        root = args.cache_root or Path(environ['APPDATA']) / 'GrandSoft/CMJGB/jgb-main'
        return monthly_packages(root, args.period, copy_to=copy_to)
    if not args.package or args.cache_root or copy_to:
        raise Rejected('PRICE_PACKAGE_INPUT', 'Provide a package or a period; copy and cache-root require a period')
    return args.package, args.association


def build_parser(prog=None):
    parser = JsonArgumentParser(prog=prog, description='GCCP7 Native CLI for BJ2025 estimates and gated BJ2021 budgets')
    parser.add_argument('--version', action='version', version=f'gccp7-native-cli {__version__}')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('doctor', help='Check the local version and toolchain without loading GCCP')
    compat = sub.add_parser('compatibility', help='Report installed build compatibility without opening GCCP')
    compat.add_argument('--gccp-root', type=Path, help='Existing installation root containing Bin and Construction')
    binding = sub.add_parser('bind', help='Bind one explicitly selected already-open test workcopy')
    for flag in ('state', 'runtime-root', 'workcopy'):
        binding.add_argument('--' + flag, required=True, type=Path)
    binding.add_argument('--expected-sha256', required=True)
    binding.add_argument('--check-only', action='store_true', help='Check archive, host, window and read-only ledger identity; no binding or writes')
    binding.add_argument('--budget-unit', help='GBQ7 only: exact current BJ2021 budget unit name')
    binding.add_argument('--refresh-from-inspector', type=Path,
                         help='Refresh the same open project after a disk replacement with unchanged verified budget')
    binding.add_argument('--reviewed-budget-sha256',
                         help='Explicit digest of the reviewed live budget headers and rows')
    binding.add_argument('--accept-price-updates', action='store_true',
                         help='With --refresh-from-inspector, accept operator-confirmed price-only changes')
    cat = sub.add_parser('catalog')
    cats = cat.add_subparsers(dest='operation', required=True)
    for operation in ('inspect', 'search', 'apply-review'):
        p = cats.add_parser(operation)
        p.add_argument('--db', required=operation == 'apply-review', type=Path,
                       help='Explicit SQLite input for historical workflows')
        if operation == 'search':
            p.add_argument('--code'); p.add_argument('--text'); p.add_argument('--source-id', type=int)
            p.add_argument('--spec'); p.add_argument('--specialty'); p.add_argument('--limit', type=int, default=20)
            p.add_argument('--vendor-id', type=int)
        if operation == 'apply-review':
            p.add_argument('--review', required=True, type=Path)
    vendor = cats.add_parser('vendor-index', help='Read or export the Beijing 2025 subitem index')
    vendor.add_argument('--library-root', type=Path, help='Read from this installation instead of the bundled export')
    vendor.add_argument('--vendor-id', type=int)
    vendor.add_argument('--code')
    vendor.add_argument('--text')
    vendor.add_argument('--specialty')
    vendor.add_argument('--output', type=Path, help='Create a new UTF-8 JSON export')
    vendor.add_argument('--limit', type=int, default=20, help='Maximum query rows when no file is exported')
    handoff = sub.add_parser('handoff-preflight', help='Review a handoff data file offline; plan candidate batches and identify unsupported writes')
    handoff.add_argument('--handoff', type=Path, required=True)
    handoff.add_argument('--source', type=Path, help='Optional original workfile for SHA256 verification')
    handoff.add_argument('--compare-archive',type=Path,help='Offline multi-unit comparison only. Requires source, baseline and both hashes')
    handoff.add_argument('--compare-archive-sha256')
    handoff.add_argument('--baseline-archive',type=Path)
    handoff.add_argument('--baseline-archive-sha256')
    handoff.add_argument('--fee-target',type=Path, help='Offline: single-unit receiver GPB7; requires paired LiteCost, source and target hash')
    handoff.add_argument('--fee-target-sha256')
    handoff.add_argument('--fee-after',type=Path,help='Optional independently saved GPB7 for structural comparison')
    handoff.add_argument('--fee-after-sha256')
    handoff.add_argument('--project-scope', action='store_true', help='Include investment status (requires --source .lcwork)')
    handoff.add_argument('--emit-draft-batches', action='store_true', help='Include reviewed natural-unit draft items in batches of at most five; no write approval')
    fees = sub.add_parser('fee-review', help='Compare explicit reviewed fee identity/formula/rate to native read-only observations; no writes')
    fees.add_argument('--snapshot', type=Path,required=True)
    fees.add_argument('--expected', type=Path,required=True)
    fee_edit = sub.add_parser('fee-rate-edit', help='Edit one reviewed original fee rate in the exact unit')
    for name in ('state','runtime-root'):
        fee_edit.add_argument('--'+name, type=Path, required=True)
    for name in ('project-id','command-id','code','name','formula','expected','value'):
        fee_edit.add_argument('--'+name, required=True)
    fee_edit.add_argument('--unit-path', action='append', required=True)
    fee_edit.add_argument('--trial-project-cell',choices=['enable','percent','fixed','reserve','equipment','equipment-row',
                            'ledger-name','ledger-unit','ledger-quantity','ledger-price'])
    fee_edit.add_argument('--trial-project-view',type=Path)
    fee_edit.add_argument('--trial-expense-review',type=Path,help='Original root review for test-copy project selection only')
    fee_edit.add_argument('--trial-expense-plan',type=Path,help='Explicit LiteCost off decisions, test-copy only')
    fee_edit.add_argument('--trial-sha256', help='Reviewed GPB7 test copy SHA256')
    fee_edit.add_argument('--check-only',action='store_true')
    measure_edit = sub.add_parser('measure-rate-edit',help='Experimentally edit a reviewed original measure fee rate in a test GPB7')
    for name in ('state','runtime-root','basis-snapshot'):
        measure_edit.add_argument('--'+name,type=Path,required=True)
    for name in ('project-id','command-id','path','name','formula','expected','value','trial-sha256'):
        measure_edit.add_argument('--'+name,required=True)
    measure_edit.add_argument('--unit-path',action='append',required=True)
    measure_edit.add_argument('--check-only',action='store_true')
    measure_edit.add_argument('--trial-green-profile',choices=('安装工程','市政工程'),
                              help='Additional opt-in for an 18-column green safety leaf at the exact positive minimum')
    measure_edit.add_argument('--trial-measures18-snapshot',type=Path,
                              help='Test copies only: full reviewed 18-column read-open snapshot, existing disposal rate or explicit green trial')
    policy_edit=sub.add_parser('fee-policy-edit',help='Test original fee-policy rate separate from actual measure rates')
    for name in ('state','runtime-root'):
        policy_edit.add_argument('--'+name,type=Path,required=True)
    for name in ('project-id','command-id','field','expected','value','trial-sha256'):
        policy_edit.add_argument('--'+name,required=True)
    policy_edit.add_argument('--unit-path',action='append',required=True)
    policy_edit.add_argument('--policy-identity',action='append',required=True)
    policy_edit.add_argument('--check-only',action='store_true')
    recovery = sub.add_parser('recover-autosave', help='Rebind an atomic GPB7 replacement with unchanged verified budget; never replay or save')
    for flag in ('state','runtime-root','inspector'):
        recovery.add_argument('--'+flag,required=True,type=Path)
    recovery.add_argument('--project-id',required=True)
    candidates = sub.add_parser('quota-candidates', help='Read exact candidate identities in the active GCCP library')
    candidates.add_argument('--state', type=Path, required=True)
    candidates.add_argument('--runtime-root', type=Path, required=True)
    candidates.add_argument('--project-id', required=True)
    identity = candidates.add_mutually_exclusive_group(required=True)
    identity.add_argument('--code')
    identity.add_argument('--vendor-id', type=int, help='Use an ID from the bundled Beijing 2025 export')
    identity.add_argument('--vendor-ids', type=int, nargs='+', help='Verify 1-20 IDs (up to 12 searches) in one query window')
    identity.add_argument('--entry-id', type=int, help='Use a reviewed SQLite entry as the lookup starting point')
    identity.add_argument('--query-status', action='store_true', help='Inspect the current native query window without writing')
    identity.add_argument('--close-query', action='store_true', help='Close one verified native query window and verify the budget')
    candidates.add_argument('--db', type=Path)
    candidates.add_argument('--allow-partial', action='store_true', help='For --vendor-ids only: keep verified groups, explicitly defer incomplete groups; no relaxed evidence')
    variables = sub.add_parser('quantity-variables', help='Read variables in the selected unit quantity detail view')
    variables.add_argument('--workcopy', required=True, type=Path)
    variables.add_argument('--expected-sha256', required=True)
    variables.add_argument('--runtime-root', required=True, type=Path)
    variables.add_argument('--unit-path', required=True, action='append')
    variables.add_argument('--row-path')
    variables.add_argument('--expression')
    variables.add_argument('--reviewed-result')
    variables.add_argument('--require-new-name', help='Check that a proposed variable name is unused; never writes')
    variables.add_argument('--new-value', help='Plain positive decimal for the read-only creation preflight')
    variables.add_argument('--reference-name', help='List candidate budget formulas that mention a variable')
    template = sub.add_parser('template-plan', help='Compile unit targets and compare template strategies offline')
    template.add_argument('--estimate', type=Path, required=True, help='Full estimate review before this stage')
    source = template.add_mutually_exclusive_group(required=True)
    source.add_argument('--draft', action='store_true', help='Collect unambiguous ordinary quota identities')
    source.add_argument('--request', type=Path, help='Reviewed target units and quantities')
    export = template.add_mutually_exclusive_group()
    export.add_argument('--emit-plan', action='store_true', help='Export only the next reviewed quantity batch')
    export.add_argument('--emit-section-items', action='store_true', help='Export the reviewed first insertion batch for live candidate checks')
    template.add_argument('--snapshot', type=Path, help='Fresh inspection of the next unit')
    template.add_argument('--review-sha256')
    template.add_argument('--expected-sha256')
    template.add_argument('--project-id')
    template.add_argument('--after-estimate', type=Path, help='Full estimate after the first planned phase')
    template.add_argument('--after-command', help='Completed quantity or section batch to verify, never replay')
    template.add_argument('--state', type=Path, help='Read the original ledger for phase verification')
    report = sub.add_parser('estimate-report', help='Verify and summarize a local estimate review without opening GCCP')
    report.add_argument('--snapshot', type=Path, required=True)
    report.add_argument('--compare-with', type=Path, metavar='PRIOR_REVIEW')
    report.add_argument('--template-review', action='store_true',
                        help='Trace priced main materials and compare template prices and fee settings offline')
    report.add_argument('--state', type=Path, help='Original read-only evidence ledger')
    receipt = report.add_mutually_exclusive_group()
    receipt.add_argument('--batch-id', help='Re-audit a completed projected quantity batch')
    receipt.add_argument('--section-id', help='Match verified insertions to the budget and resource summary')
    report.add_argument('--reviewed-plan', type=Path)
    report.add_argument('--plan-snapshot', type=Path, help='Exact native-inspect snapshot used to create the plan')
    report.add_argument('--price-period', metavar='YYYY-MM', help='Optional reviewed reference month for source screening')
    readonly = sub.add_parser('read-open', help='Observe a verified open GPB6/GPB7 or BJ2021 GBQ7; never enables writes')
    readonly.add_argument('--workcopy', required=True, type=Path)
    readonly.add_argument('--expected-sha256', required=True)
    readonly.add_argument('--runtime-root', required=True, type=Path)
    navigation = readonly.add_mutually_exclusive_group()
    navigation.add_argument('--fee-transfer-review',action='store_true',
                            help='Read one or two sibling BJ2025 units, measures, other expenses and root summary; restore budget')
    navigation.add_argument('--estimate-review', action='store_true',
                            help='Reconcile sibling budgets, fees, all-resource summaries and project amount')
    navigation.add_argument('--recheck-estimate', type=Path, metavar='JSON',
                            help='Revisit every estimate view against a previous full review')
    navigation.add_argument('--session', action='store_true',
                            help='Read bounded UTF-8 JSON lines for live views, estimates and snapshot queries')
    navigation.add_argument('--unit-path', action='append', help='Exact hierarchy name; repeat for each level')
    navigation.add_argument('--unit-budget', action='append', metavar='EXACT_NAME',
                            help='Select the exact unit path, then verify its budget; repeat for each level')
    navigation.add_argument('--unit-budgets', type=Path, metavar='JSON',
                            help='Read 1-12 distinct full unit paths in order from a JSON array of arrays')
    navigation.add_argument('--compare-units', type=Path, metavar='JSON',
                            help='Revisit units in a previous full read-open result and compare budget rows')
    navigation.add_argument('--tab', help='Unique visible enabled tab text; unavailable views are rejected')
    navigation.add_argument('--ribbon', help='Unique ribbon page title in the fingerprint-verified Qtitan host')
    native = sub.add_parser('native-inspect'); native.add_argument('--runtime', required=True, type=Path)
    select_quota = sub.add_parser('quota-select', help='Navigate to one exact quota and verify unchanged budget')
    select_quota.add_argument('--state', required=True, type=Path)
    select_quota.add_argument('--runtime-root', required=True, type=Path)
    select_quota.add_argument('--project-id', required=True)
    select_quota.add_argument('--path', required=True)
    select_quota.add_argument('--column', type=int, default=0, help='Zero-based budget column for selection')
    resources = sub.add_parser('quota-resources', help='Read quota resources and restore budget selection')
    for flag in ('state', 'runtime-root', 'snapshot'):
        resources.add_argument('--' + flag, required=True, type=Path)
    scope = resources.add_mutually_exclusive_group(required=True)
    scope.add_argument('--paths', type=Path, help='JSON array of 1-20 exact reviewed quota paths')
    scope.add_argument('--all-ordinary', action='store_true', help='Scan all 定/换 in the current budget, excluding 补')
    scope.add_argument('--reuse-request', type=Path, help='Scan all sibling candidates for reviewed reuse groups')
    resources.add_argument('--project-id', required=True)
    resources.add_argument('--expected-sha256', required=True)
    resources.add_argument('--double-read', action='store_true', help='Verify each selection again after the event loop')
    resources.add_argument('--group-size', type=int, default=1, help='Read 1-5 quotas per navigation callback')
    price_confirm = sub.add_parser('supplement-price-confirm', help='Continue the original owned supplement price allocation dialog')
    price_confirm.add_argument('--state', required=True, type=Path)
    price_confirm.add_argument('--runtime-root', required=True, type=Path)
    price_confirm.add_argument('--command-id', required=True)
    binding.add_argument('--price-summary', action='store_true', help='Bind from the native resource summary')
    shafts = sub.add_parser('shaft-quantity-plan', help='Compute reviewed shaft analogue quantities without project changes')
    shafts.add_argument('--request', type=Path, required=True)
    price_download = sub.add_parser('price-association-download', help='Download a public association price PDF; never modifies an estimate')
    price_download.add_argument('--url', required=True)
    price_download.add_argument('--output', type=Path, required=True)
    native_download = sub.add_parser('price-native-download', help='Download and verify a vendor package through the Windows Guangcai panel')
    native_download.add_argument('--source', required=True, choices=('association', 'construction', 'highway'))
    native_download.add_argument('--period', required=True, help='Price issue YYYY-MM')
    native_download.add_argument('--window-handle', type=int, help='Exact GCCP7 MainWindowHandle (required if absent locally)')
    native_download.add_argument('--text', help='Return up to five already verified matching quotes')
    prices = sub.add_parser('price-catalog', help='Read the local Beijing construction information-price package')
    prices.add_argument('--package', type=Path)
    prices.add_argument('--source', choices=('association', 'construction', 'highway'),
                        help='Read one native source independently, with --period')
    prices.add_argument('--period', help='Read both original local packages for YYYY-MM')
    prices.add_argument('--cache-root', type=Path)
    prices.add_argument('--copy-packages', type=Path, help='Snapshot both original package folders to a new folder')
    prices.add_argument('--text', help='Filter by material name or specification')
    prices.add_argument('--association', type=Path)
    prices.add_argument('--market', type=Path)
    prices.add_argument('--assistant-library', type=Path, help='Create a merged copy readable by the existing assistant')
    price_plan = sub.add_parser('price-plan', help='Match zero-price resource rows to reviewed information prices')
    plan_input = price_plan.add_mutually_exclusive_group(required=True)
    plan_input.add_argument('--capture', type=Path, help='Current single-unit price-view')
    plan_input.add_argument('--estimate', type=Path, help='Complete estimate review for all units, offline')
    price_plan.add_argument('--package', type=Path)
    price_plan.add_argument('--period', help='Read both original local packages for YYYY-MM')
    price_plan.add_argument('--cache-root', type=Path)
    price_plan.add_argument('--association', type=Path, help='Reviewed rows from an official association issue')
    price_plan.add_argument('--market', type=Path, help='Read the existing pricing assistant database')
    price_plan.add_argument('--aliases', type=Path, help='Reviewed same-unit alternatives and preferred brands')
    price_plan.add_argument('--tax-basis', required=True, choices=('ex_tax', 'incl_tax'))
    price_view = sub.add_parser('price-view', help='Switch between the budget and native resource summary')
    price_view.add_argument('--view', choices=('预算书', '人材机汇总', 'controls'), default='人材机汇总')
    price_apply = sub.add_parser('price-apply', help='Apply reviewed prices to exact unlocked zero-price resource rows')
    price_apply.add_argument('--basis-sha256', help='Pin bound single-unit GPB7 for LiteCost percentage checks')
    price_apply.add_argument('--command-id', required=True)
    price_apply.add_argument('--request', required=True, type=Path)
    price_apply.add_argument('--trial-history', type=Path,
                             help='For a provisional zero-price trial only, verify a LiteCost history.json entry')
    price_apply.add_argument('--native-direct', action='store_true',
                             help='Set one reviewed market price through the native model')
    price_apply.add_argument('--assistant-root', type=Path, help='Existing Guangcai quotation adapter checkout')
    price_action = price_apply.add_mutually_exclusive_group()
    price_action.add_argument('--check-only', action='store_true')
    price_action.add_argument('--select-only', action='store_true', help='Select one reviewed resource for the pricing assistant')
    for price_parser in (price_view, price_apply):
        price_parser.add_argument('--state', required=True, type=Path)
        price_parser.add_argument('--runtime-root', required=True, type=Path)
        price_parser.add_argument('--project-id', required=True)
    price_reconcile = sub.add_parser('price-reconcile', help='Read back one original price write without replay')
    price_reconcile.add_argument('--basis-sha256', help='Pin bound single-unit GPB7 for LiteCost percentage checks')
    price_reconcile.add_argument('--state', required=True, type=Path)
    price_reconcile.add_argument('--command-id', required=True)
    price_recovery = price_reconcile.add_mutually_exclusive_group()
    price_recovery.add_argument('--refresh-view', action='store_true')
    price_recovery.add_argument('--confirm-staged', action='store_true')
    reuse = sub.add_parser('quota-reuse-plan', help='Compare reviewed material variants with a captured budget, without writing')
    reuse_input = reuse.add_mutually_exclusive_group(required=True)
    reuse_input.add_argument('--capture', type=Path, help='JSON output of native-inspect')
    reuse_input.add_argument('--estimate', type=Path, help='Screen existing materials against a full estimate offline')
    reuse.add_argument('--unit-path', action='append', help='Exact estimate unit path, repeat for every level')
    reuse_source = reuse.add_mutually_exclusive_group(required=True)
    reuse_source.add_argument('--request', type=Path, help='JSON quota and material variants to review')
    reuse_source.add_argument('--draft', action='store_true', help='Draft variants with one unique main material per row')
    reuse.add_argument('--resources', type=Path, action='append',
                       help='Successful quota-resources envelope. Repeat only for read-only estimate screening')
    reuse.add_argument('--project-id', help='Reviewed project for grouped reuse')
    reuse.add_argument('--expected-sha256', help='Reviewed disk SHA256 for grouped reuse')
    reuse.add_argument('--emit-plan', action='store_true', help='Export only a fully resolved quantity plan')
    clone = sub.add_parser('quota-clone', help='Copy the selected quota below itself, rename one main material and fill quantity')
    for flag in ('state', 'runtime-root', 'inspector'):
        clone.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'command-id', 'code', 'quota-name', 'unit', 'material-code'):
        clone.add_argument('--' + flag, required=True)
    clone.add_argument('--material-name')
    clone.add_argument('--quantity')
    clone.add_argument('--variants', type=Path, help='JSON array of material_name and quantity pairs, copied from one source')
    clone.add_argument('--parent-section', action='append', required=True)
    clone_reconcile = sub.add_parser('quota-clone-reconcile', help='Verify completed copies after a documented no-effect paste')
    clone_reconcile.add_argument('--state', required=True, type=Path)
    clone_reconcile.add_argument('--command-id', required=True)
    quota = sub.add_parser('quota-add'); quota.add_argument('--db', type=Path)
    quota.add_argument('--runtime', required=True, type=Path); quota.add_argument('--request', required=True, type=Path)
    quota.add_argument('--state', required=True, type=Path)
    recovery = sub.add_parser('command-reconcile')
    for flag in ('db', 'runtime', 'request', 'state'):
        recovery.add_argument('--' + flag, required=flag != 'db', type=Path)
    recovery.add_argument('--inspector', type=Path, help='Bound read-only inspector for an initial inspection timeout')
    recovery.add_argument('--review-expression', help='Reconcile an already corrected scaled area expression against the original dispatch')
    for operation, help_text in (
        ('runtime-prepare', 'Check scope and prepare a runtime without dispatching a quota write'),
        ('quota-run', 'Insert reviewed quotas, fill quantities, and read back amounts and resources'),
    ):
        p = sub.add_parser(operation, help=help_text)
        if operation == 'quota-run':
            p.add_argument('--audit', action='store_true', help='Audit no-save insertion, amounts and resources from the ledger')
        for flag in ('db', 'state', 'inspector', 'runtime-root'):
            p.add_argument('--' + flag, required=flag != 'db', type=Path)
        for flag in ('project-id', 'command-id'):
            p.add_argument('--' + flag, required=True)
        scope = p.add_mutually_exclusive_group(required=True)
        scope.add_argument('--quantity')
        scope.add_argument('--section-items', type=Path, help='1-5 reviewed no-save insertions in one budget')
        p.add_argument('--expected-sha256', help='Reviewed disk SHA256 for --section-items')
        if operation == 'quota-run':
            p.add_argument('--review-sha256', help='Exact runtime-prepare plan digest for --section-items')
        parent = p.add_mutually_exclusive_group(required=True)
        parent.add_argument('--parent-id', help='Business ID of an existing top-level section')
        parent.add_argument('--item-sections',action='store_true',help='Require an exact section path in each item')
        parent.add_argument('--parent-section', action='append',
                            help='Exact section name, repeat from the top level to the target section')
        p.add_argument('--selected-anchor', action='store_true',
                       help='Require the already-selected final quota in a section path')
        p.add_argument('--navigate-anchor', action='store_true',
                       help='With --selected-anchor, allow bounded verified native grid steps within the target top-level section')
        p.add_argument('--entry-id', type=int)
        p.add_argument('--vendor-id', type=int, help='Exact subitem ID from catalog search')
        p.add_argument('--library-root', type=Path, help='Use this installed library instead of the bundled export')
        p.add_argument('--expect-unit', help='With --vendor-id, require this exact live unit before insertion')
        p.add_argument('--candidate-evidence', help='Reuse the verified unit from a same-session --vendor-ids batch')
        p.add_argument('--item-label', help='Distinct work scope written to the remark; the same scope cannot be inserted twice')
        p.add_argument('--candidate-code', help='Exact GCCP code for catalog-free execution')
        p.add_argument('--candidate-unit', help='Exact GCCP unit for catalog-free execution')
        p.add_argument('--candidate-name', help='Exact name from the GCCP candidate table')
        p.add_argument('--candidate-specialty', help='Exact specialty from the same candidate row')
        p.add_argument('--save-timeout', type=int, default=DEFAULT_SAVE_TIMEOUT,
                       help='Seconds to wait for a stable saved file, from 30 to 1800 (default: 300)')
        p.add_argument('--no-save', action='store_true',
                       help='Apply and read back without dispatching Save; implied by --parent-section')
    supplement = sub.add_parser('quota-supplement', help='Open and submit one verified supplemental item at zero price')
    for flag in ('state', 'runtime-root', 'inspector'):
        supplement.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'code', 'name', 'quantity', 'command-id'):
        supplement.add_argument('--' + flag, required=True)
    supplement.add_argument('--unit', required=True, choices=('m', 'm2', 'm3', '段', '项', '套', '组', '个', '处', '道'))
    supplement.add_argument('--parent-section', required=True, action='append')
    supplement.add_argument('--navigate-anchor', action='store_true')
    supplement.add_argument('--fee-components', type=Path,
                            help='Only with --check-only: review labor/material/machine form values and cancel; component persistence remains disabled')
    supplement.add_argument('--trial-components-sha256', help='TEST ONLY: reviewed test GPB7 for component persistence verification')
    supplement.add_argument('--check-only', action='store_true',
                            help='Open the original form, check fields and cancel without changing the budget')
    supplement_reconcile = sub.add_parser('quota-supplement-reconcile', help='Read back one original zero-price insertion without replay')
    for flag in ('state', 'inspector'):
        supplement_reconcile.add_argument('--' + flag, required=True, type=Path)
    supplement_reconcile.add_argument('--command-id', required=True)
    supplement_reconcile.add_argument('--accept-zero-price', action='store_true', required=True)
    price_verify=sub.add_parser('supplement-price-verify',help='Verify the original component allocation without repeating any setter')
    price_verify.add_argument('--state',type=Path,required=True)
    price_verify.add_argument('--command-id',required=True)
    price_verify.add_argument('--inspector',type=Path,required=True)
    appender = sub.add_parser('material-append', help='GPB7 trial only: insert a second distinct main via Supplement Resources')
    for opt in ('state','runtime-root','snapshot','request'):
        appender.add_argument('--'+opt,type=Path,required=True)
    for opt in ('project-id','command-id','trial-sha256'):
        appender.add_argument('--'+opt,required=True)
    appender.add_argument('--check-only',action='store_true')
    appender.add_argument('--trial-blank-main',action='store_true',
                          help='Require pristine native default material dialog and explicit main selection on a trial copy')
    material = sub.add_parser('material-edit', help='Edit one existing main material by verified row identity')
    for flag in ('state', 'runtime-root'):
        material.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'command-id', 'path', 'quota-code', 'quota-quantity',
                 'quota-note', 'material-code', 'expected', 'value'):
        material.add_argument('--' + flag, required=True)
    material.add_argument('--field', required=True, choices=('name', 'content', 'quota-name', 'quota-note', 'concrete-grade', 'quota-price'))
    material.add_argument('--quota-name', help='Also match the full parent quota name')
    material.add_argument('--quota-unit', help='Also match the parent quota unit')
    material.add_argument('--resource-name', action='store_true', help='Edit the name of one exact quota resource')
    material.add_argument('--resource-spec', action='store_true', help='Edit the specification of one exact resource under the selected quota')
    material.add_argument('--resource-content', action='store_true',
                          help='Edit the selected quota resource table, using its resource row path')
    material.add_argument('--select-quota', help='Select this verified parent quota path before a resource edit')
    material.add_argument('--expect-unpriced', action='store_true',
                          help='Require an unpriced material before a name edit; block unexpected price readback')
    material.add_argument('--trial-content-sha256', help='TEST ONLY: reviewed SHA256 of a GPB7 named 测试版; allow exact resource content up to eight decimals, reject any rounded readback')
    material.add_argument('--trial-expected-effective', help='GPB7 TEST ONLY: send high precision unchanged, verify a declared four-place hypothesis using quantity and amount')
    material.add_argument('--native-content-round4', action='store_true',
                          help='Explicitly review and apply a four-place resource content plan; report original value, quantity and amount delta. Use --check-only first.')
    material.add_argument('--price-components', type=Path, help='Allocate exact labor/material/machine costs for an identified zero-price supplement via original price distribution')
    material.add_argument('--trial-price-components-sha256', help='Reviewed GPB7 test copy SHA256 for exact price allocation')
    material.add_argument('--check-only', action='store_true')
    resource_reconcile = sub.add_parser('resource-edit-reconcile', help='Verify an original resource edit without replay')
    resource_reconcile.add_argument('--state', required=True, type=Path)
    resource_reconcile.add_argument('--command-id', required=True)
    resource_reconcile.add_argument('--inspector', type=Path)
    quantity = sub.add_parser('quota-quantity', help='Update one existing quota quantity and read it back')
    for flag in ('state', 'runtime-root'):
        quantity.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'command-id', 'path', 'quota-code', 'quota-name',
                 'quota-unit', 'quota-note', 'expected', 'value'):
        quantity.add_argument('--' + flag, required=True)
    quantity.add_argument('--check-only', action='store_true')
    batch = sub.add_parser('quota-quantity-batch', help='Review and update ordered numeric quantities in one budget')
    for flag in ('state', 'runtime-root', 'snapshot'):
        batch.add_argument('--' + flag, required=True, type=Path)
    batch_input = batch.add_mutually_exclusive_group(required=True)
    batch_input.add_argument('--request', type=Path)
    batch_input.add_argument('--reviewed-plan', type=Path, help='Recompute a complete quota-quantity-plan before dispatch')
    project_quantities = sub.add_parser('quota-quantity-plan', help='Resolve exact targets and project budget cells offline')
    revision = sub.add_parser('quota-revision', help='Compare quantity CSVs and reconcile reviewed mappings offline')
    for flag in ('baseline', 'revision', 'mapping', 'snapshot'):
        revision.add_argument('--' + flag, type=Path, required=flag in ('baseline', 'revision'))
    revision.add_argument('--project-id')
    revision.add_argument('--draft-from', type=Path, metavar='OLD_MAPPING',
                          help='Suggest exact targets from a related mapping and --snapshot, without carrying approval')
    revision.add_argument('--expected-sha256')
    revision.add_argument('--emit-plan', action='store_true', help='Output a standard reviewed plan for separate execution')
    revision.add_argument('--allow-deferred', action='store_true', help='Plan only explicitly matched rows after deferrals')
    for flag in ('request', 'snapshot'):
        project_quantities.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'expected-sha256'):
        project_quantities.add_argument('--' + flag, required=True)
    batch.add_argument('--project-id', required=True)
    batch.add_argument('--command-id', required=True)
    batch.add_argument('--expected-sha256', required=True, help='Reviewed GPB7 digest for the current binding')
    batch.add_argument('--check-only', action='store_true', help='Verify every reviewed target without writing')
    batch.add_argument('--audit', action='store_true',
                       help='Audit a completed reviewed plan against the independent final readback, without saving')
    audit = sub.add_parser('quota-quantity-audit', help='Verify completed quantity evidence and propose inverse literals offline')
    for flag in ('state', 'snapshot'):
        audit.add_argument('--' + flag, required=True, type=Path)
    audit.add_argument('--project-id', required=True)
    audit.add_argument('--command-id', required=True)
    audit.add_argument('--allow-partial', action='store_true',
                       help='Audit a settled prefix and propose remaining targets without dispatching')
    formula = sub.add_parser('quota-formula', help='Write one reviewed four-operator natural-quantity expression')
    for name in ('state', 'runtime-root'):
        formula.add_argument('--' + name, required=True, type=Path)
    for name in ('project-id', 'command-id', 'path', 'quota-code', 'quota-name', 'quota-unit',
                 'quota-note', 'expected', 'expression', 'reviewed-result'):
        formula.add_argument('--' + name, required=True)
    formula.add_argument('--check-only', action='store_true')
    formula.add_argument('--trial-sha256')
    formula.add_argument('--variable', action='append', default=[], metavar='NAME=VALUE')
    cancel_quantity = sub.add_parser('quota-quantity-cancel', help='Cancel a pending quantity detail warning')
    cancel_quantity.add_argument('--state', required=True, type=Path)
    cancel_quantity.add_argument('--command-id', required=True)
    move_recovery = sub.add_parser('quota-move-reconcile',
                                   help='Read back a restarted project after a verified cut without paste')
    for name in ('state', 'probe-state', 'inspector'):
        move_recovery.add_argument('--' + name, required=True, type=Path)
    for name in ('command-id', 'expected-sha256'):
        move_recovery.add_argument('--' + name, required=True)
    move_quota = sub.add_parser('quota-move', help='Move one verified quota to a different top-level section')
    for name in ('state', 'runtime-root'):
        move_quota.add_argument('--' + name, required=True, type=Path)
    for name in ('project-id', 'command-id', 'path', 'destination', 'code', 'kind', 'name', 'unit', 'expression', 'note'):
        move_quota.add_argument('--' + name, required=True)
    move_quota.add_argument('--check-only', action='store_true')
    insert_section = sub.add_parser('section-insert', help='Insert one verified blank budget section')
    for name in ('state', 'runtime-root'):
        insert_section.add_argument('--' + name, required=True, type=Path)
    for name in ('project-id', 'command-id', 'path', 'expected'):
        insert_section.add_argument('--' + name, required=True)
    insertion_mode = insert_section.add_mutually_exclusive_group()
    insertion_mode.add_argument('--first-section-model', metavar='MODEL_ID',
                                help='Create the first section under /0 in this reviewed empty GPB7 budget model')
    insert_section.add_argument('--first-unit-path', action='append', help='Repeat for each level of the reviewed project tree')
    insertion_mode.add_argument('--quota-anchor', action='store_true', help='Insert a blank quota into an empty section')
    insertion_mode.add_argument('--child', action='store_true', help='Insert beneath the reviewed section')
    insert_section.add_argument('--wrap-existing', action='store_true', help='Authorize wrapping direct quotas when creating the first child')
    insert_section.add_argument('--trial-section-sha256', help='TEST ONLY: reviewed SHA256 of a GPB7 named 测试版 for nested section write verification')
    insert_section.add_argument('--check-only', action='store_true')
    section_reconcile = sub.add_parser('section-insert-reconcile', help='Read back one previously dispatched section insertion')
    section_reconcile.add_argument('--state', type=Path, required=True)
    section_reconcile.add_argument('--command-id', required=True)
    rename_section = sub.add_parser('section-rename', help='Rename one verified budget section')
    for flag in ('state', 'runtime-root'):
        rename_section.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'command-id', 'path', 'expected', 'value'):
        rename_section.add_argument('--' + flag, required=True)
    rename_section.add_argument('--check-only', action='store_true')
    rename_project = sub.add_parser('project-rename', help='Rename the verified root project node')
    for flag in ('state', 'runtime-root'):
        rename_project.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'command-id', 'expected', 'value'):
        rename_project.add_argument('--' + flag, required=True)
    rename_project.add_argument('--check-only', action='store_true')
    rename_unit = sub.add_parser('unit-rename', help='Rename a unit under the verified project')
    for flag in ('state', 'runtime-root'):
        rename_unit.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'command-id', 'project-name', 'expected', 'value'):
        rename_unit.add_argument('--' + flag, required=True)
    rename_unit.add_argument('--check-only', action='store_true')
    rename_unit.add_argument('--unit-path', action='append',
                             help='Exact full project-tree path, repeated from root through expected unit')
    select_unit = sub.add_parser('unit-select', help='Select a unit and verify its budget view')
    for flag in ('state', 'runtime-root'):
        select_unit.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'project-name', 'unit-name', 'expected-section'):
        select_unit.add_argument('--' + flag, required=True)
    select_unit.add_argument('--unit-path', action='append', help='Exact hierarchy names from project root through leaf; repeat each level')
    select_unit.add_argument('--expected-section-path', action='append', help='Exact complete section hierarchy; repeat each level')
    select_unit.add_argument('--reviewed-file-sha256', help='Restore a read-only unit view after a reviewed file replacement')
    save = sub.add_parser('project-save', help='Save the bound open project once and verify the changed file')
    for flag in ('state', 'runtime-root'):
        save.add_argument('--' + flag, required=True, type=Path)
    save.add_argument('--project-id', required=True)
    save.add_argument('--command-id', required=True)
    save.add_argument('--save-timeout', type=int, default=DEFAULT_SAVE_TIMEOUT)
    save.add_argument('--check-only', action='store_true')
    save.add_argument('--price-summary', action='store_true', help='Verify Save from the resource summary')
    binding = save.add_mutually_exclusive_group()
    binding.add_argument('--after-batch', help='Require the exact verified projected budget and unchanged original disk')
    binding.add_argument('--after-section', help='Require the completed insertion plan and unchanged final live budget')
    factor = sub.add_parser('quota-short-drive-factor', help='Apply the reviewed Beijing 2025 11-34 short-drive rule')
    for flag in ('state', 'runtime-root', 'inspector'):
        factor.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'quantity', 'command-id'):
        factor.add_argument('--' + flag, required=True)
    factor.add_argument('--parent-section', required=True, action='append')
    factor.add_argument('--verify-only', action='store_true',
                        help='Verify an accepted original conversion receipt with no new dispatch')
    deletion = sub.add_parser('quota-delete', help='Delete one exact quota in the current budget')
    for flag in ('state', 'runtime-root'):
        deletion.add_argument('--' + flag, required=True, type=Path)
    for flag in ('project-id', 'code', 'name', 'unit', 'command-id'):
        deletion.add_argument('--' + flag, required=True)
    delete_parent = deletion.add_mutually_exclusive_group(required=True)
    delete_parent.add_argument('--parent-id')
    delete_parent.add_argument('--parent-section', action='append',
                               help='Exact parent path, repeat per level. The target row must already be current')
    deletion.add_argument('--expected-quantity', help='Exact displayed quantity required for section-path deletion')
    deletion.add_argument('--expected-note', help='Also require this exact remark in section-path deletion')
    deletion.add_argument('--path', help='Also require the reviewed current row path in section-path deletion')
    deletion.add_argument('--kind', choices=('定', '换', '借', '补', '主'),
                          help='Budget row category for section-path deletion (default: 定)')
    deletion.add_argument('--parent-quota', help='Full parent quota name for temporary main material deletion')
    deletion.add_argument('--navigate-target', action='store_true',
                          help='Select the uniquely matched budget row using native navigation')
    deletion.add_argument('--mode', required=True, choices=('temporary', 'permanent'))
    section_delete = sub.add_parser('section-delete', help='Remove one exact empty budget section')
    for flag in ('state', 'runtime-root'):
        section_delete.add_argument('--' + flag, required=True, type=Path)
    section_delete.add_argument('--project-id', required=True)
    section_delete.add_argument('--command-id', required=True)
    section_delete.add_argument('--parent-section', required=True, action='append',
                                help='Exact section path, including the empty section to remove')
    for operation, help_text in (
        ('quota-delete-confirm', 'Confirm the original pending permanent deletion'),
        ('quota-delete-reconcile', 'Verify the original pending permanent deletion without dispatch'),
    ):
        action = sub.add_parser(operation, help=help_text)
        action.add_argument('--state', required=True, type=Path)
        action.add_argument('--command-id', required=True)
        if operation == 'quota-delete-confirm':
            action.add_argument('--reviewed-file-sha256', help='Operator-reviewed current disk digest for the original open dialog')
    wave_plan = sub.add_parser(
        'section-wave-plan',
        help='Plan a read-only multi-wave cross-unit section campaign offline (max 5 items per wave)',
    )
    wave_plan.add_argument('--state', required=True, type=Path)
    wave_plan.add_argument('--project-id', required=True)
    wave_plan.add_argument('--campaign-id', required=True)
    wave_plan.add_argument('--expected-sha256', required=True)
    wave_plan.add_argument('--candidate-evidence', required=True)
    wave_plan.add_argument('--items', required=True, type=Path)
    wave_plan_snap = wave_plan.add_mutually_exclusive_group(required=True)
    wave_plan_snap.add_argument('--snapshot', type=Path, help='Single-unit budget snapshot JSON')
    wave_plan_snap.add_argument('--unit-snapshots', type=Path, help='Multi-unit snapshots JSON (list or map)')
    wave_plan.add_argument('--unit-path', action='append', help='Unit path label when using --snapshot')
    wave_plan.add_argument('--wave-size', type=int, default=5, help='Items per wave (1..5, default 5)')
    wave_plan.add_argument('--output', type=Path, help='Write campaign manifest JSON without overwriting')
    wave_audit = sub.add_parser(
        'section-wave-audit',
        help='Audit multi-wave campaign progress, evidence chain, and budget cursors strictly read-only',
    )
    wave_audit.add_argument('--state', required=True, type=Path)
    wave_audit.add_argument('--manifest', required=True, type=Path)
    wave_audit_snap = wave_audit.add_mutually_exclusive_group(required=True)
    wave_audit_snap.add_argument('--snapshot', type=Path, help='Single-unit current budget snapshot JSON')
    wave_audit_snap.add_argument('--unit-snapshots', type=Path, help='Multi-unit current snapshots JSON')
    wave_audit.add_argument('--unit-path', action='append', help='Unit path label when using --snapshot')
    wave_audit.add_argument('--emit-next-wave', type=Path, help='Export the next pending wave section-items JSON')
    wave_audit.add_argument('--diagnose-recovery', action='store_true',
                            help='Diagnose interrupted wave recovery state without modifying ledger')
    wave_recover = sub.add_parser(
        'section-wave-recover',
        help='Recover an interrupted wave parent or emit remaining unstarted items without replaying settled items',
    )
    wave_recover.add_argument('--state', required=True, type=Path)
    wave_recover.add_argument('--manifest', required=True, type=Path)
    wave_recover.add_argument('--command-id', required=True, help='Target wave command_id from the campaign manifest')
    wave_recover_snap = wave_recover.add_mutually_exclusive_group(required=False)
    wave_recover_snap.add_argument('--snapshot', type=Path, help='Single-unit current budget snapshot JSON')
    wave_recover_snap.add_argument('--unit-snapshots', type=Path, help='Multi-unit current snapshots JSON')
    wave_recover.add_argument('--unit-path', action='append', help='Unit path label when using --snapshot')
    wave_recover_emit = wave_recover.add_mutually_exclusive_group(required=False)
    wave_recover_emit.add_argument(
        '--emit-remaining',
        type=Path,
        help='Export remaining unstarted items JSON for a partially settled wave',
    )
    wave_recover_emit.add_argument(
        '--reemit-remaining',
        type=Path,
        help='Strictly read-only re-export of an already issued unstarted continuation JSON',
    )
    wave_recover.add_argument('--recovery-suffix', default='r01',
                              help='Continuation command suffix when emitting remaining sub-batch (default r01)')
    status = sub.add_parser('command-status'); status.add_argument('--state', required=True, type=Path)
    status.add_argument('--command-id', required=True)
    status.add_argument('--audit-main-append', nargs=3, metavar=('SAVE_ID','BUDGET_JSON','SELECTION_JSON'),
                        help='Read-only audit of an existing quota with a newly appended main after reopen')
    status.add_argument('--audit-multi-main', nargs=3, metavar=('SAVE_ID','BUDGET_JSON','DETAIL_JSON'),
                        help='Read-only audit of a saved, reopened multi-main quota-run')
    status.add_argument('--audit-expense',type=Path,nargs=3,metavar=('ORIGINAL','SUMMARY','DETAIL'))
    status.add_argument('--audit-late-save', type=Path, metavar='REOPEN_JSON',
                        help='Read-only match of a late Save receipt and an independent read-open budget')
    status.add_argument('--include-resources', action='store_true',
                        help='Include archived resource rows verified for this command')
    status.add_argument('--audit-insert', action='store_true',
                        help='Check zero insertion, quantity and materials from a completed no-save quota-run')
    status.add_argument('--audit-section',action='store_true',help='Verify an entire section or its completed prefix offline')
    return parser


def main(argv=None):
    # JSON wire encoding is UTF-8 even when a Windows console defaults to GBK.
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = build_parser()
    try:
        if sys.flags.optimize:
            raise Rejected('OPTIMIZATION_UNSUPPORTED', 'Run with Python assertions enabled')
        args = parser.parse_args(argv)
        if args.command == 'doctor':
            from .native_bootstrap import doctor
            data = doctor()
            data.update(cli_version=__version__, cli_module=__file__)
        elif args.command == 'compatibility':
            from .native_compatibility import compatibility_report
            data = compatibility_report(args.gccp_root, cli_version=__version__)
        elif args.command == 'bind' and args.check_only:
            from .native_readonly import check_binding
            if any((args.refresh_from_inspector,args.accept_price_updates,args.reviewed_budget_sha256,
                    args.price_summary,args.budget_unit)):
                raise Rejected('BIND_INPUT_INVALID','Use --check-only without live binding options')
            data = check_binding(args.workcopy,args.expected_sha256,state=args.state)
        elif args.command == 'bind':
            from .native_bootstrap import bind_open
            data = bind_open(args.state, args.runtime_root, args.workcopy, args.expected_sha256,
                             **({'budget_unit':args.budget_unit} if args.budget_unit is not None else {}),
                             refresh_from_inspector=args.refresh_from_inspector,
                             accept_price_updates=args.accept_price_updates, price_summary=args.price_summary,
                             reviewed_budget_sha256=args.reviewed_budget_sha256)
        elif args.command == 'catalog' and args.operation == 'apply-review':
            from .catalog_review import apply_review
            data = apply_review(args.db, args.review)
        elif args.command == 'catalog' and args.operation == 'vendor-index':
            from .vendor_catalog import vendor_index
            data = vendor_index(args.library_root, code=args.code, text=args.text,
                                specialty=args.specialty, vendor_id=args.vendor_id, output=args.output, limit=args.limit)
        elif args.command == 'catalog':
            if args.db is None:
                from .vendor_catalog import bundled_index, vendor_index
                if args.operation == 'inspect':
                    data, _ = bundled_index()
                else:
                    if args.source_id is not None or args.spec is not None:
                        raise Rejected('CATALOG_ARGUMENTS', 'Search the bundled export with --code, --text, --specialty or --vendor-id')
                    data = vendor_index(code=args.code, text=args.text, specialty=args.specialty,
                                        vendor_id=args.vendor_id, limit=args.limit)
            else:
                if args.operation == 'search' and args.vendor_id is not None:
                    raise Rejected('CATALOG_ARGUMENTS', 'Use --vendor-id with the bundled export, without --db')
                catalog = Catalog(args.db)
                try:
                    data = catalog.summary() if args.operation == 'inspect' else catalog.search(
                        code=args.code, text=args.text, source_id=args.source_id, spec=args.spec,
                        specialty=args.specialty, limit=args.limit)
                finally:
                    catalog.close()
        elif args.command == 'fee-review':
            from .native_fee_review import review_files
            data=review_files(args.snapshot,args.expected)
        elif args.command == 'fee-rate-edit':
            from .native_fee_edit import edit_fee
            request={k:getattr(args,k) for k in ('project_id','command_id','code','name','formula','expected','value')}
            request['unit']=args.unit_path
            if args.trial_sha256:request['trial_sha256']=args.trial_sha256
            if args.trial_project_cell or args.trial_project_view:
                if not args.trial_project_cell or args.trial_expense_review or args.trial_expense_plan:
                    raise Rejected('PROJECT_CELL','One project mode required')
                from .native_fee_edit import project_cell_request
                request['cell']=project_cell_request(request,args.trial_project_cell,args.trial_project_view,args.check_only)
            elif args.trial_expense_review or args.trial_expense_plan:
                from .native_fee_edit import expense_trial
                request['expense']=expense_trial(args.trial_expense_review,args.trial_expense_plan,request)
            data=edit_fee(args.state,args.runtime_root,request,check_only=args.check_only)
        elif args.command == 'measure-rate-edit':
            from .native_measure_edit import edit_measure
            request={k:getattr(args,k) for k in ('project_id','command_id','path','name','formula','expected','value','trial_sha256')}
            request['unit']=args.unit_path
            import hashlib
            raw=args.basis_snapshot.read_bytes()
            snapshot=json.loads(raw.decode('utf-8-sig'))
            request['basis_snapshot_sha256']=hashlib.sha256(raw).hexdigest()
            reviewed=None
            if args.trial_green_profile:
                request['green_profile']=args.trial_green_profile
            if args.trial_measures18_snapshot:
                raw=args.trial_measures18_snapshot.read_bytes()
                reviewed=json.loads(raw.decode('utf-8-sig'))
                request['trial18_sha256']=hashlib.sha256(raw).hexdigest()
            data=edit_measure(args.state,args.runtime_root,request,snapshot,check_only=args.check_only,reviewed=reviewed)
        elif args.command == 'fee-policy-edit':
            from .native_fee_policy import edit_policy
            request={k:getattr(args,k) for k in ('project_id','command_id','field','expected','value','trial_sha256','policy_identity')}
            request['unit']=args.unit_path
            data=edit_policy(args.state,args.runtime_root,request,check_only=args.check_only)
        elif args.command == 'recover-autosave':
            from .native_bootstrap import recover_autosave
            data = recover_autosave(args.state,args.runtime_root,args.project_id,args.inspector)
        elif args.command == 'handoff-preflight':
            from .native_handoff_preflight import preflight_file
            archive_args=(args.baseline_archive,args.baseline_archive_sha256,
                          args.compare_archive,args.compare_archive_sha256)
            comparing=any(x is not None for x in archive_args)
            if comparing and (args.emit_draft_batches or any(x is not None for x in
                    (args.fee_target,args.fee_target_sha256,args.fee_after,args.fee_after_sha256))):
                raise Rejected('HANDOFF_INVALID','Archive review cannot emit drafts or run single-unit fee transfer')
            data = preflight_file(args.handoff, source=args.source, emit_draft_batches=args.emit_draft_batches,
                                  project_scope=comparing or args.project_scope or args.fee_target is not None)
            if comparing:
                from .native_handoff_preflight import archive_review
                data['archive_review'] = archive_review(args.handoff,args.source,data,*archive_args)
            if any(v is not None for v in (args.fee_target,args.fee_target_sha256,args.fee_after,args.fee_after_sha256)):
                from .native_handoff_preflight import fee_transfer
                data['fee_transfer'] = fee_transfer(args.handoff,args.source,data['source_sha256'],
                    args.fee_target,args.fee_target_sha256,args.fee_after,args.fee_after_sha256)
        elif args.command == 'quota-candidates':
            from .native_lookup import lookup, lookup_vendor
            if args.allow_partial and args.vendor_ids is None:
                raise Rejected('VENDOR_LIST_INVALID', '--allow-partial requires --vendor-ids')
            code = args.code
            vendor = entry = None
            if args.vendor_id is not None:
                from .vendor_catalog import match_live_entry, vendor_entry
                if args.db is not None:
                    raise Rejected('CATALOG_ARGUMENTS', 'Use --vendor-id without --db')
                vendor = vendor_entry(None, args.vendor_id)
                code = vendor['code']
            elif args.entry_id is not None:
                if args.db is None:
                    raise Rejected('CATALOG_ARGUMENTS', '--entry-id requires --db')
                catalog = Catalog(args.db)
                try:
                    entry = catalog.entry(args.entry_id)
                finally:
                    catalog.close()
                code = entry['code']
            if args.vendor_ids is not None:
                if args.db is not None:
                    raise Rejected('CATALOG_ARGUMENTS', 'Use --vendor-ids without --db')
                data = lookup(args.state, args.runtime_root, args.project_id, None, vendor_ids=args.vendor_ids,
                              allow_partial=args.allow_partial)
            elif args.query_status or args.close_query:
                data = lookup(args.state, args.runtime_root, args.project_id, None,
                              query_action='status' if args.query_status else 'close')
            elif vendor is not None:
                data = lookup_vendor(args.state, args.runtime_root, args.project_id, vendor)
                data['vendor_entry'] = vendor
                data['matched_candidate'] = match_live_entry(vendor, data)
            else:
                data = lookup(args.state, args.runtime_root, args.project_id, code)
                if entry is not None:
                    data['catalog_entry'] = entry
                    data['candidate_selection_required'] = True
        elif args.command == 'quota-add':
            data = execute(args.state, args.db, args.runtime, json.loads(args.request.read_text(encoding='utf-8-sig')))
        elif args.command == 'command-reconcile':
            data = reconcile(args.state, args.db, args.runtime, json.loads(args.request.read_text(encoding='utf-8-sig')),
                             inspector=args.inspector, reviewed_expression=args.review_expression)
        elif args.command in ('runtime-prepare','quota-run') and args.section_items is not None:
            require_quota_schema()
            data = run_section(args)
        elif args.command in ('runtime-prepare', 'quota-run'):
            require_quota_schema()
            from .native_runtime import prepare_entry
            if args.item_sections or args.expected_sha256 is not None or getattr(args,'review_sha256',None) is not None:
                raise Rejected('SECTION_PLAN_INVALID','Section SHA256 options require --section-items')
            save = args.parent_section is None and not args.no_save
            if args.command == 'quota-run':
                if args.audit and save:
                    raise Rejected('INSERT_AUDIT_INVALID', 'Audit requires a no-save insertion')
                require_quota_execution_scope(args.parent_section, selected_anchor=args.selected_anchor,
                                              save=save)
            manifest, request_path, request = prepare_entry(args.db, args.state, args.inspector,
                args.project_id, args.parent_id, args.quantity, args.command_id, args.entry_id, args.runtime_root,
                candidate_name=args.candidate_name, candidate_specialty=args.candidate_specialty,
                candidate_code=args.candidate_code, candidate_unit=args.candidate_unit,
                parent_sections=args.parent_section, save_timeout=args.save_timeout,
                save=save, selected_anchor=args.selected_anchor,
                navigate_anchor=args.navigate_anchor, vendor_id=args.vendor_id,
                library_root=args.library_root, expect_unit=args.expect_unit, item_label=args.item_label,
                candidate_evidence=args.candidate_evidence)
            data = dict(runtime=str(manifest), request_path=str(request_path), business_dispatches=0)
            if args.parent_section is not None:
                data['execution_eligible'] = args.selected_anchor
                preparation = json.loads((manifest.parent/'preparation.json').read_text(encoding='utf-8'))
                data['anchor_check'] = preparation.get('anchor_check')
            if args.command == 'quota-run':
                data = {**execute(args.state, args.db, manifest, request), 'runtime':str(manifest)}
                if args.audit:
                    from contextlib import closing
                    from .native_insert_audit import audit_insert
                    try:
                        with closing(Ledger(args.state)) as store:
                            data['audit'] = audit_insert(store, args.command_id)
                    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, OSError,
                            RuntimeError, sqlite3.Error, FoundationError) as exc:
                        raise Rejected('INSERT_COMMITTED_AUDIT_FAILED',
                                       f'{args.command_id} already committed. Do not replay. '
                                       f'Check command-status --audit-insert. {exc}') from exc
        elif args.command == 'quota-supplement':
            if args.fee_components and not (args.check_only or args.trial_components_sha256):
                raise Rejected('SUPPLEMENT_COMPONENTS_DISABLED', 'Component form persistence is unverified; use --check-only or the accepted zero-price and supplement price workflow')
            from .native_supplement import supplement_quota
            request = dict(project_id=args.project_id, code=args.code, name=args.name, unit=args.unit,
                           quantity=args.quantity, command_id=args.command_id, parent_sections=args.parent_section)
            if args.navigate_anchor:
                request['navigate_anchor'] = True
            if args.fee_components:
                request['fee_components'] = json.loads(args.fee_components.read_text(encoding='utf-8-sig'))
            if args.trial_components_sha256:
                if not args.fee_components:raise Rejected('SUPPLEMENT_COMPONENTS_INVALID','Provide the reviewed components JSON')
                request['trial_components_sha256']=args.trial_components_sha256
            data = supplement_quota(args.state, args.runtime_root, args.inspector, request, check_only=args.check_only)
        elif args.command == 'quota-supplement-reconcile':
            from .native_supplement import reconcile_zero_price_supplement
            data = reconcile_zero_price_supplement(args.state, args.command_id, args.inspector)
        elif args.command == 'resource-edit-reconcile':
            from .native_material_edit import reconcile_resource_edit
            data = reconcile_resource_edit(args.state, args.command_id, inspector=args.inspector)
        elif args.command == 'supplement-price-verify':
            from .native_material_edit import reconcile_component_price
            data=reconcile_component_price(args.state,args.command_id,args.inspector)
        elif args.command == 'material-append':
            from .native_main_append import append
            data = append(args)
        elif args.command == 'material-edit':
            from .native_material_edit import edit_material
            request = {key: getattr(args, key) for key in (
                'project_id', 'command_id', 'path', 'quota_code', 'quota_quantity', 'quota_note',
                'material_code', 'field', 'expected', 'value',
            )}
            for key in ('quota_name', 'quota_unit'):
                if getattr(args, key) is not None:
                    request[key] = getattr(args, key)
            if args.expect_unpriced:
                request['expect_unpriced'] = True
            if args.resource_content:
                if args.field != 'content':
                    raise Rejected('RESOURCE_FIELD_INVALID', 'Resource editing requires --field content')
                request['field'] = 'resource-content'
                if args.select_quota is not None:
                    request['select_quota'] = args.select_quota
            elif args.resource_spec or args.resource_name:
                if args.field != 'name' or not args.select_quota or (args.resource_spec and args.resource_name):
                    raise Rejected('RESOURCE_FIELD_INVALID', 'Choose one resource name or spec edit with --select-quota')
                request.update(field='resource-specification' if args.resource_spec else 'resource-name',
                               select_quota=args.select_quota)
            elif args.select_quota is not None:
                raise Rejected('RESOURCE_FIELD_INVALID', '--select-quota requires --resource-content or --resource-spec')
            if args.native_content_round4:
                if request['field'] != 'resource-content':
                    raise Rejected('RESOURCE_PRECISION_MODE_INVALID','--native-content-round4 is for resource content only')
                request['native_content_round4']=True
            if args.trial_expected_effective is not None:
                if not args.trial_content_sha256 or args.native_content_round4:
                    raise Rejected('RESOURCE_PRECISION_TEST_ONLY', 'Require a separate exact input trial and reviewed copy')
                request['trial_expected_effective'] = args.trial_expected_effective
            if args.trial_content_sha256 is not None:
                if request['field'] != 'resource-content':
                    raise Rejected('RESOURCE_PRECISION_TEST_ONLY', '--trial-content-sha256 is for resource content only')
                request['trial_content_sha256'] = args.trial_content_sha256
            if args.price_components or args.trial_price_components_sha256:
                if request['field']!='quota-price' or not args.price_components:
                    raise Rejected('SUPPLEMENT_COMPONENTS_INVALID','Use --field quota-price and reviewed component JSON')
                request['price_components']=json.loads(args.price_components.read_text(encoding='utf-8-sig'))
                if args.trial_price_components_sha256: request['trial_price_components_sha256']=args.trial_price_components_sha256
            data = edit_material(args.state, args.runtime_root, request, check_only=args.check_only)
        elif args.command == 'quota-quantity-audit':
            from .native_quantity_batch import audit_quantity_batch
            from gccp_foundation.domain.json_values import loads
            data = audit_quantity_batch(args.state, args.project_id, args.command_id,
                                        loads(args.snapshot.read_text(encoding='utf-8-sig')),
                                        allow_partial=args.allow_partial)
        elif args.command == 'quota-revision':
            from .native_revision import revision_command
            data = revision_command(args)
        elif args.command == 'quota-quantity-plan':
            from .native_quantity_plan import quantity_plan, load_plan_snapshot
            from gccp_foundation.domain.json_values import loads
            snapshot = load_plan_snapshot(args.snapshot.read_text(encoding='utf-8-sig'),args.expected_sha256)
            data = quantity_plan(snapshot,
                                 loads(args.request.read_text(encoding='utf-8-sig')),
                                 args.project_id, args.expected_sha256)
        elif args.command == 'quota-quantity-batch':
            from .native_quantity_batch import quantity_batch
            from gccp_foundation.domain.json_values import loads
            data = quantity_batch(args.state, args.runtime_root, args.project_id, args.command_id,
                                  loads(args.snapshot.read_text(encoding='utf-8-sig')),
                                  loads(args.request.read_text(encoding='utf-8-sig')) if args.request else None,
                                  args.expected_sha256, check_only=args.check_only, audit=args.audit,
                                  projection=loads(args.reviewed_plan.read_text(encoding='utf-8-sig'))
                                  if args.reviewed_plan else None)
        elif args.command == 'quota-quantity':
            from .native_material_edit import edit_material
            request = {key: getattr(args, key) for key in (
                'project_id', 'command_id', 'path', 'quota_code', 'quota_name', 'quota_unit', 'quota_note',
                'expected', 'value',
            )}
            data = edit_material(args.state, args.runtime_root, {**request, 'field': 'quantity'},
                                 check_only=args.check_only)
        elif args.command == 'quota-formula':
            import re
            from .native_material_edit import edit_material
            variables = {}
            for v in args.variable:
                name, sep, value = v.partition('=')
                if not sep or not re.fullmatch(r'[A-Z]{1,24}', name) or name in variables:
                    raise Rejected('QUANTITY_FORMULA_VARIABLE_INVALID', 'Use one NAME=VALUE per reviewed variable')
                variables[name] = value
            request = {key: getattr(args,key) for key in ('project_id','command_id','path',
                       'quota_code','quota_name','quota_unit','quota_note','expected','reviewed_result')}
            data = edit_material(args.state,args.runtime_root,
                                 {**request,'field':'quantity-expression','value':args.expression,
                                  'trial_sha256':args.trial_sha256 or '', 'variables':variables},
                                 check_only=args.check_only)
        elif args.command == 'quota-quantity-cancel':
            from .native_material_edit import cancel_pending_quantity_edit
            data = cancel_pending_quantity_edit(args.state, args.command_id)
        elif args.command == 'quota-move-reconcile':
            from .native_quota_move import reconcile_restarted_move
            data = reconcile_restarted_move(args.state, args.command_id, args.probe_state,
                                            args.inspector, args.expected_sha256)
        elif args.command == 'quota-move':
            from .native_quota_move import move_quota
            request = {key: getattr(args, key) for key in ('project_id', 'command_id', 'path', 'destination')}
            request['row'] = [args.code, args.kind, args.name, args.unit, args.expression, args.note]
            data = move_quota(args.state, args.runtime_root, request, check_only=args.check_only)
        elif args.command == 'section-insert':
            from .native_section_insert import insert_section
            request = {key: getattr(args, key) for key in ('project_id', 'command_id', 'path', 'expected', 'child', 'quota_anchor', 'wrap_existing')}
            if args.first_section_model is not None:
                request.update(first_model=args.first_section_model, first_unit=args.first_unit_path or [], child=True)
            elif args.first_unit_path:
                raise Rejected('FIRST_UNIT_INVALID', 'Use --first-unit-path only with --first-section-model')
            if args.trial_section_sha256 is not None:
                request['trial_section_sha256'] = args.trial_section_sha256
            data = insert_section(args.state, args.runtime_root, request, check_only=args.check_only)
        elif args.command == 'section-insert-reconcile':
            from .native_section_insert import reconcile_section_insertion
            data = reconcile_section_insertion(args.state, args.command_id)
        elif args.command in ('section-rename', 'project-rename', 'unit-rename'):
            from .native_material_edit import edit_material
            request = {key: getattr(args, key) for key in (
                'project_id', 'command_id', 'expected', 'value',
            )}
            request.update(path=getattr(args, 'path', ''), field={
                'section-rename': 'section-name', 'project-rename': 'project-name', 'unit-rename': 'unit-name',
            }[args.command])
            if args.command == 'unit-rename':
                request['project_name'] = args.project_name
                if args.unit_path:
                    request['unit_path'] = args.unit_path
            data = edit_material(args.state, args.runtime_root, request, check_only=args.check_only)
        elif args.command == 'unit-select':
            from .native_material_edit import select_project_unit
            data = select_project_unit(args.state, args.runtime_root, args.project_id,
                                       args.project_name, args.unit_name, args.expected_section,
                                       reviewed_file_sha256=args.reviewed_file_sha256,
                                       unit_path=args.unit_path, expected_section_path=args.expected_section_path)
        elif args.command == 'project-save':
            from .native_project_save import save_project
            data = save_project(args.state, args.runtime_root, args.project_id, args.command_id,
                                args.save_timeout, check_only=args.check_only, price_summary=args.price_summary,
                                after_batch=args.after_batch, after_section=args.after_section)
        elif args.command == 'quota-short-drive-factor':
            from .native_standard_factor import apply_short_drive_factor
            request = dict(project_id=args.project_id, quantity=args.quantity, command_id=args.command_id,
                           parent_sections=args.parent_section)
            data = apply_short_drive_factor(args.state, args.runtime_root, args.inspector, request,
                                            verify_only=args.verify_only)
        elif args.command == 'quota-delete':
            from .native_delete import delete_quota
            request = {k:getattr(args,k) for k in ('project_id','parent_id','code','name','unit','mode','command_id')}
            if args.parent_section is not None:
                request.update(parent_sections=args.parent_section, expected_quantity=args.expected_quantity)
                if args.expected_note is not None:
                    request['expected_note'] = args.expected_note
                if args.path is not None:
                    request['path'] = args.path
                if args.kind is not None:
                    request['kind'] = args.kind
                if args.parent_quota is not None:
                    request['parent_quota'] = args.parent_quota
                if args.navigate_target:
                    request['navigate_target'] = True
            elif args.path is not None:
                raise Rejected('DELETE_SCOPE_INVALID', '--path requires --parent-section')
            elif (args.expected_quantity is not None or args.expected_note is not None
                  or args.kind is not None or args.parent_quota is not None or args.navigate_target):
                raise Rejected('DELETE_SCOPE_INVALID', 'Target filters and navigation require a section path')
            data = delete_quota(args.state, args.runtime_root, request)
        elif args.command == 'section-delete':
            from .native_delete import delete_quota
            request = dict(project_id=args.project_id, parent_id=None, code='', unit='',
                           name=args.parent_section[-1], kind='部', mode='permanent',
                           command_id=args.command_id, parent_sections=args.parent_section,
                           expected_quantity='0', navigate_target=True)
            data = delete_quota(args.state, args.runtime_root, request)
        elif args.command in ('quota-delete-confirm', 'quota-delete-reconcile'):
            from .native_delete import confirm_pending_delete, reconcile_pending_delete
            if args.command == 'quota-delete-confirm':
                data = confirm_pending_delete(args.state, args.command_id, reviewed_file_sha256=args.reviewed_file_sha256)
            else:
                data = reconcile_pending_delete(args.state, args.command_id)
        elif args.command == 'quota-clone-reconcile':
            from .native_reuse import reconcile_no_effect_paste
            data = reconcile_no_effect_paste(args.state, args.command_id)
        elif args.command == 'quota-clone':
            from .native_reuse import clone_quota
            request = {key: getattr(args, key) for key in ('project_id', 'command_id', 'code', 'quota_name',
                       'unit', 'material_code')}
            request['parent_sections'] = args.parent_section
            if args.variants is not None and args.material_name is None and args.quantity is None:
                request['variants'] = json.loads(args.variants.read_text(encoding='utf-8-sig'))
            elif args.variants is None and args.material_name is not None and args.quantity is not None:
                request['variants'] = [dict(material_name=args.material_name, quantity=args.quantity)]
            else:
                raise Rejected('REUSE_ARGUMENT_INVALID', 'Use --variants or both --material-name and --quantity')
            data = clone_quota(args.state, args.runtime_root, args.inspector, request)
        elif args.command == 'quota-reuse-plan':
            from .quota_reuse import reuse_command
            data = reuse_command(args)
        elif args.command == 'shaft-quantity-plan':
            from .shaft_quantity_plan import plan_shaft_quantities
            data = plan_shaft_quantities(json.loads(args.request.read_text(encoding='utf-8-sig')))
        elif args.command == 'price-association-download':
            from .association_download import download_association_pdf
            data = download_association_pdf(args.url, args.output)
        elif args.command == 'price-native-download':
            from .native_price_download import download_native_price
            data = download_native_price(args.source, args.period, args.window_handle, text=args.text)
        elif args.command == 'price-catalog' and args.source:
            from .native_price_download import read_native_issue
            if not args.period or any((args.package, args.association, args.market, args.copy_packages, args.assistant_library)):
                raise Rejected('PRICE_PACKAGE_INPUT', 'Use --source with --period, optional --cache-root and --text only')
            package, quotes = read_native_issue(args.source, args.period, cache=args.cache_root)
            if args.text:
                term = args.text.casefold()
                quotes = [q for q in quotes if term in f"{q['material']} {q['specification']}".casefold()]
            data = dict(count=len(quotes), quotes=quotes, package=str(package), business_dispatches=0)
        elif args.command == 'price-catalog':
            from .information_prices import (combine_assistant_library, read_association_prices,
                read_beijing_construction_prices, read_market_prices)
            market_only = (args.market and not any((args.package, args.period, args.association,
                                                   args.cache_root, args.copy_packages, args.assistant_library)))
            package, association = (None, None) if market_only else price_package_paths(args, copy_to=args.copy_packages)
            quotes = read_beijing_construction_prices(package) if package else []
            if association:
                quotes.extend(read_association_prices(association))
            if args.assistant_library:
                if not args.market or not association or args.text:
                    raise Rejected('PRICE_LIBRARY_INPUT_REQUIRED', 'Provide all three sources without a text filter')
                data = combine_assistant_library(args.market, args.assistant_library, quotes)
            elif args.market:
                quotes.extend(read_market_prices(args.market))
            if not args.assistant_library:
                if args.text:
                    quotes = [row for row in quotes if args.text.casefold() in
                              f"{row['material']} {row['specification']}".casefold()]
                data = dict(count=len(quotes), quotes=quotes, business_dispatches=0)
            if args.copy_packages:
                data['original_packages'] = [str(package), str(association)]
        elif args.command == 'price-plan':
            from .information_prices import (plan_prices, read_association_prices, read_beijing_construction_prices,
                read_market_prices)
            from .native_price import SUMMARY_HEADERS
            if args.estimate:
                from .native_estimate_review import previous_review
                from .native_estimate_prices import estimate_prices, price_scope
                review = previous_review(args.estimate)
                targets = price_scope(review['observations'])
            else:
                capture = json.loads(args.capture.read_text(encoding='utf-8-sig'))
                capture = capture.get('data', capture)
                if capture['headers'] != SUMMARY_HEADERS or capture['count'] != len(capture['rows']):
                    raise Rejected('PRICE_CAPTURE_INVALID', 'Provide a complete price-view result')
            aliases = json.loads(args.aliases.read_text(encoding='utf-8-sig')) if args.aliases else []
            package, association = price_package_paths(args)
            needed = not args.estimate or any(not t['flags'] for t in targets)
            sources = dict(construction=read_beijing_construction_prices(package) if needed else [],
                           association=read_association_prices(association) if needed and association else [],
                           tax_basis=args.tax_basis,aliases=aliases,
                           market=read_market_prices(args.market) if needed and args.market else [])
            if args.estimate:
                data = estimate_prices(review,targets,**sources)
                data['catalogs_read'] = needed
            else:
                data = plan_prices(capture['rows'],**sources)
        elif args.command == 'price-reconcile':
            from .native_price import reconcile_price
            data = reconcile_price(args.state, args.command_id, basis_sha256=args.basis_sha256, refresh_view=args.refresh_view,
                                   confirm_staged=args.confirm_staged)
        elif args.command in ('price-view', 'price-apply'):
            from .native_price import price_command
            if args.command == 'price-view':
                data = price_command(args.state, args.runtime_root, args.project_id, operation=args.view)
            else:
                items = json.loads(args.request.read_text(encoding='utf-8-sig'))['items']
                if args.select_only and len(items) != 1:
                    raise Rejected('PRICE_SELECTION_INVALID', 'Select exactly one resource')
                data = price_command(args.state, args.runtime_root, args.project_id, operation='apply',
                                     command_id=args.command_id, items=items, assistant_root=args.assistant_root, native_direct=args.native_direct,
                                     trial_history=args.trial_history, basis_sha256=args.basis_sha256,
                                     check_only='select' if args.select_only else args.check_only)
        elif args.command == 'quantity-variables':
            from .native_quantity_variables import read_quantity_variables
            data = read_quantity_variables(
                args.workcopy, args.expected_sha256, args.runtime_root, args.unit_path,
                row_path=args.row_path, expression=args.expression, reviewed_result=args.reviewed_result,
                require_new_name=args.require_new_name, new_value=args.new_value,
                reference_name=args.reference_name,
            )
        elif args.command == 'template-plan':
            from .native_template_plan import template_command
            data = template_command(args)
        elif args.command == 'estimate-report':
            from .native_estimate_report import report_snapshot
            data = report_snapshot(args.snapshot, args.price_period, args.compare_with,
                                   args.reviewed_plan, args.plan_snapshot, args.state, args.batch_id, args.section_id,
                                   template_review=args.template_review)
        elif args.command == 'read-open':
            from .native_readonly import read_open, read_unit_paths
            if args.session:
                from .native_read_session import run_session
                return run_session(args.workcopy, args.expected_sha256, args.runtime_root, sys.stdin.buffer, sys.stdout)
            data = read_open(args.workcopy, args.expected_sha256, args.runtime_root,
                             unit_path=args.unit_path, tab=args.tab, ribbon=args.ribbon, unit_budget=args.unit_budget,
                             unit_budgets=read_unit_paths(args.unit_budgets) if args.unit_budgets else None,
                             compare_units=args.compare_units, estimate_review=args.estimate_review,
                             recheck_estimate=args.recheck_estimate,fee_transfer_review=args.fee_transfer_review)
        elif args.command == 'supplement-price-confirm':
            from .native_material_edit import confirm_supplement_price
            data = confirm_supplement_price(args.state, args.runtime_root, args.command_id)
        elif args.command == 'quota-resources':
            from .native_resource_scan import scan_resources
            from gccp_foundation.domain.json_values import loads
            data = scan_resources(args.state, args.runtime_root, args.project_id, args.expected_sha256,
                                  loads(args.snapshot.read_text(encoding='utf-8-sig')),
                                  loads(args.paths.read_text(encoding='utf-8-sig')) if args.paths else None,
                                  reuse_request=loads(args.reuse_request.read_text(encoding='utf-8-sig'))
                                  if args.reuse_request else None,
                                  double_read=args.double_read, all_ordinary=args.all_ordinary,
                                  group_size=args.group_size)
        elif args.command == 'quota-select':
            from .native_material_edit import select_budget_row
            data = select_budget_row(args.state, args.runtime_root, args.project_id, args.path, column=args.column)
        elif args.command == 'native-inspect':
            _, worker = runtime_config(args.runtime)
            r = subprocess.run([sys.executable, '-X', 'utf8', str(worker), '--inspect'], capture_output=True,
                               text=True, encoding='utf-8', timeout=120, check=True)
            data = json.loads(r.stdout)
        elif args.command == 'section-wave-plan':
            from .native_wave_cli import plan_wave_campaign_cli
            data = plan_wave_campaign_cli(args)
        elif args.command == 'section-wave-audit':
            from .native_wave_cli import audit_wave_campaign_cli
            data = audit_wave_campaign_cli(args)
        elif args.command == 'section-wave-recover':
            from .native_wave_cli import recover_wave_campaign_cli
            data = recover_wave_campaign_cli(args)
        elif args.command == 'command-status' and args.audit_expense:
            if any((args.audit_main_append,args.audit_multi_main,args.audit_late_save,args.audit_section,args.audit_insert,args.include_resources)):
                raise Rejected('EXPENSE_SCOPE','Audit one original selection in isolation')
            from .native_fee_edit import audit_expense
            data=audit_expense(args.state,args.command_id,*args.audit_expense)
        elif args.command == 'command-status' and args.audit_main_append:
            if args.audit_multi_main or args.audit_late_save or args.audit_section or args.audit_insert or args.include_resources:
                raise Rejected('MAIN_APPEND_BLOCKED','Run the append audit separately')
            from .native_main_append import audit_cli
            data = audit_cli(args)
        elif args.command == 'command-status' and args.audit_multi_main:
            if args.audit_late_save or args.audit_section or args.audit_insert or args.include_resources:
                raise Rejected('INSERT_AUDIT_MISMATCH', 'Run the multi-main audit separately')
            from .native_multi_main import audit_reopened_insert
            data = audit_reopened_insert(args.state, args.command_id, *args.audit_multi_main)
        elif args.command == 'command-status' and args.audit_late_save:
            if args.audit_section or args.audit_insert or args.include_resources:
                raise Rejected('SAVE_AUDIT_MISMATCH', 'Inspect the original Save separately')
            from .native_save_audit import audit
            data = audit(args.state, args.command_id, args.audit_late_save)
        else:
            store = Ledger(args.state)
            try:
                initialize_commands(store)
                row = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (args.command_id,)).fetchone()
                data = dict(row) if row else None
                if data and data['result']:
                    data['result'] = json.loads(data['result'])
                    if data['phase'] == 'batch_progress':
                        # Report the actual row states even after a later read-only reconciliation.
                        data['child_phases'] = {}
                        for key in data['result']['child_ids']:
                            child = store.db.execute('SELECT phase FROM native_cli_commands WHERE command_id=? AND project_id=?',
                                                     (key, data['project_id'])).fetchone()
                            data['child_phases'][key] = child['phase'] if child else 'not_started'
                if args.include_resources:
                    if data is None:
                        raise Rejected('COMMAND_NOT_FOUND', 'No durable command found with this ID')
                    data['resources'] = command_resource_evidence(store, data)
                if args.audit_insert:
                    from .native_insert_audit import audit_insert
                    if data is None:
                        raise Rejected('COMMAND_NOT_FOUND', 'No durable command found with this ID')
                    data['audit'] = audit_insert(store, args.command_id)
                if args.audit_section:
                    from .native_section_run import section_status
                    if not data:
                        raise Rejected('COMMAND_NOT_FOUND','No section command found')
                    data['audit'] = section_status(store,data)
            finally:
                store.close()
        print(json.dumps(dict(schema='gccp.native-cli.v0.1', status='ok', data=data, error=None), ensure_ascii=False, indent=2))
        return 0
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        detail = (exc.detail.to_dict() if isinstance(exc, FoundationError)
                  else dict(code=getattr(exc, 'code', 'NATIVE_CLI_ERROR'), message=str(exc), retry_allowed=False))
        print(json.dumps(dict(schema='gccp.native-cli.v0.1', status='blocked', data=None,
            error=detail), ensure_ascii=False, indent=2))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
