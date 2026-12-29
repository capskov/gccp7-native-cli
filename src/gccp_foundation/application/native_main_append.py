"""GPB7 isolated trials: add one new main using the native Supplement Resources form."""
from contextlib import closing
from decimal import Decimal as D, ROUND_HALF_UP
from pathlib import Path
import json
import re
import time
import uuid

from .native_build import profile_path
from .native_cli import Rejected, digest, encoded, initialize_commands
from .native_delete import save_result
from .native_material_edit import build_material_bridge
from .native_resource_scan import RESOURCE_HEADERS
from .native_worker_support import (Ledger, SessionManager, WindowsDesktop, RuntimeProfile,
                                    execution_lock, file_sha256, table)
from .ports import SessionContext
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


def need(ok, reason):
    if not ok:
        raise Rejected('MAIN_APPEND_BLOCKED', reason)


def validate_material(m):
    need(isinstance(m, dict) and set(m)=={'code','name','spec','unit','price','usage'}
         and all(isinstance(v,str) and v==v.strip() and v.isprintable() for v in m.values()),
         'Provide exact code/name/spec/unit/price/usage strings')
    need(re.fullmatch('LC[0-9]{2}-[A-Z0-9]{3,12}',m['code'])
         and 1<=len(m['name'])<=60 and len(m['spec'])<=40 and m['unit'] in ('套','个','件','台','组','座'),
         'Use an independent LCnn- test code without suffix and a supported unit')
    for field,places in [('price',2),('usage',4)]:
        v=m[field]
        need(re.fullmatch(r'(?:0|[1-9][0-9]{0,5})(?:[.][0-9]+)?',v) and D(v)>0
             and D(v).as_tuple().exponent>=-places, 'Require positive exact '+field)


def pin(tab):
    cur=tab['current']
    need(cur['verified'] is True and cur['model_session_id']==tab['model_id_session_only']
         and [x['values'] for x in tab['rows'] if x['row_path_session_only']==cur['row_path_session_only']]==[cur['values']],
         'Verified current row required')
    return dict(path=cur['row_path_session_only'],row=cur['values'],model=cur['model_session_id'])


def frame(data, ctx):
    need(data['pid']==ctx.pid and data['created_filetime']==ctx.created_filetime
         and not data.get('error') and type(data['business_dispatches']) is int
         and data['business_dispatches']==0 and data['callback_on_app_thread'] is True
         and data['status']=='observed' and not data.get('active_menu_actions')
         and not data.get('main_dialog') and not data.get('other_modal'), 'Unexpected UI state')
    book,parts=table(data,'工程量表达式'),table(data,'单位')
    need(len(book['headers'])==13 and parts['headers']==RESOURCE_HEADERS, 'Unsupported detail view')
    return book, parts


def values(t):
    return [v['values'] for v in t['rows']]


def children(book,path):
    return [x['values'] for x in book['rows'] if x['row_path_session_only'].startswith(path+'/')]


def plan(data,ctx,material):
    validate_material(material)
    book,parts=frame(data,ctx)
    parent,first=pin(book),pin(parts)
    main=children(book,parent['path'])
    rows=values(parts)
    need(parent['row'][1]=='定' and D(parent['row'][6])>0 and first['path']=='/0'
         and [v for v in rows if v[1]=='主']==[first['row']] and first['row'][10:12]==['false','true']
         and len(main)==1 and main[0][:3]==first['row'][:3] and main[0][3]==first['row'][4]
         and main[0][5:9]==first['row'][6:10], 'Require one existing unlocked main under selected quota')
    need(all(v[0].split('@')[0].casefold()!=material['code'].casefold() and v[2]!=material['name']
             for v in values(book)+rows), 'Trial identity already present')
    qty=D(parent['row'][6])*D(material['usage'])
    need(qty<=D('1000000') and qty==qty.quantize(D('.0001')), 'Unsupported quantity precision')
    return dict(budget=parent,resource=first,details=rows,material=material)


