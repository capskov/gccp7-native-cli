"""Offline revision reconciliation. The only executable output is an ordinary reviewed plan."""
from collections import Counter
import csv
from decimal import Decimal
import hashlib
import io
import re

from gccp_foundation.domain.json_values import loads
from .native_bootstrap import budget_rows_sha256
from .native_cli import Rejected, digest
from .native_quantity_batch import budget_snapshot, review_items, snapshot_capture
from .native_quantity_plan import number, quantity_plan, resolve_items
from .native_worker_support import rows


FIELDS = ['分部', '名称', '规格', '单位', '数量', '节点／说明']
LITERAL = re.compile(r'[0-9]{1,12}(?:\.[0-9]{1,8})?')


def read_sheet(raw):
    if len(raw) > 8 * 1024 * 1024:
        raise Rejected('SHEET_INVALID', 'Maximum 8 MiB per quantity sheet')
    reader = csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
    result = {}
    section = ''
    try:
        if next(reader, None) != FIELDS:
            raise Rejected('SHEET_INVALID', 'Expected CSV columns ' + ','.join(FIELDS))
        for fields in reader:
            line = reader.line_num
            if len(fields) != 6 or len(result) >= 10000 or any('\0' in s or len(s) > 4096 for s in fields):
                raise Rejected('SHEET_INVALID', f'Invalid or oversized record at line {line}')
            group, name, spec, unit, qty, note = (field.strip() for field in fields)
            section = group or section
            if not section or not name or not unit or not LITERAL.fullmatch(qty):
                raise Rejected('SHEET_INVALID', f'Expected section, name, unit and decimal quantity at line {line}')
            key = (section, name, spec, unit)
            if key in result:
                raise Rejected('SHEET_DUPLICATE', f'Duplicate identity at lines {result[key]["line"]} and {line}')
            result[key] = dict(line=line, quantity=qty, note=note)
    except csv.Error as exc:
        raise Rejected('SHEET_INVALID', f'Invalid CSV at line {reader.line_num}') from exc
    if not result:
        raise Rejected('SHEET_INVALID', 'Quantity sheet is empty')
    return result


def split_check(record, unit):
    """Only check the explicit two-term metre breakdown. Never infer a corrected length."""
    if record is None or unit != 'm':
        return None
    note = record['note']
    if '套管内' not in note or '套管外' not in note:
        return None
    parts = re.fullmatch(r'含?套管内\s*([0-9.]+)\s*m[；;]\s*套管外\s*([0-9.]+)\s*m[。]?', note)
    if not parts or not all(LITERAL.fullmatch(s) for s in parts.groups()):
        return dict(reason='unverified_pipe_split')
    total = sum(Decimal(s) for s in parts.groups())
    if total != Decimal(record['quantity']):
        return dict(reason='pipe_split_mismatch', parts_sum=number(total),
                    difference=number(Decimal(record['quantity'])-total))
    return None


def compare_sheets(baseline, revision):
    old, new = read_sheet(baseline), read_sheet(revision)
    changes = []
    for key in dict.fromkeys([*old, *new]):
        a, b = old.get(key), new.get(key)
        if a is None:
            kind = 'added'
        elif b is None:
            kind = 'removed'
        elif Decimal(a['quantity']) != Decimal(b['quantity']):
            kind = 'quantity'
        elif a['note'] != b['note']:
            kind = 'note'
        else:
            kind = 'same'
        warnings = {k: warning for k, row in [('baseline', a), ('revision', b)]
                    if (warning := split_check(row, key[-1]))}
        changes.append(dict(source=list(key), kind=kind, baseline=a, revision=b, warnings=warnings,
                            note_changed=bool(a and b and a['note'] != b['note']),
                            delta=number(Decimal(b['quantity'])-Decimal(a['quantity'])) if a and b else None))
    return dict(baseline_sha256=hashlib.sha256(baseline).hexdigest(),
                revision_sha256=hashlib.sha256(revision).hexdigest(), records=changes,
                counts=dict(Counter(row['kind'] for row in changes)), warnings=sum(bool(r['warnings']) for r in changes),
                business_dispatches=0, save_dispatches=0, live_revalidated=False)


