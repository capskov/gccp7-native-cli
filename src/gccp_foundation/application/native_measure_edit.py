"""Reviewed original percentage measure rows. Complete hierarchy and decimal readback."""
from contextlib import closing
from decimal import Decimal,ROUND_HALF_UP
from pathlib import Path
import hashlib,json,re,time,uuid
from .native_cli import Rejected,digest,encoded,initialize_commands
from .native_worker_support import Ledger,SessionManager,WindowsDesktop,RuntimeProfile,execution_lock
from .native_build import profile_path
from .native_material_edit import build_material_bridge,verify_content_trial
from .native_delete import save_result
from .native_estimate_review import BASES,flat,check_view,numeric
from .native_fee_edit import rate
from .native_readonly import validate_unit_paths
from .ports import SessionContext
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts

HEADERS=['序号','类别','名称','单位','计算基数/指标单价','费率(%)','工程量','单价','合价','最低限价','全费合价','单位指标','取费专业','汇总类别','措施类别','备注']
STANDARD=('安全生产费','文明施工费','环境保护费','临时设施费','施工垃圾场外运输和消纳费')
TECH=('冬雨季施工增加费','工程水电费')
FORMULAS={**dict.fromkeys(STANDARD,'RGF+JXF'),**dict.fromkeys(TECH,'RGF+JXF+JSCS_RGF+JSCS_JXF')}

def require(ok,message):
    if not ok:raise Rejected('MEASURE_RATE_SCOPE',message)

def measure_rows(frame):
    require(frame.get('status')=='observed' and frame.get('callback_on_app_thread') is True
            and frame.get('business_dispatches')==0 and not frame.get('active_menu_actions'),'Original zero-dispatch capture required')
    matches=[t for t in frame['tables'] if t['headers']==HEADERS]
    require(len(matches)==1 and matches[0]['complete'],'Complete unique measures table required')
    result={}
    for r in matches[0]['rows']:
        path=r['row_path_session_only'];v=r['values']
        require(re.fullmatch(r'/0(?:/\d+){0,10}',path) and path not in result and len(v)==16 and r['depth']==path.count('/')-1,
                'Invalid or ambiguous measure row')
        result[path]=v
    require(result and list(result)[0]=='/0','Complete measure root required')
    return result

def target_row(frame,request):
    rows=measure_rows(frame);path=request['path'];v=rows.get(path)
    require(v is not None and not any(k.startswith(path+'/') for k in rows)
            and v[2:5]==[request['name'],'项',request['formula']] and Decimal(v[6])==1,
            'Exact reviewed leaf identity/formula required')
    require(request['name'] in FORMULAS and request['formula']==FORMULAS[request['name']],'Unknown measure formula')
    require(rate(v[5])==rate(request['expected']),'Measure rate drifted')
    return rows,v

def amount(base,percentage):
    return (base*rate(percentage)/100).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)

def basis_value(snapshot,request,ctx,meta):
    require(snapshot.get('status')=='ok' and isinstance(snapshot.get('data'),dict),'Use a successful original fee snapshot')
    data=snapshot['data'];frame=data['capture']
    require(Path(data['document']).resolve()==Path(meta['workcopy_path']).resolve() and
            data['sha256']==hashlib.file_digest(Path(meta['workcopy_path']).open('rb'),'sha256').hexdigest()
            and frame.get('pid')==ctx.pid and frame.get('created_filetime')==ctx.created_filetime,
            'Original basis snapshot does not match the bound project and session')
    check_view(frame,request['unit'],'费用汇总')
    require(frame.get('business_dispatches')==0 and frame.get('callback_on_app_thread') is True,'Zero-write basis required')
    rows=flat(frame,[BASES]);mapping={r[0]:numeric(r[2]) for r in rows}
    operands=request['formula'].split('+')
    require(len(mapping)==len(rows) and all(k in mapping and mapping[k] is not None for k in operands),
            'Complete exact measure calculation basis required')
    return sum(mapping[k] for k in operands)

def verify_delta(before,after,request,base):
    old,v=target_row(before,request);new=measure_rows(after);p=request['path']
    require(old.keys()==new.keys() and before.get('pid')==after.get('pid') and
            before.get('created_filetime')==after.get('created_filetime'),'Measure structure/session changed')
    require(Decimal(v[7])==amount(base,v[5]) and Decimal(v[8])==amount(base,v[5]),
            'Old measure amount differs from reviewed original basis')
    a=new[p]; wanted=amount(base,request['value'])
    require(rate(a[5])==rate(request['value']) and Decimal(a[7])==wanted and Decimal(a[8])==wanted,
            'Native edited measure rate or computed amount differs')
    for k,v in old.items():
        w=new[k]
        allowed=(5,7,8,9) if k==p else (7,8) if p.startswith(k+'/') else ()
        require([x for i,x in enumerate(v) if i not in allowed]==[x for i,x in enumerate(w) if i not in allowed],
                'Unrelated measure data changed')
        if k==p:
            require(w[9]==v[9] or numeric(w[9])==wanted,'Unexpected minimum limit changed')
    return dict(rate_before=old[p][5],rate_after=a[5],basis=str(base),
                amount_before=old[p][8],amount_after=a[8],delta=str(Decimal(a[8])-Decimal(old[p][8])))

