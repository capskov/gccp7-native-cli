"""Review selected or grouped material variants without navigating or writing."""

from collections import Counter, defaultdict
from decimal import Decimal
import re

from gccp_foundation.domain.json_values import loads
from .native_bootstrap import budget_rows_sha256
from .native_cli import Rejected, digest
from .native_quantity_batch import budget_snapshot, snapshot_capture
from .native_quantity_plan import quantity_plan, section_path
from .native_resource_scan import RESOURCE_HEADERS, scan_digest, scan_identity, usage_status, validate_detail, validate_paths
from .native_reuse import normalize_variants
from .native_runtime import displayed_quantity, find_section_path, normalize_quantity
from .native_worker_support import rows, snap, table


def plan_reuse(capture, request):
    if capture.get('schema') == 'gccp.native-cli.v0.1':
        if capture.get('status') != 'ok':
            raise Rejected('REUSE_CAPTURE_INVALID', 'Use a successful native-inspect capture')
        capture = capture['data']
    budget = table(capture, '工程量表达式')
    resources = table(capture, '单位')
    if (budget['headers'][:7] != ['编码', '类别', '名称', '单位', '工程量表达式', '含量', '工程量']
            or resources['headers'][:5] != ['编码', '类别', '名称', '规格及型号', '单位']
            or not budget['rows'] or budget['rows'][0]['values'][2] != '整个项目'):
        raise Rejected('REUSE_CAPTURE_INVALID', 'Use the entire project budget and its selected quota resource table')

    selected = budget['current']
    source_path = selected.get('row_path_session_only')
    source = rows(budget).get(source_path)
    quota = request['quota']
    identity = [quota['code'], '定', quota['name'], quota['unit']]
    if (not selected.get('verified') or source is None or source['values'] != selected['values']
            or source['values'][:4] != identity):
        raise Rejected('REUSE_SOURCE_MISMATCH', 'Select the exact reviewed ordinary quota before capturing')

    material_code = request['source_material_code']
    materials = [row['values'] for row in resources['rows']
                 if row['values'][:2] == [material_code, '主']]
    if len(materials) != 1:
        raise Rejected('REUSE_MATERIAL_NOT_UNIQUE', 'The source material code must identify one main material')
    material = materials[0]
    children = [row for row in budget['rows']
                if row['row_path_session_only'].rsplit('/', 1)[0] == source_path
                and row['values'][:4] == [material[0], '主', material[2], material[4]]]
    if len(children) != 1:
        raise Rejected('REUSE_MATERIAL_OWNER_UNVERIFIED', 'The material must match a direct child of the selected quota')

    variants = request['variants']
    if not isinstance(variants, list) or not 1 <= len(variants) <= 100:
        raise Rejected('REUSE_VARIANTS_INVALID', 'Provide 1 to 100 reviewed material variants')
    seen = set()
    plan = []
    for variant in variants:
        section = variant['parent_sections']
        if not isinstance(section, list) or not section or not all(isinstance(n, str) and n.strip() for n in section):
            raise Rejected('REUSE_SECTION_INVALID', 'Provide exact section names from the budget root')
        parent = find_section_path(budget['rows'], section)['row_path_session_only']
        target_material = [variant[key] for key in ('material_code', 'material_name', 'material_spec', 'material_unit')]
        if (not all(isinstance(value, str) for value in target_material)
                or not all(target_material[index].strip() for index in (0, 1, 3))):
            raise Rejected('REUSE_VARIANT_INVALID', 'Provide exact material code, name, specification and unit')
        key = (parent, *target_material)
        if key in seen:
            raise Rejected('REUSE_VARIANT_DUPLICATE', 'Combine repeated quantities for the same section and material first')
        seen.add(key)
        quantity = normalize_quantity(variant['quantity'])
        candidates = [dict(path=row['row_path_session_only'], values=row['values'])
                      for row in budget['rows']
                      if row['row_path_session_only'].rsplit('/', 1)[0] == parent
                      and (row['values'][0] == identity[0] or row['values'][0].startswith(identity[0] + ' '))
                      and row['values'][1] in ('定', '换')]
        same_source_material = target_material == [material[0], *material[2:5]]
        if same_source_material and len(candidates) == 1 and candidates[0]['path'] == source_path:
            decision = 'review_source_quantity'
            old = source['values']
            if (re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,4})?', old[4])
                    and Decimal(old[4]) == Decimal(quantity)
                    and old[6] == displayed_quantity(old[3], quantity)):
                decision = 'keep_source'
        elif any(candidate['path'] != source_path for candidate in candidates):
            decision = 'review_existing_rows'
        else:
            decision = 'copy_candidate'
        plan.append(dict(parent_sections=section, material=target_material, quantity=quantity,
                         decision=decision, existing_quota_candidates=candidates))

    return dict(status='quota_reuse_plan_only', business_dispatches=0, budget_digest=snap(budget).sha256,
                source_path=source_path, source_quota=source['values'], source_material=material,
                variants=plan)


