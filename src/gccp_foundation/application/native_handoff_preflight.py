"""Offline handoff validation and candidate batching; does not dispatch native writes."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import re
from pathlib import Path

from .native_cli import Rejected
from .vendor_catalog import bundled_index
from .native_runtime import displayed_quantity,normalize_quantity


def fail(message):
    raise Rejected('HANDOFF_INVALID', message)


def decimal(value, where):
    if not isinstance(value, (int, str, Decimal)) or isinstance(value, bool):
        fail(f'Use an exact decimal string at {where}')
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result > 1000000000000:
            fail(f'Decimal out of bounds at {where}')
    except InvalidOperation:
        fail(f'Invalid decimal at {where}')
    return result


def required_text(value, where, *, limit=500):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c)<32 for c in value):
        fail(f'Invalid identity at {where}')
    return value


def list_items(value, where):
    if not isinstance(value, list) or not value or len(value)>200000:
        fail(f'Expected nonempty bounded array at {where}')
    return value


def _unit_notation(unit):
    # Only verified typography pairs. Never drop scale or dimensional exponent.
    return {'m²':'m2', 'm³':'m3', '10m²':'10m2', '100m²':'100m2'}.get(unit,unit)


def natural_quantity(amount,unit):
    """Convert a quota-unit amount into the CLI's natural-unit quantity without rounding."""
    scales={'10m':10,'100m':100,'10m2':10,'100m2':100}
    if re.match(r'^\d',unit) and unit not in scales:
        raise Rejected('HANDOFF_QUANTITY_REVIEW','Unverified scaled quantity unit')
    natural=amount*scales.get(unit,1)
    text=format(natural,'f')
    if '.' in text:
        text=text.rstrip('0').rstrip('.')
    value=normalize_quantity(text)
    if Decimal(displayed_quantity(unit,value))!=amount:
        raise Rejected('HANDOFF_QUANTITY_REVIEW','The verified native displayed quantity would differ from handoff')
    return value


def _green_measure_issues(unit):
    """Check handoff consistency and CLI vocabulary only. Never infer native capacity."""
    basis = unit.get('basis')
    if not isinstance(basis, dict) or basis.get('mode') != 'bj2025.green.v1':
        return []
    fees = unit.get('fees')
    if not fees:
        return []  # FEE_BASIS_ABSENT handled by the caller
    from .native_measure_edit import FORMULAS
    if not isinstance(fees, dict) or basis.get('rates') != fees.get('rates'):
        fail('BJ2025 handoff measure rates differ from the declared basis')
    labels = basis.get('measure_labels')
    if not isinstance(labels, dict) or not labels:
        fail('Missing BJ2025 measure labels')
    amounts, bases = {}, {}
    if 'declared' in basis:
        if fees.get('confirmed') is not False or unit.get('fee_checked') is not False:
            fail('BJ2025 trial fees cannot be reported as confirmed')
        rows = list_items(fees.get('rows'), 'unit fee rows')
        amounts_by_code = {}
        for row in rows:
            if not isinstance(row,dict):
                fail('Invalid fee row')
            code = required_text(row.get('code'), 'fee code')
            if code in amounts_by_code:
                fail('Duplicate unit fee')
            amounts_by_code[code] = decimal(row.get('amount'), 'unit fee amount')
        if not {'A1','A2','B','C','D'} <= amounts_by_code.keys():
            fail('Missing labor, machine or measure amounts')
    for row in list_items(fees.get('measures'), 'measure amounts'):
        if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] in amounts
                or labels.get(str(row['id'])) != row.get('name')):
            fail('Duplicate or inconsistent BJ2025 measure')
        amounts[row['id']] = str(decimal(row.get('amount'), 'measure amount'))
        if 'declared' in basis:
            bases[row['id']] = decimal(row.get('base'), 'measure base')
    seen, rate_ids, names, issues = set(), set(), set(), []
    for pair in list_items(fees.get('rates'), 'measure rates'):
        if (not isinstance(pair, list) or len(pair)!=2 or type(pair[0]) is not int or pair[0] in rate_ids
                or not isinstance(pair[1], dict) or type(pair[1].get('measure')) is not int):
            fail('Invalid BJ2025 rate association')
        rate_ids.add(pair[0])
        rate = pair[1]
        mid = rate['measure']
        name = required_text(labels.get(str(mid)), 'measure label')
        if mid in seen or name in names or mid not in amounts:
            fail('Missing or ambiguous BJ2025 measure association')
        seen.add(mid)
        names.add(name)
        expression = required_text(rate.get('expr'), 'measure expression')
        percent = decimal(rate.get('percent'), 'measure percent')
        if percent > 100:
            fail('Invalid BJ2025 measure percent')
        if 'declared' in basis:
            base = amounts_by_code['A1'] + amounts_by_code['A2']
            if (expression!='RGF+JXF' or bases[mid]!=base or
                    (base*percent/100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)!=Decimal(amounts[mid])):
                fail('Measure base or amount differs from the declared trial')
        if FORMULAS.get(name) != expression:
            issues.append(dict(unit=unit['name'], code='MEASURE_RATE_EDIT_UNSUPPORTED', measure=name,
                               formula=expression, percent=str(percent), amount=amounts[mid],
                               note='No matching CLI rate edit. Verify the actual leaf and formula before conversion.'))
    if seen != amounts.keys() or {str(k) for k in seen} != labels.keys():
        fail('Incomplete BJ2025 measure associations')
    if 'declared' in basis:
        sums = {'B':Decimal(0),'C':Decimal(0),'D':Decimal(0)}
        covered = set()
        for pair in list_items(basis.get('measures'),'source measure groups'):
            if (not isinstance(pair,list) or len(pair)!=2 or type(pair[0]) is not int
                    or pair[0] not in amounts or pair[0] in covered or not isinstance(pair[1],dict)
                    or pair[1].get('parent') is not None):
                fail('Ambiguous source measure group')
            covered.add(pair[0])
            # Source logical codes only. These are NOT native category ids.
            k = 'B' if pair[1].get('kind')==4 else 'C' if pair[1].get('code')==20 else 'D'
            sums[k] += Decimal(amounts[pair[0]])
        if covered!=seen or any(sums[k]!=amounts_by_code[k] for k in sums):
            fail('Source measure groups differ from B, C or D')
    return issues


