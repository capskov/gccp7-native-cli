"""One reviewed original fee-rate operation. No guessed fee rows or formulas."""
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
import json,re,time,uuid
from pathlib import Path
from .native_cli import Rejected,digest,encoded,initialize_commands
from .native_worker_support import Ledger,RuntimeProfile,SessionManager,WindowsDesktop,execution_lock
from .native_material_edit import build_material_bridge, verify_content_trial
from .native_build import profile_path
from .native_delete import save_result
from .native_estimate_review import FEES,BASES,NAMES,FORMULA,flat,money,numeric
from .native_readonly import validate_unit_paths
from .ports import SessionContext
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts

FORMULAS=dict(E='A+B+C+D',F='A-A3+B+C+D+E',G='A-A3+B+C+D+E+F',
              H='A-A3+B+C+D+E+F+G',I='A+B+C+D+E+F+G+H')
SUPPORTED=frozenset('EFGH')

def require(ok,msg):
    if not ok:raise Rejected('FEE_EDIT_SCOPE',msg)

def rate(value):
    require(isinstance(value,str) and bool(re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,4})?',value)),
            'Use an explicit nonnegative rate in percent with at most four decimals')
    d=Decimal(value)
    require(d<=100,'Rate must not exceed 100 percent')
    return d

def fee_table(frame):
    require(frame.get('status')=='observed' and frame.get('callback_on_app_thread') is True
            and frame.get('business_dispatches')==0 and not frame.get('active_menu_actions'),
            'Complete original zero-business-dispatch observation required')
    result=flat(frame,[FEES])
    require(len(result)==len(NAMES) and {row[1]:row[2] for row in result}==NAMES,
            'Unknown or repeated fee identities')
    rows={row[1]:row for row in result}
    require(rows[''][3]==FORMULA and all(rows[k][3]==f for k,f in FORMULAS.items()),
            'Native fee formula differs from the reviewed schedule')
    return result

def calculated(rows):
    values={r[1]:money(r[6]) for r in rows}
    for r in rows:
        key,formula=r[1],r[3]
        if key not in FORMULAS and key!='':continue
        base=sum((values[k]*(1 if sign!='-' else -1)
                for sign,k in re.findall(r'([+-]?)([A-I][0-9]?)',formula)),Decimal(0))
        amount=base if key=='' else base*rate(r[5])/100
        expected=amount.quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
        require(expected==values[key],'Native displayed fee amounts fail cent-exact calculation: '+key)
    return values

def verify_fee_change(before,after,request):
    original,revised=fee_table(before),fee_table(after)
    previous,actual=calculated(original),calculated(revised)
    key=request['code']
    require(key in SUPPORTED,'Only a verified E/F/G/H rate is supported')
    dependents=set('EFGHI'['EFGHI'.index(key):])|{''}
    require(before.get('pid')==after.get('pid') and before.get('created_filetime')==after.get('created_filetime'),
            'Original application session changed')
    require([r[1] for r in original]==[r[1] for r in revised],'Fee row order or membership changed')
    for a,b in zip(original,revised):
        k=a[1]
        require(a[:5]+a[7:]==b[:5]+b[7:],'Unrelated fee metadata changed')
        if k==key:
            require(a[2]==request['name'] and a[3]==request['formula']
                    and rate(a[5])==rate(request['expected']) and rate(b[5])==rate(request['value']),
                    'Target fee rate or identity differs')
        else: require(a[5]==b[5],'Unrelated fee rate changed')
        if k not in dependents:require(a[6]==b[6],'Unrelated fee amount changed')
    # Basis table amounts may include derived fees; never permit identity changes.
    oldbases,newbases=flat(before,[BASES]),flat(after,[BASES])
    require(oldbases==newbases,'Unrelated fee bases changed')
    return dict(old_rate=request['expected'],new_rate=request['value'],
                changed_amounts=[dict(code=k,before=str(previous[k]),after=str(actual[k]))
                                 for k in previous if previous[k]!=actual[k]],
                amount_delta=str(actual['']-previous['']),verified_calculation=True)

