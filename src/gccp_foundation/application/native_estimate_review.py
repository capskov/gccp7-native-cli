"""Read-only reconciliation of sibling units using the host's own estimate and fee tables."""
from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import re

from .native_cli import Rejected
from .native_price import SUMMARY_HEADER_VARIANTS
from .native_quantity_batch import budget_snapshot
from .native_readonly import verify_selected_unit, validate_unit_paths, table_content, unit_delta

FEES = ['序号', '费用代号', '名称', '计算基数', '基数说明', '费率(%)', '金额', '费用类别', '备注', '输出']
BASES = ['费用代码', '费用名称', '费用金额']
TOTALS = ['序号|序号', '名称|名称', '项目造价(元)|项目造价(元)', '占造价百分比(%)|占造价百分比(%)',
          '工程规模\r\n(m2或m)|工程规模\r\n(m2或m)', '单位造价\r\n(元/m2或元/m)|单位造价\r\n(元/m2或元/m)',
          '预算书|预算书合计', '措施项目|措施项目合计', '措施项目|其中:安全生产标准化措施费',
          '措施项目|其中:施工垃圾场外运输和消纳费', '零星工程费|零星工程费', '现场管理费|现场管理费',
          '企业管理费|企业管理费', '增值税|增值税']
FORMULA = 'A+B+C+D+E+F+G+H+I'
NAMES = {'A':'人工费+材料费+施工机具使用费', 'A1':'其中：人工费', 'A2':'其中：施工机具使用费',
         'A3':'其中：工程设备费', 'B':'安全生产标准化措施费', 'C':'施工垃圾场外运输和消纳费',
         'D':'不可精确计量措施项目费', 'E':'零星工程费', 'F':'现场管理费', 'G':'企业管理费',
         'H':'利润', 'I':'增值税', '':'工程造价'}


def require(condition, detail):
    if not condition:
        raise Rejected('ESTIMATE_SCOPE_INVALID', detail)


def numeric(text):
    if isinstance(text, str) and re.fullmatch(r'-?(?:[0-9]{1,16}|[0-9]{1,3}(?:,[0-9]{3}){1,4})(?:\.[0-9]{1,20})?', text):
        return Decimal(text.replace(',', ''))
    return None


def money(text):
    value = numeric(text)
    require(value is not None and value == value.quantize(Decimal('0.01')), 'Expected an amount in cents')
    return value


def flat(frame, variants):
    matches = [t for t in frame['tables'] if t['headers'] in variants]
    require(len(matches) == 1, 'Expected one recognized native table')
    t = matches[0]
    require(t['complete'] and t['rows'] and t['root_rows'] == len(t['rows'])
            and all(r['depth'] == 0 and r['row_path_session_only'] == f'/{i}'
                    and len(r['values']) == len(t['headers']) and all(isinstance(v, str) for v in r['values'])
                    for i,r in enumerate(t['rows'])), 'Incomplete, reordered or malformed table')
    return [r['values'] for r in t['rows']]


def scope(frame):
    def selected_leaf(tree):
        paths=[r['path'] for r in tree['rows']]
        return any(2<=len(r['path'])<=12 and r['current'] and not any(
            len(path)>len(r['path']) and path[:len(r['path'])]==r['path'] for path in paths)
            for r in tree['rows'])
    trees = [tree for tree in frame['navigation_inventory']['trees'] if selected_leaf(tree)]
    require(len(trees) == 1 and trees[0]['complete'], 'Start on one unit budget in the full project tree')
    selected = [r['path'] for r in trees[0]['rows'] if r['current']]
    require(len(selected) == 1 and 2<=len(selected[0])<=12, 'Expected one selected unit')
    first = selected[0]
    paths = [r['path'] for r in trees[0]['rows']]
    units = [p for p in paths if len(p)==len(first) and p[:-1]==first[:-1]]
    validate_unit_paths(units)
    # Accept one complete ancestor chain and all immediate sibling units.
    # Other branches would invalidate the existing single-parent cost reconciliation.
    ancestors=[first[:i] for i in range(1,len(first))]
    require(len(units)<=7 and sorted(paths)==sorted([*ancestors,*units]),
            'Only one complete ancestor chain and 1-7 sibling units are supported')
    return [first] + [p for p in units if p != first]


