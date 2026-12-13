"""Plan and audit quota insertions across sections of one live budget."""
from dataclasses import asdict
from decimal import Decimal
import re
import subprocess
import sys

from .native_bootstrap import budget_rows_sha256
from .native_build import profile_path
from .native_cli import DEFAULT_SAVE_TIMEOUT, Rejected, digest, runtime_config
from .native_insert_audit import audit_insert
from .native_lookup import verified_match
from .native_quantity_batch import budget_snapshot, observed_rows
from .native_resource_scan import main_usage_review, summarize
from .native_runtime import (candidate_identity, displayed_quantity, find_section_path, is_blank_quota,
                             normalize_quantity, quota_name_and_scope, quota_trace_note)
from .native_worker_support import RuntimeProfile, SessionManager, WindowsDesktop, execution_lock
from .ports import SessionContext
from .vendor_catalog import candidate_groups
from gccp_foundation.domain.json_values import loads
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


def require(ok, message):
    if not ok:
        raise Rejected('SECTION_PLAN_INVALID', message)


def view_key(capture):
    budget = budget_snapshot(capture)
    return dict(budget_sha256=budget_rows_sha256(capture), model=budget['model_id_session_only'],
                widget=budget['widget_id_session_only'])


def verify_live(manager, ctx, guard, capture):
    require(guard['session'] == asdict(ctx) and capture['pid'] == ctx.pid
            and capture['created_filetime'] == ctx.created_filetime and view_key(capture) == guard['view'],
            'The planned budget or live view has changed')
    disk = manager.inspect_saved_open_identity(ctx, guard['disk'])
    require(disk['file_id'] == ctx.project_file_id, 'The workcopy was replaced')


def section_tail(budget, data, sections):
    parent = find_section_path(budget['rows'], sections)['row_path_session_only']
    paths = [k for k in data if k.rsplit('/',1)[0] == parent]
    require(paths == [f'{parent}/{i}' for i in range(len(paths))], 'Incomplete section paths')
    children = [data[k]['values'] for k in paths]
    require(children and children[-1][1] in ('定','换','补')
            and not is_blank_quota(children[-1]) and children[-1][0], 'Require a nonblank final quota anchor')
    existing = set()
    for v in children:
        name, scope = quota_name_and_scope(v[2], v[12])
        existing.add((v[0], name, v[3], scope))
    return parent, existing, len(children)


def review_rows(items, sections, command, vendors, evidence, ctx, capture):
    budget = budget_snapshot(capture)
    data = observed_rows(capture, ctx, budget)
    cursor = budget['current']
    require(data['/0']['values'][2] == '整个项目' and cursor.get('verified') is True
            and cursor.get('row_path_session_only') in data
            and data[cursor['row_path_session_only']]['values'] == cursor['values'],
            'A complete budget and verified selection are required')
    require(len(data)+len(items) <= 500, 'Budget too large for complete readback')
    tails = {}
    seen_notes = {r['values'][12] for r in data.values()}
    rows = []
    for index,item in enumerate(items,1):
        section = sections if sections is not None else item['section']
        require(isinstance(section,list) and 1 <= len(section) <= 10 and all(
                isinstance(s,str) and s.strip() == s and 0 < len(s) <= 240
                and all(ord(c) >= 32 for c in s) for s in section), 'Provide the exact section hierarchy')
        branch = tuple(section)
        if branch not in tails:
            tails[branch] = section_tail(budget,data,section)
        parent, existing, slot = tails[branch]
        require(slot < 100, 'Too many direct children in this section')
        tails[branch] = parent, existing, slot+1
        label, quantity = item['item_label'], item['quantity']
        require(isinstance(label,str) and label.strip() == label and re.fullmatch(r'[^\x00-\x1f\x7f\[\]"\\]{1,40}', label),
                'Each item requires a specific work scope of 1-40 characters')
        require(isinstance(quantity,str) and re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,4})?',quantity),
                'Each quantity must be a positive decimal string in natural units')
        vendor = vendors[item['vendor_id']]
        require(evidence['vendors'].count(vendor) == 1, 'Entry or source differs from the candidate batch')
        live = verified_match(vendor,evidence,ctx)
        candidate_identity(live,quantity,name=live['name'],specialty=live['specialty'])
        require(item['expect_unit'] == live['unit'], f'Unit mismatch for item {index}')
        key = (live['code'],live['name'],live['unit'],label)
        require(key not in existing, f'Duplicate scope at item {index}')
        existing.add(key)
        child = f'{command}.i{index:02}'
        note = quota_trace_note(child,label)
        require(note not in seen_notes, 'Trace note already exists')
        seen_notes.add(note)
        quantity = normalize_quantity(quantity)
        rows.append(dict(command_id=child, vendor_id=item['vendor_id'], candidate=live, quantity=quantity,
                         displayed=displayed_quantity(live['unit'],quantity), item_label=label, note=note,
                         path=f'{parent}/{slot}', section=section))
    return rows