MATERIAL_KEYS = ('material_code', 'material_name', 'material_spec', 'material_unit')
QUOTA_KEYS = ('code', 'name', 'unit')


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def entire_budget(budget):
    data = rows(budget)
    if (not data or next(iter(data)) != '/0' or data['/0']['values'][2] != '整个项目'
            or any(not k.startswith('/0/') or k.rsplit('/', 1)[0] not in data for k in list(data)[1:])):
        raise Rejected('REUSE_CAPTURE_INVALID', 'Use the complete entire-project budget')
    return data


def siblings(data, parent, code):
    return [p for p, row in data.items() if p.rsplit('/', 1)[0] == parent
            and (v := row['values'])[1] in ('定', '换') and (v[0] == code or v[0].startswith(code + ' '))]


def targets(budget, request):
    """The same scope is used for navigation and planning. Never narrow it by quantity."""
    data = entire_budget(budget)
    if not isinstance(request, dict):
        raise Rejected('REUSE_GROUP_INVALID', 'Provide quota groups')
    groups = request['groups'] if set(request) == {'groups'} else [request]
    if not isinstance(groups, list) or not 1 <= len(groups) <= 100:
        raise Rejected('REUSE_GROUP_INVALID', 'Provide 1 to 100 quota groups')
    seen, result = set(), []
    for group in groups:
        if (not isinstance(group, dict) or not {'quota', 'variants'} <= set(group) <=
                {'quota', 'variants', 'source_material_code'} or not isinstance(group['quota'], dict)
                or set(group['quota']) != set(QUOTA_KEYS) or not all(map(nonblank, group['quota'].values()))
                or ('source_material_code' in group and not nonblank(group['source_material_code']))
                or not isinstance(group['variants'], list) or not group['variants']
                or len(result) + len(group['variants']) > 100):
            raise Rejected('REUSE_GROUP_INVALID', 'Require exact quota identities and 1 to 100 total variants')
        q = group['quota']
        for variant in group['variants']:
            required = {*MATERIAL_KEYS, 'parent_sections', 'quantity'}
            if (not isinstance(variant, dict) or not required <= set(variant) <= required | {'quota_note'}
                    or ('quota_note' in variant and (not nonblank(variant['quota_note']) or variant['material_code'] is None))
                    or not isinstance(variant['parent_sections'], list) or not 1 <= len(variant['parent_sections']) <= 10
                    or not all(map(nonblank, variant['parent_sections']))
                    or not all(nonblank(variant[k]) for k in ('material_name', 'material_unit'))
                    or not isinstance(variant['material_spec'], str)
                    or not (nonblank(variant['material_code']) or
                            (variant['material_code'] is None and 'source_material_code' in group))
                    or not isinstance(variant['quantity'], str)
                    or not re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,4})?', variant['quantity'])):
                raise Rejected('REUSE_VARIANT_INVALID', 'Require a section, exact material and numeric natural quantity')
            section = variant['parent_sections']
            parent = find_section_path(budget['rows'], section)['row_path_session_only']
            material = [variant[k] for k in MATERIAL_KEYS]
            key = (parent, q['code'], *material, variant.get('quota_note'))
            if key in seen:
                raise Rejected('REUSE_VARIANT_DUPLICATE', 'Combine repeated variants before review')
            seen.add(key)
            paths = siblings(data, parent, q['code'])
            result.append(dict(parent=parent, parent_sections=section, quota=q, material=material,
                               quantity=normalize_quantity(variant['quantity']), candidates=paths,
                               source_material_code=group.get('source_material_code'), quota_note=variant.get('quota_note')))
    return result


