"""Compile desired quota rows for a whole estimate. No runtime, ledger or write calls."""
from collections import Counter, defaultdict
from copy import deepcopy
from decimal import Decimal
import re

from gccp_foundation.domain.json_values import loads
from .native_bootstrap import budget_rows_sha256
from .native_cli import Rejected, digest
from .native_estimate_report import batch_plan, cost_changes, section_plan
from .native_estimate_review import FEES, flat, previous_review
from .native_price import SUMMARY_HEADER_VARIANTS
from .native_quantity_batch import budget_snapshot, snapshot_capture
from .native_quantity_plan import quantity_plan, section_path
from .native_runtime import (displayed_quantity, find_section_path, is_blank_quota,
                             normalize_quantity, quota_name_and_scope)
from .native_section_run import section_tail
from .native_template_review import inventory
from .native_worker_support import rows
from .vendor_catalog import candidate_groups


LITERAL = re.compile(r'[0-9]{1,7}(?:\.[0-9]{1,4})?')
EXISTING = {'section', 'quota_code', 'name', 'unit', 'value'}
VENDOR = {'section', 'vendor_id', 'expect_unit', 'item_label', 'quantity'}


def require(ok, reason):
    if not ok:
        raise Rejected('TEMPLATE_REQUEST_INVALID', reason)


def valid_path(value):
    return (isinstance(value, list) and 1 <= len(value) <= 10
            and all(isinstance(s, str) and 0 < len(s) <= 240 and s.strip() == s
                    and all(ord(c) >= 32 for c in s) for s in value))


def batches(items, size):
    return [items[i:i+size] for i in range(0, len(items), size)]


def validate_item(item):
    require(isinstance(item, dict) and valid_path(item.get('section')), 'Exact section path required')
    if set(item) == VENDOR:
        require(type(item['vendor_id']) is int and item['vendor_id'] > 0 and valid_path([item['expect_unit']])
                and valid_path([item['item_label']]) and len(item['item_label']) <= 40
                and not any(c in item['item_label'] for c in '[]"\\\x7f'), 'Invalid vendor target')
        value = item['quantity']
    else:
        require(EXISTING <= set(item) <= EXISTING | {'note', 'expected', 'material'}
                and all(isinstance(item[k], str) and item[k].strip() for k in ('quota_code','name','unit'))
                and isinstance(item.get('note', ''), str), 'Expected exact existing row or vendor target')
        if 'expected' in item:
            require(isinstance(item['expected'], str) and LITERAL.fullmatch(item['expected']), 'Invalid old expression')
        if 'material' in item:
            m = item['material']
            require(isinstance(m, list) and len(m) == 4 and all(isinstance(v, str) for v in m)
                    and all(m[i].strip() for i in (0,1,3)), 'Expected material code, name, spec and unit')
        value = item['value']
    require(isinstance(value, str) and LITERAL.fullmatch(value), 'Use numeric natural quantities')
    normalize_quantity(value)


