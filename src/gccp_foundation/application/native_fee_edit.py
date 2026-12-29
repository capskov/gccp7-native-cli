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
    require(rate(request['expected'])!=rate(request['value']),'Old and new fee rates must differ')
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

# Trial project selection has a separate layout, identity and calculation contract.
EXP_HEADERS='编码 费用代码 名称 单位 计算方式 单价/计算基数 基数说明 数量/费率(%) 金额 费用类别 是否计算 计价依据 计算过程 备注'.split()
EXP_NAMES={'J1':'场地准备及临时设施费','J2':'工程保险费','J5':'劳动安全卫生评审费','L1':'联合试运转费'}
EXP_EXPR='JAGCF+SBGZF'
EXP_RULE='(建筑安装工程费+设备购置费)*100%'

def _project_request(req):
    key=req['code']
    require(key in EXP_NAMES and req['name']==EXP_NAMES[key] and req['formula']==EXP_EXPR
            and req['expected']=='true' and req['value']=='false'
            and re.fullmatch('[a-f0-9]{64}',req.get('trial_sha256',''))
            and len(req['unit'])==1 and 0<len(req['unit'][0].strip())<=160,
            'Only an explicit original project selection on an identified test copy can be cleared')

def _project_rows(frame):
    require(frame.get('status')=='observed' and frame.get('callback_on_app_thread') is True
            and frame.get('business_dispatches')==0 and not frame.get('active_menu_actions'),
            'Complete zero-dispatch observation required')
    tables=[t for t in frame['tables'] if t['headers']==EXP_HEADERS]
    require(len(tables)==1 and tables[0]['complete'] and tables[0]['model_class']=='GLDGridDataSourceModel'
            and tables[0]['root_rows']==1 and len(tables[0]['rows'])==102,'Unknown project expenses view')
    result={}
    seen=set()
    for r in tables[0]['rows']:
        path=r['row_path_session_only']
        v=r['values']
        require(re.fullmatch(r'/0(?:/[0-9]+){0,3}',path) and path not in result
                and (path=='/0' or path.rpartition('/')[0] in result) and r['depth']==path.count('/')-1
                and len(v)==14 and all(type(s) is str for s in v) and v[1] not in seen,
                'Duplicate, malformed or detached expense')
        result[path]=v
        seen.add(v[1])
    require(result['/0'][1:3]==['','工程建设其他费用'] and EXP_NAMES.keys()<=seen,'Missing reviewed identities')
    return result

def expense_trial(receipt,plan,request):
    import hashlib
    from .native_estimate_review import check_view
    from .native_readonly import verify_selected_unit
    _project_request(request)
    require(receipt and plan,'Both matching receipt and expense decision plan required')
    original=receipt.read_bytes()
    decisions=plan.read_bytes()
    source=json.loads(original.decode('utf-8-sig'))
    p=json.loads(decisions.decode('utf-8-sig'))
    d=source['data']
    seed=p.get('schema')=='LiteCost/seed/1'
    if seed:
        fp=hashlib.sha256(json.dumps(d,ensure_ascii=False,sort_keys=True,
                          separators=(',',':'),allow_nan=False).encode()).hexdigest()
        obs=d['observations']
        inv=d['fee_capture']['investment_review']
        path=p['path']
        require(p['archive']==d['sha256'] and p['inputs']['review']==fp
                and p['matched'] is False and p['native_writes']==0 and p['items']
                and len(obs)==1 and len(path)==3 and path[:1]==request['unit']
                and obs[0]['path']==path and list(inv['units'])==[path[-1]]
                and d['capabilities']['write'] is False and d['parent']['created_filetime']
                and p['observed']==inv['amounts'] and money(p['delta'])==money(inv['amounts']['B']),
                'Require exact single-unit trial evidence before clearing project defaults')
    require(source['status']=='ok' and d['sha256']==request['trial_sha256'] and d['business_dispatches']==0
            and d['save_dispatches']==0 and d['unit_count']==(1 if seed else 2)
            and d['fee_capture']['construction_numeric_match'] is True
            and (seed or p['schema']=='LiteCost/migration-plan/1')
            and p['formal'] is False and p['authorized'] is False,
            'Need matching trial archive, receipt and plan')
    capture=d['fee_capture']['other']
    verify_selected_unit(capture,request['unit'])
    check_view(capture,request['unit'],'建设其他费')
    rows=_project_rows(capture)
    a=p['investment']['work_projection']
    summary=d['fee_capture']['investment_review']['amounts']
    base=money(a['A'])
    require(base>0 and money(a['TOTAL'])==base==money(summary['A']) and money(a['B'])==money(a['C'])==0
            and money(summary['C'])==0 and money(summary['A2'])==0 and money(summary['B'])==4*base
            and money(summary['TOTAL'])==5*base, 'Expected A only, original A plus four full-base items')
    for code in EXP_NAMES:
        choice=p['investment']['rows'][code]
        require(choice['state']=='off' and choice['desired'] is None and choice['selected'] is True
                and choice['expression']==EXP_EXPR and choice['process']==EXP_RULE
                and choice['comparison']=='selection_change','Explicit selection change required')
    ref=dict(rows=rows,base=str(base),receipt_sha256=hashlib.sha256(original).hexdigest(),
             plan_sha256=hashlib.sha256(decisions).hexdigest())
    require(expense_state(rows,ref)==set(),'First receipt must be the original all-selected template')
    return ref

