"""Read-only BJ2025 project summary. Never infer total investment from a sibling subtotal."""
from decimal import Decimal, ROUND_HALF_UP
from .native_estimate_review import BASES, archive_amount, flat, money, require
from .native_readonly import verify_selected_unit

HEADERS = [s+'|'+s for s in ('序号','费用代号','名称','取费基数','费率(%)')]
HEADERS += ['概算造价|'+s for s in ('建筑工程费','安装工程费','设备购置费','其他费用','金额')]
HEADERS += ['技术经济指标|'+s for s in ('单位','工程规模','单方造价')]
HEADERS += [s+'|'+s for s in ('占总投资比例（%）','费用类别','基数说明','备注','输出')]
ROOT = [
    ('/0','A','工程费用',''),
    ('/1','B','工程建设其他费用','GCJSQTF'),
    ('/2','C','三类费用','C1+C2+C3+C4'),
    ('/2/0','C1','预备费','C1_1+C1_2'),
    ('/2/0/0','C1_1','基本预备费','A+B'),
    ('/2/0/1','C1_2','价差预备费',''),
    ('/2/1','C2','固定资产投资方向调节税',''),
    ('/2/2','C3','建设期贷款利息',''),
    ('/2/3','C4','铺底流动资金',''),
    ('/3','D','静态总投资','A+B+C1_1'),
    ('/4','E','动态总投资','D+C1_2+C3'),
    ('/5','','建设项目概算总投资','A+B+C'),
]
CODES = dict(JAGCF='建筑安装工程费', JZGCF='建筑工程费', AZGCF='安装工程费',
             SBF='设备费', SBGZF='设备购置费', GCJSQTF='工程建设其他费用', JZMJ='建筑面积')


def equipment_total(frame,project):
    from .native_estimate_review import check_view
    verify_selected_unit(frame,[project])
    check_view(frame,[project],'设备购置费')
    headers='序号 设备名称 规格型号 计量单位 数量 出厂价 运杂费率(%) 市场价 市场价合计 产地 备注'.split()
    tables=[v for v in frame['tables'] if v['headers']==headers]
    require(frame['status']=='observed' and frame['callback_on_app_thread'] is True and
            frame['business_dispatches']==0 and not frame['active_menu_actions'] and
            len(tables)==1 and tables[0]['complete'] is True and tables[0]['root_rows']==1 and
            len(tables[0]['rows'])==1,'Expected one equipment purchase line')
    row=tables[0]['rows'][0]
    v=row['values']
    require(row['row_path_session_only']=='/0' and len(v)==11 and v[1] and v[3] and
            v[0]==v[2]==v[9]=='' and v[10]=='国内设备运杂费率5%' and
            money(v[4])>0 and money(v[5])==money(v[7])>0 and money(v[6])==0 and
            money(v[8])==money(v[4])*money(v[7])>0,'Unverified equipment fields or freight')
    return money(v[8])


