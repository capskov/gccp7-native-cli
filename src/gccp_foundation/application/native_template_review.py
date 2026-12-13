"""Compare displayed template prices and fee settings without changing the estimate."""
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP, localcontext

from .native_estimate_prices import material_uses
from .native_estimate_review import FEES, flat, numeric
from .native_price import SUMMARY_HEADER_VARIANTS
from .native_quantity_batch import budget_snapshot
from .native_worker_support import rows


def inventory(unit):
    prices = flat(unit['prices'], SUMMARY_HEADER_VARIANTS)
    uses = material_uses(unit)
    budget = rows(budget_snapshot(unit['budget']))
    # Budget children have no specification column. Do not guess which summary row owns them.
    keys = Counter((*v[:3], v[4]) for v in prices if v[1] == '主')
    materials = []
    sections = defaultdict(list)
    for i, v in enumerate(prices):
        if v[1] != '主':
            continue
        key = (*v[:3], v[4])
        detail = uses.get(key, [])
        qty, price = numeric(v[5]), numeric(v[6])
        flags = []
        if not v[3].strip():
            flags.append('missing_spec')
        if not v[8].strip():
            flags.append('missing_source')
        if v[9] != 'false' or v[10] != 'true':
            flags.append('locked_or_excluded')
        if price is None or price <= 0:
            flags.append('no_positive_price')
        if keys[key] != 1 or not all(x.strip() for x in key):
            trace = 'ambiguous'
        elif (not detail or qty is None or price is None
              or any(not d.get('quota_path') or not d.get('section') or not d.get('code')
                     or budget[d['quota_path'].rsplit('/', 1)[0]]['values'][1] != '部'
                     or numeric(d['quantity']) is None or numeric(d['quantity']) < 0
                     or numeric(d.get('price')) != price for d in detail)
              or sum(numeric(d['quantity']) for d in detail) != qty):
            trace = 'unverified'
        else:
            owners = {d['quota_path'] for d in detail}
            trace = 'single_quota' if len(owners) == 1 else 'shared'
            # Keep a section's exact path. Identical section captions can denote different rows.
            parents = {p.rsplit('/', 1)[0] for p in owners}
            if len(parents) == 1 and price > 0:
                sections[next(iter(parents))].append(i)
        materials.append(dict(row=i, identity=v[:5], quantity=v[5], price=v[6], source=v[8],
                              trace=trace, flags=flags, uses=detail if trace in ('single_quota', 'shared') else []))
    by_row = {m['row']:m for m in materials}
    exclusive = [dict(path=p, section=by_row[ids[0]]['uses'][0]['section'], rows=ids)
                 for p, ids in sections.items()]
    return dict(unit=unit['path'], main_rows=materials, exclusive_to_section=exclusive,
                references=dict(Counter(m['trace'] for m in materials)),
                priced_main=sum('no_positive_price' not in m['flags'] for m in materials),
                missing_source=sum('missing_source' in m['flags'] for m in materials),
                missing_spec=sum('missing_spec' in m['flags'] for m in materials))


def compare_template(before, after):
    def prices(unit):
        groups = defaultdict(list)
        for v in flat(unit['prices'], SUMMARY_HEADER_VARIANTS):
            groups[tuple(v[:5])].append(v)
        return groups

    def settings(unit):
        return {v[1]:v[2:6] + v[7:] for v in flat(unit['fees'], [FEES])}

    left, right = prices(before), prices(after)
    counts, changes = Counter(), []
    for key in sorted(left.keys() | right.keys()):
        a, b = left[key], right[key]
        if len(a) > 1 or len(b) > 1 or not all(key[i].strip() for i in (0, 1, 2, 4)):
            kind = 'ambiguous'
        elif not b:
            kind = 'absent'
        elif not a:
            qty, price = numeric(b[0][5]), numeric(b[0][6])
            if qty is not None and qty > 0 and (price == 0 or not b[0][6].strip()):
                kind = 'added_unpriced'
            else:
                kind = 'added'
        else:
            old, new = numeric(a[0][6]), numeric(b[0][6])
            if old is None or old <= 0:
                kind = 'no_positive_baseline'
            elif new is None or new <= 0:
                kind = 'no_positive_price'
            elif old != new:
                kind = 'price_changed'
            elif a[0][8:] != b[0][8:]:
                kind = 'attributes_changed'
            else:
                kind = 'same_price_and_attributes'
        counts[kind] += 1
        if kind != 'same_price_and_attributes':
            changes.append(dict(identity=list(key), kind=kind, before=a, after=b))
    prior, current = settings(before), settings(after)
    return dict(resource_counts=dict(counts), exceptions=changes,
                changed_fee_codes=sorted(k for k in prior.keys() | current.keys() if prior.get(k) != current.get(k)))