def expense_state(rows,ref):
    """Compare all rows to a frozen receipt. Only accepted deselections and ancestor sums may differ."""
    original=ref['rows']
    require(rows.keys()==original.keys(),'Unexpected tree')
    base=money(ref['base'])
    sums={k:Decimal(0) for k,v in original.items() if not v[10]}
    require(len(sums)==16 and base>0,'Unexpected expense groups')
    off=set()
    for path,old in original.items():
        v=rows[path]
        code=old[1]
        expected=old.copy()
        if code in EXP_NAMES:
            parent=original[path.rpartition('/')[0]]
            require(parent[1]==code[0] and parent[2]=={'J':'专项费用','L':'与项目运营有关的费用'}[code[0]]
                    and old[2:8]==[EXP_NAMES[code],'元','计算基数 * 费率',EXP_EXPR,'建筑安装工程费+设备购置费','0']
                    and old[10]=='true' and old[12]==EXP_RULE and money(old[8])==base
                    and v[10] in ('true','false'),'Expense formula, identity or selection changed')
            expected[10]=v[10]
            if v[10]=='false': off.add(code)
            amount=base if v[10]=='true' else Decimal(0)
            require(v[8]==old[8],'Original line amount changed on deselection')
            expected[8]=v[8]
            while '/' in path[1:]:
                path=path.rpartition('/')[0]
                require(path in sums,'Unexpected expense ancestor')
                sums[path]+=amount
        elif path in sums:
            expected[8]=v[8]
        else:
            require(money(old[8])==0,'Unreviewed fee amount')
        require(v==expected,'Non-target expense fields changed')
    for path,total in sums.items():
        require(money(rows[path][8])==total,'Ancestor expense amount changed unexpectedly')
    return off

def expense_target(frame,req,*,post=False):
    _project_request(req)
    rows=_project_rows(frame)
    off=expense_state(rows,req['expense'])
    require((req['code'] in off)==post,'Unexpected current selection')
    path,=[k for k,v in rows.items() if v[1]==req['code']]
    return dict(expense_mode=True,unit=req['unit'],headers=EXP_HEADERS,path=path,column=10,
                code=req['code'],name=req['name'],trial_sha256=req['trial_sha256'],
                rows=[dict(path=k,values=v) for k,v in rows.items()],expected=rows[path][10],value='false'), off

# Deliberately constrained original-project cases. "equipment" is inspect-only.
ROOT_CASES={
    'enable':('J2','工程保险费',EXP_EXPR,'/0/9/1',10,'false','true'),
    'percent':('J2','工程保险费',EXP_EXPR,'/0/9/1',7,'0','0.37'),
    'fixed':('A2','租地费用','手动输入','/0/0/1',8,'0','1234.56'),
    'reserve':('C1_1','基本预备费','A+B','/2/0/0',4,'0','1.25'),
    'equipment-row':('SBGZF','设备购置费','明细','/0',1,'blank','inspect'),
    'equipment':('A2','设备购置费','SBGZF','/0/1',7,'0','inspect'),
}

