"""Offline handoff validation and candidate batching; does not dispatch native writes."""
from decimal import Decimal, InvalidOperation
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
                if quota.get('unit')!=identity[3]:
                    fail(f'Quota unit mismatch at {name}/{row}/{pos}')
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
                        if emit_draft_batches:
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
        if not unit.get('fees'):
            issues.append(dict(unit=name,code='FEE_BASIS_ABSENT',note='Supply reviewed native fees separately; do not infer them from project totals'))
    issue_counts={}
    for issue in issues:
        issue_counts[issue['code']]=issue_counts.get(issue['code'],0)+1
    return dict(schema='gccp.handoff-preflight.v1',source_sha256=document['sha256'].lower(),
                source_hash_verified=source_matches is True,totals=totals,units=summaries,
                candidate_batches=batches,section_plan=section_plan,issue_counts=issue_counts,
                issues=issues,draft_batches=draft_batches,native_write_authorized=False,
                native_import_complete=False,business_dispatches=0,save_dispatches=0)


def preflight_file(handoff, *, source=None, emit_draft_batches=False):
    handoff=Path(handoff)
    if handoff.stat().st_size>32*1024*1024:
        fail('Handoff exceeds 32 MiB review limit')
    document=json.loads(handoff.read_text(encoding='utf-8-sig'),parse_float=Decimal)
    source_matches=None
    if source is not None:
        with Path(source).open('rb') as stream:
            actual=hashlib.file_digest(stream,'sha256').hexdigest()
        if not isinstance(document,dict) or actual!=str(document.get('sha256','')).lower():
            fail('Source workfile SHA256 differs from handoff')
        source_matches=True
    _,entries=bundled_index()
    return preflight(document,index_entries=entries,source_matches=source_matches,emit_draft_batches=emit_draft_batches)