def main_consumption(unit, summary):
    """Budget facts only. Never infer original usage, loss, or locks from a visible child."""
    budget = rows(budget_snapshot(unit['budget']))
    linked = {d['path']:m for m in summary['main_rows'] for d in m['uses']}
    keys = {(*m['identity'][:3],m['identity'][4]) for m in summary['main_rows']}
    uses, issues = [], Counter()
    with localcontext() as ctx:
        ctx.prec = 80
        subtotal = Decimal(0)
        for path, row in budget.items():
            v = row['values']
            if v[1] != '主':
                continue
            parent = path.rsplit('/',1)[0]
            owner = budget.get(parent, {}).get('values', [])
            material = linked.get(path)
            flags = []
            if not material:
                flags.append('untraced' if tuple(v[:4]) in keys else 'absent_from_summary')
            if not owner or owner[1] not in ('定','换','补'):
                flags.append('owner_unverified')
            usage, qty, price, amount = map(numeric, v[5:9])
            if usage is None:
                flags.append('unknown_usage')
            elif usage <= 0:
                flags.append('nonpositive_usage')
            if None in (qty, price, amount):
                flags.append('unknown_amount_inputs')
            elif (qty*price).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) != amount:
                flags.append('check_displayed_amount')
            if amount is not None:
                subtotal += amount
            issues.update(flags)
            uses.append(dict(path=path, quota_path=parent, quota_code=owner[0] if owner else None,
                             code=v[0], name=v[2], unit=v[3], current_usage=v[5], quantity=v[6],
                             displayed_price=v[7], displayed_amount=v[8],
                             summary_row=material['row'] if material else None, flags=flags))
    return dict(uses=uses, total_rows=len(uses), linked_rows=len(linked),
                displayed_amount_sum=str(subtotal) if all(numeric(u['displayed_amount']) is not None for u in uses) else None,
                issues=dict(issues), original_usage_observed=False)


def template_inventory(current, baseline):
    prior = {tuple(u['path']):u for u in baseline['observations']} if baseline else {}
    units = []
    for u in current['observations']:
        item = inventory(u)
        item['main_consumption'] = main_consumption(u, item)
        if baseline:
            item['comparison'] = compare_template(prior[tuple(u['path'])], u)
        units.append(item)
    return dict(units=units, baseline_sha256=baseline['sha256'] if baseline else None)


def template_lines(report, cell):
    labels = {'nonpositive_usage':'含量非正数', 'absent_from_summary':'汇总无对应行',
              'untraced':'汇总归属不明', 'owner_unverified':'所属定额不明',
              'unknown_usage':'含量不明', 'unknown_amount_inputs':'合价信息不完整',
              'check_displayed_amount':'核对显示合价与舍入'}
    lines = ['', '## 模板取费与材料原价', '',
             '按当前快照追溯主材。仅一处引用不代表删除后一定丢价。原价仅供试算，仍需核实适用性。']
    for item in report['units']:
        refs = item['references']
        lines += ['', '### ' + cell(item['unit'][-1]), '',
                  f"主材汇总 {len(item['main_rows'])} 行，有正价 {item['priced_main']} 行，"
                  f"仅一条定额引用 {refs.get('single_quota', 0)} 行，共用 {refs.get('shared', 0)} 行，"
                  f"归属待核 {refs.get('ambiguous', 0)+refs.get('unverified', 0)} 行。"
                  f"缺规格 {item['missing_spec']} 行，缺价源 {item['missing_source']} 行。"]
        usage = item.get('main_consumption')
        if usage:
            amount = usage['displayed_amount_sum']
            lines += ['', f"预算主材 {usage['total_rows']} 处，关联汇总 {usage['linked_rows']} 处。"
                      f"主材行显示合价之和 {cell(amount) if amount is not None else '待核'}，不另加到工程总价。"
                      '原始含量与锁量须另查工料机明细。']
            for row in usage['uses']:
                if row['flags']:
                    lines.append(f"- {cell(row['path'])} {cell(row['name'])}，当前含量 {cell(row['current_usage'])}，"
                                 f"{'、'.join(labels[k] for k in row['flags'])}。")
        for section in item['exclusive_to_section']:
            lines.append(f"- {cell(' / '.join(section['section']))}（{cell(section['path'])}）"
                         f"独有的已定价主材 {len(section['rows'])} 行")
        if 'comparison' in item:
            comp = item['comparison']
            c = comp['resource_counts']
            fee = '、'.join(cell(code or '工程造价') for code in comp['changed_fee_codes'])
            lines += ['', '显示取费设置' + ('有变化，核对 '+fee if fee else '未变') + '。',
                      f"人材机按五列身份比较，原正价及属性一致 {c.get('same_price_and_attributes',0)} 组，"
                      f"本次未见 {c.get('absent',0)} 组，新增 {c.get('added',0)+c.get('added_unpriced',0)} 组"
                      f"（其中有量缺价 {c.get('added_unpriced',0)} 组），"
                      f"原正价变为无正价 {c.get('no_positive_price',0)} 组，其他差异或待核 "
                      f"{sum(c.get(k,0) for k in ('price_changed','attributes_changed','ambiguous','no_positive_baseline'))} 组。"]
    return lines