LEDGER_SHA='5139645471d67347bf27a404f44db05204c74cc84e7126ddafd58549de1c3b42'
LEDGER_MODES=('ledger-name','ledger-unit','ledger-quantity','ledger-price')
LEDGER_LABEL='LC试算设备01'
LEDGER_STEPS=((1,LEDGER_LABEL),(3,'台'),(4,'2'),(5,'4000'))

def ledger_row(mode,post=False):
    v=['','','','','0','0','0','0','0','','国内设备运杂费率5%']
    for col,value in LEDGER_STEPS[:LEDGER_MODES.index(mode)+int(post)]:
        v[col]=value
    if v[5]!='0':
        v[7:9]=['4000','8000']
    return v

for _mode,(_col,_value) in zip(LEDGER_MODES,LEDGER_STEPS,strict=True):
    ROOT_CASES[_mode]=('SBGZF','设备购置费','明细','/0',_col,ledger_row(_mode)[_col],_value)

def _single_reserve_layout(rows):
    # 7.5000.2.4, one work package with one unit. Check the order as well as keys.
    expected={'/0':'A','/0/0':'','/0/0/0':'','/0/1':'A2','/1':'B','/2':'C',
              '/2/0':'C1','/2/0/0':'C1_1','/2/0/1':'C1_2','/2/1':'C2',
              '/2/2':'C3','/2/3':'C4','/3':'D','/4':'E','/5':''}
    require(list(rows)==list(expected) and all(rows[k][1]==v for k,v in expected.items()),
            'Unexpected single-unit reserve hierarchy')
    require(all(rows[k][2].strip() for k in ('/0/0','/0/0/0')) and
            rows['/0/1'][3]=='SBGZF' and rows['/1'][3]=='GCJSQTF'
            and rows['/2/0/0'][2]=='基本预备费' and rows['/2/0/0'][3].replace(' ','')=='A+B'
            and rows['/5'][3].replace(' ','')=='A+B+C','Unexpected reserve basis')
    for col in range(5,10):
        require(money(rows['/0/0'][col])==money(rows['/0/0/0'][col])==money(rows['/0'][col])
                and money(rows['/0/1'][col])==0,'Single-unit construction rollup mismatch')
    value=lambda k:money(rows[k][9])
    require(value('/0')>0 and value('/1')>=0 and
            all(value(k)==0 for k in ('/2/0/1','/2/1','/2/2','/2/3'))
            and value('/2')==value('/2/0')==value('/2/0/0')
            and value('/3')==value('/4')==value('/5')==value('/0')+value('/1')+value('/2'),
            'Unsupported single-unit investment scope')


def _reserve_tree(frame,root,rows):
    path=root+[rows['/0/0'][2],rows['/0/0/0'][2]]
    trees=[tree for tree in frame['navigation_inventory']['trees']
           if any(r['path'][:1]==root for r in tree['rows'])]
    require(len(trees)==1 and trees[0]['complete'] is True
            and [r['path'] for r in trees[0]['rows']]==[root,path[:2],path]
            and all(r['current'] is (i==0) for i,r in enumerate(trees[0]['rows'])),
            'Single-unit reserve requires the exact complete project tree')


def project_view(frame,mode):
    if mode=='equipment-row' or mode in LEDGER_MODES:
        headers='序号 设备名称 规格型号 计量单位 数量 出厂价 运杂费率(%) 市场价 市场价合计 产地 备注'.split()
        rows=[t for t in frame['tables'] if t['headers']==headers]
        require(len(rows)==1 and rows[0]['complete'] is True and type(rows[0]['root_rows']) is int
                and rows[0]['root_rows']==1 and len(rows[0]['rows'])==1 and not frame.get('active_menu_actions')
                and type(frame['business_dispatches']) is int
                and rows[0]['rows'][0]['row_path_session_only']=='/0' and frame['business_dispatches']==0
                and frame['status']=='observed' and frame['callback_on_app_thread'] is True,'Expected one complete equipment row')
        return headers,{'/0':rows[0]['rows'][0]['values']}
    if mode not in ('reserve','equipment'):
        return EXP_HEADERS,_project_rows(frame)
    from .native_investment_review import HEADERS
    require(frame['status']=='observed' and frame['business_dispatches']==0
            and frame['callback_on_app_thread'] is True and not frame.get('active_menu_actions'),'Unsafe view')
    tables=[t for t in frame['tables'] if t['headers']==HEADERS]
    require(len(tables)==1 and tables[0]['complete'] and tables[0]['root_rows']==6
            and tables[0]['model_class']=='GLDGridDataSourceModel','Unrecognized root table')
    rows={r['row_path_session_only']:r['values'] for r in tables[0]['rows']}
    single=mode=='reserve' and len(rows)==15
    require(len(rows)==len(tables[0]['rows']) and (single or len(rows)==16)
            and all(len(v)==len(HEADERS) for v in rows.values()),'Incomplete root table')
    if single:
        require(tables[0]['complete'] is True and type(frame['business_dispatches']) is int,
                'Incomplete reserve observation')
        _single_reserve_layout(rows)
    return HEADERS,rows