def _active_view(frame, path, tab):
    verify_selected_unit(frame, path)
    selected = [item for item in frame['navigation_inventory']['tabs'] if item['text'] == tab]
    require(len(selected) == 1 and selected[0]['enabled'] and selected[0]['current'], 'Expected active tab ' + tab)


def _expand_resource_filter(frame, path, bridge, ctx, observe, verify_host, reserve):
    """Only recover a unique standard child filter, never a wrong unit or ambiguous snapshot."""
    _active_view(frame, path, '人材机汇总')
    root = ['所有人材机']
    trees = [tree for tree in frame['navigation_inventory']['trees']
             if any(row['path'] == root for row in tree['rows'])]
    if len(trees) != 1 or not trees[0].get('complete'):
        return frame, None  # check_view will reject the incomplete/ambiguous view
    rows = trees[0]['rows']
    current = [r['path'] for r in rows if r['current']]
    if len(current) != 1 or current[0] == root:
        return frame, None
    child = current[0]
    require(len(child) == 2 and child[:1] == root and child[1] in
            ('人工表', '材料表', '机械表', '设备表', '主材表')
            and sum(r['path'] == root for r in rows) == 1, 'Unknown resource filter')
    verify_selected_unit(frame, child)
    if len(bridge.records) + 2 + reserve > 48:
        raise Rejected('READ_SESSION_LIMIT', 'No room for a full resource readback and budget restoration')
    verify_host()
    nav = bridge.call('read.navigate', expected_target=dict(unit_path=root, tab='', ribbon=''))
    def safe(record):
        return (record.get('status') == 'observed' and record.get('pid') == ctx.pid
                and record.get('created_filetime') == ctx.created_filetime
                and record.get('callback_on_app_thread') is True and record.get('business_dispatches') == 0
                and not record.get('active_menu_actions'))
    require(safe(nav) and nav.get('application_selection_changed') is True
            and nav.get('selected_path') == root, 'Resource filter navigation not verified')
    fresh = observe(None)['capture']
    verify_host()
    require(safe(fresh), 'Unsafe resource readback')
    check_view(fresh, path, '人材机汇总')
    return fresh, child


def check_view(frame, path, tab):
    _active_view(frame, path, tab)
    if tab == '人材机汇总':
        verify_selected_unit(frame, ['所有人材机'])
        filters = [t for t in frame['navigation_inventory']['trees']
                   if any(r['path'] == ['所有人材机'] for r in t['rows'])]
        require(len(filters) == 1 and sum(bool(r['current']) for r in filters[0]['rows']) == 1,
                'Ambiguous resource filter')