def preflight(document, *, index_entries, source_matches=None, emit_draft_batches=False):
    """Inspect the handoff interface, not the original application's fee model."""
    if not isinstance(document, dict) or not re.fullmatch(r'[a-fA-F0-9]{64}',document.get('sha256','')):
        fail('Handoff requires the SHA256 of its source workfile')
    indexed = {entry['vendor_id']:entry for entry in index_entries}
    summaries, issues, batches, section_plan, draft_batches = [], [], [], [], []
    totals = dict(lines=0,quotas=0,parts=0,library_quotas=0,supplements=0)
    unit_names=set()
    for unit in list_items(document.get('units'), 'units'):
        if not isinstance(unit,dict):
            fail('Expected unit object')
        name=required_text(unit.get('name'),'unit')
        if name in unit_names:
            fail(f'Duplicate unit name: {name}; use a unique reviewed hierarchy')
        unit_names.add(name)
        counts={k:0 for k in totals}
        seen=set(); ids=[]; sections={}; drafts=[]
        for line in list_items(unit.get('lines'),name):
            if not isinstance(line,dict):
                fail(f'Expected line object in {name}')
            row=required_text(line.get('id'),name)
            if row in seen:
                fail(f'Duplicate line ID {name}/{row}')
            seen.add(row); counts['lines']+=1
            path=list_items(line.get('path'),f'{name}/{row}/path')
            for level in path:
                required_text(level,f'{name}/{row}/path')
            section=sections.setdefault(tuple(path),dict(unit=name,path=path,line_ids=[],quotas=0,
                                                          native_creation_review_required=len(path)>1))
            section['line_ids'].append(row)
            decimal(line.get('qty'),f'{name}/{row}/qty')
            quotas=list_items(line.get('quotas'),f'{name}/{row}/quotas')
            for pos,quota in enumerate(quotas,1):
                section['quotas']+=1
                if not isinstance(quota,dict):
                    fail(f'Expected quota object in {name}/{row}')
                location=dict(unit=name,line=row,quota=pos)
                counts['quotas']+=1
                identity=quota.get('identity')
                if not isinstance(identity,list) or len(identity)!=4:
                    fail(f'Expected specialty, code, name, unit at {name}/{row}/{pos}')
                for field in identity:
                    required_text(field,f'{name}/{row}/{pos}')
                unit_text = required_text(quota.get('unit'), 'quota unit')
                spelling_change = unit_text != identity[3]
                if spelling_change:
                    if _unit_notation(unit_text) != _unit_notation(identity[3]):
                        fail(f'Quota unit mismatch at {name}/{row}/{pos}')
                    issues.append(dict(**location,code='UNIT_NOTATION_REVIEW',
                                       identity_unit=identity[3], quota_unit=unit_text))
                q=decimal(quota.get('qty'),f'{name}/{row}/{pos}/qty')
                if q.as_tuple().exponent < -4 and q != q.quantize(Decimal('0.0001')):
                    issues.append(dict(**location,code='QUOTA_QUANTITY_PRECISION_REVIEW',value=str(q)))
                vid=quota.get('vendor_id')
                if vid is None:
                    counts['supplements']+=1
                    issues.append(dict(**location,code='SUPPLEMENT_COMPONENTS_UNVERIFIED',identity=identity,
                                       note='Native supplement fee components are not yet write-verified'))
                else:
                    counts['library_quotas']+=1
                    if type(vid) is not int or vid <= 0:
                        fail(f'Invalid vendor ID at {name}/{row}/{pos}')
                    entry=indexed.get(vid)
                    if not entry or [entry['specialty'],entry['code'],entry['name']]!=identity[:3]:
                        issues.append(dict(**location,code='INDEX_IDENTITY_REVIEW',vendor_id=vid,identity=identity))
                    else:
                        if vid not in ids:
                            ids.append(vid)
                        if emit_draft_batches and not spelling_change:
                            label=line.get('name','')
                            # Two quota variants on one line must not be mistaken for a duplicate.
                            if isinstance(label,str) and len(quotas)>1:
                                label=f'{label} ({pos}/{len(quotas)})'
                            try:
                                if (not isinstance(label,str) or label.strip()!=label
                                        or not re.fullmatch(r'[^\x00-\x1f\x7f\[\]"\\]{1,40}',label)):
                                    raise Rejected('HANDOFF_LABEL_REVIEW','Review an exact 1-40 character scope label')
                                natural=natural_quantity(q,identity[3])
                                drafts.append(dict(location=location,item=dict(section=path,vendor_id=vid,
                                      expect_unit=identity[3],quantity=natural,item_label=label)))
                            except Rejected as exc:
                                issues.append(dict(**location,code='DRAFT_ITEM_REVIEW',reason=str(exc)))
                if quota.get('adjust'):
                    issues.append(dict(**location,code='RESOURCE_ADJUSTMENT_REVIEW',adjustment=quota['adjust']))
                for part in list_items(quota.get('parts'),f'{name}/{row}/{pos}/parts'):
                    if not isinstance(part,dict):
                        fail(f'Expected resource object in {name}/{row}/{pos}')
                    counts['parts']+=1
                    resource=required_text(part.get('code'),f'{name}/{row}/{pos}/resource')
                    usage=decimal(part.get('usage'),f'{name}/{row}/{pos}/{resource}/usage')
                    if usage.as_tuple().exponent < -4 and usage != usage.quantize(Decimal('0.0001')):
                        issues.append(dict(**location,code='RESOURCE_CONTENT_PRECISION_REVIEW',resource=resource,value=str(usage),
                                           note='Do not round; production native write remains unverified'))
                    if part.get('fixed'):
                        issues.append(dict(**location,code='FIXED_RESOURCE_QUANTITY_REVIEW',resource=resource))
                    if part.get('price') is None or part.get('price')=='':
                        issues.append(dict(**location,code='RESOURCE_PRICE_MISSING',resource=resource))
                    else:
                        decimal(part['price'],f'{name}/{row}/{pos}/{resource}/price')
        section_plan.extend(sections.values())
        for section in sections.values():
            if section['native_creation_review_required']:
                issues.append(dict(unit=name,code='NESTED_SECTION_REVIEW',path=section['path'],
                                   line_ids=section['line_ids'],quotas=section['quotas']))
        # Catalogue matching here does not prove native units or a unique live row.
        # At most 12 ids per candidate group request; actual live search remains bounded.
        for i in range(0,len(ids),12):
            batches.append(dict(unit=name,vendor_ids=ids[i:i+12],live_candidate_check_required=True))
        if emit_draft_batches:
            for i in range(0,len(drafts),5):
                chunk=drafts[i:i+5]
                draft_batches.append(dict(unit=name,items=[entry['item'] for entry in chunk],
                                          locations=[entry['location'] for entry in chunk],
                                          live_evidence_required=True,review_required=True))
        summaries.append(dict(unit=name,**counts,fee_basis_supplied=bool(unit.get('fees'))))
        for key in totals:
            totals[key]+=counts[key]
        issues.extend(_green_measure_issues(unit))
        if not unit.get('fees'):
            issues.append(dict(unit=name,code='FEE_BASIS_ABSENT',note='Supply reviewed native fees separately; do not infer them from project totals'))
    if document.get('investment') is not None:
        _check_plan(document['investment'])
    issue_counts={}
    for issue in issues:
        issue_counts[issue['code']]=issue_counts.get(issue['code'],0)+1
    return dict(schema='gccp.handoff-preflight.v1',source_sha256=document['sha256'].lower(),
                source_hash_verified=source_matches is True,totals=totals,units=summaries,
                candidate_batches=batches,section_plan=section_plan,issue_counts=issue_counts,
                issues=issues,draft_batches=draft_batches,native_write_authorized=False,
                native_import_complete=False,business_dispatches=0,save_dispatches=0)


