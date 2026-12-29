"""Read detailed resources through the existing quota selection adapter."""
from collections import Counter
from contextlib import closing, nullcontext
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import uuid

from .native_bootstrap import budget_rows_sha256
from .native_build import batch_headers, profile_path
from .native_cli import Rejected, digest, initialize_commands
from .native_material_edit import build_material_bridge
from .native_quantity_batch import budget_snapshot, observed_rows, snapshot_capture
from .native_worker_support import (Ledger, RuntimeProfile, SessionManager, WindowsDesktop,
                                    execution_lock, rows, table)
from .ports import SessionContext
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


RESOURCE_HEADERS = ['编码', '类别', '名称', '规格及型号', '单位', '损耗率', '含量', '数量', '市场价',
                    '合价', '锁定数量', '是否计价', '原始含量']
SECTION_HEADERS = RESOURCE_HEADERS[:5] + RESOURCE_HEADERS[7:10]


def scan_identity(capture, budget, project_id, disk):
    return dict(project_id=project_id, disk=disk.lower(), pid=capture['pid'], birth=capture['created_filetime'],
                model=budget['model_id_session_only'], widget=budget['widget_id_session_only'])


def scan_digest(result):
    return digest({k: result[k] for k in ('identity', 'budget_sha256', 'scope', 'resource_headers', 'items')})


def _decimal_cell(text, pattern):
    if isinstance(text, str) and re.fullmatch(pattern, text):
        return Decimal(text.replace(',', ''))
    return None


def validate_detail(data, owner, detail, *, section=False):
    width = len(SECTION_HEADERS if section else RESOURCE_HEADERS)
    if (not isinstance(detail, list) or not detail
            or any(r['row_path_session_only'] != f'/{i}' or r['depth'] != 0
                   or not isinstance(r['values'], list) or len(r['values']) != width
                   or not all(isinstance(v, str) for v in r['values']) for i, r in enumerate(detail))):
        raise Rejected('RESOURCE_TABLE_INVALID', 'Expected complete flat resource rows')
    if section:
        return  # An anchor summary is only used to verify restoration, never as quota evidence.
    qty_pattern = r'-?(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.[0-9]{1,8})?'
    def norm_qty(value):
        parsed = _decimal_cell(value, qty_pattern)
        return parsed if parsed is not None else value
    main = Counter()
    for key, row in data.items():
        v = row['values']
        if key.startswith(owner + '/') and v[1] == '主':
            if key.rsplit('/', 1)[0] != owner:
                raise Rejected('RESOURCE_MAIN_CHANGED', 'Main material is not a direct quota child')
            main[(v[0], v[2], v[3], norm_qty(v[6]))] += 1
    actual = Counter((v[0], v[2], v[4], norm_qty(v[7])) for row in detail if (v := row['values'])[1] == '主')
    if main != actual:
        raise Rejected('RESOURCE_MAIN_CHANGED', 'Resource material identities or quantities differ from budget')


def validate_paths(paths, budget, *, limit=20):
    if (not isinstance(paths, list) or not 1 <= len(paths) <= limit
            or any(not isinstance(k, str) or not re.fullmatch(r'(?:/[0-9]+){3,12}', k)
                   or k not in budget or budget[k]['values'][1] not in ('定', '换', '补') for k in paths)
            or len(set(paths)) != len(paths)):
        raise Rejected('RESOURCE_PATHS_INVALID', f'Review 1 to {limit} distinct quota paths in the snapshot')


def scan_batches(paths, data, group_size, double_read):
    # Keep the native limit of 48 calls. Reserve initial inspection, restore and independent final read.
    capacity = 20 if double_read else 45 * group_size
    batches = [paths[i:i+capacity] for i in range(0, len(paths), capacity)]
    for group in batches:
        validate_paths(group, data, limit=capacity)
    return batches


