"""Offline, read-only verification of a single BJ2025 archive against its native save and reopen receipts."""
import argparse
import hashlib
import io
import zipfile
import json
from pathlib import Path
from .native_estimate_review import require, previous_review, flat, FEES, money, numeric, check_view
from .native_readonly import table_content

BUDGET = '编码 类别 名称 单位 工程量表达式 含量 工程量 单价 合价 全费合价 单位指标 汇总类别 备注'.split()
PRICES = '编码 类别 名称 规格型号 单位 数量 市场价 市场价合计 价格来源 市场价锁定 输出标记 产地 厂家 品牌 送达地点 质量等级 供货时间 备注'.split()
MEASURES = '序号 类别 名称 单位 计算基数/指标单价 费率(%) 工程量 单价 合价 最低限价 全费合价 单位指标 取费专业 汇总类别 措施类别 备注'.split()


def load(path):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj)==len(pairs),'Duplicate receipt field')
        return obj
    require(path.stat().st_size <= 64<<20, 'Oversized receipt')
    return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique)


def tree(frame, headers):
    matches = [t for t in frame['tables'] if t['headers']==headers]
    require(len(matches)==1 and matches[0]['complete'] and matches[0]['root_rows']==1,'Incomplete tree')
    nodes, stack = {}, []
    for row in matches[0]['rows']:
        path, depth, v = row['row_path_session_only'], row['depth'], row['values']
        parent, _, index = path.rpartition('/')
        require(path not in nodes and len(v)==len(headers) and all(isinstance(s,str) for s in v)
                and type(depth) is int and 0<=depth<=len(stack) and
                (parent==stack[depth-1] if depth else path=='/0' and not nodes), 'Tree identity changed')
        stack[depth:] = [path]
        if parent:
            siblings = nodes[parent]['children']
            require(index==str(len(siblings)), 'Tree sibling gap')
            siblings.append(path)
        nodes[path] = dict(v=v, children=[], parent=parent)
    require(nodes,'No native rows')
    return nodes


def check_budget(frame, unit):
    nodes = tree(frame,BUDGET)
    groups, items, paths = {}, {}, {}
    for key,g in unit.data['groups'].items():
        names = tuple(unit.data['groups'][int(i)]['name'] for i in g['path'].split('\\'))
        require(names not in groups, 'Ambiguous archive section')
        groups[names]=key
    for key,row in unit.data['items'].items():
        require(row['code'] not in items,'Duplicate quota needs explicit item mapping')
        items[row['code']]=key
    mains,owners={},{}
    for lid,link in unit.model['links'].items():
        res=unit.data['resources'][link['resource']]
        if res['category']!=5:
            continue
        identity=(link['item'],res['code'],res['name'],res['unit'])
        require(identity not in mains and not link['fixed'] and not link['factor_expr'],
                'Ambiguous, fixed or factor-based main material')
        mains[identity]=(lid,link,res)
    separate=bool(mains)
    total = unit.baseline.calc
    for path,node in nodes.items():
        v = node['v']
        if v[1]=='主':
            identity=(owners.get(node['parent']),v[0],v[2],v[3])
            require(identity in mains and not node['children'],'Unknown or misplaced main material')
            lid,link,res=mains.pop(identity)
            # Only exact-cent independent mains are in this evidence profile.
            # No inference of the vendor's rounding rule for sub-cent or tie inputs.
            amount=total['links'][lid]['amount']
            require(amount*100==int(amount*100) and numeric(v[5])==link['usage']
                    and numeric(v[6])==unit.baseline.quantities[lid]
                    and numeric(v[7])==res['price'] and money(v[8])==amount,
                    'Main material usage, quantity, price or amount differs')
            continue
        require(not node['parent'] or node['parent'] in paths,'Quota may only own independent mains')
        parent = paths.get(node['parent'],())
        if not v[0]:
            names = parent+(v[2],)
            require(names in groups and v[1]==('部' if parent else ''),'Unknown native section')
            gid = groups.pop(names)
            require(money(v[8])==total['groups'][gid][200]+(0 if separate else total['groups'][gid][205]), 'Section amount differs')
            paths[path]=names
        else:
            require(v[0] in items and (separate or v[1]=='定' and not node['children']),'Unknown or duplicate quota')
            key = items.pop(v[0])
            row, calc = unit.data['items'][key],total['items'][key]
            if separate:
                kind='补' if row.get('source_code') is None and row['code'].startswith('补-') else '定'
                require(v[1]==kind and (v[12] or '')==(row.get('inspection_note') or ''),
                        'Quota class or purpose changed')
                owners[path]=key
            group = unit.data['groups'][row['group']]
            expected = tuple(unit.data['groups'][int(i)]['name'] for i in group['path'].split('\\'))
            require(parent==expected and v[2:4]==[row['name'],row['unit']] and numeric(v[6])==row['qty']
                    and money(v[7])==calc['rate'] and money(v[8])==calc['base' if separate else 'total'], 'Quota or parent differs')
    require(not groups and not items and not mains,'Missing archive section or quota')
    return len(nodes)