def mapped_item(data, target, change):
    if (not isinstance(target, dict) or not {'section', 'quota_code', 'unit'} <= set(target)
            or not set(target) <= {'section', 'quota_code', 'unit', 'note', 'name', 'material', 'unit_pair'}):
        raise Rejected('REVISION_TARGET_INVALID', 'Use a complete business identity, without a mutable row path')
    target = dict(target)
    pair = target.pop('unit_pair', None)
    source_unit = change['source'][-1]
    unit = source_unit.replace('²', '2').replace('³', '3')
    destination = target['unit']
    if pair is not None:
        if pair != [source_unit, destination] or pair not in (['件', '个'], ['个', '件']):
            raise Rejected('REVISION_UNIT_MISMATCH', 'Only reviewed one-for-one 件/个 mappings are supported')
    elif not unit or unit[0].isdigit() or destination not in (unit, '10'+unit, '100'+unit):
        raise Rejected('REVISION_UNIT_MISMATCH', 'Use the approved natural unit')
    item = dict(target, expected=change['baseline']['quantity'], value=change['revision']['quantity'])
    resolved = resolve_items(data, dict(items=[item]))['items'][0]
    actual = data[resolved['path']]['values'][4]
    if not LITERAL.fullmatch(actual) or Decimal(actual) != Decimal(item['expected']):
        raise Rejected('REVISION_BASELINE_CHANGED', f'Expected {item["expected"]}, observed {actual!r}')
    return dict(item, expected=actual), resolved['path']


def template(report):
    return dict(baseline_sha256=report['baseline_sha256'], revision_sha256=report['revision_sha256'],
                rules=[dict(source=r['source'], basis='', targets=[])
                       for r in report['records'] if r['kind'] != 'same' or r['warnings']])