def reuse_paths(snapshot, request):
    budget = budget_snapshot(snapshot_capture(snapshot))
    paths = {p for target in targets(budget, request) for p in target['candidates']}
    if not paths:
        raise Rejected('REUSE_SCOPE_INVALID', 'No sibling quotas to observe')
    return [p for p in rows(budget) if p in paths]


def resource_index(capture, budget, envelope, project_id, disk):
    if (not isinstance(envelope, dict) or envelope.get('status') != 'ok'
            or not isinstance(envelope.get('data'), dict)):
        raise Rejected('REUSE_SCAN_INVALID', 'Use the complete successful quota-resources envelope')
    scan = envelope['data']
    data = rows(budget)
    items = scan['items']
    if (scan['status'] != 'quota_resources_observed' or scan['resource_headers'] != RESOURCE_HEADERS
            or scan['scope'] not in ('paths', 'all_ordinary', 'reuse') or not isinstance(items, list)
            or scan['business_dispatches'] != 0 or scan['save_dispatches'] != 0
            or scan['budget_sha256'] != budget_rows_sha256(capture) or scan['quotas'] != len(items)
            or scan['resource_rows'] != sum(len(i['rows']) for i in items)):
        raise Rejected('REUSE_SCAN_INVALID', 'Resources must match the complete reviewed budget and counts')
    bound = 'identity' in scan or 'scan_sha256' in scan
    if bound and (scan.get('identity') != scan_identity(capture, budget, project_id, disk)
                  or scan.get('scan_sha256') != scan_digest(scan)):
        raise Rejected('REUSE_SCAN_CHANGED', 'Scan identity or details changed')
    paths = [item['path'] for item in items]
    validate_paths(paths, data, limit=20 if scan['scope'] == 'paths' else len(data))
    if scan['scope'] == 'reuse':
        selected = set(paths)
        if not bound or paths != [p for p, r in data.items() if p in selected and r['values'][1] in ('定', '换')]:
            raise Rejected('REUSE_SCAN_INVALID', 'Expected bound ordinary candidates in budget order')
    if scan['scope'] == 'all_ordinary' and paths != [p for p, r in data.items() if r['values'][1] in ('定', '换')]:
        raise Rejected('REUSE_SCAN_INVALID', 'Incomplete ordinary quota coverage')
    index = {}
    for item in items:
        path = item['path']
        if item['quota'] != data[path]['values']:
            raise Rejected('REUSE_SCAN_CHANGED', 'Quota row does not match the budget')
        validate_detail(data, path, item['rows'])
        index[path] = [r['values'] for r in item['rows'] if r['values'][1] == '主']
    return index, bound


def classify(item, data, index):
    paths, quota = item['candidates'], item['quota']
    code, name, spec, unit = item['material']
    if not paths:
        return 'no_quota'
    if any(p not in index for p in paths):
        return 'scan_incomplete'
    identity = [quota['code'], '定', quota['name'], quota['unit']]
    materials = [(p, m) for p in paths for m in index[p]]
    if code is None:
        # A clone inherits its specification and receives a vendor-assigned code.
        if any(p.startswith(item['parent'] + '/') and r['values'][1:3] == ['主', name]
               for p, r in data.items()):
            return 'material_name_exists'
        matches = [(p, m) for p, m in materials if m[0] == item['source_material_code']]
    else:
        matches = [(p, m) for p, m in materials if m[0] == code]
        if not matches:
            return 'material_missing'
        if any(m[2:5] != [name, spec, unit] for _, m in matches):
            return 'material_conflict'
        # Only the caller's explicit full note may narrow otherwise identical material uses.
        if item['quota_note'] is not None:
            matches = [(p, m) for p, m in matches if data[p]['values'][12] == item['quota_note']]
            if not matches:
                return 'quota_note_mismatch'
    if len(matches) != 1:
        item['matching_rows'] = [dict(path=p, note=data[p]['values'][12]) for p, _ in matches]
        return 'material_not_unique'
    path, material = matches[0]
    old = data[path]['values']
    item.update(path=path, expected=old[4], displayed=old[6], current_material=material, current_note=old[12],
                detail_usage=dict(current=material[6], original=material[12], status=usage_status(material[6],material[12])))
    if old[:4] != identity:
        return 'quota_mismatch'
    if any(m[10:12] != ['false', 'true'] for m in index[path]):
        return 'material_locked_or_excluded'
    if not re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,4})?', old[4]):
        return 'quantity_expression'
    try:
        previous = normalize_quantity(old[4])
        if Decimal(displayed_quantity(old[3], previous)) != Decimal(old[6]):
            return 'quantity_display_mismatch'
        item['projected_display'] = displayed_quantity(old[3], item['quantity'])
        if code is None:
            if material[3:5] != [spec, unit] or material[8] != '0' or old[4] != old[6]:
                return 'clone_source_incompatible'
            normalize_variants([dict(material_name=name, quantity=item['quantity'])], quota['unit'])
            return 'clone_candidate'
    except Rejected as exc:
        return exc.code
    except ArithmeticError:
        return 'quantity_display_mismatch'
    return 'keep' if previous == item['quantity'] else 'change'