def project_cell_request(req,mode,path,check_only):
    import hashlib
    from .native_estimate_review import check_view
    from .native_readonly import verify_selected_unit
    code,name,formula,key,col,old,new=ROOT_CASES[mode]
    require(path and req.get('trial_sha256') and len(req['unit'])==1 and req['unit'][0].strip()
            and (req['code'],req['name'],req['formula'],req['expected'],req['value'])==(code,name,formula,old,new)
            and (check_only or not mode.startswith('equipment')),'Use exact trial profile. Equipment cannot be changed')
    raw=path.read_bytes()
    obj=json.loads(raw.decode('utf-8-sig'))
    d=obj['data']
    require(obj['status']=='ok' and d['sha256']==req['trial_sha256'] and d['business_dispatches']==0
            and d['format']['region']=='BeiJing' and d['format']['file_type']=='1000'
            and req['unit']==[d['format']['description']],'Wrong root observation')
    frame=d['capture']
    verify_selected_unit(frame,req['unit'])
    check_view(frame,req['unit'],'设备购置费' if mode=='equipment-row' or mode in LEDGER_MODES else '概算汇总' if mode in ('reserve','equipment') else '建设其他费')
    headers,rows=project_view(frame,mode)
    if mode=='reserve' and len(rows)==15:
        require(d['format']['archive_version']=='7.5000.2.4' and d['capabilities']['write'] is False
                and type(d['business_dispatches']) is int,'Expected original read-only single-unit view')
        _reserve_tree(frame,req['unit'],rows)
    v=rows[key]
    if mode in LEDGER_MODES:
        require(req['trial_sha256']==LEDGER_SHA and v==ledger_row(mode)
                and d['capabilities']['write'] is False and d['format']['archive_version']=='7.5000.2.4'
                and d['capture']['pid'] and d['capture']['created_filetime'],'Wrong ledger trial or row state')
        return dict(mode=mode,view_sha256=hashlib.sha256(raw).hexdigest(),rows=rows,
                    file_id=d['file_id'],pid=frame['pid'],birth=frame['created_filetime'])
    if mode=='equipment-row':
        require(v==['','','','','0','0','0','0','0','','国内设备运杂费率5%'],'Not an empty original row')
        return dict(mode=mode,view_sha256=hashlib.sha256(raw).hexdigest(),rows=rows,
                    file_id=d['file_id'],pid=frame['pid'],birth=frame['created_filetime'])
    require(v[1:3]==[code,name] and v[col]==old and sum(w[1]==code for w in rows.values())==1,
            'Unreviewed or ambiguous project row')
    if mode in ('enable','percent'):
        require(rows['/0/9'][1:3]==['J','专项费用'] and v[3:8]==['元','计算基数 * 费率',EXP_EXPR,'建筑安装工程费+设备购置费','0']
                and v[10]==('false' if mode=='enable' else 'true') and v[12]==EXP_RULE and money(v[8])>0,
                'Expected original J2 template')
    elif mode=='fixed':
        require(rows['/0/0'][1:3]==['A','建设用地费'] and v[3:9]==['元','手动输入','','','0','0']
                and v[10]=='true' and v[12]=='0','Expected untouched manual row')
    else:
        require(v[3].replace(' ','')==formula and rows['/0/1'][1:4]==['A2','设备购置费','SBGZF']
                and money(rows['/0/1'][9])==0 and money(rows['/2'][9])==0
                and money(rows['/0'][9])+money(rows['/1'][9])==money(rows['/5'][9]),'Wrong summary layout')
    return dict(mode=mode,view_sha256=hashlib.sha256(raw).hexdigest(),rows=rows,
                file_id=d['file_id'],pid=frame['pid'],birth=frame['created_filetime'])