class UnitIndex:
    """Keep row paths local to one verified budget. Quantities never select between matches."""
    def __init__(self, unit):
        self.unit = unit
        self.budget = budget_snapshot(unit['budget'])
        self.data = rows(self.budget)
        self.parents = {}
        self.children = defaultdict(list)
        self.materials = defaultdict(list)
        self.prices = inventory(unit)
        for p, row in self.data.items():
            v = row['values']
            if v[1] in ('定', '换', '补') and not is_blank_quota(v):
                self.children[p.rsplit('/', 1)[0]].append(p)
        for m in self.prices['main_rows']:
            for use in m['uses']:
                ident = m['identity']
                self.materials[use['quota_path']].append([ident[0], *ident[2:]])

    def parent(self, section):
        key = tuple(section)
        if key not in self.parents:
            self.parents[key] = find_section_path(self.budget['rows'], section)['row_path_session_only']
        return self.parents[key]

    def match(self, item, vendor):
        parent = self.parent(item['section'])
        paths = self.children[parent]
        if vendor:
            # Recompiling after a successful append must recognize its scope, even with a new trace ID.
            named = []
            for p in paths:
                v = self.data[p]['values']
                name, scope = quota_name_and_scope(v[2], v[12])
                if v[0] == vendor['code'] and (scope == item['item_label'] or v[12] == item['item_label']):
                    if name != vendor['name'] or v[3] != item['expect_unit']:
                        return 'scope_conflict', [p]
                    named.append(p)
            return ('existing' if named else 'insert'), named
        matches = []
        for p in paths:
            v = self.data[p]['values']
            if (v[0] == item['quota_code'] and v[2:4] == [item['name'], item['unit']]
                    and ('note' not in item or item['note'] == v[12])):
                matches.append(p)
        if 'material' in item:
            material = item['material']
            if any(m[0] == material[0] and m != material for p in matches for m in self.materials[p]):
                return 'material_conflict', matches
            matches = [p for p in matches for m in self.materials[p] if m == material]
        return 'existing', matches

    def resolve(self, item, vendor):
        kind, paths = self.match(item, vendor)
        if kind == 'scope_conflict':
            return dict(decision=kind, candidates=paths)
        value = normalize_quantity(item['quantity'] if vendor else item['value'])
        if kind == 'insert':
            section_tail(self.budget, self.data, item['section'])
            displayed_quantity(item['expect_unit'], value)
            return dict(decision='insert', code=vendor['code'], name=vendor['name'], item=dict(item, quantity=value))
        if kind != 'existing' or len(paths) != 1:
            reason = kind if kind != 'existing' else ('ambiguous' if paths else 'unmatched')
            return dict(decision=reason, candidates=paths)
        path = paths[0]
        v = self.data[path]['values']
        if v[1] != '定' or not LITERAL.fullmatch(v[4]):
            return dict(decision='special_or_formula', path=path)
        old = normalize_quantity(v[4])
        if Decimal(v[6]) != Decimal(displayed_quantity(v[3], old)):
            return dict(decision='display_mismatch', path=path)
        if old == value:
            return dict(decision='keep', path=path)
        if 'expected' in item and item['expected'] != v[4]:
            return dict(decision='old_quantity_changed', path=path)
        return dict(decision='change', path=path,
                    item=dict(path=path, quota_code=v[0], expected=v[4], value=value))


def draft(estimate):
    units, skipped = [], []
    for unit in estimate['observations']:
        index = UnitIndex(unit)
        items = []
        for paths in index.children.values():
            for p in paths:
                v = index.data[p]['values']
                if v[1] != '定' or not LITERAL.fullmatch(v[4]):
                    skipped.append(dict(unit=unit['path'], path=p, code=v[0],
                                        reason='nonordinary' if v[1] != '定' else 'nonliteral_quantity'))
                    continue
                item = dict(section=section_path(index.data, p), quota_code=v[0], name=v[2], unit=v[3],
                            expected=v[4], value=v[4], note=v[12])
                try:
                    validate_item(item)
                    match = index.resolve(item, None)
                    if match['decision'] == 'ambiguous':
                        choices = [m for m in index.materials[p] if
                                   index.match(dict(item, material=m), None) == ('existing', [p])]
                        if len(choices) == 1:
                            item['material'] = choices[0]
                            match = index.resolve(item, None)
                    if match['decision'] == 'keep' and match['path'] == p:
                        items.append(item)
                        continue
                    reason = match['decision']
                except (Rejected, ArithmeticError) as exc:
                    reason = getattr(exc, 'code', 'invalid_number')
                skipped.append(dict(unit=unit['path'], path=p, code=v[0], reason=reason))
        if items:
            units.append(dict(unit=unit['path'], items=items))
    return dict(request=dict(units=units), skipped=skipped, suggested=sum(len(u['items']) for u in units),
                business_dispatches=0, save_dispatches=0, live_revalidated=False)