def draft_request(budget, index):
    """Suggest one unique key per quota, never choose by order, price, quantity or note."""
    data = entire_budget(budget)
    groups, skipped = {}, []
    for path, materials in index.items():
        q = data[path]['values']
        parent = path.rsplit('/', 1)[0]
        paths = siblings(data, parent, q[0])
        codes = Counter(m[0] for p in paths for m in index.get(p, []))
        unique = [m for m in materials if codes[m[0]] == 1]
        if q[1] != '定' or data[parent]['values'][1] != '部':
            reason = 'quota_mismatch'
        elif any(p not in index for p in paths):
            reason = 'scan_incomplete'
        elif len(unique) != 1:
            reason = 'no_unique_key'
        else:
            m = unique[0]
            identity = (q[0], q[2], q[3])
            quota = dict(zip(QUOTA_KEYS, identity, strict=True))
            variant = dict(zip(MATERIAL_KEYS, (m[0], *m[2:5]), strict=True),
                           parent_sections=section_path(data, path), quantity=q[4])
            try:
                item, = targets(budget, dict(quota=quota, variants=[variant]))
                reason = classify(item, data, index)
            except Rejected as exc:
                reason = exc.code
            else:
                if reason == 'keep' and item['path'] == path:
                    groups.setdefault(identity, dict(quota=quota, variants=[]))['variants'].append(variant)
                    continue
        skipped.append(dict(path=path, reason=reason))
    count = len(index) - len(skipped)
    if count > 100:
        raise Rejected('REUSE_DRAFT_LIMIT', 'Narrow the scan to at most 100 proposed variants')
    return dict(status='quota_reuse_draft', request=dict(groups=list(groups.values())), suggested=count,
                skipped=skipped, business_dispatches=0, save_dispatches=0, live_revalidated=False)