def investment_summary(frame, fmt, *, sibling_amounts=None, equipment=None):
    require(frame['status']=='observed' and frame['callback_on_app_thread'] is True
            and frame['business_dispatches']==0 and not frame['active_menu_actions']
            and fmt['region']=='BeiJing' and fmt['file_type']=='1000' and fmt['description'],
            'Expected a Beijing estimate project read')
    verify_selected_unit(frame, [fmt['description']])
    tabs = [v for v in frame['navigation_inventory']['tabs'] if v['text']=='概算汇总']
    require(len(tabs)==1 and tabs[0]['enabled'] and tabs[0]['current'], 'Not on project summary')
    tables = [v for v in frame['tables'] if v['headers']==HEADERS]
    require(len(tables)==1 and tables[0]['complete'] and tables[0]['root_rows']==6,
            'Unknown project summary table')
    rows = tables[0]['rows']
    if sibling_amounts is not None:
        require(len(sibling_amounts) in (1,2) and len(rows)==len(ROOT)+2+len(sibling_amounts),
                'Expected one parent with all reviewed units')
        count = 1
    else:
        count = len(rows)-len(ROOT)-1
    require(0 < count <= 256, 'Unexpected project children')
    layout = [ROOT[0]] + [(f'/0/{i}','','','') for i in range(count)]
    layout += [(f'/0/{count}','A2','设备购置费','SBGZF'), *ROOT[1:]]
    leaves = {}
    if sibling_amounts is not None:
        layout[2:2] = [(f'/0/0/{i}','','','') for i in range(len(sibling_amounts))]
    values, children, columns = {}, {}, {}
    for row, (path, code, label, expr) in zip(rows, layout, strict=True):
        v = row['values']
        require(row['depth']==path.count('/')-1 and row['row_path_session_only']==path and
                len(v)==len(HEADERS) and all(isinstance(s,str) for s in v) and v[1]==code and
                v[2].strip() and (not label or v[2]==label) and v[3].replace(' ','')==expr,
                'Ambiguous project fee hierarchy or expression')
        parts = list(map(money, v[5:10]))
        if not label:
            target = leaves if row['depth']==2 else children
            require(v[2] not in target and sum(parts[:2])==parts[4] and parts[2:4]==[0,0],
                    'Duplicate child or unsupported equipment split')
            target[v[2]] = parts
        else:
            key = code or 'TOTAL'
            columns[key] = parts
            values[key] = parts[4]
            if code=='C1_1':
                reserve_rate=money(v[4])
                require(reserve_rate in (Decimal(0),Decimal('1.25')) and all(x==0 for x in parts[:4]),
                        'Unverified reserve profile or unsupported cost split')
    if sibling_amounts is not None:
        require({name:parts[4] for name,parts in leaves.items()} == sibling_amounts
                and list(map(sum, zip(*leaves.values()))) == next(iter(children.values())),
                'Unit amounts or cost columns differ from reviewed siblings')
    codes = flat(frame, [BASES])
    require(len(codes)==len(CODES) and {r[0]:r[1] for r in codes}==CODES, 'Project basis set differs')
    bases = {k:money(v) for k, _, v in codes if k!='JZMJ'}
    purchase=Decimal(0)
    if equipment is not None:
        require(sibling_amounts and (frame['pid'],frame['created_filetime'])==
                (equipment['pid'],equipment['created_filetime']),'Mixed equipment processes')
        purchase=equipment_total(equipment,fmt['description'])
        require(columns['A2']==[0,0,purchase,0,purchase],'Unexpected equipment column assignment')
    require(bases['SBF']==0 and bases['SBGZF']==values['A2']==purchase,
            'Equipment requires separate review')
    differences = []
    def check(key, observed, expected):
        if observed!=expected:
            differences.append(dict(field=key, observed=str(observed), expected=str(expected)))
    for i,k in enumerate(('JZGCF','AZGCF','SBGZF','other','JAGCF')):
        check('child_sum.'+k, columns['A'][i], sum(v[i] for v in children.values())+(purchase if i in (2,4) else 0))
        if k!='other':
            check('basis.'+k, columns['A'][i], bases[k]+(purchase if k=='JAGCF' else 0))
    for i,k in enumerate(('JZGCF','AZGCF','SBGZF','GCJSQTF')):
        check('B.'+k,columns['B'][i],bases[k] if i==3 else Decimal(0))
    check('basis.GCJSQTF',values['B'],bases['GCJSQTF'])
    expected=((values['A']+values['B'])*reserve_rate/100).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
    check('C1_1',values['C1_1'],expected)
    for name, expr in [('C1','C1_1+C1_2'),('C','C1+C2+C3+C4'),('D','A+B+C1_1'),
                       ('E','D+C1_2+C3'),('TOTAL','A+B+C')]:
        check(name, values[name], sum(values[k] for k in expr.split('+')))
    check('ProjectAmount', values['TOTAL'], archive_amount(fmt['overview']))
    return dict(schema='gccp.investment-summary.v1', project=fmt['description'],
                **(dict(purchase=str(purchase)) if purchase else {}),
                children={k:str(v[4]) for k,v in children.items()},
                **(dict(units={k:[str(x) for x in v] for k,v in leaves.items()}) if leaves else {}),
                amounts={k:str(v) for k,v in values.items()}, differences=differences,
                summary_numeric_match=not differences, business_dispatches=0, write=False,
                scope='概算汇总数值核对，不确认建设其他费明细、取费依据或来源工作稿。')