def _check_plan(plan):
    if not isinstance(plan,dict) or type(plan.get('confirmed')) is not bool:
        fail('Invalid investment confirmation')
    required_text(plan.get('source'), 'investment.source')
    if decimal(plan.get('reserve'),'investment.reserve') > 100:
        fail('Invalid reserve percent')
    if plan.get('items') == []:
        return  # explicit zero other fees, distinct from no plan
    names = set()
    for item in list_items(plan.get('items'), 'investment.items'):
        if not isinstance(item,dict) or item.get('mode') not in ('fixed','percent'):
            fail('Invalid other fee')
        name = required_text(item.get('name'),'investment.name',limit=100)
        value = decimal(item.get('value'),'investment.value')
        if name in names or (item['mode']=='percent' and value>100):
            fail('Duplicate project fee or invalid rate')
        names.add(name)


def _verify_declared_measures(source, document):
    # Hashing the workfile alone cannot detect a fee declaration removed from the handoff.
    if not isinstance(source, dict) or source.get('format') != 'LiteCost/work/1':
        fail('Unknown LiteCost source document')
    def green_units(doc):
        result = {}
        for unit in list_items(doc.get('units'), 'source units'):
            if not isinstance(unit, dict):
                fail('Invalid source unit')
            basis = unit.get('basis')
            if isinstance(basis, dict) and basis.get('mode') == 'bj2025.green.v1':
                name = required_text(unit.get('name'), 'unit')
                if name in result:
                    fail('Duplicate source unit')
                result[name] = basis
        return result
    if source.get('investment') is not None:
        _check_plan(source['investment'])
    if source.get('investment') != document.get('investment'):
        fail('Source and handoff investment declarations differ')
    if green_units(source) != green_units(document):
        fail('BJ2025 source and handoff unit declarations differ')


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        fail('Duplicate JSON keys in source or handoff')
    return result