def cell_target(frame,req,post=False):
    ref=req['cell']
    mode=ref['mode']
    headers,rows=project_view(frame,mode)
    code,name,formula,path,col,old,new=ROOT_CASES[mode]
    require(frame['pid']==ref['pid'] and frame['created_filetime']==ref['birth'],'Different process')
    if not post:
        require(rows==ref['rows'],'Stale project expense snapshot')
    return dict(expense_mode=True,project_cell=mode,unit=req['unit'],headers=headers,path=path,column=col,
                code=code,name=name,trial_sha256=req['trial_sha256'],
                rows=[dict(path=k,values=v) for k,v in rows.items()],expected=rows[path][col],value=new)

def verify_project_edit(req,after):
    ref=req['cell']
    mode=ref['mode']
    code,name,formula,path,col,old,new=ROOT_CASES[mode]
    prev=ref['rows']
    _,rows=project_view(after,mode)
    require(rows.keys()==prev.keys() and not mode.startswith('equipment'),'Project layout changed')
    if mode in LEDGER_MODES:
        require(req['trial_sha256']==LEDGER_SHA and prev[path]==ledger_row(mode)
                and rows[path]==ledger_row(mode,True),'Unexpected equipment row after single edit')
        return dict(code=code,mode=mode,amount_delta=str(money(rows[path][8])-money(prev[path][8])))
    allowed={path:{col}}
    def cents(n):
        return n.quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
    if mode=='reserve':
        base=money(prev['/0'][9])+money(prev['/1'][9])
        delta=cents(base*Decimal(new)/100)
        require(rate(rows[path][col])==Decimal(new),'Reserve rate mismatch')
        for k in rows:
            allowed.setdefault(k,set()).add(13)
            if k in ('/2/0/0','/2/0','/2','/3','/4','/5'):
                allowed[k].update([8,9])
                require(money(rows[k][9])==money(prev[k][9])+delta,'Reserve or total did not recalculate')
    else:
        base=money(prev[path][8])
        if mode=='enable':
            require(rows[path][10]=='true','Not reselected')
            delta=base
        elif mode=='percent':
            amount=cents(base*Decimal(new)/100)
            require(rate(rows[path][7])==Decimal(new) and money(rows[path][8])==amount
                    and rows[path][12]=='(建筑安装工程费+设备购置费)*'+new+'%','Rate or actual rule mismatch')
            allowed[path].update([8,12])
            delta=amount-base
        else:
            require(money(rows[path][8])==money(new) and rows[path][12]==new,'Fixed amount did not persist')
            allowed[path].add(12)
            delta=money(new)
        for k in ('/0',path.rpartition('/')[0]):
            allowed[k]={8}
            require(money(rows[k][8])==money(prev[k][8])+delta,'Expense ancestor delta mismatch')
    for k,v in rows.items():
        require(all(a==b or i in allowed.get(k,set()) for i,(a,b) in enumerate(zip(v,prev[k],strict=True))),
                'Other project fields changed')
    return dict(code=code,mode=mode,amount_delta=str(delta))