def unit_values(budget, fees, prices):
    rows = budget_snapshot(budget)['rows']
    require(rows and rows[0]['row_path_session_only'] == '/0' and rows[0]['values'][2] == '整个项目'
            and all(r['row_path_session_only'].startswith('/0/') for r in rows[1:]), 'Full unit budget required')
    fee_rows = flat(fees, [FEES])
    basis_rows = flat(fees, [BASES])
    price_rows = flat(prices, SUMMARY_HEADER_VARIANTS)
    fee = {r[1]:money(r[6]) for r in fee_rows}
    require(len(fee) == len(fee_rows) and {r[1]:r[2] for r in fee_rows} == NAMES
            and next(r[3] for r in fee_rows if not r[1]) == FORMULA
            and next(r[3] for r in fee_rows if r[1] == 'A') == 'ZJF+ZCF+SBF', 'Unrecognized fee schedule')
    bases = {r[0]:r for r in basis_rows}
    needed = dict(ZJF='直接费', ZCF='主材费', SBF='设备费', CSXMHJ='措施项目合计', RGF='人工费',
                  JXF='机械费', AQSCBZHCSF='安全生产标准化措施费', SGLJCWYSF='施工垃圾场外运输和消纳费')
    require(len(bases) == len(basis_rows) and all(k in bases and bases[k][1] == v for k,v in needed.items()),
            'Fee bases are incomplete or ambiguous')
    values = {key:money(bases[key][2]) for key in needed}
    direct = money(rows[0]['values'][8])
    checks = []
    def check(name, left, right):
        if left != right:
            checks.append(dict(field=name, displayed=str(left), compared=str(right), difference=str(left-right)))
    check('预算书与直接费', direct, values['ZJF'])
    check('A', fee['A'], direct + values['ZCF'] + values['SBF'])
    for code,key in [('A1','RGF'),('A2','JXF'),('A3','SBF'),('B','AQSCBZHCSF'),('C','SGLJCWYSF')]:
        check(code, fee[code], values[key])
    measures = fee['B']+fee['C']+fee['D']
    check('措施项目合计', measures, values['CSXMHJ'])
    check('工程造价', fee[''], sum(fee[c] for c in 'ABCDEFGHI'))
    columns = {2:fee[''], 6:direct, 7:measures, 8:fee['B'], 9:fee['C'],
               10:fee['E'], 11:fee['F'], 12:fee['G'], 13:fee['I']}
    budget_review = []
    for row in rows:
        r = row['values']
        if r[1] in ('','部'):
            continue
        qty, price = numeric(r[6]), numeric(r[7])
        reason = None
        if r[1] not in ('定','换','主','补') or qty is None or qty < 0:
            reason = 'unclassified'
        elif qty > 0 and (not r[7].strip() or price == 0):
            reason = 'missing_unit_price'
        elif qty > 0 and (price is None or price < 0):
            reason = 'unclassified'
        if reason:
            budget_review.append(dict(path=row['row_path_session_only'], reason=reason, row=r))
    total = sum(money(row[7]) for row in price_rows) if all(r[7].strip() for r in price_rows) else None
    return columns, dict(amount=str(fee['']), budget_amount=str(direct), main_basis=str(values['ZCF']),
                         equipment_basis=str(values['SBF']), material_labor_machine=str(fee['A']),
                         resource_display_sum=str(total) if total is not None else None,
                         display_sum_minus_A=str(total-fee['A']) if total is not None else None,
                         profit=str(fee['H']), tax=str(fee['I']), discrepancies=checks, budget_review=budget_review,
                         budget_rows=len(rows), price_rows=len(price_rows), fee_rows=len(fee_rows)), price_rows


def prices_report(prices):
    groups = defaultdict(list)
    issues = []
    for path, rows in prices:
        for i,r in enumerate(rows):
            qty, price = numeric(r[5]), numeric(r[6])
            use = dict(unit_path=path, row_path=f'/{i}', quantity=r[5], price=r[6], source=r[8],
                       locked=r[9], output=r[10])
            if (qty is None or qty < 0 or not all(r[k].strip() for k in (0,1,2,4))
                    or r[9] not in ('true','false') or r[10] not in ('true','false')):
                issues.append(dict(reason='unclassified', row=r, **use))
            elif qty > 0:
                if not r[6].strip() or price == 0:
                    issues.append(dict(reason='missing_market_price', row=r, **use))
                elif price is None or price < 0:
                    issues.append(dict(reason='unclassified', row=r, **use))
                else:
                    groups[tuple(r[:5])].append(use)
                    if not r[7].strip():
                        issues.append(dict(reason='missing_display_total', row=r, **use))
    conflicts, sources = [], []
    for key,uses in groups.items():
        item = dict(identity=list(key), uses=uses)
        if len({numeric(u['price']) for u in uses}) > 1:
            conflicts.append(item)
        elif len({u['source'] for u in uses}) > 1:
            sources.append(item)
    return dict(positive_priced_identities=len(groups), price_conflicts=conflicts, source_variations=sources,
                market_review=issues)