def _same_export(value, expected):
    # dict equality alone treats False as 0 (and True as 1).
    if isinstance(expected, dict):
        return (isinstance(value, dict) and value.keys() == expected.keys()
                and all(_same_export(value[k], v) for k, v in expected.items()))
    if isinstance(expected, list):
        return (isinstance(value, list) and len(value) == len(expected)
                and all(_same_export(v, e) for v, e in zip(value, expected)))
    return type(value) is type(expected) and value == expected


def _verify_paired_export(supplied, canonical):
    """Permit a renamed copy only in the known basename fields. Never change the input."""
    if not isinstance(supplied, dict):
        fail('Expected a handoff object')
    filename = required_text(supplied.get('source'), 'source filename', limit=255)
    if (filename != filename.strip() or any(c in filename for c in '<>:"/\\|?*')
            or not filename.lower().endswith('.lcwork') or not filename[:-7].strip('. ')):
        fail('Expected a workfile basename')
    expected = dict(canonical, source=filename)
    portable = canonical.get('portability')
    if portable is not None:
        if ('portability' not in supplied or 'handoff_preflight' not in supplied):
            fail('Missing paired review metadata. Keep the original handoff and re-export '
                 'a new JSON from the SHA-verified workfile with the paired LiteCost version')
        if (portable.get('schema') != 'LiteCost/handoff-portability/1'
                or portable.get('source_work_filename') != canonical['source']):
            fail('Unsupported paired portability declaration')
        expected['portability'] = dict(portable, source_work_filename=filename)
    if not _same_export(supplied, expected):
        fail('Handoff must be the complete paired export of this exact source')


