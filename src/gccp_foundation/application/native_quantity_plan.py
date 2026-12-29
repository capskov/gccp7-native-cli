"""Resolve reviewed business identities and project simple additive quota edits offline."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import re

from .native_bootstrap import budget_rows_sha256
from .native_cli import Rejected, digest
from .native_material_edit import _parse_decimal, main_material_quantity
from .native_quantity_batch import budget_snapshot, review_items, snapshot_capture
from .native_runtime import displayed_quantity
from .native_worker_support import rows


def section_path(data, path):
    parts = []
    while '/' in path[1:]:
        path = path.rsplit('/', 1)[0]
        values = data[path]['values']
        if values[1] == '部':
            parts.append(values[2])
    return parts[::-1]


def resolve_items(data, request):
    if (not isinstance(request, dict) or set(request) != {'items'} or not isinstance(request['items'], list)
            or not 1 <= len(request['items']) <= 20):
        raise Rejected('QUANTITY_BATCH_INVALID', 'Provide 1 to 20 targets')
    resolved = []
    required = {'section', 'quota_code', 'unit', 'expected', 'value'}
    for i, item in enumerate(request['items'], 1):
        if isinstance(item, dict) and 'path' in item:
            resolved.append(item)
            continue
        if (not isinstance(item, dict) or not required <= set(item) <= required | {'note', 'name', 'material'}
                or not isinstance(item['section'], list) or not 1 <= len(item['section']) <= 10
                or not all(isinstance(s, str) and s.strip() for s in item['section'])
                or not all(isinstance(v, str) and (k == 'note' or v.strip())
                           for k, v in item.items() if k != 'section')):
            raise Rejected('QUANTITY_SELECTOR_INVALID', f'Invalid exact identity at item {i}')
        candidates = []
        for path, row in data.items():
            values = row['values']
            if (values[1] not in ('定', '换') or values[0] != item['quota_code'] or values[3] != item['unit']
                    or section_path(data, path) != item['section']
                    or ('note' in item and values[12] != item['note'])
                    or ('name' in item and values[2] != item['name'])):
                continue
            if 'material' in item and not any(k.rsplit('/', 1)[0] == path and r['values'][1] == '主'
                                              and r['values'][2] == item['material'] for k, r in data.items()):
                continue
            candidates.append(path)
        # Quantity is mutable. It must never disambiguate two otherwise identical quotas.
        if len(candidates) != 1:
            raise Rejected('QUANTITY_IDENTITY_AMBIGUOUS', f'Item {i} matched {len(candidates)} rows. '
                           'Review section, note, material or explicit path')
        resolved.append(dict(path=candidates[0], **{k: item[k] for k in ('quota_code', 'expected', 'value')}))
    return dict(items=resolved)


def number(value):
    return format(value.normalize(), 'f') if value else '0'


def projected_step(data, target):
    path, value = target['path'], target['value']
    old = target['material']
    shown = displayed_quantity(old[3], value)
    changes = []

    def set_column(key, column, text):
        cells = data[key]['values']
        if cells[column] != text:
            changes.append(dict(path=key, column=column, old=cells[column], new=text))
            cells[column] = text

    def amount(quantity, price):
        return (_parse_decimal(quantity) * _parse_decimal(price)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    total = amount(shown, old[7])
    delta = total - _parse_decimal(old[8])
    set_column(path, 4, value)
    set_column(path, 6, shown)
    set_column(path, 8, number(total))
    for key, item in data.items():
        if key.startswith(path + '/'):
            material = item['values']
            qty = main_material_quantity(shown, material[5])
            set_column(key, 6, number(qty))
            set_column(key, 8, number(amount(qty, material[7])))
    ancestor = path.rsplit('/', 1)[0]
    while ancestor:
        set_column(ancestor, 8, number(_parse_decimal(data[ancestor]['values'][8]) + delta))
        ancestor = ancestor.rsplit('/', 1)[0]
    return dict(path=path, section=section_path(data, path), quota_code=old[0], name=old[2], unit=old[3],
                note=old[12], quota_delta=number(delta), changes=changes)


def load_plan_snapshot(text, expected_sha256):
    # Offline projection only. The live batch writer still requires a bound inspection.
    import json, math
    from gccp_foundation.domain.json_values import loads
    from .native_estimate_review import check_view

    def unique(items):
        result = dict(items)
        if len(items) != len(result):
            raise Rejected('QUANTITY_SNAPSHOT_INVALID','Duplicate field')
        return result

    data = json.loads(text,object_pairs_hook=unique)
    if not (isinstance(data,dict) and data.get('schema')=='gccp.native-cli.v0.1'
            and isinstance(data.get('data'),dict) and 'capture' in data['data']
            and 'target_identity' in data['data']):
        return loads(text)
    try:
        obj = data['data']
        timing = obj.pop('timing_ms')
        if not (isinstance(timing,dict) and set(timing)=={
                'file_host_identity','bridge_prepare','view_navigation_and_snapshot',
                'identity_and_schema_readback','total'} and all(
                type(v) in (float,int) and 0<=v and math.isfinite(v) for v in timing.values())):
            raise ValueError
        # Preserve strict duplicate, non-finite and binary float checks on all business fields.
        data = loads(json.dumps(data,ensure_ascii=False,allow_nan=False))
        obj = data['data']
        identity = obj['target_identity']
        frame = obj['capture']
        path = obj['navigation']['selected_path']
        doc = identity['document']
        if not (data['status']=='ok' and obj['entry_contract_version']=='gccp.entry-identity.v1'
                and obj['capabilities']['write'] is False
                and all(type(x['business_dispatches']) is int and x['business_dispatches']==0
                        for x in (frame,obj))
                and frame['status']=='observed' and frame['callback_on_app_thread'] is True
                and frame['active_menu_actions']==[]
                and type(frame['pid']) is int and frame['pid']>0
                and frame['pid']==identity['window']['pid']==identity['process']['pid']
                and frame['created_filetime']==identity['process']['created_filetime']
                and doc['sha256']==obj['sha256']==expected_sha256.lower()
                and obj['file_id']==doc['file_id'] and doc['workcopy_path']==obj['document']
                and obj['navigation']['selected_tab']=='预算书'
                and isinstance(path,list) and len(path)==3 and path[0]==doc['description']):
            raise ValueError
        check_view(frame,path,'预算书')
        return dict(status='ok',data=frame)
    except (KeyError,TypeError,ValueError,OverflowError,AttributeError) as exc:
        raise Rejected('QUANTITY_SNAPSHOT_INVALID','Use a complete read-only unit-budget receipt') from exc


def quantity_plan(snapshot, request, project_id, expected_sha256):
    if not re.fullmatch('[a-fA-F0-9]{64}', expected_sha256):
        raise Rejected('DISK_DIGEST_INVALID', 'Provide the reviewed SHA256')
    try:
        capture = snapshot_capture(snapshot)
        if (snapshot.get('schema') == 'gccp.read-session.v1'
                and snapshot['data']['identity']['sha256'] != expected_sha256.lower()):
            raise Rejected('QUANTITY_PLAN_CHANGED', 'Read session references another disk digest')
        model = budget_snapshot(capture)
        original = rows(model)
        resolved = resolve_items(original, request)
        _, targets = review_items(snapshot, resolved)
        future = dict(capture, tables=[deepcopy(model)])
        data = rows(future['tables'][0])
        steps = []
        for target in targets:
            step = projected_step(data, target)
            step['budget_sha256'] = budget_rows_sha256(future)
            steps.append(step)
        changes = [dict(path=key, column=i, header=model['headers'][i], old=x, new=y)
                   for key, row in original.items()
                   for i, (x, y) in enumerate(zip(row['values'], data[key]['values'], strict=True)) if x != y]
        return dict(schema='gccp.quantity-plan.v1', project_id=project_id, disk=expected_sha256.lower(),
                    pid=capture['pid'], birth=capture['created_filetime'], model=model['model_id_session_only'],
                    widget=model['widget_id_session_only'], budget_sha256=budget_rows_sha256(capture),
                    source=request, request=resolved, steps=steps, cells=changes, projected_sha256=steps[-1]['budget_sha256'],
                    quota_delta=number(sum(Decimal(s['quota_delta']) for s in steps)),
                    live_revalidated=False, business_dispatches=0, save_dispatches=0)
    except (ArithmeticError, KeyError, AttributeError, TypeError, IndexError) as exc:
        raise Rejected('QUANTITY_PROJECTION_INVALID', 'Invalid quantity, amount or hierarchy') from exc


def reviewed_plan(snapshot, envelope, project_id, expected_sha256):
    if (not isinstance(envelope, dict) or envelope.get('status') != 'ok'
            or not isinstance(envelope.get('data'), dict)):
        raise Rejected('QUANTITY_PLAN_INVALID', 'Expected a complete quantity plan envelope')
    plan = envelope['data']
    computed = quantity_plan(snapshot, plan.get('source'), project_id, expected_sha256)
    if digest(computed) != digest(plan):
        raise Rejected('QUANTITY_PLAN_CHANGED', 'Reviewed plan differs from the recomputed plan')
    return computed