def grouped_reuse(snapshot, request, resources, project_id, disk, *, emit=False, draft=False):
    if not nonblank(project_id) or not isinstance(disk, str) or not re.fullmatch('[0-9A-Fa-f]{64}', disk):
        raise Rejected('REUSE_OPTIONS_INVALID', 'Grouped review requires --project-id and --expected-sha256')
    capture = snapshot_capture(snapshot)
    budget = budget_snapshot(capture)
    if (snapshot.get('schema') == 'gccp.read-session.v1'
            and snapshot['data']['identity']['sha256'] != disk.lower()):
        raise Rejected('REUSE_SCAN_CHANGED', 'Read session references another disk digest')
    data = rows(budget)
    try:
        index, bound = resource_index(capture, budget, resources, project_id, disk)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise Rejected('REUSE_SCAN_INVALID', 'Malformed quota resources') from exc
    if draft:
        if emit or not bound:
            raise Rejected('REUSE_DRAFT_INVALID', 'Use a bound scan for drafting without plan export')
        return draft_request(budget, index)
    items = targets(budget, request)
    owners, names = defaultdict(list), defaultdict(list)
    for item in items:
        item['decision'] = classify(item, data, index)
        if item['decision'] in ('keep', 'change'):
            owners[item['path']].append(item)
        if item['material'][0] is None:
            names[item['parent'], item['material'][1]].append(item)
    for groups, reason in ((owners, 'shared_quota'), (names, 'duplicate_clone_name')):
        for group in groups.values():
            if len(group) > 1:
                for item in group:
                    item['decision'] = reason
    clones, changes = {}, []
    for item in items:
        if item['decision'] == 'change':
            changes.append(dict(path=item['path'], quota_code=item['quota']['code'],
                                expected=item['expected'], value=item['quantity']))
        elif item['decision'] == 'clone_candidate':
            key = item['path'], item['source_material_code']
            clone = clones.setdefault(key, dict(source_path=key[0], material_code=key[1], quota=item['quota'],
                                                parent_sections=item['parent_sections'], variants=[]))
            clone['variants'].append(dict(material_name=item['material'][1], quantity=item['quantity']))
    decisions = Counter(item['decision'] for item in items)
    report = dict(status='quota_reuse_groups_reviewed', variants=items, decisions=dict(decisions),
                  clone_groups=[dict(group, variants=group['variants'][i:i+5])
                                for group in clones.values() for i in range(0, len(group['variants']), 5)],
                  budget_sha256=budget_rows_sha256(capture), scan_sha256=resources['data'].get('scan_sha256'),
                  scan_identity_verified=bound, live_revalidated=False, plan_available=False,
                  business_dispatches=0, save_dispatches=0)
    if not bound:
        report['blocker'] = 'REUSE_SCAN_UNBOUND'
    elif set(decisions) - {'change', 'keep'}:
        report['blocker'] = 'REUSE_REVIEW_REQUIRED'
    elif not changes:
        report['blocker'] = 'REUSE_NO_CHANGES'
    elif len(changes) > 20:
        report['blocker'] = 'REUSE_BATCH_LIMIT'
    else:
        try:
            plan = quantity_plan(snapshot, dict(items=changes), project_id, disk)
        except Rejected as exc:
            report.update(blocker=exc.code, reason=str(exc))
        else:
            if emit:
                return plan
            report.update(plan_available=True, plan_sha256=digest(plan), quota_delta=plan['quota_delta'],
                          projected_sha256=plan['projected_sha256'], changed_cells=len(plan['cells']))
    if emit:
        raise Rejected(report['blocker'], 'Review the complete reuse report before exporting a quantity plan')
    return report


def screen_variant(item, data, by_owner):
    """Only prove unchanged targets. A summary is never a resource edit or clone receipt."""
    code, name, spec, unit = item['material']
    if not item['candidates']:
        return 'no_quota'
    if code is None:
        return 'clone_needs_detail'
    matches = [(p, material) for p in item['candidates'] for material in by_owner[p, code]]
    if not matches:
        return 'material_missing'
    if any(m is None for _, m in matches):
        return 'untraced_material'
    if any(m['identity'][2:] != [name, spec, unit] for _, m in matches):
        return 'material_conflict'
    if item['quota_note'] is not None:
        matches = [(p,m) for p,m in matches if data[p]['values'][12] == item['quota_note']]
        if not matches:
            return 'quota_note_mismatch'
    if len(matches) != 1:
        return 'material_not_unique'
    path, material = matches[0]
    item.update(path=path, summary_row=material['row'], flags=material['flags'])
    old = data[path]['values']
    q = item['quota']
    if old[:4] != [q['code'], '定', q['name'], q['unit']]:
        return 'quota_mismatch'
    if material['flags']:
        return 'summary_needs_review'
    if not re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,4})?', old[4]):
        return 'quantity_expression'
    try:
        previous = normalize_quantity(old[4])
        if Decimal(displayed_quantity(old[3], previous)) != Decimal(old[6]):
            return 'quantity_display_mismatch'
    except (Rejected, ArithmeticError):
        return 'quantity_display_mismatch'
    return 'matched_in_estimate' if previous == item['quantity'] else 'change_needs_detail'