def reconcile(report, snapshot, mapping, project_id, disk, *, draft=False):
    if (not isinstance(mapping, dict) or set(mapping) != {'baseline_sha256', 'revision_sha256', 'rules'}
            or not isinstance(mapping['rules'], list)
            or any(not isinstance(mapping[k], str) or not re.fullmatch('[0-9a-f]{64}', mapping[k])
                   for k in ('baseline_sha256', 'revision_sha256'))):
        raise Rejected('REVISION_SOURCE_CHANGED', 'Expected exact CSV hashes and mapping rules')
    if draft:
        if report['baseline_sha256'] not in (mapping['baseline_sha256'], mapping['revision_sha256']):
            raise Rejected('REVISION_SOURCE_CHANGED', 'New baseline must equal one of the previous sheets')
    elif any(mapping[k] != report[k] for k in ('baseline_sha256','revision_sha256')):
        raise Rejected('REVISION_SOURCE_CHANGED', 'Review both exact CSV files and the mapping')
    capture = snapshot_capture(snapshot)
    data = rows(budget_snapshot(capture))
    changes = {tuple(row['source']): row for row in report['records'] if row['kind'] != 'same' or row['warnings']}
    rules = {}
    for rule in mapping['rules']:
        key = rule.get('source') if isinstance(rule, dict) else None
        if (not isinstance(key, list) or len(key) != 4 or not all(isinstance(v, str) for v in key)
                or (not draft and tuple(key) not in changes) or tuple(key) in rules):
            raise Rejected('REVISION_RULE_INVALID', 'Unknown or repeated changed source identity')
        rules[tuple(key)] = rule
    targets, owners = [], {}
    for key, change in changes.items():
        rule = rules.get(key)
        if rule is None:
            change['decision'] = 'unmapped'
            continue
        if set(rule) == {'source','defer'} and isinstance(rule['defer'], str) and rule['defer'].strip():
            if draft:
                change.update(decision='previously_deferred')
            else:
                change.update(decision='deferred', reason=rule['defer'])
            continue
        if (set(rule) != {'source','targets','basis'} or not isinstance(rule['basis'], str)
                or not rule['basis'].strip() or not isinstance(rule['targets'], list) or not 1 <= len(rule['targets']) <= 20):
            raise Rejected('REVISION_RULE_INVALID', 'Supply reviewed targets and basis, or an explicit deferral')
        if change['kind'] != 'quantity' or change['warnings'] or (draft and change['note_changed']):
            change['decision'] = 'manual_review'
            continue
        try:
            paths, items = [], []
            for target in rule['targets']:
                item, path = mapped_item(data, target, change)
                if path in owners or path in paths:
                    raise Rejected('REVISION_TARGET_REPEATED', 'A target cannot receive multiple source quantities')
                paths.append(path)
                items.append(item)
            review_items(snapshot, resolve_items(data, dict(items=items)))
        except Rejected as exc:
            if draft and exc.code == 'REVISION_TARGET_REPEATED':
                raise
            change.update(decision='blocked', code=exc.code, reason=str(exc))
            continue
        owners.update(dict.fromkeys(paths, key))
        targets.extend(items)
        if draft:
            change.update(decision='suggested', paths=paths)
        else:
            change.update(decision='matched', paths=paths, basis=rule['basis'])
    decisions = Counter(row['decision'] for row in changes.values())
    if draft:
        result = template(report)
        for entry in result['rules']:
            key = tuple(entry['source'])
            if changes[key]['decision'] == 'suggested':
                entry['targets'] = rules[key]['targets']
        report.update(decisions=dict(decisions), previous_mapping_sha256=digest(mapping),
                      budget_sha256=budget_rows_sha256(capture), suggested_targets=len(targets),
                      mapping_template=result, plan_available=False)
        return None
    report.update(decisions=dict(decisions), mapping_sha256=digest(mapping), budget_sha256=budget_rows_sha256(capture),
                  matched_targets=len(targets), plan_available=False)
    if not targets or set(decisions)-{'matched', 'deferred'}:
        return None
    plan = quantity_plan(snapshot, dict(items=targets), project_id, disk)
    report.update(plan_available=True, plan_sha256=digest(plan), projected_sha256=plan['projected_sha256'],
                  quota_delta=plan['quota_delta'], changed_cells=len(plan['cells']))
    return plan


def revision_command(args):
    report = compare_sheets(args.baseline.read_bytes(), args.revision.read_bytes())
    if args.draft_from:
        if not args.snapshot or any((args.mapping, args.project_id, args.expected_sha256,
                                     args.emit_plan, args.allow_deferred)):
            raise Rejected('REVISION_OPTIONS_INVALID', 'Drafting takes two sheets, --draft-from and --snapshot only')
        reconcile(report, loads(args.snapshot.read_text(encoding='utf-8-sig')),
                  loads(args.draft_from.read_text(encoding='utf-8-sig')), None, None, draft=True)
        return report
    if args.allow_deferred and not args.emit_plan:
        raise Rejected('REVISION_OPTIONS_INVALID', 'Deferral override applies only to explicit plan export')
    if not any((args.mapping, args.snapshot, args.project_id, args.expected_sha256, args.emit_plan)):
        report['mapping_template'] = template(report)
        return report
    if not all((args.mapping, args.snapshot, args.project_id, args.expected_sha256)):
        raise Rejected('REVISION_OPTIONS_INVALID', 'Mapping requires a snapshot, project id and reviewed disk SHA256')
    plan = reconcile(report, loads(args.snapshot.read_text(encoding='utf-8-sig')),
                     loads(args.mapping.read_text(encoding='utf-8-sig')), args.project_id, args.expected_sha256)
    if not args.emit_plan:
        return report
    if not plan or (report['decisions'].get('deferred') and not args.allow_deferred):
        raise Rejected('REVISION_PLAN_BLOCKED', 'Resolve all differences and explicitly review any deferrals')
    return plan