def edit_measure(state,runtime_root,request,basis_snapshot,*,check_only=False):
    require(not check_only or request.get('trial_sha256') is not None,'Use a reviewed test file for the measure trial')
    require(request['name'] in FORMULAS and request['formula']==FORMULAS[request['name']],'Unsupported measure definition')
    require(rate(request['expected'])!=rate(request['value']),'Provide a genuinely changed rate')
    validate_unit_paths([request['unit']])
    command=request['command_id']; pid=request['project_id']
    require(re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}',command),'Unique command ID required')
    signature=digest(request)
    with closing(Ledger(state)) as store:
        initialize_commands(store);project=store.db.execute('select * from projects where project_id=?',(pid,)).fetchone()
        require(project is not None,'Bind the test project first')
        with execution_lock(store.root,project['file_id']):
            prior=store.db.execute('select * from native_cli_commands where command_id=?',(command,)).fetchone()
            if prior:
                if prior['phase']=='readback_verified' and prior['request_digest']==signature:
                    return {**json.loads(prior['result']),'receipt_only':True}
                raise Rejected('COMMAND_ALREADY_RECORDED','Use original receipt; do not repeat measure edit')
            ctx=SessionContext(**json.loads(project['metadata'])['session'])
            profile=profile_path(ctx.profile_id);manager=SessionManager(store,WindowsDesktop(),RuntimeProfile.load(profile))
            meta=manager.validate_session(ctx)
            require(not meta.get('dirty') and not store.load_pending(pid) and not NativeSaveAttempts(store).active(pid)
                    and not store.db.execute("select 1 from native_cli_commands where project_id=? and phase='armed_unknown'",(pid,)).fetchone(),
                    'Resolve pending command first')
            verify_content_trial({'trial_content_sha256':request['trial_sha256']},meta['workcopy_path'])
            base=basis_value(basis_snapshot,request,ctx,meta)
            directory=Path(runtime_root).resolve()/'measure-edit'/uuid.uuid4().hex
            bridge=build_material_bridge(directory,command,meta,profile,operation='measure.rate',template='measure_rate_edit.h.in')
            before=bridge.call('inspect',timeout=25)
            old,row=target_row(before,request)
            require(Decimal(row[7])==amount(base,row[5]) and Decimal(row[8])==amount(base,row[5]),
                    'Old measure amount does not agree with reviewed original basis')
            if request['name'] in STANDARD[:4]:
                minimum=numeric(row[9])
                require(minimum is not None and amount(base,request['value'])>=minimum,
                        'Safety measure rate must not reduce original minimum amount')
            target=dict(headers=HEADERS,rows=[dict(path=k,values=v) for k,v in old.items()],unit=request['unit'],
                        path=request['path'],name=request['name'],formula=request['formula'],expected=row[5],value=request['value'])
            check=bridge.call('measure.check',timeout=25,expected_target=target)
            require(check.get('editable') is True and check.get('business_dispatches')==0,'Native measure rate is not editable')
            if check_only:return dict(status='native_measure_rate_checked',basis=str(base),business_dispatches=0,
                                      proposed_amount=str(amount(base,request['value'])))
            intent='intent.'+uuid.uuid4().hex; proof=store.put_evidence(pid,ctx.session_id,'native_measure_rate_preflight',
                dict(request=request,capture=before,basis_snapshot={k:basis_snapshot['data'][k] for k in ('document','sha256','file_id','capture')},intent_id=intent))
            result=dict(command_id=command,status='armed_unknown',preflight_evidence_id=proof,runtime=str(directory),save_dispatches=0)
            with store._transaction():
                store.db.execute('insert into native_cli_commands values(?,?,?,?,?,?)',
                                  (command,pid,signature,'armed_unknown',encoded(result),int(time.time()*1000)))
            try:
                dispatched=bridge.call('measure.rate',intent,timeout=25,expected_target=target)
                after=bridge.call('inspect',timeout=25)
                require(dispatched.get('setter_accepted') is True and dispatched.get('business_dispatches')==1,'Original measure write not accepted')
                delta=verify_delta(before,after,request,base)
                current=measure_rows(after)
                final=bridge.call('measure.check',timeout=25,expected_target={**target,'rows':[dict(path=k,values=v) for k,v in current.items()],
                                                                            'expected':current[request['path']][5]})
                require(final['business_dispatches']==0,'Original post-change unit verification failed')
                manager.validate_session(ctx)
                evidence=store.put_evidence(pid,ctx.session_id,'native_measure_rate_readback',
                    dict(capture=after,dispatch=dispatched,preflight_evidence_id=proof))
                result.update(status='native_measure_rate_verified_not_saved',evidence_id=evidence,business_dispatches=1,
                    ipc_records=bridge.records,delta=delta)
                save_result(store,result,'readback_verified');return result
            except (Rejected,ValueError,OSError,RuntimeError,KeyError) as exc:
                result.update(error=str(exc),ipc_records=bridge.records);save_result(store,result)
                raise Rejected('NEEDS_RECONCILIATION','Inspect original measure receipt; do not replay') from exc
