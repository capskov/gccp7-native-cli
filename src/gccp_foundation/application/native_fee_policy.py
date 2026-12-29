"""Explicit original fee-policy fields, distinct from actual measure rates."""
from contextlib import closing
import json,re,time,uuid
from pathlib import Path
from .native_cli import Rejected,digest,encoded,initialize_commands
from .native_worker_support import Ledger,SessionManager,WindowsDesktop,RuntimeProfile,execution_lock
from .native_build import profile_path
from .native_material_edit import build_material_bridge,verify_content_trial
from .native_delete import save_result
from .native_estimate_review import flat
from .native_fee_edit import rate
from .native_readonly import validate_unit_paths
from .ports import SessionContext
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts

HEADERS=['取费专业|取费专业','取费条件|工程地点','安全生产措施费专业|安全生产措施费专业',
         '零星工程费|零星工程费','现场管理费|现场管理费','企业管理费|企业管理费','利润|利润',
         '安全生产标准化措施费|安全生产','安全生产标准化措施费|文明施工',
         '安全生产标准化措施费|环境保护','安全生产标准化措施费|临时设施',
         '施工垃圾场外运输和消纳费|施工垃圾场外运输和消纳费']
def require(ok,msg):
    if not ok:raise Rejected('FEE_POLICY_SCOPE',msg)

def policy_rows(frame):
    require(isinstance(frame,dict) and frame.get('status')=='observed' and frame.get('callback_on_app_thread') is True
            and frame.get('business_dispatches')==0 and not frame.get('active_menu_actions'),'Original zero-dispatch observation required')
    rows=flat(frame,[HEADERS]);require(len(rows)==1,'Require one exact fee policy row')
    return rows

def verify_policy(before,after,request):
    a,b=policy_rows(before)[0],policy_rows(after)[0]
    field=request.get('field')
    require(field in HEADERS[7:],'Provide one verified policy rate field')
    col=HEADERS.index(field)
    require(a[:3]==request.get('policy_identity') and b[:3]==request.get('policy_identity'),'Fee policy row identity changed')
    require(rate(a[col])==rate(request['expected']) and rate(b[col])==rate(request['value']),'Fee policy rate differs')
    require(rate(b[col])>rate(a[col]),'Only upward changes of verified policy rates are enabled')
    require(a[:col]+a[col+1:]==b[:col]+b[col+1:],'An unrelated fee policy column changed')
    require(before.get('pid')==after.get('pid') and before.get('created_filetime')==after.get('created_filetime'),'Original session changed')
    return dict(field=field,old_rate=a[col],new_rate=b[col],policy_identity=b[:3],
                measures_followup_required=True)

def edit_policy(state,runtime_root,request,*,check_only=False):
    require(request.get('field') in HEADERS[7:] and isinstance(request.get('policy_identity'),list)
            and len(request['policy_identity'])==3,'Provide exact policy row and one field')
    require(isinstance(request.get('trial_sha256'),str) and bool(request['trial_sha256']),
            'Use a reviewed test file for the fee policy trial')
    require(rate(request['value'])>rate(request['expected']),'Only upward changes of verified policy rates are enabled')
    validate_unit_paths([request['unit']]); command=request['command_id'];pid=request['project_id']
    require(re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}',command),'Unique command ID required')
    signature=digest(request)
    with closing(Ledger(state)) as store:
        initialize_commands(store);project=store.db.execute('select * from projects where project_id=?',(pid,)).fetchone()
        require(project is not None,'Bind the original project first')
        with execution_lock(store.root,project['file_id']):
            prior=store.db.execute('select * from native_cli_commands where command_id=?',(command,)).fetchone()
            if prior:
                if prior['phase']=='readback_verified' and prior['request_digest']==signature:
                    return {**json.loads(prior['result']),'receipt_only':True}
                raise Rejected('COMMAND_ALREADY_RECORDED','Do not repeat original fee policy setter')
            ctx=SessionContext(**json.loads(project['metadata'])['session'])
            profile=profile_path(ctx.profile_id);manager=SessionManager(store,WindowsDesktop(),RuntimeProfile.load(profile))
            meta=manager.validate_session(ctx)
            require(not meta.get('dirty') and not store.load_pending(pid) and not NativeSaveAttempts(store).active(pid)
                    and not store.db.execute("select 1 from native_cli_commands where project_id=? and phase='armed_unknown'",(pid,)).fetchone(),
                    'Resolve pending original command first')
            verify_content_trial({'trial_content_sha256':request['trial_sha256']},meta['workcopy_path'])
            directory=Path(runtime_root).resolve()/'fee-policy'/uuid.uuid4().hex
            bridge=build_material_bridge(directory,command,meta,profile,operation='fee.rate',template='fee_rate_edit.h.in')
            before=bridge.call('inspect',timeout=25)
            rows=policy_rows(before);col=HEADERS.index(request['field'])
            require(rows[0][:3]==request['policy_identity'] and rate(rows[0][col])==rate(request['expected']),'Reviewed policy row/rate drift')
            target=dict(headers=HEADERS,rows=rows,unit=request['unit'],row=0,column=col,expected=rows[0][col],
                        value=request['value'],policy_mode=True)
            checked=bridge.call('fee.check',timeout=25,expected_target=target)
            require(checked.get('editable') is True and checked.get('business_dispatches')==0,'Original fee policy field not editable')
            if check_only:return dict(status='native_fee_policy_checked',business_dispatches=0)
            intent='intent.'+uuid.uuid4().hex
            proof=store.put_evidence(pid,ctx.session_id,'native_fee_policy_preflight',dict(request=request,capture=before,intent_id=intent))
            result=dict(command_id=command,status='armed_unknown',preflight_evidence_id=proof,runtime=str(directory),save_dispatches=0)
            with store._transaction():
                store.db.execute('insert into native_cli_commands values(?,?,?,?,?,?)',
                                  (command,pid,signature,'armed_unknown',encoded(result),int(time.time()*1000)))
            try:
                action=bridge.call('fee.rate',intent,timeout=25,expected_target=target)
                after=bridge.call('inspect',timeout=25)
                require(action.get('setter_accepted') is True and action.get('business_dispatches')==1,'One original policy setter required')
                delta=verify_policy(before,after,request)
                current=policy_rows(after)
                confirmation=bridge.call('fee.check',timeout=25,expected_target={**target,'rows':current,'expected':current[0][col]})
                require(confirmation['business_dispatches']==0,'Fee policy post-change identity differs')
                manager.validate_session(ctx)
                evidence=store.put_evidence(pid,ctx.session_id,'native_fee_policy_readback',
                             dict(capture=after,dispatch=action,preflight_evidence_id=proof))
                result.update(status='native_fee_policy_verified_not_saved',evidence_id=evidence,business_dispatches=1,
                              ipc_records=bridge.records,delta=delta)
                save_result(store,result,'readback_verified');return result
            except (Rejected,ValueError,OSError,RuntimeError,KeyError) as exc:
                result.update(error=str(exc),ipc_records=bridge.records);save_result(store,result)
                raise Rejected('NEEDS_RECONCILIATION','Inspect original policy receipt; do not replay') from exc