def prepare_section(store, args):
    require((args.parent_section or args.item_sections) and args.selected_anchor and args.navigate_anchor
            and args.save_timeout == DEFAULT_SAVE_TIMEOUT
            and args.candidate_evidence and args.expected_sha256
            and re.fullmatch('[0-9a-fA-F]{64}',args.expected_sha256)
            and re.fullmatch('[A-Za-z0-9_.:-]{1,92}',args.command_id)
            and all(v is None for v in (args.entry_id,args.vendor_id,args.db,args.library_root,args.item_label,
                    args.expect_unit,args.candidate_code,args.candidate_unit,args.candidate_name,args.candidate_specialty)),
            'Use --section-items with --parent-section or --item-sections, --selected-anchor --navigate-anchor, '
            '--candidate-evidence, --expected-sha256 and no save timeout or single-item options')
    require(args.section_items.stat().st_size <= 65536, 'Oversize section input')
    items = loads(args.section_items.read_text(encoding='utf-8-sig'))
    fields = {'vendor_id','expect_unit','quantity','item_label'}
    if args.item_sections:
        fields.add('section')
    require(isinstance(items,list) and 1 <= len(items) <= 5 and
            all(isinstance(r,dict) and set(r) == fields
                and type(r['vendor_id']) is int for r in items), 'Provide 1-5 reviewed section items')
    vendors, _ = candidate_groups(list(dict.fromkeys(r['vendor_id'] for r in items)))
    project = store.db.execute('SELECT * FROM projects WHERE project_id=?',(args.project_id,)).fetchone()
    require(project, 'Bind this project first')
    meta = loads(project['metadata'])
    ctx = SessionContext(**meta['session'])
    require(ctx.project_id == args.project_id and ctx.project_file_id == project['file_id'], 'Project binding mismatch')
    with execution_lock(store.root,project['file_id']):
        require(not meta['dirty'] and not store.load_pending(args.project_id)
                and not NativeSaveAttempts(store).active(args.project_id)
                and not store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                         (args.project_id,)).fetchone(), 'Reconcile pending activity first')
        artifact = store.read_evidence(args.candidate_evidence,args.project_id)
        require(artifact['kind'] == 'quota_candidate_batch' and artifact['session_id'] == ctx.session_id
                and artifact['data']['session'] == asdict(ctx), 'Obtain fresh candidate evidence for this binding')
        manager = SessionManager(store,WindowsDesktop(),RuntimeProfile.load(profile_path(ctx.profile_id)))
        manager.validate_session(ctx)
        config, worker = runtime_config(args.inspector)
        require(config.get('runtime_kind') == 'inspector', 'A bound read-only inspector is required')
        result = subprocess.run([sys.executable,'-X','utf8',str(worker),'--inspect'],
                                capture_output=True,text=True,encoding='utf-8',check=True,timeout=100)
        capture = loads(result.stdout)
        scope = dict(session=asdict(ctx),disk=args.expected_sha256.lower(),view=view_key(capture))
        verify_live(manager,ctx,scope,capture)
        rows = review_rows(items,args.parent_section,args.command_id,{v['vendor_id']:v for v in vendors},
                           artifact['data'],ctx,capture)
        plan = dict(command_id=args.command_id,project_id=args.project_id,section=args.parent_section,
                    candidate_evidence=args.candidate_evidence,scope=scope,items=rows)
        for key in [args.command_id]+[r['command_id'] for r in rows]:
            require(not store.db.execute('SELECT 1 FROM native_cli_commands WHERE command_id=?',(key,)).fetchone()
                    and not store.db.execute('SELECT 1 FROM jobs WHERE project_id=? AND job_key=?',
                                             (args.project_id,key)).fetchone(), f'Inspect original command {key}. No replay')
        return plan,capture,manager,ctx


def checked_step(store, plan, item, prior_sha):
    key = item['command_id']
    command = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?',(key,)).fetchone()
    require(command and command['project_id'] == plan['project_id'] and command['phase'] == 'readback_verified',
            f'No verified receipt for {key}')
    result = loads(command['result'])
    audit = audit_insert(store,key)
    candidate = item['candidate']
    require(audit['before_sha256'] == prior_sha and audit['section'] == item.get('section',plan['section'])
            and result['quota'][:4] == [candidate['code'],'定',candidate['name'],candidate['unit']]
            and all(result['vendor_entry'][k] == candidate[k] for k in ('code','name','specialty'))
            and audit['target_path'] == item['path'] and result['quota'][12] == item['note']
            and audit['expression'] == item['quantity'] and audit['quantity'] == item['displayed']
            and result['vendor_entry']['vendor_id'] == item['vendor_id']
            and result['candidate_evidence'] == plan['candidate_evidence']
            and result['section_plan_sha256'] == digest(plan), f'Unexpected insertion result at {key}')
    final = store.read_evidence(result['evidence_id'],plan['project_id'])
    capture = final['data']['capture']
    session = plan['scope']['session']
    require(final['session_id'] == session['session_id'] and capture['pid'] == session['pid']
            and capture['created_filetime'] == session['created_filetime']
            and view_key(capture) == dict(plan['scope']['view'], budget_sha256=audit['after_sha256']),
            'Session or view changed during batch')
    summary = dict(command_id=key,path=item['path'],quota=result['quota'],evidence_id=result['evidence_id'],
                   budget_delta=audit['budget_delta'],after_sha256=audit['after_sha256'],
                   resource_rows=result['resource_rows'],review=audit['resource_review']['review'])
    return summary,capture,dict(path=item['path'],rows=audit['resources']['rows'])