def compare_routes(index, sections, changes, additions, surplus):
    """Compare row operations for the same final content, including unmentioned retained rows."""
    existing = {p for parent in sections for p in index.children[parent]}
    old, remove = len(existing), len(surplus)
    rebuild = old - remove + len(additions)
    def price_exposure(targets):
        return [m['row'] for m in index.prices['main_rows'] if m['uses'] and 'no_positive_price' not in m['flags']
                and all(u['quota_path'] in targets for u in m['uses'])]

    def route(name, edits, inserts, temporary, deletes, risks, blockers):
        return dict(strategy=name, quantity_rows=edits, insert_rows=inserts, temporary_rows=temporary,
                    cleanup_rows=deletes, row_operations=edits+inserts+temporary+deletes,
                    quantity_batches=(edits+19)//20, insert_batches=(inserts+4)//5,
                    priced_main_rows_to_recheck=risks, blockers=blockers)

    exposed = price_exposure(existing)
    issues = ['cleanup_not_authorized'] if old else []
    if old > remove:
        issues += ['retained_rows_need_reconstruction']
    if old and exposed:
        issues += ['price_carryover_unverified']
    return [
        route('edit_and_append', len(changes), len(additions), 0, remove, price_exposure(set(surplus)),
              ['cleanup_not_authorized'] if remove else []),
        route('append_then_remove', 0, rebuild, 0, old, exposed, issues + (['overlap_until_cleanup'] if old else [])),
        route('temporary_then_rebuild', 0, rebuild, old, old, exposed,
              issues + (['temporary_restore_unverified', 'temporary_anchor_unverified'] if old else [])),
        route('clear_then_rebuild', 0, rebuild, 0, old, exposed,
              issues + (['empty_anchor_unsupported'] if rebuild else [])),
    ]