def measure_paths(nodes, unit, categories, *, category_column=14):
    """The native view wraps stored rows in five display-only groups. Match every path, including zeros."""
    safety = ('措施项目','安全生产标准化措施费')
    groups = {4:safety+('管理目标等级（绿色）对应的《图集》标准内项目措施费',),
              7:safety+('特殊安全生产标准化措施费',), 6:('措施项目','其他总价措施')}
    wrappers = {('措施项目',), safety, *groups.values()}
    expected = {}
    for i, row in unit.data['measures'].items():
        names, seen, j = (), set(), i
        while j is not None:
            require(j not in seen, 'Cyclic measure')
            seen.add(j)
            current = unit.data['measures'][j]
            require(current['kind']==row['kind'] and current['kind'] in groups, 'Unsupported measure kind')
            names = (current['name'] or '',) + names
            j = current['parent']
        path = groups[row['kind']] + names
        require(path not in expected and path not in wrappers,'Duplicate measure path')
        expected[path] = (categories[row['code']] if row['code'] is not None else '',
                          unit.baseline.calc['measures'][i])
    paths = {}
    for k,node in nodes.items():
        v = node['v']
        path = paths.get(node['parent'],()) + (v[2],)
        paths[k] = path
        if path in wrappers:
            require(node['children'] and not v[4] and not v[5], 'Unexpected wrapper rate')
            wrappers.remove(path)
        else:
            require(path in expected and expected.pop(path)==(v[category_column],money(v[8])),
                    'Measure path, category or value differs')
    require(not expected and not wrappers, 'Missing measures or display groups')


def check_values(observation, measures, unit, categories):
    active = {r['resource'] for r in unit.model['links'].values()}
    resources = {unit.data['resources'][k]['code']:k for k in active}
    require(len(resources)==len(active),'Ambiguous native resource code')
    prices = flat(observation['prices'],[PRICES])
    for v in prices:
        require(v[0] in resources, 'Missing or duplicate resource')
        k = resources.pop(v[0])
        row = unit.data['resources'][k]
        qty, amount = unit.baseline.rolled[k]
        category = {1:'人',2:'材',3:'机',5:'主'}.get(row['category'])
        require(v[1:5]==[category,row['name'],row['spec'] or '',row['unit']] and
                numeric(v[5])==qty and numeric(v[6])==row['price'] and money(v[7])==amount,
                'Resource identity, quantity, price or amount differs')
    require(not resources,'Omitted native resource')
    fees = flat(observation['fees'],[FEES])
    require(len(fees)==len(unit.data['fees']),'Fee count differs')
    for v,(i,f) in zip(fees,unit.data['fees'].items(),strict=True):
        require((v[1] or 'TOTAL')==f['key'] and v[2]==f['name'] and v[3]==f['expr']
                and numeric(v[5])==(f['percent'] or 0) and money(v[6])==unit.baseline.calc['fees'][i]['amount'],
                'Native fee, expression or rate differs')
    return dict(resources=len(prices),fees=len(fees),**measure_values(measures,unit,categories))