def collect_scans(capture, budget, scans, project_id, disk):
    """Join bound readbacks only. Do not create a synthetic write receipt."""
    if not scans or len(scans)>32 or not nonblank(project_id):
        raise Rejected('REUSE_OPTIONS_INVALID', 'Use 1-32 bound scans and the original project ID')
    details, sources, hashes = {}, defaultdict(list), []
    # Validate current usage as well as quantity. Budget price may use a different rate basis.
    expected = defaultdict(Counter)
    for path,row in rows(budget).items():
        v = row['values']
        if v[1] == '主':
            expected[path.rsplit('/',1)[0]][(v[0],v[2],v[3],v[5],v[6])] += 1
    for scan in scans:
        try:
            _, bound = resource_index(capture, budget, scan, project_id, disk)
        except (KeyError, TypeError, AttributeError, IndexError) as exc:
            raise Rejected('REUSE_SCAN_INVALID', 'Malformed quota resources') from exc
        if not bound:
            raise Rejected('REUSE_SCAN_UNBOUND', 'Estimates require bound scans')
        sha = scan['data']['scan_sha256']
        if sha in hashes:
            raise Rejected('REUSE_SCAN_DUPLICATE', 'Repeated scan digest')
        hashes.append(sha)
        for item in scan['data']['items']:
            path = item['path']
            actual = Counter((v[0],v[2],v[4],v[6],v[7]) for r in item['rows'] if (v:=r['values'])[1]=='主')
            if expected[path] != actual:
                raise Rejected('REUSE_SCAN_CONFLICT', f'Budget and scan main usage differ at {path}')
            if path in details and details[path] != item['rows']:
                raise Rejected('REUSE_SCAN_CONFLICT', f'Resource observations differ at {path}')
            details[path] = item['rows']
            sources[path].append(sha)
    return details, sources, hashes


def observed_materials(details, sources, paths):
    result = []
    for path, detail in details.items():
        if path not in paths:
            continue
        for row in detail:
            v = row['values']
            if v[1] == '主':
                result.append(dict(path=path, resource_path=row['row_path_session_only'], identity=v[:5],
                                   current=v[6], original=v[12], status=usage_status(v[6],v[12]),
                                   quantity_locked=v[10], included=v[11], scan_sha256=sources[path]))
    return result