def reconcile(units, parent, archive_total):
    rows = flat(parent, [TOTALS])
    require(all(not any(r) or r[1].strip() for r in rows), 'Unnamed totals row')
    indexed = {r[1]:r for r in rows if r[1]}
    require(len(indexed) == sum(bool(r[1]) for r in rows) == len(units)+1
            and set(indexed) == {'合计', *(u['path'][-1] for u in units)}, 'Unexpected or duplicate unit totals')
    results, prices, differences = [], [], []
    for unit in units:
        path = unit['path']
        cols, result, price_rows = unit_values(unit['budget'],unit['fees'],unit['prices'])
        for i,value in cols.items():
            parent_amount = money(indexed[path[-1]][i])
            if value != parent_amount:
                result['discrepancies'].append(dict(field=TOTALS[i], displayed=str(value), compared=str(parent_amount),
                                                    difference=str(value-parent_amount)))
        results.append(dict(path=path, **result))
        prices.append((path, price_rows))
    for i in (2,6,7,8,9,10,11,12,13):
        actual = money(indexed['合计'][i])
        expected = sum(money(r[i]) for name,r in indexed.items() if name != '合计')
        if actual != expected:
            differences.append(dict(field=TOTALS[i], displayed=str(actual), compared=str(expected),
                                    difference=str(actual-expected)))
    total = money(indexed['合计'][2])
    if total != archive_total:
        differences.append(dict(field='ProjectAmount', displayed=str(total), compared=str(archive_total),
                                difference=str(total-archive_total)))
    return dict(units=results, project_amount=str(total), archive_amount=str(archive_total),
                totals_discrepancies=differences, totals_match=not differences and not any(r['discrepancies'] for r in results),
                **prices_report(prices))



def archive_amount(overview):
    amounts = [s.partition('=')[2] for s in overview.splitlines() if s.startswith('ProjectAmount=')]
    require(len(amounts) == 1, 'Archive project amount is unavailable')
    return money(amounts[0])


def previous_review(file, document=None):
    """Only use a full, internally consistent result as a read-only comparison baseline."""
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), 'Duplicate reference keys')
        return obj

    def invalid(value):
        raise ValueError(value)

    try:
        # CLI timing metadata uses floating point. Native business cells must remain strings.
        envelope = json.loads(file.read_text(encoding='utf-8-sig'), object_pairs_hook=unique, parse_constant=invalid)
        old = envelope['data']
        require(envelope['status'] == 'ok' and old['capabilities'] == dict(read=True, estimate_review=True, write=False)
                and old['business_dispatches'] == old['save_dispatches'] == 0
                and isinstance(old['document'], str) and re.fullmatch('[a-f0-9]{64}',old['sha256'])
                and (document is None or Path(old['document']).resolve() == document),
                'Use a complete review of this document')
        units, parent = old['observations'], old['parent']
        paths = scope(units[0]['budget'])
        require(paths == [u['path'] for u in units] and len(paths) == old['unit_count'], 'Reference scope changed')
        for u in units:
            for key,tab in [('budget','预算书'), ('fees','费用汇总'), ('prices','人材机汇总')]:
                check_view(u[key], u['path'], tab)
        check_view(parent, paths[0][:-1], '造价分析')
        for frame in [parent] + [u[k] for u in units for k in ('budget','fees','prices')]:
            require(frame['status'] == 'observed' and frame['business_dispatches'] == 0
                    and frame['callback_on_app_thread'] is True and not frame.get('active_menu_actions')
                    and all(t['complete'] for t in frame['tables']), 'Invalid reference observations')
        require(old['review'] == reconcile(units, parent, archive_amount(old['format']['overview'])),
                'Reference report differs from source observations')
        return old
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, RecursionError) as exc:
        raise Rejected('ESTIMATE_REFERENCE_INVALID', 'Invalid previous review') from exc


