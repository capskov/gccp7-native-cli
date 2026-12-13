"""Resolve reviewed business identities and project simple additive quota edits offline."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import re

from .native_bootstrap import budget_rows_sha256
from .native_cli import Rejected, digest
from .native_material_edit import main_material_quantity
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
        return (Decimal(quantity) * Decimal(price)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    total = amount(shown, old[7])
    delta = total - Decimal(old[8])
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
        set_column(ancestor, 8, number(Decimal(data[ancestor]['values'][8]) + delta))
        ancestor = ancestor.rsplit('/', 1)[0]
    return dict(path=path, section=section_path(data, path), quota_code=old[0], name=old[2], unit=old[3],
                note=old[12], quota_delta=number(delta), changes=changes)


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