def plan_unit(unit, spec, vendors, disk):
    index = UnitIndex(unit)
    complete = spec.get('complete_sections', [])
    require(isinstance(complete, list) and all(map(valid_path, complete)), 'Invalid complete sections')
    parents = {index.parent(s) for s in complete}
    require(len(parents) == len(complete), 'Repeated complete section')
    touched = set(parents)
    results, owners, pending = [], defaultdict(list), defaultdict(list)
    for n, item in enumerate(spec['items'], 1):
        try:
            touched.add(index.parent(item['section']))
            result = index.resolve(item, vendors.get(item.get('vendor_id')))
        except (Rejected, ArithmeticError) as exc:
            result = dict(decision=getattr(exc, 'code', 'invalid_number'))
        result['index'] = n
        results.append(result)
        if result['decision'] in ('keep', 'change'):
            owners[result['path']].append(result)
        elif result['decision'] == 'insert':
            key = (tuple(item['section']), result['code'], item['item_label'])
            pending[key].append(result)
    for group in [*owners.values(), *pending.values()]:
        if len(group) > 1:
            for result in group:
                result['decision'] = 'duplicate_target'
    counts = Counter(r['decision'] for r in results)
    issues = sorted(set(counts) - {'keep', 'change', 'insert'})
    changes = [r['item'] for r in results if r['decision'] == 'change']
    additions = [r['item'] for r in results if r['decision'] == 'insert']
    # A partial list never implies removal. Ambiguity invalidates the entire comparison.
    surplus = [] if issues else [p for parent in sorted(parents)
                                 for p in index.children[parent] if p not in owners]
    routes = [] if issues else compare_routes(index, touched, changes, additions, surplus)
    if surplus:
        issues.append('cleanup_review_required')
    if len(index.data)+len(additions) > 500 and additions:
        issues.append('budget_limit')
    for section, count in Counter(tuple(i['section']) for i in additions).items():
        if section_tail(index.budget, index.data, list(section))[2]+count > 100:
            issues.append('section_limit')
    phases = []
    # Simulate earlier quantity batches locally. Never export this simulated view as a live snapshot.
    preview = deepcopy(unit['budget'])
    future = rows(budget_snapshot(preview))
    for group in batches(changes, 20):
        try:
            projection = quantity_plan(dict(status='ok', data=preview), dict(items=group), 'preview', disk)
        except Rejected as exc:
            issues.append(exc.code)
            break
        else:
            for change in projection['cells']:
                future[change['path']]['values'][change['column']] = change['new']
            require(budget_rows_sha256(preview) == projection['projected_sha256'], 'Inconsistent projected budget')
            phases.append(dict(operation='quota-quantity-batch', items=group, quota_delta=projection['quota_delta'],
                               before_sha256=projection['budget_sha256'], projected_sha256=projection['projected_sha256']))
    for group in batches(additions, 5):
        phases.append(dict(operation='quota-run', section_items=group,
                           vendor_ids=list(dict.fromkeys(i['vendor_id'] for i in group))))
    # A mixed project may call for very different choices in each section.
    comparisons = []
    if not issues or issues == ['cleanup_review_required']:
        names = {p:list(names) for names,p in index.parents.items()}
        for parent in sorted(touched):
            name = names[parent]
            local = compare_routes(index, {parent},
                                   [i for i in changes if i['path'].rsplit('/',1)[0] == parent],
                                   [i for i in additions if i['section'] == name],
                                   [p for p in surplus if p.rsplit('/',1)[0] == parent])
            comparisons.append(dict(section=name, path=parent, existing=len(index.children[parent]), routes=local))
    return dict(unit=unit['path'], budget_sha256=budget_rows_sha256(unit['budget']), decisions=dict(counts),
                quota_rows=sum(len(paths) for paths in index.children.values()),
                compared_rows=sum(len(index.children[p]) for p in touched),
                results=results, sections=sorted(touched), review_only_surplus=surplus,
                routes=routes, by_section=comparisons, blockers=sorted(set(issues)), phases=phases,
                priced_main_untraced=[m['row'] for m in index.prices['main_rows']
                                      if not m['uses'] and 'no_positive_price' not in m['flags']])


def compile_template(estimate, request):
    units = {tuple(u['path']):u for u in estimate['observations']}
    require(isinstance(request, dict) and set(request) == {'units'} and isinstance(request['units'], list)
            and 1 <= len(request['units']) <= len(units), 'Provide reviewed target units')
    ids, selected = {}, {}
    for spec in request['units']:
        require(isinstance(spec, dict) and {'unit','items'} <= set(spec) <= {'unit','items','complete_sections'}
                and valid_path(spec['unit']) and tuple(spec['unit']) in units and tuple(spec['unit']) not in selected
                and isinstance(spec['items'], list) and len(spec['items']) <= 500
                and (spec['items'] or spec.get('complete_sections')),
                'Provide each unit once and specify targets or a complete section')
        selected[tuple(spec['unit'])] = spec
        for item in spec['items']:
            validate_item(item)
            if 'vendor_id' in item:
                ids[item['vendor_id']] = None
    vendors = {v['vendor_id']:v for group in batches(list(ids), 20) for v in candidate_groups(group)[0]}
    plans = [plan_unit(units[path], spec, vendors, estimate['sha256']) for path,spec in selected.items()]
    # Export needs a unique budget even if the second unit was omitted from the request.
    fingerprints = Counter(budget_rows_sha256(u['budget']) for u in units.values())
    for p in plans:
        if p['phases'] and fingerprints[p['budget_sha256']] != 1:
            p['blockers'].append('ambiguous_unit_budget')
    blocked = any(p['blockers'] for p in plans)
    steps = [(i,j) for i,p in enumerate(plans) for j in range(len(p['phases']))]
    # Review covers all units. Only the first stage can be bound to the current budget.
    next_step = None
    if steps and not blocked:
        i,j = steps[0]
        next_step = dict(unit_index=i, phase_index=j, operation=plans[i]['phases'][j]['operation'])
    # Partial lists are valid. Keep unclaimed rows visible even after a draft is edited
    # or a verified phase is recompiled from a new snapshot.
    counts = Counter()
    for p in plans:
        counts.update(p['decisions'])
    action = 'resolve_blockers' if blocked else ('review_batch' if steps else 'review_scope_and_cost')
    guidance = dict(action=action, strategy='edit_and_append' if next_step else None,
                    decisions=dict(counts), omitted_unit_count=len(units)-len(plans),
                    unclaimed_rows_in_selected_units=sum(p['quota_rows'] for p in plans)
                    - counts['keep'] - counts['change'],
                    blockers=[dict(unit=p['unit'], reasons=p['blockers']) for p in plans if p['blockers']])
    basis = [dict(unit=u['path'], budget=budget_rows_sha256(u['budget']), fees=flat(u['fees'], [FEES]),
                  prices=flat(u['prices'], SUMMARY_HEADER_VARIANTS)) for u in units.values()]
    result = dict(schema='gccp.template-plan.v1', document=estimate['document'], disk=estimate['sha256'],
                  estimate_sha256=digest(basis),
                  request_sha256=digest(request), catalog_sha256=digest(list(vendors.values())), units=plans,
                  status='review_required' if blocked else ('planned' if steps else 'targets_already_met'),
                  next_step=next_step, guidance=guidance, phase_count=len(steps), replan_after_each_batch=True,
                  omitted_units=[u['path'] for key,u in units.items() if key not in selected],
                  live_revalidated=False, business_dispatches=0, save_dispatches=0)
    result['plan_sha256'] = digest(result)
    return result


