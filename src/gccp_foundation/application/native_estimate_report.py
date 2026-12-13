"""Offline review of displayed fee rates and resource price sources."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

from .native_estimate_review import FEES, BASES, changes, flat, money, numeric, previous_review, require
from .native_price import SUMMARY_HEADER_VARIANTS

FORMULAS = {'E':'A+B+C+D', 'F':'A-A3+B+C+D+E', 'G':'A-A3+B+C+D+E+F',
            'H':'A-A3+B+C+D+E+F+G', 'I':'A+B+C+D+E+F+G+H'}
PERIOD = re.compile(r'(?<![0-9])([12][0-9]{3})年(0?[1-9]|1[0-2])月')


def rate_checks(unit):
    fees = {r[1]:r for r in flat(unit['fees'],[FEES])}
    amounts = {key:money(row[6]) for key,row in fees.items()}
    bases = {r[0]:r[2] for r in flat(unit['fees'], [BASES])}
    equipment = money(bases['SBF'])
    rows = []
    for code, expression in FORMULAS.items():
        row = fees[code]
        rate = numeric(row[5])
        result = dict(unit=unit['path'], code=code, name=row[2], formula=row[3], rate=row[5],
                      displayed=row[6], status='unverified')
        if row[3] == expression and rate is not None and 0 <= rate <= 100:
            basis = sum(amounts[k] for k in expression.replace('-A3','').split('+'))
            if '-A3' in expression:
                basis -= equipment
            with localcontext() as ctx:
                ctx.prec = 48
                expected = (basis*rate/100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            result.update(basis=str(basis), expected=str(expected), difference=str(amounts[code]-expected),
                          status='matched' if amounts[code] == expected else 'different')
        rows.append(result)
    return rows


def assess(units, period=None):
    require(period is None or re.fullmatch(r'[12][0-9]{3}-(?:0[1-9]|1[0-2])',period), 'Expected YYYY-MM')
    fees, sources, blank, other_periods = [], {}, [], []
    rates = defaultdict(set)
    for u in units:
        for check in rate_checks(u):
            fees.append(check)
            rates[check['code']].add((check['formula'], numeric(check['rate'])))
        for i,r in enumerate(flat(u['prices'], SUMMARY_HEADER_VARIANTS)):
            label = r[8].strip()
            dates = PERIOD.findall(label)
            month = f'{dates[0][0]}-{int(dates[0][1]):02}' if len(dates)==1 else None
            entry = sources.setdefault(label,dict(source=label, month=month, count=0, displayed_amount=Decimal(0)))
            entry['count'] += 1
            if not r[7].strip():
                entry['displayed_amount'] = None
            elif entry['displayed_amount'] is not None:
                entry['displayed_amount'] += money(r[7])
            item = dict(unit=u['path'], row_path=f'/{i}', identity=r[:5], amount=r[7],
                        quantity=r[5],price=r[6],source=r[8],month=month)
            if not label:
                blank.append(item)
            elif month and period and month != period:
                other_periods.append(item)
    def rank(row):
        return -abs(money(row['amount'])) if row['amount'].strip() else 0
    ordered = sorted(sources.values(), key=lambda s:-abs(s['displayed_amount'] or 0))
    return dict(rate_checks=fees, rates_match=all(r['status']=='matched' for r in fees),
                rate_variations=[code for code,values in rates.items() if len(values)>1],
                sources=[dict(s,displayed_amount=str(s['displayed_amount']) if s['displayed_amount'] is not None else None)
                         for s in ordered],
                blank_sources=sorted(blank,key=rank), price_period=period,
                outside_period=sorted(other_periods,key=rank) if period else None)


def cost_components(unit):
    costs = {row[0]:money(row[2]) for row in flat(unit['fees'],[BASES]) if row[0] in ('ZJF','ZCF','SBF')}
    costs.update({r[1]:money(r[6]) for r in flat(unit['fees'],[FEES]) if r[1] in ('', *'BCDEFGHI')})
    return costs


def cost_changes(old, current):
    old_units = {tuple(u['path']):u for u in old['observations']}
    require(old_units.keys() == {tuple(u['path']) for u in current['observations']},
            'Cannot compare different unit scopes')
    delta = changes(old, current['observations'], current['parent'],current['review'])
    amounts = []
    for unit in current['observations']:
        prior = old_units[tuple(unit['path'])]
        a,b = cost_components(prior),cost_components(unit)
        part = {k:b[k]-a[k] for k in a if k}
        total = b['']-a['']
        amounts.append(dict(path=unit['path'], amount_delta=str(total), components={k:str(v) for k,v in part.items()},
                            unexplained=str(total-sum(part.values()))))
    gap = money(delta['amount_delta'])-sum(money(row['amount_delta']) for row in amounts)
    delta.update(amounts=amounts, parent_gap=str(gap),
                 reconciled=not gap and all(not money(u['unexplained']) for u in amounts))
    return delta


def check_plan(old, current, envelope, original):
    from .native_bootstrap import budget_rows_sha256
    from .native_quantity_plan import reviewed_plan
    from .native_readonly import unit_delta
    plan = envelope.get('data') if isinstance(envelope,dict) else None
    require(isinstance(plan,dict) and isinstance(plan.get('project_id'),str), 'Expected original reviewed plan')
    verified = reviewed_plan(original,envelope,plan['project_id'],old['sha256'])
    matches = [u for u in old['observations'] if budget_rows_sha256(u['budget']) == verified['budget_sha256']]
    require(len(matches) == 1, 'Original budget not uniquely represented in prior review')
    prior = matches[0]
    actual = next(u for u in current['observations'] if u['path']==prior['path'])
    delta = unit_delta(prior['budget'],actual['budget'])
    old_hashes = {tuple(u['path']):budget_rows_sha256(u['budget']) for u in old['observations']}
    other = [u['path'] for u in current['observations'] if u['path'] != prior['path']
             and budget_rows_sha256(u['budget']) != old_hashes[tuple(u['path'])]]
    return dict(unit=prior['path'], planned_cells=len(verified['cells']), observed_cells=delta.get('changed_cells'),
                target_matches=(budget_rows_sha256(actual['budget']) == verified['projected_sha256']
                                and delta.get('cells') == verified['cells']),
                other_budget_changes=other, quota_delta=verified['quota_delta'], receipt_verified=False)


def batch_plan(state, batch_id, baseline, current, *, expected_items=None):
    """Re-audit historical evidence only. No live identity refresh or save authorization."""
    from contextlib import closing
    import json
    from pathlib import Path
    from .native_cli import digest
    from .native_quantity_batch import audit_quantity_batch
    from .native_worker_support import Ledger

    require((state/'ledger.sqlite3').is_file(), 'Original ledger required')
    with closing(Ledger(state, read_only=True)) as ledger:
        def command(key):
            row = ledger.db.execute('SELECT project_id, phase, result FROM native_cli_commands WHERE command_id=?',
                                    (key,)).fetchone()
            require(row and row['phase']=='readback_verified', 'Completed quantity batch required')
            return row['project_id'],json.loads(row['result'])
        project, batch = command(batch_id)
        require(batch.get('status') == 'native_quantity_batch_verified_not_saved' and batch.get('projection_sha256')
                and batch.get('child_ids'), 'Expected a complete projected batch')
        meta = ledger.db.execute('SELECT metadata FROM projects WHERE project_id=?',(project,)).fetchone()
        require(meta and Path(json.loads(meta['metadata'])['workcopy_path']) == Path(baseline['document']),
                'Batch belongs to another workcopy')
        def data(key):
            return ledger.read_evidence(key,project)['data']
        plan = data(batch['plan_evidence_id'])['projection']
        if expected_items is not None:
            require(plan['request']['items'] == expected_items, 'Different reviewed quantity sequence')
        first_id, first = command(batch['child_ids'][0])
        last_id, last = command(batch['child_ids'][-1])
        require(first_id == last_id == project and last['evidence_id']==batch['evidence_id'], 'Wrong batch evidence')
        start = data(first['preflight_evidence_id'])['capture']
        end = data(last['evidence_id'])['capture']
    proof = audit_quantity_batch(state,project,batch_id,dict(status='ok',data=end))
    require(proof['status']=='quantity_evidence_verified' and proof['projection_sha256']==digest(plan)
            and proof['disk_sha256']==baseline['sha256'] and proof['final_sha256']==plan['projected_sha256'],
            'Original batch could not be reconciled with this baseline')
    result = check_plan(baseline,current,dict(status='ok',data=plan),dict(status='ok',data=start))
    result.update(receipt_verified=True, batch_id=batch_id, verified_steps=proof['verified_steps'])
    return result


def resource_checks(prior, actual, groups):
    """Compare like-for-like displayed quantities. Missing or split identities stay unverified."""
    def index(unit):
        data = defaultdict(list)
        for r in flat(unit['prices'], SUMMARY_HEADER_VARIANTS):
            data[tuple(r[:5])].append(r)
        return data

    left, right = index(prior), index(actual)
    checks = []
    for group in groups:
        key = tuple(group[k] for k in ('code','kind','name','specification','unit'))
        old, new = left[key], right[key]
        expected = numeric(group['quantity'])
        before = numeric(old[0][5]) if len(old)==1 else (None if old else Decimal(0))
        after = numeric(new[0][5]) if len(new)==1 else None
        observed = after-before if before is not None and after is not None else None
        state = 'unverified' if observed is None or expected is None else (
            'matched' if expected == observed else 'different')
        checks.append(dict(identity=list(key), expected=group['quantity'], paths=[r['path'] for r in group['uses']],
                           observed=str(observed) if observed is not None else None, status=state,
                           market_prices=group['market_prices'], price_conflict=group['price_conflict']))
    return checks


def match_section(proof, baseline, current):
    from .native_bootstrap import budget_rows_sha256
    plan = proof['plan']
    require(proof['complete'] and plan['scope']['disk'] == baseline['sha256'],
            'Insertion batch is incomplete or uses another disk baseline')
    hashes = {tuple(u['path']):budget_rows_sha256(u['budget']) for u in baseline['observations']}
    matches = [u for u in baseline['observations']
               if hashes[tuple(u['path'])] == plan['scope']['view']['budget_sha256']]
    require(len(matches)==1, 'Expected a unique original unit budget for these insertions')
    prior, = matches
    target, = [u for u in current['observations'] if u['path']==prior['path']]
    other = [u['path'] for u in current['observations'] if u is not target
             and budget_rows_sha256(u['budget']) != hashes[tuple(u['path'])]]
    totals = defaultdict(Decimal)
    for item, step in zip(plan['items'], proof['verified'], strict=True):
        totals[tuple(item.get('section',plan['section']))] += money(step['budget_delta'])
    review = proof['resource_review']
    return dict(kind='section_insert', unit=target['path'], batch_id=plan['command_id'],
                verified_steps=len(proof['verified']), receipt_verified=True,
                target_matches=budget_rows_sha256(target['budget']) == proof['budget_sha256'],
                other_budget_changes=other, quota_delta=proof['budget_delta'],
                sections=[dict(path=list(k),amount=str(v)) for k,v in totals.items()],
                resource_checks=resource_checks(prior,target,review['groups']), resource_flags=review['review'],
                main_usage_review=proof.get('main_usage_review', []))


def section_plan(state, section_id, baseline, current, *, expected_items=None):
    from contextlib import closing
    from pathlib import Path
    import json
    from .native_section_run import section_status
    from .native_worker_support import Ledger

    require((state/'ledger.sqlite3').is_file(), 'Original ledger required')
    with closing(Ledger(state, read_only=True)) as ledger:
        ledger.db.execute('BEGIN')
        row = ledger.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?',(section_id,)).fetchone()
        require(row and row['phase']=='readback_verified', 'Completed insertion batch required')
        meta = ledger.db.execute('SELECT metadata FROM projects WHERE project_id=?',(row['project_id'],)).fetchone()
        require(meta and Path(json.loads(meta['metadata'])['workcopy_path']) == Path(baseline['document']),
                'Insertion belongs to another workcopy')
        proof = section_status(ledger,dict(row,result=json.loads(row['result'])))
    if expected_items is not None:
        items = [dict(section=i.get('section', proof['plan']['section']), vendor_id=i['vendor_id'],
                      expect_unit=i['candidate']['unit'], item_label=i['item_label'], quantity=i['quantity'])
                 for i in proof['plan']['items']]
        require(items == expected_items, 'Different reviewed insertion sequence')
    return match_section(proof,baseline,current)


def delta_lines(delta, plan):
    labels = [('ZJF','直接费'), ('ZCF','主材费'), ('SBF','设备费'), ('B','安全生产标准化措施费'),
              ('C','施工垃圾场外运输和消纳费'), ('D','不可精确计量措施项目费'), ('E','零星工程费'),
              ('F','现场管理费'), ('G','企业管理费'), ('H','利润'), ('I','增值税')]
    lines = ['', '## 造价变化', '', f"工程造价变化 {delta['amount_delta']} 元，"
             f"上级变化与各单位变化之和相差 {delta['parent_gap']} 元。"]
    if plan and plan.get('kind') == 'section_insert':
        lines += ['', f"套项批次 {cell(plan['batch_id'])} 已核验 {plan['verified_steps']} 项历史回执，"
                  f"目标预算与批末{'一致' if plan['target_matches'] else '不一致'}，"
                  f"其他预算变化 {len(plan['other_budget_changes'])} 个。", '',
                  f"新增定额合价 {plan['quota_delta']} 元，工程造价变化按费用汇总另核。"]
        lines.extend(f"- {cell(' / '.join(s['path']))} 新增 {s['amount']} 元" for s in plan['sections'])
        checks = plan['resource_checks']
        lines += ['', f"新增工料机与汇总数量变化一致 {sum(c['status']=='matched' for c in checks)}/{len(checks)} 组，"
                  f"定额明细待复核 {len(plan['resource_flags'])} 行，"
                  f"主材含量另核 {len(plan.get('main_usage_review', []))} 处。"]
        for c in checks:
            if c['status']!='matched' or c['price_conflict'] or any(numeric(p)==0 for p in c['market_prices']):
                lines.append(f"- {cell(' '.join(c['identity']))}，明细增量 {c['expected'] or '待核'}，"
                             f"汇总增量 {c['observed'] or '待核'}，明细市场价 {'、'.join(c['market_prices']) or '待核'}")
    elif plan:
        lines += ['', f"目标预算与重算计划{'一致' if plan['target_matches'] else '不一致'}，"
                  f"计划 {plan['planned_cells']} 格，读回 {plan['observed_cells']} 格，"
                  f"其他预算变化 {len(plan['other_budget_changes'])} 个。"]
        lines += ['', f"批次 {cell(plan['batch_id'])} 的 {plan['verified_steps']} 步历史回执均已核验。"
                  if plan['receipt_verified'] else '仅核对快照，未验证写入回执。']
    for unit in delta['amounts']:
        title = cell(' / '.join(unit['path']))
        lines += ['', f"### {title}（{unit['amount_delta']} 元）", '']
        lines += [f"- {label} {unit['components'][code]} 元" for code,label in labels
                  if money(unit['components'][code])]
        if money(unit['unexplained']):
            lines.append(f"- 未解释差额 {unit['unexplained']} 元")
        diff = next((u for u in delta['units'] if u['path']==unit['path']),None)
        if diff:
            if diff['changed_fee_settings']:
                lines.append('- 取费设置变化，核对 '+cell('、'.join(diff['changed_fee_settings'])))
            count = diff['resource_changes'].get('quantity',0)
            attention = [r for r in diff['price_rows'] if r['kind'] not in ('quantity','format_only')]
            lines.append(f"- 资源数量变化 {count} 组，价格、来源、属性或其他待复核变化 {len(attention)} 组")
            for r in attention:
                lines.append('- 复核 '+cell(' '.join(r['identity'])))
            for r in [p for p in diff['price_rows'] if p['kind']=='quantity'][:5]:
                lines.append(f"- {cell(' '.join(r['identity']))}，数量 {cell(r['before'][0][0])} → "
                             f"{cell(r['after'][0][0])}，显示合价变化 {r['display_delta']} 元")
    return lines


def report_snapshot(file, period, compare_with=None, plan=None, plan_snapshot=None, state=None, batch_id=None,
                    section_id=None, *, template_review=False):
    require((state is None and batch_id is None and section_id is None)
            or (state and bool(batch_id) != bool(section_id) and compare_with and not plan),
            'Provide --state, --compare-with and exactly one of --batch-id or --section-id')
    require(bool(plan) == bool(plan_snapshot) and (not plan or compare_with),
            'Provide --compare-with and both original plan inputs for offline plan checks')
    old = previous_review(file)
    from .native_estimate_prices import price_scope
    result = dict(old['review'], **assess(old['observations'], period), document=old['document'],
                  price_targets=price_scope(old['observations']),
                  snapshot_sha256=old['sha256'], live_revalidated=False, business_dispatches=0, save_dispatches=0)
    baseline = None
    if compare_with:
        baseline = previous_review(compare_with)
        require(baseline['document'] == old['document'], 'Compare only reviews of the same document path')
        result['comparison'] = cost_changes(baseline,old)
        if batch_id:
            result['plan_check'] = batch_plan(state,batch_id,baseline,old)
        if section_id:
            result['plan_check'] = section_plan(state,section_id,baseline,old)
        if plan:
            from gccp_foundation.domain.json_values import loads
            result['plan_check'] = check_plan(baseline,old,loads(plan.read_text(encoding='utf-8-sig')),
                                              loads(plan_snapshot.read_text(encoding='utf-8-sig')))
    if template_review:
        from .native_template_review import template_inventory
        result['template_review'] = template_inventory(old, baseline)
    result['markdown'] = brief(result)
    return result


def cell(text):
    return re.sub(r'[\x00-\x1f]+', ' ', str(text)).replace('\\','\\\\').replace('|','\\|').replace(
        '<','&lt;').replace('>','&gt;').replace('[','\\[').replace(']','\\]')


def brief(result):
    lines = ['# 概算核对记录','', '工程文件 SHA256 `'+result['snapshot_sha256']+'`','',
             '按存档快照复核，金额单位为元。未重新访问现场。','',
             f"原厂工程合计 {result['project_amount']}，磁盘概要 {result['archive_amount']}。",
             '总额和分项勾稽'+('一致。' if result['totals_match'] else '有差异，需复核。'),
             f"E 至 I 共 {len(result['rate_checks'])} 项显示费率试算"+('一致。' if result['rates_match'] else '存在差异或未支持的公式。'),
             '', '| 单位 | 预算书 | 主材费基数 | 利润 | 增值税 | 工程造价 | 汇总显示合计减 A |',
             '| --- | ---: | ---: | ---: | ---: | ---: | ---: |']
    findings = []
    for u in result['units']:
        name = cell(u['path'][-1])
        lines.append('| '+' | '.join([name]+[u[k] or '未显示完整' for k in ('budget_amount','main_basis','profit','tax',
                      'amount','display_sum_minus_A')])+' |')
        for r in u['budget_review']:
            v = r['row']
            label = '有量缺价' if r['reason']=='missing_unit_price' else '字段需核对'
            findings.append(f"{name} 预算 {r['path']} {cell(v[0])} {cell(v[2])}，{cell(v[6])} {cell(v[3])}，{label}")
        for d in u['discrepancies']:
            findings.append(f"{name} {cell(d['field'])} 差 {d['difference']} 元")
    for d in result['totals_discrepancies']:
        findings.append(f"{cell(d['field'])} 差 {d['difference']} 元")
    for r in result['rate_checks']:
        if r['status']!='matched':
            findings.append(f"{cell(r['unit'][-1])} {r['code']} {cell(r['name'])} 费率或公式需复核")
    for code in result['rate_variations']:
        findings.append(f"不同单位的 {code} 费率或基数公式不同")
    for r in result['market_review']:
        findings.append(f"{cell(r['unit_path'][-1])} 汇总 {r['row_path']} {cell(r['row'][2])} 数量、市场价或合价需复核")
    for t in result.get('price_targets',[]):
        if t['target'][1]!='主':
            continue
        label = cell(t['unit'][-1]+' '+t['row_path']+' '+t['target'][2])
        if 'multiple_quota_identities' in t['flags']:
            findings.append(label+' 汇总了不同定额且缺少规格，先核实各处规格，暂不整行取价')
        elif t['flags']:
            findings.append(label+' 暂不取价，核对规格、数量、汇总身份和锁定状态')
        for d in t['uses']:
            if d['quota_path']:
                findings.append(label+' 来自 '+cell(' / '.join(d['section'])+' '+d['code']+' '+d['name'])
                                +'，数量 '+cell(d['quantity']+t['target'][4]))
    for r in result['price_conflicts']+result['source_variations']:
        desc = '，'.join(cell(u['unit_path'][-1])+' '+cell(u['price'])+' 元（'+cell(u['source'])+'）' for u in r['uses'])
        findings.append(cell(' '.join(r['identity']))+'，'+desc)
    lines += ['', '汇总显示合计与费用表 A 可能使用不同精度或口径。差额仅供追溯。']
    if 'comparison' in result:
        lines += delta_lines(result['comparison'], result.get('plan_check'))
    if 'template_review' in result:
        from .native_template_review import template_lines
        lines += template_lines(result['template_review'], cell)
    lines += ['', '## 待复核', '']
    lines += ['- '+d for d in findings] or ['本次检查范围内没有上述提示。']
    lines += ['', '## 价源', '', '空白来源、跨期或同料异价均需结合批准的取价口径复核。不自动改价。']
    groups = [('来源空白',result['blank_sources'])]
    if result['price_period']:
        groups.append(('来源年月与 '+result['price_period']+' 不同', result['outside_period']))
    for title,rows in groups:
        lines += ['', f'### {title}（{len(rows)} 行）', '']
        for r in rows:
            lines.append(f"- {cell(r['unit'][-1])} {r['row_path']} {cell(' '.join(r['identity']))}，"
                         f"显示合价 {cell(r['amount']) or '未显示'} {cell(r['source'])}".rstrip())
    return '\n'.join(lines)+'\n'