def resource_change(key, before, after):
    item = dict(identity=list(key), before=before, after=after)
    if not before or not after:
        return dict(item, kind='added' if after else 'removed')
    if len(before) != 1 or len(after) != 1:
        return dict(item, kind='ambiguous')
    a,b = before[0],after[0]
    changed = [i for i,(x,y) in enumerate(zip(a,b,strict=True)) if x != y
               and not (i < 3 and numeric(x) is not None and numeric(x) == numeric(y))]
    if not changed:
        return dict(item, kind='format_only')
    if 1 in changed:
        kind = 'price'
    elif 3 in changed:
        kind = 'source'
    elif any(i > 3 for i in changed):
        kind = 'attributes'
    elif 0 in changed and all(numeric(v) is not None for v in a[:3]+b[:3]):
        kind = 'quantity'
    else:
        kind = 'amount_or_unknown'
    item.update(kind=kind, columns=[i+5 for i in changed])
    if a[2].strip() and b[2].strip():
        item['display_delta'] = str(money(b[2])-money(a[2]))
    return item


def changes(old, units, parent, report):
    previous = {tuple(u['path']):u for u in old['observations']}
    updated = []
    auxiliary = []
    for u in units:
        base = previous[tuple(u['path'])]
        # Resource detail follows the cursor. Compare it separately without
        # relaxing the full-view checks used for inline navigation.
        def budget_parts(frame):
            budget = budget_snapshot(frame)
            other = table_content(dict(tables=[t for t in frame['tables'] if t is not budget]))
            return (budget['headers'], budget['rows']), other
        left_budget, left_detail = budget_parts(base['budget'])
        right_budget, right_detail = budget_parts(u['budget'])
        if left_detail != right_detail:
            auxiliary.append(u['path'])
        changed = ['budget'] if left_budget != right_budget else []
        changed.extend(key for key in ('fees','prices') if table_content(u[key]) != table_content(base[key]))
        if not changed:
            continue
        old_prices, new_prices = (flat(frame['prices'], SUMMARY_HEADER_VARIANTS) for frame in (base,u))
        def index(rows):
            grouped = defaultdict(list)
            for r in rows:
                grouped[tuple(r[:5])].append(r[5:])
            return grouped
        left, right = index(old_prices), index(new_prices)
        prices = [resource_change(key,left[key],right[key])
                  for key in sorted(left.keys() | right.keys()) if sorted(left[key]) != sorted(right[key])]
        prices.sort(key=lambda r:-abs(money(r.get('display_delta','0'))))
        fee_rows = []
        for model in (FEES,BASES):
            key_index = 1 if model==FEES else 0
            a,b = ({r[key_index]:r for r in flat(f['fees'],[model])} for f in (base,u))
            for key in sorted(a.keys() | b.keys()):
                if a.get(key)!=b.get(key):
                    fee_rows.append(dict(table=model[0],code=key, before=a.get(key),after=b.get(key)))
        policy = [row['code'] for row in fee_rows if row['table']==FEES[0]
                  and (row['before'][3:6]!=row['after'][3:6] or row['before'][7:]!=row['after'][7:])]
        updated.append(dict(path=u['path'], changed_tables=changed, price_rows=prices,
                            resource_changes=dict(Counter(r['kind'] for r in prices)), fee_rows=fee_rows,
                            changed_fee_settings=policy,
                            budget=unit_delta(base['budget'], u['budget'])))
    return dict(previous_sha256=old['sha256'], units=updated, auxiliary_budget_tables_changed=auxiliary,
                parent_changed=table_content(parent) != table_content(old['parent']),
                amount_delta=str(money(report['project_amount']) - money(old['review']['project_amount'])))