def measure_values(measures,unit,categories):
    from .native_measure_edit import TRIAL_HEADERS
    layouts = [t['headers'] for t in measures['tables'] if '措施类别' in t['headers']]
    require(len(layouts)==1 and layouts[0] in (MEASURES,TRIAL_HEADERS),'Unknown or duplicate measure view')
    layout, = layouts
    rates = {}
    for r in unit.model['rates'].values():
        if r['expr']:
            k = r['measure']
            name = unit.data['measures'][k]['name']
            require(name and name not in rates,'Ambiguous native measure')
            rates[name]=(r['expr'],r['percent'],unit.baseline.calc['measures'][k])
    count = len(rates)
    nodes = tree(measures, layout)
    measure_paths(nodes,unit,categories,category_column=layout.index('措施类别'))
    if layout==TRIAL_HEADERS:
        check_comprehensive(nodes)
    for node in nodes.values():
        v = node['v']
        if node['children']:
            require(not v[4] and money(v[8])==sum(money(nodes[p]['v'][8]) for p in node['children']),
                    'Measure subtotal differs')
        elif v[4]:
            require(v[2] in rates and v[3]=='项' and numeric(v[6])==1 and money(v[7])==money(v[8])
                    and rates.pop(v[2])==(v[4],numeric(v[5]),money(v[8])), 'Measure leaf differs')
        else:
            require(not v[5] and money(v[8])==0,'Unknown measure rate or amount')
    require(not rates,'Omitted measure leaf')
    return dict(measure_nodes=len(nodes), rate_leaves=count)


def check_comprehensive(nodes):
    for node in nodes.values():
        v=node['v']
        require(money(v[11])==money(v[8]), 'Comprehensive measure amount drift')
        require((not v[7] and not v[10]) or money(v[7])==money(v[10]),'Comprehensive unit price drift')


def profile_observation(frame,profile):
    """Keep the document configuration distinct from the visible profile on each branch."""
    from .native_measure_edit import TRIAL_HEADERS,measure_rows
    matches = [t for t in frame['tables'] if '措施类别' in t['headers']]
    require(len(matches)==1 and matches[0]['headers'] in (MEASURES,TRIAL_HEADERS),'Unknown profile layout')
    headers=matches[0]['headers']
    rows=measure_rows(frame,trial18=headers==TRIAL_HEADERS)
    expected={'/0/0':'安全生产标准化措施费','/0/0/0':'管理目标等级（绿色）对应的《图集》标准内项目措施费',
              '/0/0/1':'特殊安全生产标准化措施费','/0/1':'其他总价措施'}
    seen={}
    for k,name in expected.items():
        require(k in rows and rows[k][2]==name,'Unexpected native branch')
        seen[k]=rows[k][headers.index('取费专业')]
    mismatches=[k for k,v in seen.items() if v and v!=profile['family']]
    return dict(archive_family=profile['family'],displayed=seen,
                blank=[k for k,v in seen.items() if not v],contradictions=mismatches,
                visible_match=all(v==profile['family'] for v in seen.values()),professional_approval=False)


def compare_columns(before, reopened):
    """Compare post-setter 18-column receipt to later 16-column read. No column rewriting."""
    from .native_measure_edit import TRIAL_HEADERS, measure_rows
    require(int(before['created_filetime'])<int(reopened['created_filetime']),
            'A later reopen process is required')
    old = measure_rows(before,trial18=True)
    new = measure_rows(reopened)
    check_comprehensive(tree(before,TRIAL_HEADERS))
    tree(reopened,MEASURES)
    require(list(old)==list(new), 'Measure tree or order changed')
    differences, lost = [], []
    for path,v in old.items():
        for i,key in enumerate(MEASURES):
            a,b = v[TRIAL_HEADERS.index(key)],new[path][i]
            if a==b:
                continue
            if (key=='取费专业' and a in ('市政工程','安装工程') and b=='' and
                    path in ('/0/0','/0/0/0','/0/0/1','/0/1')):
                lost.append(dict(path=path,before=a,reopened=b))
            else:
                differences.append(dict(path=path,field=key,before=a,reopened=b))
    return dict(rows=len(old),common_cells=len(old)*len(MEASURES),unexplained=differences,
                blank_profiles=lost,missing_columns=[k for k in TRIAL_HEADERS if k not in MEASURES],
                all_common_fields_equal=not (differences or lost),professional_approval=False,
                native_write_authorized=False)