def verify(before,after,ctx,material):
    b0,r0=frame(before,ctx)
    b1,r1=frame(after,ctx)
    target=plan(before,ctx,material)
    path=target['budget']['path']
    def outside(t):
        return [v for v in t['rows'] if v['row_path_session_only']!=path
                and not v['row_path_session_only'].startswith(path+'/')]
    cur=pin(b1)['row']
    need(cur==target['budget']['row'], 'Parent classification, inputs or base amounts changed')
    need(outside(b0)==outside(b1) and pin(b1)['path']==path, 'Unrelated budget change')
    code=material['code']
    main=children(b1,path)
    detail=values(r1)
    need(len(main)==2 and [v for v in main if v[0]!=code]==children(b0,path)
         and len(detail)==len(values(r0))+1 and [v for v in detail if v[0]!=code]==values(r0),
         'Original material or unrelated resource changed')
    need(sum(v[0]==code for v in main)==sum(v[0]==code for v in detail)==1, 'New identity not unique')
    row,=[v for v in detail if v[0]==code]
    child,=[v for v in main if v[0]==code]
    usage,price=D(material['usage']),D(material['price'])
    qty=usage*D(target['budget']['row'][6])
    amount=(qty*price).quantize(D('.01'),rounding=ROUND_HALF_UP)
    need(row[:5]==[code,'主',material['name'],material['spec'],material['unit']]
         and child[:4]==row[:3]+row[4:5] and row[10:12]==['false','true']
         and child[5:9]==row[6:10] and list(map(D,row[6:10]))==[usage,qty,price,amount],
         'New main classification, identity or amount differs')
    return dict(target_path=path, parent=cur, main=child, resource=row, budget_rows=len(b1['rows']),resource_rows=len(detail))


def append(args):
    material=json.loads(args.request.read_bytes())
    validate_material(material)
    snap=json.loads(args.snapshot.read_bytes())
    expected=snap['data']
    need(snap['status']=='ok' and expected['status']=='native_quota_selection_verified'
         and expected['business_dispatches']==0 and re.fullmatch('[a-zA-Z0-9_.-]{1,80}',args.command_id),
         'Use quota-select output and a unique command ID')
    project,command=args.project_id,args.command_id
    blank=getattr(args,'trial_blank_main',False)
    signature=digest(dict(operation='material-append',project=project,command=command,
                          **({'blank_main':True} if blank else {}),
                          material=material,snapshot=digest(snap),sha256=args.trial_sha256))
    with closing(Ledger(args.state)) as store:
        initialize_commands(store)
        info=store.db.execute('SELECT * FROM projects WHERE project_id=?',(project,)).fetchone()
        need(info,'Bound trial required')
        with execution_lock(store.root,info['file_id']):
            prior=store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?',(command,)).fetchone()
            if prior:
                need(prior['request_digest']==signature and prior['phase']=='readback_verified',
                     'Previous command recorded. Never replay an unresolved insert')
                return dict(json.loads(prior['result']),receipt_only=True,new_dispatches=0)
            meta=json.loads(info['metadata'])
            ctx=SessionContext(**meta['session'])
            path=Path(meta['workcopy_path'])
            need(path.suffix.lower()=='.gpb7' and '测试版' in path.stem
                 and file_sha256(path)==args.trial_sha256 and not meta.get('dirty')
                 and not store.load_pending(project) and not NativeSaveAttempts(store).active(project)
                 and not store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                          (project,)).fetchone(), 'Require clean, hash-pinned test copy without pending work')
            profile=profile_path(ctx.profile_id)
            manager=SessionManager(store,WindowsDesktop(),RuntimeProfile.load(profile))
            manager.validate_session(ctx)
            target=plan(expected['capture'],ctx,material)
            need(target['budget']['path']==expected['path'], 'Selected parent changed')
            runtime=Path(args.runtime_root).resolve()/'material-append'/uuid.uuid4().hex
            bridge=build_material_bridge(runtime,command,meta,profile,operation='append.commit',
                                         template='main_append.h.in')
            before=bridge.call('inspect')
            need(plan(before,ctx,material)==target and table(before,'工程量表达式')['rows']==
                 table(expected['capture'],'工程量表达式')['rows'], 'Reviewed views changed')
            checked=bridge.call('append.check',expected_target=target)
            need(checked['action']=='GPS_NewRes' and checked['business_dispatches']==0,'Native action not available')
            if args.check_only:
                return dict(status='checked',business_dispatches=0,save_dispatches=0,
                            parent=target['budget']['row'],existing=target['resource']['row'],material=material)
            manager.validate_session(ctx)
            if blank:
                target['blank_main']=True
            bridge.call('append.open',expected_target=target)
            for _ in range(12):
                opened=bridge.call('inspect')
                if opened.get('main_dialog') or opened.get('other_modal'):break
                time.sleep(.1)
            need(opened.get('main_dialog'), 'No verified supplement form. No submission attempted')
            fill=bridge.call('append.fill',expected_target=target)
            form_ok(fill,material,0,blank=blank)
            need(fill['category']=='主材' and fill['fields']==material and fill['button']=='m_pBtnInsert'
                 and fill['business_dispatches']==0 and file_sha256(path)==args.trial_sha256,
                 'Form changed before insert')
            intent='intent.'+uuid.uuid4().hex
            evidence=store.put_evidence(project,ctx.session_id,'main_append_preflight',
                dict(capture=before,material=material,fill=fill,intent_id=intent,sha256=args.trial_sha256,blank_main=blank))
            result=dict(command_id=command,preflight_evidence_id=evidence,status='armed_unknown',
                        runtime=str(runtime),save_dispatches=0)
            with store._transaction():
                store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                     (command,project,signature,'armed_unknown',encoded(result),int(time.time()*1000)))
            try:
                dispatch=bridge.call('append.commit',intent,expected_target=target,timeout=25)
                form_ok(dispatch,material,1)
                need(dispatch['business_dispatches']==1 and dispatch['button']=='m_pBtnInsert'
                     and dispatch['category']=='主材' and dispatch['fields']==material,'Unverified dispatch')
                after=bridge.call('inspect')
                change=verify(before,after,ctx,material)
                manager.validate_session(ctx)
                need(file_sha256(path)==args.trial_sha256,'Disk changed')
                saved=store.put_evidence(project,ctx.session_id,'main_append_readback',
                     dict(capture=after,dispatch=dispatch,preflight_evidence_id=evidence))
                result.update(change,status='native_main_append_verified_not_saved',business_dispatches=1,
                              ipc_records=bridge.records,evidence_id=saved)
                save_result(store,result,'readback_verified')
                return result
            except (ValueError,RuntimeError,OSError,KeyError,ArithmeticError,TypeError) as exc:
                result.update(ipc_records=bridge.records,error=str(exc))
                save_result(store,result)
                raise Rejected('NEEDS_RECONCILIATION','Inspect original append only. Never resubmit') from exc


