"""Read-only quote planning from complete estimate reviews, partitioned by unit."""
from collections import Counter, defaultdict
import re

from .information_prices import plan_prices
from .native_cli import Rejected
from .native_estimate_review import flat, numeric
from .native_price import SUMMARY_HEADER_VARIANTS
from .native_quantity_batch import budget_snapshot
from .native_quantity_plan import section_path

SUPPORTED_RESOURCE_KINDS = frozenset({'人', '材', '机', '主', '主材'})
MAIN_MATERIAL_KINDS = frozenset({'主', '主材'})


def material_uses(unit):
    data = {r['row_path_session_only']:r for r in budget_snapshot(unit['budget'])['rows']}
    uses = defaultdict(list)
    for path, row in data.items():
        v = row['values']
        if v[1] not in MAIN_MATERIAL_KINDS:
            continue
        key = v[0],'主',v[2],v[3]
        parent = path.rsplit('/',1)[0]
        p = data.get(parent)
        if not p or p['values'][1] not in ('定','换','补'):
            uses[key].append(dict(path=path,quantity=v[6],quota_path=None))
            continue
        q = p['values']
        try:
            sections = section_path(data,parent)
        except KeyError:
            uses[key].append(dict(path=path,quantity=v[6],quota_path=None))
            continue
        uses[key].append(dict(path=path, quantity=v[6], price=v[7], quota_path=parent, section=sections,
                              code=q[0], name=q[2], note=q[12]))
    return uses


def price_scope(units):
    """Do not infer a material specification from its parent quota."""
    result = []
    for unit in units:
        raw = flat(unit['prices'],SUMMARY_HEADER_VARIANTS)
        uses = material_uses(unit)
        def budget_key(row):
            kind = '主' if row[1] in MAIN_MATERIAL_KINDS else row[1]
            return (row[0],kind,row[2],row[4])
        counts = Counter(tuple(r[:5]) for r in raw)
        materials = Counter(budget_key(r) for r in raw)
        for index,row in enumerate(raw):
            qty, price = numeric(row[5]), numeric(row[6])
            if qty is None or qty <= 0 or (row[6].strip() and price != 0):
                continue
            flags = []
            if not all(row[i].strip() for i in (0,1,2,4)) or row[4]=='%' or row[1] not in SUPPORTED_RESOURCE_KINDS:
                flags.append('unsupported_identity')
            if counts[tuple(row[:5])] != 1:
                flags.append('duplicate_identity')
            if price is None or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?',row[5]):
                flags.append('unverified_numeric_cells')
            if row[7].strip() and numeric(row[7])!=0:
                flags.append('summary_amount_mismatch')
            if row[9]!='false':
                flags.append('locked_or_unknown')
            if row[10]!='true':
                flags.append('excluded_or_unknown')
            detail = []
            if row[1] in MAIN_MATERIAL_KINDS:
                key = budget_key(row)
                detail = uses[key]
                if materials[key]!=1:
                    flags.append('ambiguous_budget_material')
                if not detail or any(not d['quota_path'] or not d['code'] or not d['name'] or
                                     numeric(d['quantity']) is None or numeric(d['quantity'])<0
                                     or numeric(d['price'])!=0 for d in detail):
                    flags.append('unverified_material_detail')
                elif sum(numeric(d['quantity']) for d in detail) != qty:
                    flags.append('material_quantity_mismatch')
                if not row[3].strip():
                    flags.append('missing_material_specification')
                    if len({(d.get('code'),d.get('name')) for d in detail})>1:
                        flags.append('multiple_quota_identities')
            result.append(dict(unit=unit['path'], row_path=f'/{index}', target=row[:5], flags=flags,
                               expected_current=dict(quantity=row[5],price=row[6],source=row[8]), uses=detail))
    return result


def estimate_prices(review, scope, construction, association, *, tax_basis, aliases=(), market=()):
    # Deduplicate the search, never the quantities, lock decisions or actual targets.
    unique = {}
    for target in scope:
        if not target['flags']:
            key = tuple(target['target'])
            current = target['expected_current']
            unique.setdefault(key,[*key,current['quantity'],current['price'],'',current['source'],'false'])
    plan = plan_prices(unique.values(),construction,association,tax_basis=tax_basis,aliases=aliases,market=market)
    matched = {tuple(item['target']):item for item in plan['items']}
    by_unit = {tuple(u['path']):dict(unit=u['path'],batches=[],unresolved=[]) for u in review['observations']}
    proposed = 0
    for target in scope:
        unit_key = tuple(target['unit'])
        if unit_key not in by_unit:
            raise Rejected('ESTIMATE_PRICE_SCOPE_INVALID', 'Price target unit is absent from estimate observations')
        unit = by_unit[unit_key]
        item = matched.get(tuple(target['target']))
        if target['flags']:
            unit['unresolved'].append(dict(target,reason='review_required'))
        elif not item:
            unit['unresolved'].append(dict(target,reason='no_matching_quote'))
        elif (not all(numeric(str(item['quote'].get(k))) is not None and numeric(str(item['quote'][k]))>0
                      for k in ('ex_tax','incl_tax')) or not item['source'].strip() or len(item['source'])>120
              or not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,6})?',item['price'])):
            unit['unresolved'].append(dict(target,reason='incomplete_quote'))
        else:
            if not unit['batches'] or len(unit['batches'][-1]['items'])==8:
                unit['batches'].append(dict(items=[],references=[]))
            batch = unit['batches'][-1]
            batch['items'].append(dict(item,expected_current=target['expected_current']))
            batch['references'].append(dict(row_path=target['row_path'],uses=target['uses']))
            proposed += 1
    return dict(document=review['document'],snapshot_sha256=review['sha256'],tax_basis=tax_basis,
                units=list(by_unit.values()), distinct_lookups=len(unique), missing_rows=len(scope),
                proposed=proposed, unresolved=len(scope)-proposed, live_revalidated=False,
                business_dispatches=0,save_dispatches=0)