def screen_reuse(estimate, unit_path, request, *, scans=None, project_id=None):
    from .native_template_review import inventory, main_consumption
    units = [u for u in estimate['observations'] if u['path'] == unit_path]
    if len(units) != 1:
        raise Rejected('REUSE_UNIT_INVALID', 'Provide one exact full unit path in the estimate')
    unit = units[0]
    budget = budget_snapshot(unit['budget'])
    data = entire_budget(budget)
    items = targets(budget, request)
    details, sources, hashes = {}, {}, []
    if scans is not None:
        details, sources, hashes = collect_scans(unit['budget'], budget, scans, project_id, estimate['sha256'])
    observed = {p:[r['values'] for r in detail if r['values'][1]=='主'] for p,detail in details.items()}
    summary = inventory(unit)
    linked = {use['path']:m for m in summary['main_rows'] for use in m['uses']}
    usage = {r['path']:r for r in main_consumption(unit,summary)['uses']}
    by_owner = defaultdict(list)
    for path, row in data.items():
        v = row['values']
        if v[1] == '主':
            # Retain untraced siblings. A failed join must not resolve ambiguity.
            parent = path.rsplit('/',1)[0]
            if parent not in data or data[parent]['values'][1] not in ('定','换','补'):
                raise Rejected('REUSE_CAPTURE_INVALID', 'Main material has no direct quota owner')
            material = linked.get(path)
            if material and usage[path]['flags']:
                material = dict(material, flags=material['flags'] + usage[path]['flags'])
            by_owner[parent, v[0]].append(material)
    owners = Counter()
    for item in items:
        item['decision'] = screen_variant(item, data, by_owner)
        if 'path' in item:
            owners[item['path']] += 1
    needed, candidates, detail = set(), set(), set()
    confirmed = defaultdict(list)
    for i, item in enumerate(items):
        if 'path' in item and owners[item['path']] > 1:
            item['decision'] = 'shared_quota'
        candidates.update(item['candidates'])
        if item['candidates'] and all(p in observed for p in item['candidates']):
            # Keep the original screen separate from the evidence-based decision.
            check = dict(item)
            decision = classify(check, data, observed)
            item['detail_decision'] = decision
            if decision in ('keep','change'):
                confirmed[check['path']].append(item)
            if 'detail_usage' in check:
                item['detail_usage'] = check['detail_usage']
            if decision == 'keep' and check['path'] != item.get('path') and item['decision']=='matched_in_estimate':
                raise Rejected('REUSE_SCAN_CONFLICT', 'Summary and detail disagree on material ownership')
        if item['decision'] != 'matched_in_estimate' and item['candidates']:
            needed.add(i)
            detail.update(item['candidates'])
    for group in confirmed.values():
        if len(group) > 1:
            for item in group:
                item['detail_decision'] = 'shared_quota'
    # Include overlapping requests whenever their siblings will already be observed.
    # This keeps duplicate ownership visible in the downstream grouped review.
    while True:
        overlap = [i for i,item in enumerate(items) if i not in needed and detail.intersection(item['candidates'])]
        if not overlap:
            break
        for i in overlap:
            needed.add(i)
            detail.update(items[i]['candidates'])
    # A complete sibling group already covered by matching observations needs no new scan.
    # Partial groups stay together so the regular read command can recheck them independently.
    needed = {i for i in needed if not all(p in observed for p in items[i]['candidates'])}
    detail = {p for i in needed for p in items[i]['candidates']}
    groups, start = [], 0
    for group in request.get('groups', [request]):
        variants = [v for i,v in enumerate(group['variants'],start) if i in needed]
        if variants:
            groups.append(dict(group, variants=variants))
        start += len(group['variants'])
    counts = Counter(i['decision'] for i in items)
    for i, item in enumerate(items):
        item['included_in_detail_request'] = i in needed
    materials = observed_materials(details, sources, candidates)
    review = [m for m in materials if m['status'] != 'unchanged' or m['quantity_locked']!='false'
              or m['included']!='true']
    observed_decisions = Counter(item['detail_decision'] for item in items if 'detail_decision' in item)
    check_details = bool(review or set(observed_decisions)-{'keep'} or set(counts)-{'matched_in_estimate'})
    action = 'review_observed_details' if check_details else 'review_scope_and_cost'
    if counts['no_quota']:
        action = 'review_missing_quota'
    elif detail:
        action = 'read_details'
    return dict(status='estimate_reuse_screened', unit=unit_path, disk=estimate['sha256'],
                budget_sha256=budget_rows_sha256(unit['budget']), request_sha256=digest(request),
                decisions=dict(counts), variants=items, candidate_rows=len(candidates),
                scan_sha256=hashes, covered_rows=len(candidates.intersection(details)),
                observed_decisions=dict(observed_decisions), observed_main_uses=len(materials),
                main_usage_review=review, unobserved_candidates=[p for p in data if p in candidates and p not in details],
                detail_rows=len(detail), skipped_selections=len(candidates-detail),
                detail_request=dict(groups=groups) if groups else None,
                next_action=action,
                live_revalidated=False, plan_available=False, business_dispatches=0, save_dispatches=0)


def reuse_command(args):
    if args.estimate:
        from .native_estimate_review import previous_review
        if (not args.unit_path or args.draft or args.emit_plan or args.expected_sha256 is not None
                or (args.resources is None) != (args.project_id is None) or len(args.resources or [])>32):
            raise Rejected('REUSE_OPTIONS_INVALID', 'Use --unit-path and --request, optionally bound scans with --project-id')
        return screen_reuse(previous_review(args.estimate), args.unit_path, loads(args.request.read_text(encoding='utf-8-sig')),
                            scans=[loads(p.read_text(encoding='utf-8-sig')) for p in args.resources] if args.resources else None,
                            project_id=args.project_id)
    if args.unit_path is not None:
        raise Rejected('REUSE_OPTIONS_INVALID', 'Use --unit-path only with --estimate')
    snapshot = loads(args.capture.read_text(encoding='utf-8-sig'))
    request = None if args.draft else loads(args.request.read_text(encoding='utf-8-sig'))
    if args.resources:
        if len(args.resources)!=1:
            raise Rejected('REUSE_OPTIONS_INVALID', 'Multiple scans are for read-only estimate screening only')
        return grouped_reuse(snapshot, request, loads(args.resources[0].read_text(encoding='utf-8-sig')),
                             args.project_id, args.expected_sha256, emit=args.emit_plan, draft=args.draft)
    if args.draft or args.emit_plan or args.project_id is not None or args.expected_sha256 is not None:
        raise Rejected('REUSE_OPTIONS_INVALID', 'Grouped reuse requires --resources')
    return plan_reuse(snapshot, request)