def section_summary(steps, resources):
    return dict(verified=steps, budget_delta=str(sum(Decimal(s['budget_delta']) for s in steps)),
                resource_review=summarize(resources))


def section_status(store, command):
    parent = command['result']
    require(parent and parent.get('kind') == 'section_insert'
            and parent['command_id'] == command['command_id'] and parent['project_id'] == command['project_id']
            and command['phase'] in ('batch_progress','readback_verified'), 'Expected a section insertion receipt')
    proof = store.read_evidence(parent['plan_evidence_id'],command['project_id'])
    plan = proof['data']['plan']
    require(proof['kind'] == 'section_insert_plan' and digest(plan) == command['request_digest']
            and plan['command_id'] == command['command_id'] and plan['project_id'] == command['project_id'],
            'Section plan evidence mismatch')
    require(1 <= len(plan['items']) <= 5 and proof['session_id'] == plan['scope']['session']['session_id'] and
            parent['child_ids'] == [f"{command['command_id']}.i{i:02}" for i in range(1,len(plan['items'])+1)] and
            view_key(proof['data']['capture']) == plan['scope']['view']
            and parent['child_ids'] == [item['command_id'] for item in plan['items']]
            and parent['save_dispatches'] == 0 and parent['plan_sha256'] == digest(plan),
            'Invalid section baseline or command IDs')
    cursor = plan['scope']['view']['budget_sha256']
    steps, resources = [], []
    states = {}
    for key in parent['child_ids']:
        row = store.db.execute('SELECT project_id,phase FROM native_cli_commands WHERE command_id=?',(key,)).fetchone()
        require(not row or row['project_id'] == command['project_id'], 'Foreign child command')
        states[key] = row['phase'] if row else 'not_started'
    for item in plan['items']:
        if states[item['command_id']] != 'readback_verified':
            break
        step, _, detail = checked_step(store,plan,item,cursor)
        steps.append(step)
        resources.append(detail)
        cursor = step['after_sha256']
    require(steps[:len(parent['verified'])] == parent['verified'] and
            (command['phase'] != 'readback_verified' or len(steps) == len(plan['items']) == len(parent['verified'])),
            'Section progress differs from its child receipts')
    require(all(s == 'not_started' for s in list(states.values())[len(steps)+1:]),
            'Unexpected nonsequential receipts')
    complete = command['phase'] == 'readback_verified'
    if complete:
        require(parent['budget_sha256'] == cursor and parent['active_command_id'] is None
                and parent['status'] == 'native_section_insert_verified_not_saved'
                and parent['evidence_id'] == steps[-1]['evidence_id'], 'Invalid completed section receipt')
    else:
        n = len(parent['verified'])
        require(parent['status'] == 'section_insert_incomplete' and n < len(plan['items'])
                and parent['active_command_id'] == parent['child_ids'][n] and len(steps) <= n+1
                and all(s == 'not_started' for s in list(states.values())[n+1:]),
                'Interrupted section has inconsistent progress')
    summary = section_summary(steps,resources)
    require(not complete or all(parent[k] == v for k,v in summary.items()), 'Aggregate receipt mismatch')
    return dict(**summary,historical=True, business_dispatches=0,save_dispatches=0, child_phases=states,
                main_usage_review=main_usage_review(resources),
                complete=complete, budget_sha256=cursor, plan=plan)


def check_section_save(store, manager, ctx, capture, command_id):
    row = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=? AND project_id=?',
                           (command_id,ctx.project_id)).fetchone()
    if not row or row['phase'] != 'readback_verified':
        raise Rejected('SAVE_SECTION_INVALID', 'Completed same-project insertion batch required')
    report = section_status(store,dict(row,result=loads(row['result'])))
    scope = report['plan']['scope']
    expected = dict(scope,view=dict(scope['view'],budget_sha256=report['budget_sha256']))
    if not report['complete'] or view_key(capture) != expected['view']:
        raise Rejected('SAVE_SECTION_CHANGED', 'Current budget or view differs from the verified insertion batch')
    verify_live(manager,ctx,expected,capture)
    return dict(disk_sha256=scope['disk'])
