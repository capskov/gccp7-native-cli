"""Compare reviewed fee identities/rates to a complete native fee observation. Never writes."""
from pathlib import Path
from gccp_foundation.domain.json_values import loads
from .native_cli import Rejected
from .native_estimate_review import FEES,flat,check_view,numeric
from .native_readonly import validate_unit_paths


def require(ok,message):
    if not ok:
        raise Rejected('FEE_REVIEW_INVALID',message)


def fee_rows(frame,path):
    check_view(frame,path,'费用汇总')
    require(frame.get('status')=='observed' and frame.get('callback_on_app_thread') is True
            and frame.get('business_dispatches')==0 and not frame.get('active_menu_actions'),
            'Require a complete zero-write native fee observation')
    result={}
    for row in flat(frame,[FEES]):
        key=(row[1],row[2])
        require(bool(row[2]),'The native fee name may not be absent')
        require(key not in result,'Ambiguous repeated native fee identity')
        result[key]=dict(code=row[1],name=row[2],formula=row[3],rate=row[5],amount=row[6])
    return result


def compare_fee_review(snapshot,expected):
    require(isinstance(snapshot,dict) and snapshot.get('status')=='ok' and isinstance(snapshot.get('data'),dict),
            'Use a successful original read-only native snapshot')
    data=snapshot['data']
    require(isinstance(expected,dict) and isinstance(expected.get('units'),list) and expected['units']
            and all(isinstance(item,dict) and 'path' in item for item in expected['units']),
            'Provide a reviewed explicit unit and fee settings list')
    paths=[item['path'] for item in expected['units']]
    validate_unit_paths(paths)
    observations=data.get('observations')
    if observations is None:
        require(len(paths)==1 and isinstance(data.get('capture'),dict),'Provide the exact fee view for one unit')
        observations=[dict(path=paths[0],fees=data['capture'])]
    require(isinstance(observations,list)
            and all(isinstance(u,dict) and isinstance(u.get('path'),list) and isinstance(u.get('fees'),dict)
                    for u in observations)
            and len({tuple(u['path']) for u in observations})==len(observations),
            'Repeated or invalid native unit paths')
    captured={tuple(u['path']):u['fees'] for u in observations}
    report=[]
    for unit in expected['units']:
        path=unit['path']
        require(tuple(path) in captured,'The exact expected unit is missing from the native observation')
        actual=fee_rows(captured[tuple(path)],path)
        desired={}
        unit_rows=unit.get('rows')
        require(isinstance(unit_rows,list),'No reviewed fee rows for the unit')
        for row in unit_rows:
            require(isinstance(row,dict) and set(row)=={'code','name','formula','rate'}
                    and all(isinstance(v,str) and len(v)<=400 for v in row.values())
                    and bool(row['name']) and (not row['rate'] or numeric(row['rate']) is not None),
                    'Explicit fee identity, formula and literal rate are required')
            key=row['code'],row['name']
            require(key not in desired,'Repeated approved fee identity')
            desired[key]=row
        require(bool(desired),'No reviewed fee rows for the unit')
        changes=[]
        for key,row in desired.items():
            old=actual.get(key)
            if old is None:
                changes.append(dict(kind='missing',expected=row,actual=None))
                continue
            diff=[]
            if old['formula']!=row['formula']:
                diff.append('formula')
            left,right=numeric(old['rate']),numeric(row['rate'])
            if old['rate']!=row['rate'] and not (left is not None and right is not None and left==right):
                diff.append('rate')
            if diff:
                changes.append(dict(kind='different',fields=diff,expected=row,actual=old))
        extras=[row for key,row in actual.items() if key not in desired]
        report.append(dict(path=path,reviewed_rows=len(desired),observed_rows=len(actual),differences=changes,
                           not_in_reviewed_basis=extras))
    return dict(schema='gccp.fee-review.v1',units=report,
                difference_count=sum(len(u['differences']) for u in report),
                live_revalidated=False,native_rate_write_supported=False,business_dispatches=0,save_dispatches=0)


def review_files(snapshot,expected):
    for path in (snapshot,expected):
        require(Path(path).stat().st_size<=64*1024*1024,'Review input exceeds 64 MiB')
    return compare_fee_review(loads(Path(snapshot).read_text(encoding='utf-8-sig')),
                              loads(Path(expected).read_text(encoding='utf-8-sig')))