def check_chain(saved, records, budget):
    require(saved['status']=='native_project_save_verified' and type(saved['save_dispatches']) is int
            and saved['save_dispatches']==1 and
            saved['command_id'] and len(records)==len(saved['ipc_records'])==3, 'Unverified save')
    identities = set()
    for r,(op,count) in zip(records,[('save.check',0),('save',1),('inspect',0)],strict=True):
        q,c = r['request'],r['receipt']
        require(r['operation']==q['operation']==op and q['command_id']==saved['command_id'] and
                r['pid']==q['pid']==c['pid'] and str(q['created_filetime'])==str(c['created_filetime'])
                and c['status']=='observed' and c['callback_on_app_thread'] is True and
                q['nonce']==c['nonce'] and type(c['business_dispatches']) is int and c['business_dispatches']==count,'Save chain mismatch')
        identities.add((c['pid'],int(c['created_filetime'])))
        if count:
            require(c['enabled_save_action_count']==1 and c['save_action_name']=='ToolbarSave','Save not unique')
        else:
            require(all(t['complete'] for t in c['tables']) and table_content(c)==table_content(budget),
                    'Saved budget or resource table differs on reopen')
    require(len(identities)==1 and next(iter(identities))[1]<int(budget['created_filetime']),
            'Fresh process after save required')
    return next(iter(identities))[0]


def verify_root(receipt, archive, path, parent, identity):
    from .native_investment_review import investment_summary
    data = receipt['data']
    require(receipt['status']=='ok' and data['business_dispatches']==0 and
            data['capabilities']['write'] is False and data['sha256']==archive.sha256 and
            data['file_id']==identity['file_id'] and data['document']==identity['document'],
            'Root read is not bound to this reopened copy')
    frame = data['capture']
    process = identity['parent']
    require((frame['pid'],frame['created_filetime'])==(process['pid'],process['created_filetime']),
            'Root from another process')
    from .native_investment_review import HEADERS
    expanded=any(row['row_path_session_only']=='/0/0/0' for table in frame['tables']
                 if table['headers']==HEADERS for row in table['rows'])
    amounts=None
    if expanded:
        require(len(archive.units)==1 and len(identity['observations'])==1,'Single-unit evidence required')
        uid,=archive.units
        name=archive.names[uid]
        require(identity['observations'][0]['path']==[*path,name] and
                archive.units[uid].baseline.calc['total']==parent,'Expanded unit identity differs')
        amounts={name:parent}
    result = investment_summary(frame,data['format'],sibling_amounts=amounts)
    require(result['summary_numeric_match'] and path[:-1]==[result['project']] and
            list(result['children'])==[path[-1]] and money(result['children'][path[-1]])==parent,
            'Unknown additional child or mismatched parent')
    expected = archive.rules.calculate(parent)['values']
    require(all(money(v)==expected[k] for k,v in result['amounts'].items()),
            'Project summary differs from stored model')
    return result