def review(bridge, observe, verify_host, ctx, overview, previous=None):
    archive_total = archive_amount(overview)
    first = observe(None)['capture']
    paths = scope(first)
    check_view(first, paths[0], '预算书')
    budget_snapshot(first)
    # Up to two calls for each of 3*n visits, plus four for restoration.
    # Reserve the fallback reads before navigating, even with a cached baseline.
    if len(bridge.records) + 6 * len(paths) + 4 > 48:
        raise Rejected('READ_SESSION_LIMIT', 'Not enough calls to visit and restore every estimate view')
    units = [dict(path=p) for p in paths]
    units[0]['budget'] = first
    references = {}
    reads = []
    if previous:
        require(sorted(paths) == sorted(u['path'] for u in previous['observations']),
                'Project scope changed. Run a fresh estimate review')
        for old in previous['observations']:
            for key,tab in [('budget','预算书'), ('fees','费用汇总'), ('prices','人材机汇总')]:
                references[(tuple(old['path']),tab)] = table_content(old[key])
        references[(tuple(paths[0][:-1]),'造价分析')] = table_content(previous['parent'])

    def visit(path, tab, *, change_tab=False):
        target = dict(unit_path=[] if change_tab else path, tab=tab if change_tab else '', ribbon='')
        fingerprint = references.get((tuple(path),tab))
        if fingerprint and list(references.values()).count(fingerprint) == 1:
            target['compare_view'] = True
        nav = bridge.call('read.navigate', expected_target=target)
        require(nav.get('status') == 'observed' and nav.get('pid') == ctx.pid
                and nav.get('created_filetime') == ctx.created_filetime
                and nav.get('callback_on_app_thread') is True and nav.get('business_dispatches') == 0
                and nav.get('application_selection_changed') is True
                and (nav.get('selected_tab') == tab if change_tab else nav.get('selected_path') == path),
                'Navigation was not verified')
        inline = (target.get('compare_view') and nav.get('estimate_snapshot') is True
                  and not nav.get('active_menu_actions') and all(t['complete'] for t in nav['tables'])
                  and table_content(nav) == fingerprint)
        if inline:
            verify_host()
            frame = nav
        else:
            frame = observe(None)['capture']
        reads.append(dict(path=path, tab=tab, readback='inline_match' if inline else 'independent'))
        require(frame.get('status') == 'observed' and not frame.get('active_menu_actions'), 'Invalid readback')
        if tab == '人材机汇总':
            # Two calls per remaining visit plus four reserved for final restoration.
            reserve = 2 * (3 * len(paths) - len(reads)) + 4
            frame, child = _expand_resource_filter(frame, path, bridge, ctx, observe, verify_host, reserve)
            if child:
                reads[-1].update(filter_before=child, readback='independent')
        check_view(frame, path, tab)
        return frame

    for unit in units[1:]:
        unit['budget'] = visit(unit['path'], '预算书')
    for i,unit in enumerate(reversed(units)):
        unit['fees'] = visit(unit['path'], '费用汇总', change_tab=i==0)
    for i,unit in enumerate(units):
        unit['prices'] = visit(unit['path'], '人材机汇总', change_tab=i==0)
    parent = visit(paths[0][:-1], '造价分析')
    restored = observe(paths[0])['capture']
    verify_host()
    check_view(restored, paths[0], '预算书')
    require(scope(restored) == paths and budget_snapshot(first)['rows'] == budget_snapshot(restored)['rows'],
            'Initial budget or project tree changed during review')
    changed_identity = any(budget_snapshot(first)[k] != budget_snapshot(restored)[k]
                           for k in ('widget_id_session_only','model_id_session_only'))
    result = reconcile(units, parent, archive_total)
    from .native_estimate_report import assess, cost_changes
    from .native_estimate_prices import price_scope
    current = dict(observations=units,parent=parent,review=result)
    # Compatibility: retain legacy checks and their strict flags, expose the two scopes separately.
    scopes = dict(parent_path=paths[0][:-1], parent_construction=result['project_amount'],
                  archive_investment=result['archive_amount'], root_observed=False,
                  parent_rows_match=not any(r['discrepancies'] for r in result['units']) and
                  not any(r['field']!='ProjectAmount' for r in result['totals_discrepancies']),
                  unallocated_delta=str(archive_total-money(result['project_amount'])),
                  root_review_required=True)
    return dict(review=result, observations=units, parent=parent, restored_budget=paths[0], reads=reads,
                assessment=assess(units), price_targets=price_scope(units), budget_view_recreated=changed_identity,
                write_context_reusable=False,
                comparison=cost_changes(previous,current) if previous else None,
                amount_scopes=scopes, unit_count=len(units), save_dispatches=0)
