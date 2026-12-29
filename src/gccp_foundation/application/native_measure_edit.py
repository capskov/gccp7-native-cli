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
MEASURES_REQUIRED={'序号','名称','工程量','合价','措施类别'}
STANDARD=('安全生产费','文明施工费','环境保护费','临时设施费','施工垃圾场外运输和消纳费')
TECH=('冬雨季施工增加费','工程水电费')
FORMULAS={**dict.fromkeys(STANDARD,'RGF+JXF'),**dict.fromkeys(TECH,'RGF+JXF+JSCS_RGF+JSCS_JXF')}

def require(ok,message):
    if not ok:raise Rejected('MEASURE_RATE_SCOPE',message)

def _decimal(text,message):
    value=numeric(text)
    require(value is not None,message)
    return value

TRIAL_HEADERS=HEADERS[:10]+['综合单价','综合合价']+HEADERS[10:]
DISPOSAL='施工垃圾场外运输和消纳费'

def measure_rows(frame,*,trial18=False):
    schema=TRIAL_HEADERS if trial18 else HEADERS
    require(isinstance(frame,dict) and frame.get('status')=='observed' and frame.get('callback_on_app_thread') is True
            and frame.get('business_dispatches')==0 and not frame.get('active_menu_actions'),'Original zero-dispatch capture required')
    tables=frame.get('tables')
    require(isinstance(tables,list),'Complete unique measures table required')
    matches=[t for t in tables if isinstance(t,dict) and t.get('headers')==schema]
    if trial18:
        candidates=[t for t in tables if isinstance(t,dict) and isinstance(t.get('headers'),list)
                    and MEASURES_REQUIRED.issubset(t['headers'])]
        require(len(candidates)==len(matches)==1,'Exact unique trial 18-column layout required')
    if len(matches)!=1:
        alt=[t for t in tables if isinstance(t,dict) and isinstance(t.get('headers'),list)
             and MEASURES_REQUIRED<=set(t['headers'])]
        if alt:
            raise Rejected('MEASURE_RATE_SCOPE',
                           f"Unverified measures table schema ({len(alt[0]['headers'])} columns); "
                           'only the verified 16-column measures schema is write-enabled')
        raise Rejected('MEASURE_RATE_SCOPE','Complete unique measures table required')
    rows=matches[0].get('rows')
    require(matches[0].get('complete') is True and isinstance(rows,list),'Complete unique measures table required')
    result={}
    for r in rows:
        require(isinstance(r,dict),'Invalid or ambiguous measure row')
        path=r.get('row_path_session_only');v=r.get('values')
        require(isinstance(path,str) and re.fullmatch(r'/0(?:/\d+){0,10}',path) and path not in result
                and isinstance(v,list) and len(v)==len(schema) and all(isinstance(x,str) for x in v)
                and r.get('depth')==path.count('/')-1,
                'Invalid or ambiguous measure row')
        if trial18 and path!='/0':
            require(path.rsplit('/',1)[0] in result,'Missing measure ancestor')
        result[path]=v
    require(result and list(result)[0]=='/0','Complete measure root required')
    return result

# 京建发〔2025〕377号 附件第一部分 一 03 通用安装、04 市政道路桥梁管道。仅一般计税绿色。
GREEN={'安装工程':('5.45','5.18','4.80','7.84'),'市政工程':('5.90','4.37','6.22','10.49')}

def green_leaf(rows,request):
    profile=request['green_profile']
    require(profile in GREEN and request['name'] in STANDARD[:4], 'Unknown green profile or category')
    group=rows.get('/0/0/0')
    require(group and group[14]==profile and '（绿色）' in group[2] and
            rows['/0/0'][2]=='安全生产标准化措施费' and rows['/0/0'][14]==profile,
            'Green branch or professional template mismatch')
    for i,name in enumerate(STANDARD[:4]):
        path=f'/0/0/0/{i}'
        row=rows.get(path)
        require(row and row[2:5]==[name,'项','RGF+JXF'] and row[16]==name[:-1]
                and numeric(row[6])==1 and sum(r[2]==name for r in rows.values())==1
                and not any(k.startswith(path+'/') for k in rows)
                and numeric(row[9]) is not None and numeric(row[9])>0
                and numeric(row[7])==numeric(row[8])==numeric(row[10])==numeric(row[11])
                and numeric(row[7]) is not None,
                'Green measure identity or comprehensive values differ')
        if request['name']==name:
            require(request['path']==path and numeric(row[5])==0 and numeric(row[8])==0
                    and rate(request['value'])==Decimal(GREEN[profile][i]),
                    'Only zero to reviewed green percentage allowed')