def edit_fee(state,runtime_root,request,*,check_only=False):
    key=request['code'];command=request['command_id']
    cell='cell' in request
    expense='expense' in request
    if cell:
        if request['cell']['mode'] in LEDGER_MODES:
            require(request['trial_sha256']==LEDGER_SHA and request['code']=='SBGZF'
                    and request['cell']['rows']=={'/0':ledger_row(request['cell']['mode'])},'Trial identity mismatch')
        require(not expense and request.get('trial_sha256') and
                (check_only or not request['cell']['mode'].startswith('equipment')),'Invalid project cell intent')
    elif expense:
        _project_request(request)
    else:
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
            if cell:
                require(ctx.project_file_id==request['cell']['file_id'],'Wrong bound file')
                target=cell_target(before,request)
                prior_off=set()
            elif expense:
                target,prior_off=expense_target(before,request)
            else:
                old=fee_table(before);calculated(old)
                target_rows=[i for i,r in enumerate(old) if (r[1],r[2],r[3])==(key,request['name'],request['formula'])]
                require(len(target_rows)==1 and rate(old[target_rows[0]][5])==rate(request['expected']),
                        'Exact current fee identity or rate changed')
                target=dict(headers=FEES,rows=old,unit=request['unit'],row=target_rows[0],column=5,
                            expected=old[target_rows[0]][5],value=request['value'])
            checked=bridge.call('fee.check',expected_target=target,timeout=25)
            if (expense or cell) and check_only:
                require(checked['business_dispatches']==0,'Unexpected trial dispatch')
                return dict(status='expense_selection_observed',code=key,disabled=sorted(prior_off),
                            flags=checked.get('expense_flags'),role=checked.get('expense_role'),
                            editable=checked.get('editable') is True,runtime=str(directory),
                            business_dispatches=0,save_dispatches=0)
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
                if cell:
                    delta=verify_project_edit(request,after)
                    latest=cell_target(after,request,post=True)
                    final_check=bridge.call('fee.check',expected_target=latest,timeout=25)
                elif expense:
                    latest,off=expense_target(after,request,post=True)
                    require(off==prior_off|{key},'Unexpected other selection changes')
                    delta=dict(code=key,disabled=sorted(off),amount_delta=str(-money(request['expense']['base'])))
                    final_check=bridge.call('fee.check',expected_target=latest,timeout=25)
                else:
                    delta=verify_fee_change(before,after,request)
                    # Revalidate same unit against the new full table without dispatching.
                    latest=fee_table(after)
                    final_check=bridge.call('fee.check',expected_target={**target,'rows':latest,
                                                                     'expected':latest[target_rows[0]][5]},timeout=25)
                require(final_check['business_dispatches']==0,'Post-change identity failed')
                manager.validate_session(ctx)
                evidence=store.put_evidence(project_id,ctx.session_id,'native_fee_edit_readback',
                            dict(capture=after,dispatch=dispatched,preflight_evidence_id=proof))
                result.update(status='project_cell_verified_not_saved' if cell else 'expense_selection_verified_not_saved' if expense else 'native_fee_rate_verified_not_saved',evidence_id=evidence,
                              business_dispatches=1,ipc_records=bridge.records,delta=delta)
                save_result(store,result,'readback_verified')
                return result
            except (Rejected,ValueError,OSError,RuntimeError,KeyError) as exc:
                result.update(error=str(exc),ipc_records=bridge.records)
                save_result(store,result)
                raise Rejected('NEEDS_RECONCILIATION','Inspect original fee write; do not replay') from exc