def reviewed_phase(estimate, plan, review_sha, snapshot, project_id, disk, operation):
    step = plan['next_step']
    if (plan['plan_sha256'] != review_sha or not step or step['operation'] != operation
            or not project_id or not project_id.strip() or disk.lower() != plan['disk']):
        raise Rejected('TEMPLATE_EXPORT_BLOCKED', f'Require reviewed plan, exact disk and a pending {operation} phase')
    target = plan['units'][step['unit_index']]
    capture = snapshot_capture(snapshot)
    budget_snapshot(capture)
    source = next(u['budget'] for u in estimate['observations'] if u['path'] == target['unit'])
    if (any(capture[k] != source[k] for k in ('pid','created_filetime'))
            or budget_rows_sha256(capture) != target['budget_sha256']
            or sum(budget_rows_sha256(u['budget']) == target['budget_sha256']
                   for u in estimate['observations']) != 1):
        raise Rejected('TEMPLATE_BUDGET_CHANGED', 'Current budget must uniquely match the planned unit')
    return target, target['phases'][step['phase_index']]


def next_quantity(estimate, plan, review_sha, snapshot, project_id, disk):
    _, phase = reviewed_phase(estimate, plan, review_sha, snapshot, project_id, disk, 'quota-quantity-batch')
    result = quantity_plan(snapshot, dict(items=phase['items']), project_id, disk)
    require(result['projected_sha256'] == phase['projected_sha256'], 'Recomputed quantity projection differs')
    return result


def next_section(estimate, plan, review_sha, snapshot, project_id, disk):
    target, phase = reviewed_phase(estimate, plan, review_sha, snapshot, project_id, disk, 'quota-run')
    # No live candidate evidence or authority to dispatch. runtime-prepare still owns both.
    return dict(source_plan_sha256=review_sha, project_id=project_id, disk=plan['disk'],
                unit=target['unit'], budget_sha256=target['budget_sha256'],
                vendor_ids=phase['vendor_ids'], section_items=phase['section_items'],
                business_dispatches=0, save_dispatches=0, live_revalidated=False)