def scan(bridge, ctx, reviewed, baseline, paths, verify, double_read, group_size=1):
    def extract(capture, path=None, column=None):
        data = observed_rows(capture, ctx, reviewed)
        selection = budget_snapshot(capture)['current']
        owner = selection.get('row_path_session_only')
        if (budget_rows_sha256(capture) != baseline or selection.get('verified') is not True
                or selection.get('model_session_id') != reviewed['model_id_session_only']
                or owner not in data or selection.get('values') != data[owner]['values']
                or data[owner]['values'][1] not in ('定', '换', '补', '部')
                or type(selection.get('column_session_only')) is not int
                or not 0 <= selection['column_session_only'] < len(reviewed['headers'])
                or (path is not None and (owner != path or selection['column_session_only'] != column))):
            raise Rejected('RESOURCE_OWNER_CHANGED', 'Select an exact quota in the unchanged budget')
        resources = table(capture, '单位')
        detail = resources['rows']
        section = data[owner]['values'][1] == '部'
        if ((section and owner in paths) or not resources.get('model_id_session_only')
                or resources['headers'] != (SECTION_HEADERS if section else RESOURCE_HEADERS)):
            raise Rejected('RESOURCE_TABLE_INVALID', 'Expected complete flat resource rows')
        validate_detail(data, owner, detail, section=section)
        return selection, detail

    def focus(path, column):
        target = dict(path=path, quota=original[path]['values'], focus_column=column)
        result = bridge.call('material.focus', expected_target=target, timeout=25)
        if result.get('application_selection_changed') is not True:
            raise Rejected('RESOURCE_SELECTION_FAILED', 'Missing selection receipt')
        return extract(result, path, column)[1]

    original = rows(reviewed)
    start, initial = extract(bridge.call('inspect', timeout=25))
    anchor = start['row_path_session_only']
    column = start['column_session_only']
    verify()
    results = []
    for offset in range(0, len(paths), group_size):
        group = paths[offset:offset+group_size]
        first = len(bridge.records)
        if len(group) == 1:
            path = group[0]
            detail = focus(path, 0)
            if double_read and extract(bridge.call('inspect', timeout=25), path, 0)[1] != detail:
                raise Rejected('RESOURCE_DATA_CHANGED', 'Resource table changed after selection')
            details = [detail]
        else:
            targets = [dict(path=k, quota=original[k]['values'], focus_column=0) for k in group]
            receipt = bridge.call('resource.observe', expected_target=dict(targets=targets), timeout=25)
            frames = receipt.get('snapshots')
            if (receipt.get('business_dispatches') != 0 or receipt.get('callback_on_app_thread') is not True
                    or receipt.get('status') != 'observed' or receipt.get('pid') != ctx.pid
                    or receipt.get('created_filetime') != ctx.created_filetime or not receipt.get('nonce')
                    or not isinstance(frames, list) or len(frames) != len(group)
                    or any(f.get('nonce') != receipt['nonce'] or f.get('application_selection_changed') is not True
                           for f in frames)):
                raise Rejected('RESOURCE_GROUP_INVALID', 'Missing or mismatched grouped resource frames')
            details = [extract(frame, key, 0)[1] for frame, key in zip(frames, group, strict=True)]
        verify()
        for key, detail in zip(group, details, strict=True):
            results.append(dict(path=key, quota=original[key]['values'], rows=detail, ipc_records=bridge.records[first:]))
    if paths[-1] != anchor or column != 0:
        if focus(anchor, column) != initial:
            raise Rejected('RESOURCE_RESTORE_FAILED', 'Original resource table changed')
    if extract(bridge.call('inspect', timeout=25), anchor, column)[1] != initial:
        raise Rejected('RESOURCE_RESTORE_FAILED', 'Independent final resource read differs')
    verify()
    return dict(status='quota_resources_observed', items=results, resource_headers=RESOURCE_HEADERS,
                resource_rows=sum(len(item['rows']) for item in results), budget_sha256=baseline,
                restored_selection=dict(path=anchor, column=column), double_read=double_read, group_size=group_size,
                business_dispatches=0, save_dispatches=0, ipc_records=bridge.records)


def usage_status(current, original):
    """Compare numeric cells only. A changed usage may be intentional."""
    pattern = r'-?(?:[0-9]{1,16}|[0-9]{1,3}(?:,[0-9]{3}){1,4})(?:\.[0-9]{1,20})?'
    a, b = _decimal_cell(current, pattern), _decimal_cell(original, pattern)
    if a is None or b is None:
        return 'unknown'
    return 'unchanged' if a == b else 'different'


def main_usage_review(items):
    """Derived display evidence, deliberately outside the persisted receipt summary."""
    usage = []
    for item in items:
        for row in item['rows']:
            v = row['values']
            if v[1] != '主':
                continue
            state = usage_status(v[6], v[12])
            if state != 'unchanged':
                usage.append(dict(path=item['path'], resource_path=row['row_path_session_only'],
                                  identity=v[:5], current=v[6], original=v[12], status=state))
    return usage