def target_row(frame,request):
    trial18=bool(request.get('trial18_sha256'))
    rows=measure_rows(frame,trial18=trial18);path=request['path'];v=rows.get(path)
    if trial18:
        require(all(numeric(r[8]) is not None and numeric(r[8])==numeric(r[11])
                    for k,r in rows.items() if path.startswith(k+'/')),
                'Comprehensive ancestor amount mismatch before dispatch')
        if request.get('green_profile'):
            green_leaf(rows,request)
        else:
            require(request['name']==DISPOSAL and v and v[16]==DISPOSAL
                and sum(r[2]==DISPOSAL for r in rows.values())==1
                and numeric(v[9])==0 and numeric(v[7])==numeric(v[10]) and numeric(v[8])==numeric(v[11]),
                'Only the reviewed unambiguous disposal leaf is supported in the 18-column trial')
    require(v is not None and not any(k.startswith(path+'/') for k in rows)
            and v[2:5]==[request['name'],'项',request['formula']] and numeric(v[6])==1,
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
    trial18=bool(request.get('trial18_sha256'))
    old,v=target_row(before,request);new=measure_rows(after,trial18=trial18);p=request['path']
    require((not trial18 or list(old)==list(new)) and old.keys()==new.keys() and before.get('pid')==after.get('pid') and
            before.get('created_filetime')==after.get('created_filetime'),'Measure structure/session changed')
    old_unit=_decimal(v[7],'Old measure amount differs from reviewed original basis')
    old_amount=_decimal(v[8],'Old measure amount differs from reviewed original basis')
    require(old_unit==amount(base,v[5]) and old_amount==amount(base,v[5]),
            'Old measure amount differs from reviewed original basis')
    a=new[p]; wanted=amount(base,request['value'])
    new_unit=_decimal(a[7],'Native edited measure rate or computed amount differs')
    new_amount=_decimal(a[8],'Native edited measure rate or computed amount differs')
    require(rate(a[5])==rate(request['value']) and new_unit==wanted and new_amount==wanted,
            'Native edited measure rate or computed amount differs')
    leaf_delta=new_amount-old_amount
    for k,v in old.items():
        w=new[k]
        allowed=(5,7,8,9) if k==p else (7,8) if p.startswith(k+'/') else ()
        if trial18:
            if k==p:
                allowed=(5,7,8,10,11)
                require(numeric(w[10])==numeric(w[11])==wanted,'Comprehensive leaf amount mismatch')
            elif p.startswith(k+'/'):
                allowed=(8,11)
                require(numeric(v[11])==numeric(v[8]) and numeric(w[11])==numeric(w[8])
                        and numeric(w[11]) is not None and numeric(v[11]) is not None,
                        'Comprehensive ancestor amount mismatch')
        require([x for i,x in enumerate(v) if i not in allowed]==[x for i,x in enumerate(w) if i not in allowed],
                'Unrelated measure data changed')
        if k==p:
            require(w[9]==v[9] or numeric(w[9])==wanted,'Unexpected minimum limit changed')
        elif p.startswith(k+'/') and (v[8].strip() or w[8].strip()):
            old_sub=_decimal(v[8],'Ancestor measure subtotal invalid')
            new_sub=_decimal(w[8],'Ancestor measure subtotal invalid')
            require(new_sub-old_sub==leaf_delta,'Ancestor measure subtotal delta mismatch')
    return dict(rate_before=old[p][5],rate_after=a[5],basis=str(base),
                amount_before=old[p][8],amount_after=a[8],delta=str(leaf_delta))

def reviewed_rows(snapshot,basis,request):
    require(isinstance(snapshot,dict) and snapshot.get('status')=='ok','Successful measure snapshot required')
    actual=snapshot['data'];expected=basis['data']
    require(all(actual.get(k) and actual[k]==expected[k] for k in ('document','file_id','sha256')) and
            all(actual['capture'].get(k) and actual['capture'][k]==expected['capture'][k]
                for k in ('pid','created_filetime')),'Measures and basis snapshots must share file and process')
    check_view(actual['capture'],request['unit'],'措施项目')
    return target_row(actual['capture'],request)[0]

def edit_measure(state,runtime_root,request,basis_snapshot,*,check_only=False,reviewed=None):
    trial18=bool(request.get('trial18_sha256'))
    require(not request.get('green_profile') or trial18,'Green trial requires reviewed 18-column snapshot')
    require(trial18==(reviewed is not None),'Trial snapshot required')
    require(isinstance(request.get('trial_sha256'),str) and bool(request['trial_sha256']),
            'Use a reviewed test file for the measure trial')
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
            if trial18:
                require(list(old.items())==list(reviewed_rows(reviewed,basis_snapshot,request).items()),
                        'Measure snapshot changed before preflight')
            require(_decimal(row[7],'Old measure amount does not agree with reviewed original basis')==amount(base,row[5])
                    and _decimal(row[8],'Old measure amount does not agree with reviewed original basis')==amount(base,row[5]),
                    'Old measure amount does not agree with reviewed original basis')
            if request['name'] in STANDARD[:4]:
                minimum=numeric(row[9])
                require(minimum is not None and amount(base,request['value'])>=minimum,
                        'Safety measure rate must not reduce original minimum amount')
            if request.get('green_profile'):
                for i,percent in enumerate(GREEN[request['green_profile']]):
                    require(amount(base,percent)==numeric(old[f'/0/0/0/{i}'][9]),
                            'All four native minimums must equal the selected profile')
            target=dict(headers=TRIAL_HEADERS if trial18 else HEADERS,rows=[dict(path=k,values=v) for k,v in old.items()],unit=request['unit'],
                        path=request['path'],name=request['name'],formula=request['formula'],expected=row[5],value=request['value'])
            if request.get('green_profile'):target['green_profile']=request['green_profile']
            if trial18:target['trial18_sha256']=request['trial18_sha256']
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
                current=measure_rows(after,trial18=trial18)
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