def advance(estimate, request, plan, review_sha, current, state, command):
    step = plan['next_step']
    require(step and plan['plan_sha256'] == review_sha, 'Expected the reviewed first phase')
    require(estimate['document'] == current['document'], 'Use the same workcopy for phase verification')
    delta = cost_changes(estimate, current)
    target = plan['units'][step['unit_index']]
    phase = target['phases'][step['phase_index']]
    quantity = phase['operation'] == 'quota-quantity-batch'
    expected = phase['items'] if quantity else phase['section_items']
    audit = batch_plan if quantity else section_plan
    proof = audit(state, command, estimate, current, expected_items=expected)
    require(proof['receipt_verified'] and proof['target_matches'] and not proof['other_budget_changes']
            and proof['unit'] == target['unit'] and proof['verified_steps'] == len(expected),
            'Original receipt does not verify this unit and the complete phase')
    actual = next(u for u in current['observations'] if u['path'] == target['unit'])
    if quantity:
        require(budget_rows_sha256(actual['budget']) == phase['projected_sha256'], 'Quantity projection drift')
    require(delta['reconciled'], 'Unexplained estimate amount change')
    for change in delta['units']:
        require(change['path'] == target['unit'] and not change['changed_fee_settings'],
                'Other units or fee settings changed')
        allowed = {'quantity','format_only'} if quantity else {'quantity','format_only','added'}
        require(not set(change['resource_changes']) - allowed, 'Existing resource prices, sources or identities changed')
    checks = proof.get('resource_checks', [])
    require(not any(c['status'] == 'different' or c['price_conflict'] for c in checks),
            'Inserted resource evidence differs from summary')
    remaining = compile_template(current, request)
    completed = next(u for u in remaining['units'] if u['unit'] == target['unit'])
    indices = [r['index'] for r in target['results'] if r['decision'] == ('change' if quantity else 'insert')]
    require(all(completed['results'][n-1]['decision'] == 'keep' for n in indices[:len(expected)]),
            'A completed target was not uniquely recognized. Do not repeat')
    review = bool(proof.get('resource_flags') or proof.get('main_usage_review')
                  or any(c['status']!='matched' for c in checks))
    action = remaining['guidance']['action']
    if review and action != 'resolve_blockers':
        action = 'review_resources'
    return dict(status='template_phase_verified', source_plan_sha256=review_sha, command_id=command,
                unit=target['unit'], verified_steps=proof['verified_steps'], amount_delta=delta['amount_delta'],
                next_action=action, resource_review_required=review,
                main_usage_review=proof.get('main_usage_review', []),
                unverified_resources=[c for c in checks if c['status'] != 'matched'],
                resource_flags=proof.get('resource_flags', []), remaining=remaining,
                business_dispatches=0, save_dispatches=0, live_revalidated=False)


def template_command(args):
    estimate = previous_review(args.estimate)
    options = (args.snapshot, args.project_id, args.expected_sha256)
    audit = (args.after_estimate, args.after_command, args.state)
    if args.emit_plan or args.emit_section_items:
        require(not args.draft and all(options) and args.review_sha256 and not any(audit),
                'Export needs request, snapshot, review SHA, project and disk')
    elif any(audit):
        require(not args.draft and not any(options) and all(audit) and args.review_sha256,
                'Verify with request, review SHA, original ledger, command ID and resulting estimate')
    else:
        require(all(x is None for x in options) and args.review_sha256 is None, 'Unexpected export parameters')
    if args.draft:
        return draft(estimate)
    request = loads(args.request.read_text(encoding='utf-8-sig'))
    plan = compile_template(estimate, request)
    if args.after_estimate:
        return advance(estimate, request, plan, args.review_sha256, previous_review(args.after_estimate),
                       args.state, args.after_command)
    if not (args.emit_plan or args.emit_section_items):
        return plan
    export = next_section if args.emit_section_items else next_quantity
    return export(estimate, plan, args.review_sha256, loads(args.snapshot.read_text(encoding='utf-8-sig')),
                  args.project_id, args.expected_sha256)