def form_ok(frame, material, count, *, blank=False):
    need(frame['status']=='observed' and frame['callback_on_app_thread'] is True
         and type(frame['business_dispatches']) is int and frame['business_dispatches']==count
         and not frame.get('error') and frame['main_dialog'] is True and frame['other_modal'] is False
         and frame['fields']==material and frame['category']=='主材' and frame['button']=='m_pBtnInsert',
         'Unexpected supplement form identity')
    if not count and blank:
        need(frame.get('initial_type')=='普通材料' and frame.get('blank_verified') is True
             and re.fullmatch('补充材料[0-9]+',frame.get('initial_code',''))
             and re.fullmatch('补充主材[0-9]+',frame.get('generated_code',''))
             and frame.get('main_confirmed') is True,'Trial requires verified blank and native main identity')
    elif not count:
        need(frame.get('initial_type')=='主材' and re.fullmatch('补充主材[0-9]+',frame.get('generated_code','')),
             'Only a native preselected main is supported. No insertion authorized')


def audit_saved(store, command, saved_by, budget, selected):
    """Audit only. Bind previous and reopened snapshots to the original immutable evidence."""
    from .native_bootstrap import budget_rows_sha256
    from .native_multi_main import verified
    def receipt(key, status):
        row=store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?',(key,)).fetchone()
        need(row and row['phase']=='readback_verified','Verified command required')
        data=json.loads(row['result'])
        need(data['command_id']==key and data['status']==status,'Unexpected command type')
        return row,data
    row,applied=receipt(command,'native_main_append_verified_not_saved')
    saved,save=receipt(saved_by,'native_project_save_verified')
    project=row['project_id']
    need(saved['project_id']==project and saved['created_ms']>=row['created_ms']
         and saved['request_digest']==digest(dict(operation='project-save',project_id=project,command_id=saved_by))
         and save['save_dispatches']==1 and applied['business_dispatches']==1 and applied['save_dispatches']==0,
         'Unrelated save command')
    sessions=set()
    def proof(key,kind):
        e=store.read_evidence(key,project)
        need(e['kind']==kind,'Wrong evidence kind')
        sessions.add(e['session_id'])
        return e['data']
    pre=proof(applied['preflight_evidence_id'],'main_append_preflight')
    post=proof(applied['evidence_id'],'main_append_readback')
    disk=proof(save['preflight_evidence_id'],'native_project_save_preflight')
    read=proof(save['evidence_id'],'native_project_save_readback')
    need(len(sessions)==1 and post['preflight_evidence_id']==applied['preflight_evidence_id']
         and read['preflight_evidence_id']==save['preflight_evidence_id']
         and pre['sha256']==disk['sha256']!=save['sha256']==read['sha256']==budget['sha256']
         and save['path']==budget['document'] and budget['navigation']['selected_tab']=='预算书',
         'Session, file or evidence mismatch')
    before,after=pre['capture'],post['capture']
    material=pre['material']
    form_ok(pre['fill'],material,0,blank=pre.get('blank_main') is True)
    form_ok(post['dispatch'],material,1)
    old=verified(before,0)
    sequence=[(pre['fill'],0),(post['dispatch'],1),(after,0),(disk['capture'],0),
              (read['dispatch'],1),(read['capture'],0)]
    need(all(verified(f,n)==old for f,n in sequence) and read['dispatch']['save_action_name']=='ToolbarSave'
         and read['dispatch']['enabled_save_action_count']==1, 'Original process or save changed')
    from types import SimpleNamespace
    ctx=SimpleNamespace(pid=before['pid'],created_filetime=before['created_filetime'])
    change=verify(before,after,ctx,material)
    need(all(applied[k]==v for k,v in change.items()),'Archived result mismatch')
    final=selected['capture']
    new=verified(final,0)
    need(new==verified(budget['capture'],0) and old[0]!=new[0] and old[1]<new[1]
         and selected['status']=='native_quota_selection_verified' and selected['business_dispatches']==0
         and budget['business_dispatches']==0 and selected['path']==applied['target_path'],
         'Independent reopen required')
    times=[f['started_ms'] for f in [before,*[x for x,n in sequence],budget['capture'],final]]
    need(times==sorted(times),'Out of order evidence')
    fingerprint=budget_rows_sha256(after)
    need(all(budget_rows_sha256(f)==fingerprint for f in (disk['capture'],read['capture'],budget['capture'],final))
         and pin(table(final,'工程量表达式'))['row']==change['parent']
         and pin(table(final,'工程量表达式'))['path']==change['target_path']
         and save['budget_rows']==change['budget_rows'],'Reopened budget changed')
    prev,again=table(after,'单位'),table(final,'单位')
    need(prev['rows']==again['rows'] and prev['headers']==again['headers'],'Resource rows changed on reopen')
    return dict(status='main_append_reopened',command_id=command,saved_by=saved_by,
                original_sha256=pre['sha256'],saved_sha256=save['sha256'],material=material,
                unit_path=budget['navigation']['selected_path'],original_main=children(table(before,'工程量表达式'),
                change['target_path'])[0],budget_digest=fingerprint,original_dispatches=1,
                original_save_dispatches=1,new_dispatches=0,independent_resource_verified=False,**change)


def audit_cli(args):
    save_id,book,detail=args.audit_main_append
    docs=[json.loads(Path(p).read_bytes()) for p in (book,detail)]
    need(all(x['status']=='ok' and x['schema']=='gccp.native-cli.v0.1' for x in docs),'Original CLI JSON required')
    with closing(Ledger(args.state,read_only=True)) as store:
        store.db.execute('BEGIN')
        result=audit_saved(store,args.command_id,save_id,docs[0]['data'],docs[1]['data'])
        row=store.db.execute('SELECT result FROM native_cli_commands WHERE command_id=?',(save_id,)).fetchone()
        need(file_sha256(Path(json.loads(row['result'])['path']))==result['saved_sha256'],'Disk has changed')
        return result