def edit_fee(state,runtime_root,request,*,check_only=False):
    key=request['code'];command=request['command_id']
    require(key in SUPPORTED and request['name']==NAMES[key] and request['formula']==FORMULAS[key],
            'Provide reviewed E/F/G/H code, exact native name and formula')
    require(rate(request['expected'])!=rate(request['value']),'Old and new fee rates must differ')
    validate_unit_paths([request['unit']])
    require(bool(re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}',command)),'Use a unique command ID')
    signature=digest(request)
    project_id=request['project_id']
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        project=store.db.execute('SELECT * FROM projects WHERE project_id=?',(project_id,)).fetchone()
        require(project is not None,'Bind the current project first')
        with execution_lock(store.root,project['file_id']):
            prior=store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?',(command,)).fetchone()
            if prior:
                if prior['request_digest']==signature and prior['phase']=='readback_verified':
                    return {**json.loads(prior['result']),'receipt_only':True}
                raise Rejected('COMMAND_ALREADY_RECORDED','Inspect original fee receipt; do not retry')
            ctx=SessionContext(**json.loads(project['metadata'])['session'])
            profile=profile_path(ctx.profile_id)
            manager=SessionManager(store,WindowsDesktop(),RuntimeProfile.load(profile))
            meta=manager.validate_session(ctx)
            require(not meta.get('dirty') and not store.load_pending(project_id) and
                    not NativeSaveAttempts(store).active(project_id) and
                    not store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                         (project_id,)).fetchone(),'Resolve pending command first')
            if request.get('trial_sha256'):
                verify_content_trial({'trial_content_sha256':request['trial_sha256']},meta['workcopy_path'])
            directory=Path(runtime_root).resolve()/'fee-edit'/uuid.uuid4().hex
            bridge=build_material_bridge(directory,command,meta,profile,operation='fee.rate',template='fee_rate_edit.h.in')
            before=bridge.call('inspect',timeout=25)
            old=fee_table(before);calculated(old)
            target_rows=[i for i,r in enumerate(old) if (r[1],r[2],r[3])==(key,request['name'],request['formula'])]
            require(len(target_rows)==1 and rate(old[target_rows[0]][5])==rate(request['expected']),
                    'Exact current fee identity or rate changed')
            target=dict(headers=FEES,rows=old,unit=request['unit'],row=target_rows[0],column=5,
                        expected=old[target_rows[0]][5],value=request['value'])
            checked=bridge.call('fee.check',expected_target=target,timeout=25)
            require(checked.get('editable') is True and checked['business_dispatches']==0,'Fee preflight rejected')
            if check_only:return dict(status='native_fee_rate_checked',old=target['expected'],new=target['value'],
                                      runtime=str(directory),business_dispatches=0,save_dispatches=0)
            intent='intent.'+uuid.uuid4().hex
            proof=store.put_evidence(project_id,ctx.session_id,'native_fee_edit_preflight',
                                    dict(request=request,capture=before,intent_id=intent))
            result=dict(command_id=command,status='armed_unknown',runtime=str(directory),
                        preflight_evidence_id=proof,save_dispatches=0)
            with store._transaction():
                store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                                 (command,project_id,signature,'armed_unknown',encoded(result),int(time.time()*1000)))
            try:
                dispatched=bridge.call('fee.rate',intent,expected_target=target,timeout=25)
                after=bridge.call('inspect',timeout=25)
                require(dispatched.get('business_dispatches')==1 and dispatched.get('setter_accepted') is True,
                        'Fee setter did not return a single accepted dispatch')
                delta=verify_fee_change(before,after,request)
                # Revalidate same unit against the new full table without dispatching.
                latest=fee_table(after)
                final_check=bridge.call('fee.check',expected_target={**target,'rows':latest,
                                                                 'expected':latest[target_rows[0]][5]},timeout=25)
                require(final_check['business_dispatches']==0,'Post-change identity failed')
                manager.validate_session(ctx)
                evidence=store.put_evidence(project_id,ctx.session_id,'native_fee_edit_readback',
                            dict(capture=after,dispatch=dispatched,preflight_evidence_id=proof))
                result.update(status='native_fee_rate_verified_not_saved',evidence_id=evidence,
                              business_dispatches=1,ipc_records=bridge.records,delta=delta)
                save_result(store,result,'readback_verified')
                return result
            except (Rejected,ValueError,OSError,RuntimeError,KeyError) as exc:
                result.update(error=str(exc),ipc_records=bridge.records)
                save_result(store,result)
                raise Rejected('NEEDS_RECONCILIATION','Inspect original fee write; do not replay') from exc