def verify(archive, save, records, review, measure, root=None, *, inspection=False):
    from litecost.project import Project
    p = Project.open(archive,transfer_inspection=True) if inspection else Project.open(archive)
    require(len(p.units)==1 and p.rules and not p.errors and not p.warning,'Unsupported archive')
    u, = p.units.values()
    data = previous_review(review)
    bundle = data.get('fee_capture')
    if measure is None:
        require(bundle and root is None, 'Require --fee-transfer-review or separate measure receipt')
        from .native_fee_capture import measure_context
        require(bundle['business_dispatches']==bundle['save_dispatches']==0 and
                bundle['restored_budget_verified'] is True and
                bundle['measure_context']==measure_context(bundle['measures']), 'Inconsistent fee bundle')
        expense = bundle['other']
        check_view(expense,data['observations'][0]['path'][:1],'建设其他费')
        require(expense['status']=='observed' and expense['business_dispatches']==0 and
                expense['callback_on_app_thread'] is True and not expense.get('active_menu_actions') and
                (expense['pid'],expense['created_filetime'])==(data['parent']['pid'],data['parent']['created_filetime'])
                and expense['tables'] and all(t['complete'] for t in expense['tables'])
                and any(t['rows'] for t in expense['tables']), 'Inconsistent other expenses observation')
        m = dict(status='ok',data=dict(data,capture=bundle['measures']))
        root_receipt = dict(status='ok',data=dict(data,capture=bundle['summary']))
    else:
        m = load(measure)
        root_receipt = load(root) if root else None
    s = load(save)
    require(s['status']==m['status']=='ok','Invalid receipt status')
    saved,other = s['data'],m['data']
    require(data['sha256']==other['sha256']==saved['sha256']==p.sha256 and
            data['file_id']==other['file_id'] and other['document']==data['document']
            and other['capabilities']['write'] is False and other['business_dispatches']==0 and
            data['unit_count']==1,'Mixed documents or scopes')
    obs, = data['observations']
    b,c = obs['budget'], other['capture']
    check_view(c,obs['path'],'措施项目')
    require(obs['path'][-1]==p.names[u.id] and c['status']=='observed' and c['business_dispatches']==0
            and c['callback_on_app_thread'] is True and not c['active_menu_actions'] and
            all((f['pid'],f['created_filetime'])==(b['pid'],b['created_filetime'])
                for f in (c,obs['fees'],obs['prices'],data['parent'])), 'Mixed reopen processes')
    for file,ref in zip(records,saved['ipc_records'],strict=True):
        require(file.name==ref.replace(chr(92),'/').split('/')[-1], 'Unbound save receipt')
    previous = check_chain(saved,[load(f) for f in records],b)
    rows = check_budget(b,u)
    require(rows==saved['budget_rows'],'Budget row count differs')
    from litecost import measure_capacity, reader
    with archive.open('rb') as stream:
        raw = stream.read((128<<20)+1)
    require(hashlib.sha256(raw).hexdigest()==p.sha256, 'Archive changed during verification')
    member, = (reader.read_copy(raw,transfer_inspection=True) if inspection else reader.read_copy(raw))['units']
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        _,categories = measure_capacity.categories(z.read(member))
    counts = check_values(obs,c,u,categories)
    summary = data['review']
    parent = money(summary['project_amount'])
    require(not summary['units'][0]['discrepancies'] and
            all(e['field']=='ProjectAmount' for e in summary['totals_discrepancies']) and
            parent==u.baseline.calc['total'] and money(summary['archive_amount'])==p.overview and
            parent+p.other+p.third==p.overview,'Unexplained project difference')
    root_review = verify_root(root_receipt,p,obs['path'][:-1],parent,data) if root_receipt else None
    if measure is None:
        require(root_review==bundle['investment_review'] and bundle['construction_numeric_match'] is True,
                'Inconsistent root or parent summary')
    profile = {}
    if inspection:
        profile = dict(archive_fee_profile=u.data['fee_profile'],professional_approval=False,
                       profile_observation=profile_observation(c,u.data['fee_profile']))
    return dict(schema='gccp.native-transfer-evidence.v1',sha256=p.sha256,**profile,
                saved_pid=previous,reopened_pid=b['pid'],observed_save_dispatches=1,
                budget_nodes=rows,**counts,construction=str(parent), archive_other=str(p.other),
                archive_third=str(p.third), archive_investment=str(p.overview),
                legacy_totals_match=summary['totals_match'], root_observed=root_review is not None,
                root_review=root_review,
                source_equivalence_certified=False, business_dispatches=0,save_dispatches=0)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('archive','save','review','measure'):
        parser.add_argument(name,type=Path)
    parser.add_argument('records',nargs=3,type=Path)
    parser.add_argument('--inspection',action='store_true',help='Opt into relationship-checked variable-rate layout')
    parser.add_argument('--root',type=Path,help='Optional same-reopen read-open --tab 概算汇总')
    args = parser.parse_args()
    if str(args.measure)=='-':
        args.measure = None  # combined fee-transfer-review receipt
    print(json.dumps(verify(**vars(args)),indent=2))
