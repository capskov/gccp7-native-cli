"""Offline, verified per-unit request preview. Never binds, writes, saves or replays."""
from decimal import Decimal
import argparse
import json
from pathlib import Path

from .native_fee_edit import FORMULAS, SUPPORTED, fee_table, rate
from .native_price import (approved_quote_value, matches_current_price, native_price_source,
                           reviewed_price, summary)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def price_candidate(change, rows):
    q = change['proposal']
    require(not change['holds'] and q and q['review'] in ('reviewed','trial'), 'unresolved price')
    offer = q['quote']
    item = dict(target=change['target'], price=change['price'], source=q['source'], quote=offer,
                tax_basis=q['tax_basis'], expected_current=change['current'])
    target, price, source = reviewed_price(item)
    require(q['target']==list(target) and offer['unit']==target[4] and offer.get('source')
            and source==native_price_source(offer), 'quote source or identity changed')
    require(q['tax_basis'] in ('ex_tax','incl_tax')
            and all(Decimal(offer[k]).is_finite() and Decimal(offer[k])>0
                    for k in ('ex_tax','incl_tax'))
            and approved_quote_value(item,offer,q['tax_basis'],native_direct=True)==Decimal(price),
            'invalid tax basis')
    candidates = [r for r in rows if tuple(r[:5])==target]
    require(len(candidates)==1, 'ambiguous resource before price comparison')
    row, = candidates
    require(matches_current_price(item,row) and Decimal(row[5])>0 and row[9]=='false',
            'changed, locked or inactive resource')
    return dict(resource=change['resource'],review=q['review'],reference=q['reference'],
                request=dict(items=[item]),requires_new_preflight=True)


def prepare(doc, archive, capture, choices, pinned):
    from litecost.migration_plan import plan, digest, unwrap_plan
    recomputed = plan(doc,archive,capture,choices)
    require(digest(recomputed)==digest(unwrap_plan(pinned)),'changed plan or inputs')
    units = {}
    for uid, data in recomputed['units'].items():
        obs, = [o for o in capture['observations'] if digest(o['path'])==data['scope']]
        rows = summary(obs['prices'])
        targets = set()
        candidates, held = [],[]
        for change in data['prices']:
            key = tuple(change['target'])
            require(key not in targets,'duplicate resource')
            targets.add(key)
            if change['holds']:
                held.append(dict(resource=change['resource'],reasons=change['holds']))
                continue
            candidates.append(price_candidate(change,rows))
        rates = []
        for row in fee_table(obs['fees']):
            code = row[1]
            if code not in SUPPORTED:
                continue
            d = data['controls']['rates']['fee/'+code]
            require(row[3]==d['expression']==FORMULAS[code] and rate(row[5])==Decimal(d['before']),
                    'fee target or expression differs')
            if d['interface_to_check']=='fee-rate-edit':
                require(rate(d['planned'])!=rate(row[5]),'redundant fee change')
                rates.append(dict(code=code,name=row[2],formula=row[3],expected=row[5],value=d['planned']))
        units[uid] = dict(path=obs['path'],price_candidates=candidates,price_holds=held,
                          fee_candidates=rates,configuration_holds=data['controls']['holds'])
    return dict(schema='gccp.migration-preview/1',plan_digest=digest(recomputed),units=units,
                project_holds=recomputed['investment']['holds'],write_authorized=False,
                native_business_dispatches=0,save_dispatches=0)


def main():
    from litecost.migration_plan import _read
    from litecost.project import Project
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('work','archive','review','choices','plan'):
        p.add_argument(key,type=Path)
    args=p.parse_args()
    receipt=_read(args.review)
    require(receipt['status']=='ok','unsuccessful review')
    preview=prepare(_read(args.work),Project.open(args.archive,transfer_inspection=True),
                    receipt['data'],_read(args.choices),_read(args.plan))
    print(json.dumps(preview,ensure_ascii=False,sort_keys=True,allow_nan=False))


if __name__=='__main__':
    main()