def audit_expense(state,command,original,summary,current):
    """Resolve only the known retained-line-amount rejection, never invoke the setter."""
    import hashlib
    from .native_investment_review import investment_summary
    from .native_readonly import verify_selected_unit
    from .native_estimate_review import check_view
    with closing(Ledger(state)) as store:
        row=store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?',(command,)).fetchone()
        require(row and row['phase']=='armed_unknown','Not an unresolved expense command')
        result=json.loads(row['result'])
        require(result.get('error')=='Project expense did not recalculate' and
                result.get('status')=='armed_unknown' and result['command_id']==command
                and result['save_dispatches']==0,'Not the retained-amount rejection')
        pid=row['project_id']
        project=store.db.execute('SELECT * FROM projects WHERE project_id=?',(pid,)).fetchone()
        with execution_lock(store.root,project['file_id']):
            ctx=SessionContext(**json.loads(project['metadata'])['session'])
            manager=SessionManager(store,WindowsDesktop(),RuntimeProfile.load(profile_path(ctx.profile_id)))
            meta=manager.validate_session(ctx)
            require(not meta.get('dirty') and not store.load_pending(pid) and not NativeSaveAttempts(store).active(pid),
                    'Unrelated pending or dirty state')
            proof=store.read_evidence(result['preflight_evidence_id'],pid)
            req=proof['data']['request']
            require(proof['kind']=='native_fee_edit_preflight' and proof['session_id']==ctx.session_id
                    and digest(req)==row['request_digest'] and req['command_id']==command and req['project_id']==pid,
                    'Wrong original intent')
            verify_content_trial({'trial_content_sha256':req['trial_sha256']},meta['workcopy_path'])
            before=proof['data']['capture']
            target,prior=expense_target(before,req)
            root=Path(result['runtime'])
            receipt=[]
            for op,name in zip(('inspect','fee.check','fee.rate','inspect'),result['ipc_records'],strict=True):
                rec=json.loads(Path(name).read_bytes())
                q=rec['request']
                nonce=q['nonce']
                r=rec['receipt']
                require(re.fullmatch('[0-9a-f]{32}',nonce) and Path(name)==root/'ipc'/(nonce+'.result.json')
                        and q['command_id']==command and rec['operation']==q['operation']==op
                        and r==json.loads((root/'build'/(nonce+'.json')).read_bytes())
                        and r['nonce']==nonce and r['pid']==q['pid']==ctx.pid
                        and r['created_filetime']==q['created_filetime']==ctx.created_filetime
                        and r['status']=='observed' and r['business_dispatches']==int(op=='fee.rate')
                        and r['callback_on_app_thread'] is True,'Invalid or foreign original IPC')
                if op!='inspect':
                    require(q['expected_target']==target and r['editable'] is True,'Unexpected target')
                if op=='fee.rate':
                    require(q['outer_intent_id']==proof['data']['intent_id'] and r['setter_accepted'] is True
                            and (root/'build'/(nonce+'.prepare-01-before-fee-rate.stage')).read_bytes()==b'01-before-fee-rate',
                            'Missing accepted original setter')
                receipt.append(r)
            require(receipt[0]==before and len({r['nonce'] for r in receipt})==4
                    and len(list((root/'build').glob('*.stage')))==1,'Duplicate dispatch or different preflight')
            post=receipt[-1]
            _,off=expense_target(post,req,post=True)
            require(off==prior|{req['code']},'Unexpected deselections')
            raw=original.read_bytes()
            require(hashlib.sha256(raw).hexdigest()==req['expense']['receipt_sha256'],'Different original review')
            units=json.loads(raw.decode('utf-8-sig'))['data']['fee_capture']['investment_review']['units']
            last=post['started_ms']
            records=[]
            for path,tab in [(summary,'概算汇总'),(current,'建设其他费')]:
                obj=json.loads(path.read_bytes().decode('utf-8-sig'))
                data=obj['data']
                frame=data['capture']
                require(obj['status']=='ok' and data['sha256']==req['trial_sha256']
                        and data['file_id']==ctx.project_file_id and data['business_dispatches']==0
                        and frame['pid']==ctx.pid and frame['created_filetime']==ctx.created_filetime
                        and frame['started_ms']>last,'Unbound or stale independent readback')
                last=frame['started_ms']
                verify_selected_unit(frame,req['unit'])
                check_view(frame,req['unit'],tab)
                records.append(frame)
                if tab=='概算汇总':
                    check=investment_summary(frame,data['format'],sibling_amounts={k:money(v[4]) for k,v in units.items()})
                    base=money(req['expense']['base'])
                    require([v['field'] for v in check['differences']]==['ProjectAmount']
                            and money(check['differences'][0]['expected'])==5*base
                            and money(check['amounts']['A'])==base and money(check['amounts']['C'])==0
                            and money(check['amounts']['B'])==base*(4-len(off))
                            and money(check['amounts']['TOTAL'])==base*(5-len(off)),
                            'Unsaved root does not match selection delta')
                else:
                    require(_project_rows(frame)==_project_rows(post),'Readback changed')
            manager.validate_session(ctx)
            evidence=store.put_evidence(pid,ctx.session_id,'expense_retained_amount_reconciled',
                      dict(ipc=receipt,reads=records,summary=check,original=result.copy()))
            result.update(status='expense_selection_verified_not_saved',evidence_id=evidence,
                          business_dispatches=1,reconciliation_dispatches=0,
                          delta=dict(code=req['code'],disabled=sorted(off),amount_delta=str(-base)))
            save_result(store,result,'readback_verified')
            return result