def summarize(items):
    """Group exact identities, without inferring a project price or summing percentage units."""
    groups, exceptions = {}, []
    counts = Counter()
    for item in items:
        for row in item['rows']:
            values = row['values']
            code, kind, name, spec, unit = key = tuple(values[:5])
            counts[kind] += 1
            use = dict(path=item['path'], resource_path=row['row_path_session_only'])
            group = groups.setdefault(key, dict(code=code, kind=kind, name=name, specification=spec, unit=unit,
                                                uses=[], market_prices=set(), quantity=Decimal(0)))
            group['uses'].append(use)
            flags = []
            for col, label in ((7, 'quantity'), (8, 'market_price')):
                # GCCP also returns prices such as 1.6800000000000002. Retain the full text.
                pattern = (r'-?(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.[0-9]{1,8})?'
                           if col == 7 else r'-?(?:[0-9]{1,16}|[0-9]{1,3}(?:,[0-9]{3}){1,4})(?:\.[0-9]{1,20})?')
                value = _decimal_cell(values[col], pattern)
                if value is None:
                    flags.append('unknown_' + label)
                if col == 7:
                    qty = value
                    if qty is None or unit == '%' or not unit:
                        group['quantity'] = None
                    elif group['quantity'] is not None:
                        group['quantity'] += qty
                elif value is not None:
                    group['market_prices'].add(value)
                    if value == 0 and qty and values[11] == 'true':
                        flags.append('zero_price_with_quantity')
            if values[10] != 'false':
                flags.append('locked_or_unknown')
            if values[11] != 'true':
                flags.append('excluded_or_unknown')
                group['quantity'] = None
            if flags:
                exceptions.append(dict(**use, flags=flags))
    for group in groups.values():
        group['market_prices'] = [format(price, 'f') for price in sorted(group['market_prices'])]
        group['price_conflict'] = len(group['market_prices']) > 1
        if group['quantity'] is not None:
            group['quantity'] = format(group['quantity'], 'f')
    return dict(identity_count=len(groups), category_counts=dict(counts), groups=list(groups.values()),
                price_conflicts=sum(g['price_conflict'] for g in groups.values()), review=exceptions)


def scan_resources(state, runtime_root, project_id, expected_sha256, snapshot, paths, *,
                   double_read=False, all_ordinary=False, group_size=1, reuse_request=None):
    if type(group_size) is not int or not 1 <= group_size <= 5 or (double_read and group_size != 1):
        raise Rejected('RESOURCE_GROUP_INVALID', 'Choose group size 1-5 or double read each selection')
    if not re.fullmatch('[a-fA-F0-9]{64}', expected_sha256):
        raise Rejected('DISK_DIGEST_INVALID', 'Reviewed SHA256 required')
    capture = snapshot_capture(snapshot)
    reviewed = budget_snapshot(capture)
    data = rows(reviewed)
    scope = 'paths'
    if reuse_request is not None:
        if paths is not None or all_ordinary:
            raise Rejected('RESOURCE_PATHS_INVALID', 'Select one scope')
        from .quota_reuse import reuse_paths
        paths = reuse_paths(snapshot, reuse_request)
        scope = 'reuse'
    elif all_ordinary:
        scope = 'all_ordinary'
        if paths is not None:
            raise Rejected('RESOURCE_PATHS_INVALID', 'Select one scope')
        paths = [k for k, row in data.items() if row['values'][1] in ('定', '换')]
        if not paths:
            raise Rejected('RESOURCE_PATHS_INVALID', 'No ordinary quotas in this budget')
    else:
        validate_paths(paths, data)
    batches = scan_batches(paths, data, group_size, double_read)
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if not project:
            raise Rejected('PROJECT_NOT_BOUND', 'Original project binding required')
        with execution_lock(store.root, project['file_id']), (
                batch_headers() if len(batches)>1 else nullcontext()) as headers:
            meta = json.loads(project['metadata'])
            ctx = SessionContext(**meta['session'])
            observed_rows(capture, ctx, reviewed)
            if (ctx.project_id != project_id or meta.get('dirty') or store.load_pending(project_id)
                    or NativeSaveAttempts(store).active(project_id) or store.db.execute(
                        "SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                        (project_id,)).fetchone()):
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve pending operations before navigating')
            profile = profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))

            def verify():
                identity = manager.inspect_saved_open_identity(ctx, expected_sha256.lower())
                if identity['file_id'] != project['file_id'] or identity['file_id'] != ctx.project_file_id:
                    raise Rejected('PROJECT_IDENTITY_MISMATCH', 'Bound workcopy changed')

            baseline = budget_rows_sha256(capture)
            result = None
            for idx, group in enumerate(batches, 1):
                verify()
                directory = Path(runtime_root) / 'navigation' / uuid.uuid4().hex
                bridge = build_material_bridge(directory, 'scan-'+uuid.uuid4().hex, meta, profile,
                                               navigation_only=True, headers=headers)
                try:
                    part = scan(bridge, ctx, reviewed, baseline, group, verify, double_read, group_size)
                    if result is None:
                        result = part
                    else:
                        if result['restored_selection'] != part['restored_selection']:
                            raise Rejected('RESOURCE_OWNER_CHANGED', 'Selection changed between groups')
                        result['items'].extend(part['items'])
                        result['resource_rows'] += part['resource_rows']
                        result['ipc_records'].extend(part['ipc_records'])
                except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
                    raise Rejected(getattr(exc, 'code', 'RESOURCE_SCAN_FAILED'),
                        f'Group {idx}/{len(batches)}. {exc}. Check current selection. Evidence {directory}') from exc
            result.update(identity=scan_identity(capture, reviewed, project_id, expected_sha256),
                          main_usage_review=main_usage_review(result['items']),
                          summary=summarize(result['items']), batches=len(batches), quotas=len(paths),
                          scope=scope,
                          excluded_supplements=sum(r['values'][1] == '补' for r in data.values()) if all_ordinary else None)
            result['scan_sha256'] = scan_digest(result)
            return result