def preflight_file(handoff, *, source=None, emit_draft_batches=False, project_scope=False):
    handoff=Path(handoff)
    if handoff.stat().st_size>32*1024*1024:
        fail('Handoff exceeds 32 MiB review limit')
    with handoff.open('rb') as stream:
        original_handoff = stream.read((32<<20)+1)
    if len(original_handoff)>32<<20:
        fail('Handoff exceeds 32 MiB review limit')
    document=json.loads(original_handoff.decode('utf-8-sig'), parse_float=Decimal, object_pairs_hook=_unique)
    source_matches=None
    if source is not None:
        is_work = Path(source).suffix.lower() == '.lcwork'
        with Path(source).open('rb') as stream:
            if is_work:
                raw = stream.read((32 << 20)+1)
                if len(raw) > 32 << 20:
                    fail('Source exceeds 32 MiB review limit')
                actual = hashlib.sha256(raw).hexdigest()
            else:
                actual=hashlib.file_digest(stream,'sha256').hexdigest()
        if not isinstance(document,dict) or actual!=str(document.get('sha256','')).lower():
            fail('Source workfile SHA256 differs from handoff')
        if is_work:
            _verify_declared_measures(json.loads(raw.decode('utf-8-sig'), parse_float=Decimal, object_pairs_hook=_unique), document)
        source_matches=True
    _,entries=bundled_index()
    result = preflight(document,index_entries=entries,source_matches=source_matches,emit_draft_batches=emit_draft_batches)
    result['handoff_sha256']=hashlib.sha256(original_handoff).hexdigest()
    if project_scope:
        if source is None or not is_work:
            fail('Project scope requires a verified .lcwork source')
        result['project_scope'] = dict(
            status=('source_absent' if document.get('investment') is None else
                    'confirmed_plan' if document['investment']['confirmed'] else 'unconfirmed_plan'),
            native_transfer_supported=False, target_review_required=True)
    return result


def fee_transfer(handoff, source, source_hash, target, target_hash, after=None, after_hash=None):
    """Optional private pairing. Never download a component or start a host."""
    if not target or not re.fullmatch('[0-9a-fA-F]{64}',target_hash or ''):
        fail('Fee transfer requires a target and its SHA256')
    if not source or Path(source).suffix.lower()!='.lcwork':
        fail('Fee transfer requires the original workfile')
    if (after is None)!=(after_hash is None) or (after and not re.fullmatch('[0-9a-fA-F]{64}',after_hash)):
        fail('After archive and SHA256 must be supplied together')
    try:
        from litecost import fee_transfer as transfer, bridge, work
    except ImportError as exc:
        raise Rejected('PAIRED_LITECOST_REQUIRED','Use the paired private LiteCost revision') from exc
    _check_source_export(handoff, source, source_hash, bridge, work)
    return transfer.prepare(source,source_hash,target,target_hash.lower(),after=after,
                            after_sha256=after_hash.lower() if after_hash else None)


def _check_source_export(handoff, source, source_hash, bridge, work, *, handoff_sha=None):
    with Path(handoff).open('rb') as stream:
        raw = stream.read((32<<20)+1)
    if len(raw)>32<<20:
        fail('Handoff size changed')
    if handoff_sha is not None and hashlib.sha256(raw).hexdigest()!=handoff_sha:
        fail('Handoff changed after initial review')
    supplied = json.loads(raw.decode('utf-8-sig'), parse_float=Decimal, object_pairs_hook=_unique)
    canonical = bridge.handoff(work.read(source),Path(source),source_hash)
    _verify_paired_export(supplied, canonical)


def archive_review(handoff, source, result, baseline, baseline_sha, target, target_sha):
    """Paired offline reconciliation only. All fingerprints are mandatory."""
    if not source or not baseline or not target or not result.get('source_hash_verified'):
        fail('Require the source workfile, baseline and comparison archives')
    for digest in (baseline_sha, target_sha):
        if not re.fullmatch('[a-fA-F0-9]{64}', digest or ''):
            fail('Both archive SHA256 values are required')
    try:
        from litecost import bridge, cross_archive, work
    except ImportError as exc:
        raise Rejected('PAIRED_LITECOST_REQUIRED','Use the paired LiteCost archive review') from exc
    sha = result['source_sha256']
    if not result.get('handoff_sha256'):
        fail('Missing initial handoff digest')
    _check_source_export(handoff,source,sha,bridge,work,handoff_sha=result['handoff_sha256'])
    try:
        return cross_archive.review(source,sha,baseline,baseline_sha.lower(),target,target_sha.lower())
    except ValueError as exc:
        fail(str(exc))
