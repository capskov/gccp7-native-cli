"""Edit one verified existing main material cell and read back the budget."""
from contextlib import closing
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from .native_batch_tx import cas_update_command, parse_grid_decimal, verify_terminal_reentry
from .native_build import TEMPLATES, compile_bridge, profile_path, with_sdk_boundary, BUDGET_PROFILE
from .native_cli import Rejected, digest, encoded, initialize_commands, runtime_config
from .native_delete import load_bridge, save_result
from .native_runtime import _replace, displayed_quantity, normalize_quantity, render_transport
from .native_worker_support import (
    Ledger, RuntimeProfile, SessionManager, WindowsDesktop, execution_lock, project_window_prefix, rows, table,
)
from .ports import SessionContext
from .price_state import PriceStateChanged, display_decimal, require_unchanged
from gccp_foundation.execution.session import exact_project_window
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts

_RESOURCE_REENTRY_STATUSES = frozenset({
    'native_material_edit_verified_not_saved',
    'native_quota_quantity_verified_not_saved',
    'native_quota_quantity_no_dispatch_verified',
    'native_concrete_grade_not_changed_verified',
    'native_section_rename_verified_not_saved',
    'native_unit_rename_verified_not_saved',
    'native_project_rename_verified_not_saved',
    'native_supplement_unit_price_verified_not_saved',
    'native_supplement_component_price_verified_not_saved',
})


def _parse_decimal(value):
    try:
        return parse_grid_decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f'Invalid decimal cell: {value!r}') from exc


def main_material_quantity(quota_quantity, content):
    return (_parse_decimal(quota_quantity) * _parse_decimal(content)).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)


def normalize_trial_resource_content(value):
    """Exact decimal input for a high precision experiment; never rounds."""
    try:
        q = Decimal(str(value))
        if not q.is_finite() or q < 0 or q > 1000000 or q.as_tuple().exponent < -8:
            raise ValueError('unsafe content')
    except (InvalidOperation, ValueError) as exc:
        raise Rejected('RESOURCE_PRECISION_TRIAL_INVALID',
                       'Provide nonnegative content with at most eight decimal places') from exc
    if q == 0:
        return '0'
    text = format(q, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def native_content_plan(value, quota_quantity, market_price=None):
    """Explicit four-place planning, not a silent alteration of source data.

    The observed original editor computed using 0.1111 rather than 0.11112.
    ROUND_HALF_UP is an opt-in reviewed proposal, not proof of all native tie rules.
    """
    raw = normalize_trial_resource_content(value)
    try:
        quantity = Decimal(str(quota_quantity).replace(',', ''))
    except InvalidOperation as exc:
        raise Rejected('RESOURCE_PRECISION_INVALID', 'Require a nonnegative reviewed quota quantity') from exc
    if not quantity.is_finite() or quantity < 0:
        raise Rejected('RESOURCE_PRECISION_INVALID', 'Require a nonnegative reviewed quota quantity')
    proposed = Decimal(raw).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)
    effective = normalize_quantity(format(proposed,'f'), allow_zero=True)
    raw_quantity = quantity * Decimal(raw)
    native_quantity = quantity * proposed
    result = dict(policy='explicit-reviewed-four-decimal',
                  requested_content=str(value), normalized_source_content=raw, effective_content=effective,
                  content_delta=str(proposed-Decimal(raw)),
                  midpoint=(abs(proposed-Decimal(raw)) == Decimal('0.00005')),
                  original_resource_quantity=str(raw_quantity),
                  effective_resource_quantity=str(native_quantity),
                  resource_quantity_delta=str(native_quantity-raw_quantity),
                  tie_rule='proposed ROUND_HALF_UP; original tie behavior not established')
    if market_price is not None:
        try:
            price=Decimal(str(market_price).replace(',',''))
        except InvalidOperation as exc:
            raise Rejected('RESOURCE_PRECISION_INVALID', 'Invalid market price') from exc
        if not price.is_finite() or price < 0:
            raise Rejected('RESOURCE_PRECISION_INVALID', 'Invalid market price')
        original_amount=(raw_quantity*price).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
        native_amount=(native_quantity*price).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
        result.update(reviewed_market_price=str(price), original_amount=str(original_amount),
                      effective_amount=str(native_amount), amount_delta=str(native_amount-original_amount))
    return result


def exact_decimal_display(value, expected):
    """Accept formatting differences only, not a differently rounded value."""
    try:
        actual = Decimal(value.replace(',', ''))
        wanted = Decimal(expected)
        return actual.is_finite() and wanted.is_finite() and actual == wanted
    except (InvalidOperation, AttributeError, TypeError):
        return False


def observation_plan(source, effective, parent_quantity, price):
    # This is a predeclared hypothesis, not a conversion applied to the outbound setter.
    plan = native_content_plan(source, parent_quantity, price)
    raw = Decimal(plan['normalized_source_content'])
    candidate = Decimal(normalize_trial_resource_content(effective))
    qty = Decimal(str(parent_quantity).replace(',', ''))
    unit_price = Decimal(plan['reviewed_market_price'])
    used = candidate*qty
    amount = (used*unit_price).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    if (candidate <= 0 or candidate.as_tuple().exponent < -4
            or not 0 < abs(candidate-raw) <= Decimal('0.00005')
            or qty <= 0 or unit_price <= 0 or used.as_tuple().exponent < -12
            or used != used.quantize(Decimal('.0001')) or amount == Decimal(plan['original_amount'])):
        raise Rejected('RESOURCE_PRECISION_TRIAL_INVALID','Require a discriminating nearest positive four-place hypothesis')
    return dict(setter_input=str(raw), effective_hypothesis=str(candidate),
                raw_quantity=plan['original_resource_quantity'], raw_amount=plan['original_amount'],
                expected_quantity=str(used), expected_amount=str(amount),
                midpoint=plan['midpoint'], scope='current test resource only; not a default rounding policy')


def observe_content(plan, actual):
    # Accept only the original or the declared effective rendering. The extended
    # quantity and market amount must independently match the one declared outcome.
    if (len(actual) != 13 or actual[10:12] != ['false', 'true']
            or not any(exact_decimal_display(actual[6], plan[k]) for k in ('setter_input','effective_hypothesis'))
            or not exact_decimal_display(actual[7], plan['expected_quantity'])
            or not exact_decimal_display(actual[9], plan['expected_amount'])):
        raise ValueError('Precision observation differs from the declared hypothesis')
    return dict(plan, displayed=actual[6], quantity=actual[7], amount=actual[9])


def verify_content_trial(request, workcopy):
    """Require an explicitly identified test file; a production workcopy is not a trial."""
    import hashlib
    trial = Path(workcopy)
    expected = request.get('trial_content_sha256', '')
    if (trial.suffix.lower() != '.gpb7' or not trial.stem.endswith('测试版')
            or not re.fullmatch(r'[a-f0-9]{64}', expected)):
        raise Rejected('RESOURCE_PRECISION_TEST_ONLY',
                       'Use an explicitly named 测试版 GPB7 and its reviewed SHA256')
    with trial.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != expected:
        raise Rejected('RESOURCE_PRECISION_TEST_HASH_MISMATCH', 'The test copy changed; review its current SHA256')


def validate_unit_path(path, project_name, expected):
    if (not isinstance(path, list) or not 2 <= len(path) <= 12
            or any(not isinstance(s, str) or not s.strip() or len(s) > 160
                   or any(ord(c) < 32 for c in s) for s in path)
            or path[0] != project_name or path[-1] != expected):
        raise Rejected('UNIT_PATH_INVALID', 'Full path must start at the reviewed project and end at the exact old unit name')
    return path


def native_spec_replacement(old, actual, value):
    """Native catalog replacement changes code and clears price; never changes quantity."""
    return (len(old) == len(actual) == 13 and actual[3] == value
            and actual[0] != old[0] and bool(actual[0])
            and actual[1:3] == old[1:3] and actual[4:8] == old[4:8]
            and actual[10:] == old[10:] and Decimal(actual[8]) == 0 and Decimal(actual[9]) == 0)


def normalize_spec_owner(old, actual, resource_name, value):
    actual = actual.copy()
    if actual[1] == '换':
        actual[1] = old[1]
    expected = old[2] + ' \x7f换为【' + resource_name + value + '】'
    if actual[2] == expected:
        actual[2] = old[2]
    return actual


def confirm_supplement_price(state, runtime_root, command_id):
    """Continue one owned price-allocation modal without replaying the setter."""
    with closing(Ledger(state)) as store:
        record=store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?',(command_id,)).fetchone()
        if not record or record['phase']!='armed_unknown':
            raise Rejected('COMMAND_CHANGED','One original pending price setter required')
        result=json.loads(record['result']);project_id=record['project_id']
        with execution_lock(state,project_id):
            proof=store.read_evidence(result['preflight_evidence_id'],project_id);data=proof['data'];request=data['request']
            if request.get('price_components'):
                raise Rejected('SUPPLEMENT_COMPONENTS_REVIEW_REQUIRED','Use supplement-price-verify for a component-bearing original write; do not confirm a second time')
            if request['field']!='quota-price' or digest(request)!=record['request_digest']:
                raise Rejected('PRICE_INTENT_MISMATCH','Original reviewed supplement price required')
            project=store.db.execute('SELECT * FROM projects WHERE project_id=?',(project_id,)).fetchone()
            meta=json.loads(project['metadata']);ctx=SessionContext(**meta['session']);profile=profile_path(ctx.profile_id)
            desktop=WindowsDesktop();runtime_profile=RuntimeProfile.load(profile)
            def validate_original():
                runtime_profile.verify()
                windows=[w for w in desktop.windows() if w['hwnd']==ctx.hwnd and w['pid']==ctx.pid
                         and exact_project_window(w,meta['workcopy_path'])]
                if (not meta.get('owned_workcopy') or len(windows)!=1
                        or desktop.process(ctx.pid)['created_filetime']!=ctx.created_filetime):
                    raise Rejected('PRICE_INTENT_MISMATCH','Original project/process window changed')
            validate_original()
            dispatches=[json.loads(Path(p).read_text(encoding='utf-8')) for p in result['ipc_records']]
            dispatches=[d for d in dispatches if d['operation']=='material.edit']
            if len(dispatches)!=1 or dispatches[0]['request'].get('outer_intent_id')!=data['intent_id']:
                raise Rejected('PRICE_INTENT_MISMATCH','One original setter intent required')
            dispatch=dispatches[0];target=dispatch['request']['expected_target']
            bridge=build_material_bridge(Path(runtime_root).resolve()/'price-confirm'/uuid.uuid4().hex,command_id,meta,profile,operation='material.confirm-unit-price')
            confirmation=bridge.call('material.confirm-unit-price',data['intent_id'],expected_target=target,timeout=25)
            after=bridge.call('inspect',timeout=25)
            receipt_path=Path(result['runtime'])/'build'/(dispatch['request']['nonce']+'.json')
            receipt=json.loads(receipt_path.read_text(encoding='utf-8'))
            if (receipt.get('nonce')!=dispatch['request']['nonce'] or receipt.get('pid')!=ctx.pid
                    or receipt.get('created_filetime')!=ctx.created_filetime or not receipt.get('setter_accepted')
                    or receipt.get('business_dispatches')!=1 or not confirmation.get('supplement_price_confirmation')):
                raise Rejected('PRICE_INTENT_MISMATCH','Original native setter receipt missing')
            before_rows=rows(table(data['capture'],'工程量表达式'));after_rows=rows(table(after,'工程量表达式'));path=request['path']
            if before_rows.keys()!=after_rows.keys() or after['pid']!=ctx.pid or after['created_filetime']!=ctx.created_filetime:
                raise Rejected('PRICE_READBACK_MISMATCH','Budget/session changed')
            old=before_rows[path]['values'];actual=after_rows[path]['values']
            if (old[1]!='补' or old[7]!=request['expected'] or Decimal(actual[7])!=Decimal(request['value'])
                    or Decimal(actual[8])!=(Decimal(actual[6])*Decimal(request['value'])).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
                    or actual[:7]+actual[9:]!=old[:7]+old[9:]):
                raise Rejected('PRICE_READBACK_MISMATCH','Supplement unit price does not match reviewed result')
            for key,row in before_rows.items():
                if key==path:continue
                a=row['values'];b=after_rows[key]['values']
                if path.startswith(key+'/'):a,b=a[:7]+a[10:],b[:7]+b[10:]
                if a!=b:raise Rejected('PRICE_READBACK_MISMATCH','Unrelated budget field changed')
            validate_original()
            evidence=store.put_evidence(project_id,ctx.session_id,'native_material_edit_readback',dict(capture=after,original_dispatch=receipt,confirmation=confirmation,preflight_evidence_id=result['preflight_evidence_id']))
            result.update(status='native_supplement_unit_price_verified_not_saved',evidence_id=evidence,quota=actual,new_setter_dispatches=0,confirmation_dispatches=1)
            result.pop('error',None);save_result(store,result,'readback_verified');return result


def select_budget_row(state, runtime_root, project_id, path, *, column=0):
    """Use the already verified focus adapter; certify identical budget before/after."""
    if type(column) is not int or not 0 <= column < 13:
        raise Rejected('NAVIGATION_COLUMN_INVALID', 'Budget column must be between 0 and 12')
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if project is None:
            raise Rejected('PROJECT_NOT_BOUND', 'Bind the current project first')
        with execution_lock(store.root, project['file_id']):
            if store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'", (project_id,)).fetchone():
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve the pending command first')
            meta = json.loads(project['metadata'])
            ctx = SessionContext(**meta['session'])
            profile = profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
            manager.validate_session(ctx)
            directory = Path(runtime_root)/'navigation'/uuid.uuid4().hex
            command = 'select-'+uuid.uuid4().hex
            bridge = build_material_bridge(directory, command, meta, profile, navigation_only=True)
            try:
                before = bridge.call('inspect', timeout=25)
            except TimeoutError as exc:
                raise Rejected('SELECT_INSPECTION_TIMEOUT',
                               f'{command}: initial read unresolved. No selection sent. '
                               f'Preserve the request and check {directory.resolve()}') from exc
            budget = table(before, '工程量表达式')
            original = rows(budget)
            if path not in original or original[path]['values'][1] not in ('定', '换', '补'):
                raise Rejected('QUOTA_TARGET_MISMATCH', 'Exact current quota path required')
            focus = bridge.call('material.focus', expected_target=dict(path=path, quota=original[path]['values'],
                                                                        focus_column=column))
            after = bridge.call('inspect', timeout=25)
            current = table(after, '工程量表达式')
            manager.validate_session(ctx)
            if (rows(current) != original or current['current']['row_path_session_only'] != path
                    or current['current'].get('column_session_only') != column
                    or focus.get('business_dispatches') != 0 or focus.get('application_selection_changed') is not True):
                raise Rejected('NAVIGATION_READBACK_MISMATCH', 'Selection or unchanged budget could not be verified')
            return dict(status='native_quota_selection_verified', path=path, business_dispatches=0, capture=after, ipc_records=bridge.records)


def build_material_bridge(directory, command, meta, profile, *, operation='material.edit', template='material_edit.h.in',
                          quantity_plan=None, navigation_only=False, headers=None):
    generated = render_transport(TEMPLATES, directory, command, meta['session'], profile,
                                 project_window_prefix(meta['workcopy_path']))
    generated['operations.h'] = (TEMPLATES / template).read_text(encoding='utf-8')
    if navigation_only:
        if quantity_plan is not None or template != 'material_edit.h.in':
            raise Rejected('NAVIGATION_INVALID', 'Navigation requires a dedicated read-only build')
        generated['operations.h'] = '#define GCCP_RESOURCE_SCAN\n' + generated['operations.h']
    if quantity_plan is not None:
        # Only literal JSON data goes into the compiled allowlist. No caller-supplied C++.
        plan = encoded(quantity_plan).encode('utf-8').hex()
        chunks = [f'    data.append("{plan[i:i+2048]}");' for i in range(0, len(plan), 2048)]
        generated['operations.h'] = '\n'.join([
            '#define GCCP_QUANTITY_BATCH', 'static QJsonArray reviewedQuantities() {', '    QByteArray data;',
            *chunks, '    return QJsonDocument::fromJson(QByteArray::fromHex(data)).array();', '}',
            generated['operations.h']])
    guard = 'QStringList{"insert","material.confirm","note.commit","quantity.commit","name.set","quantity.set","quantity.normal.zero","quantity.normal.one","save"}.contains(op)'
    operations = (operation,) if isinstance(operation, str) else operation
    operation_guard = ' || '.join(f'op == "{name}"' for name in operations)
    generated['bridge.cpp'] = _replace(generated['bridge.cpp'], guard, operation_guard)
    if headers is not None:
        if not navigation_only:
            raise Rejected('NAVIGATION_INVALID', 'Use shared SDK headers only for multi-part resource navigation')
        generated['bridge.cpp'] = with_sdk_boundary(generated['bridge.cpp'])
    directory.mkdir(parents=True)
    for filename, source in generated.items():
        (directory / filename).write_text(source, encoding='utf-8', newline='\n')
    compile_bridge(directory, headers=headers)
    return load_bridge(directory)


def check_budget_quantity(material,request):
    if (len(material)!=15 or material[1]!='标' or material[4]!='m3'
            or not re.fullmatch(r'\d+(?:\.\d{1,4})?',material[5])
            or not re.fullmatch(r'\d+(?:\.\d{1,4})?',material[6])
            or Decimal(material[5])!=Decimal(material[6]) or Decimal(material[5])<=0
            or Decimal(request['value'])<=0 or Decimal(request['value'])==Decimal(material[5])):
        raise Rejected('BUDGET_QUANTITY_SCOPE','Only a plain positive m3 quantity with matching display is supported')
    if ([material[i] for i in (0,2,4,5,14)] !=
            [request[k] for k in ('quota_code','quota_name','quota_unit','expected','quota_note')]):
        raise Rejected('QUOTA_TARGET_MISMATCH', 'The budget quota differs from the reviewed snapshot')


def edit_material(state, runtime_root, request, *, check_only=False):
    command = request['command_id']
    formula_edit = request['field'] == 'quantity-expression'
    if formula_edit and not re.fullmatch(r'[a-f0-9]{64}', request.get('trial_sha256', '')):
        raise Rejected('QUANTITY_FORMULA_DISABLED', 'Pass the reviewed test-copy SHA-256; wildcard unlock is not supported')
    quota_edit = request['field'] in ('quantity', 'quantity-expression')
    quota_price = request['field'] == 'quota-price'
    if 'price_components' in request:
        from .native_supplement import reviewed_components
        if not quota_price or Decimal(request['expected'])!=0:
            raise Rejected('SUPPLEMENT_COMPONENTS_INVALID','Only a verified zero-price supplemental item can receive this allocation')
        request['price_components']=reviewed_components(request['price_components'])
        if sum(map(Decimal,request['price_components'].values()))!=Decimal(request['value']):
            raise Rejected('SUPPLEMENT_COMPONENTS_INVALID','Allocation must equal the reviewed unit price')
    resource_text_column = {'resource-name': 2, 'resource-specification': 3}.get(request['field'])
    resource_text = resource_text_column is not None
    identity_edit = request['field'] == 'name' or resource_text
    price_slice = slice(8, 10) if resource_text else slice(7, 10)
    expect_unpriced = request.get('expect_unpriced', False)
    if expect_unpriced and not identity_edit:
        raise Rejected('MATERIAL_PRICE_GUARD_INVALID', '--expect-unpriced requires a material name or specification edit')
    observe = 'trial_expected_effective' in request
    if observe and (request['field'] != 'resource-content' or not request.get('trial_content_sha256')
                    or request.get('native_content_round4')):
        raise Rejected('RESOURCE_PRECISION_TEST_ONLY','Observation requires exact resource-content trial')
    resource_edit = request['field'] == 'resource-content' or resource_text
    concrete_edit = request['field'] == 'concrete-grade'
    section_edit = request['field'] == 'section-name'
    unit_edit = request['field'] == 'unit-name'
    if unit_edit and 'unit_path' in request:
        validate_unit_path(request['unit_path'], request['project_name'], request['expected'])
    tree_edit = request['field'] == 'project-name' or unit_edit
    quota_text = request['field'] in ('quota-name', 'quota-note')
    text_edit = quota_text or section_edit
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', command):
        raise Rejected('IDENTIFIER_INVALID', 'Provide a bounded command ID')
    minimum_depth = 2 if section_edit else 3
    if not tree_edit and not re.fullmatch(
            r'/\d+' if resource_edit else rf'(?:/\d+){{{minimum_depth},12}}', request['path']):
        raise Rejected('MATERIAL_PATH_INVALID', 'Use the current native-inspect material row path')
    if formula_edit:
        from .quantity_expressions import review_expression
        reviewed = review_expression(request['value'], request['reviewed_result'], variables=request.get('variables'))
        request['evaluated_quantity'] = reviewed['evaluated_quantity']
    elif quota_edit or quota_price or request['field'] in ('content', 'resource-content'):
        if request.get('native_content_round4'):
            if ('trial_content_sha256' in request or request['field'] != 'resource-content'
                    or not request.get('select_quota') or not request.get('quota_name') or not request.get('quota_unit')):
                raise Rejected('RESOURCE_PRECISION_MODE_INVALID','Explicit native content plan requires exact parent identity; cannot combine experiment and rounding modes')
            plan = native_content_plan(request['value'], request['quota_quantity'])
            request['requested_content'] = plan['requested_content']
            request['value'] = plan['effective_content']
        elif 'trial_content_sha256' in request:
            if request['field'] != 'resource-content' or not request.get('select_quota') or not request.get('quota_name') or not request.get('quota_unit'):
                raise Rejected('RESOURCE_PRECISION_TEST_ONLY', 'High precision trial requires exact parent identity and --resource-content')
            request['value'] = normalize_trial_resource_content(request['value'])
        else:
            request['value'] = normalize_quantity(request['value'], allow_zero=not quota_edit)
    elif not request['value'].strip() or len(request['value']) > 160:
        raise Rejected('MATERIAL_NAME_INVALID', 'Provide a nonempty name of at most 160 characters')
    signature = digest(request)
    project_id = request['project_id']
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if project is None:
            raise Rejected('PROJECT_NOT_BOUND', 'Bind the current project first')
        with execution_lock(store.root, project['file_id']):
            prior = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command,)).fetchone()
            if prior:
                if prior['request_digest'] == signature and prior['phase'] == 'readback_verified':
                    return {**json.loads(prior['result']), 'receipt_only': True}
                raise Rejected('COMMAND_ALREADY_RECORDED', 'Check the existing command receipt before any further write')
            ctx = SessionContext(**json.loads(project['metadata'])['session'])
            is_budget = ctx.profile_id == BUDGET_PROFILE
            if is_budget and request['field']!='quantity':
                raise Rejected('BUDGET_QUANTITY_SCOPE','Only the quota-quantity command is enabled for GBQ7')
            profile = profile_path(ctx.profile_id,allow_budget=True) if is_budget else profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
            meta = manager.validate_session(ctx)
            if (meta.get('dirty') or store.load_pending(project_id) or NativeSaveAttempts(store).active(project_id)
                    or store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                        (project_id,)).fetchone()):
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve the pending command before editing')
            if formula_edit:
                import hashlib
                trial = Path(meta['workcopy_path'])
                if not trial.stem.endswith('测试版'):
                    raise Rejected('QUANTITY_FORMULA_TEST_ONLY', 'Use an explicitly named 测试版 workcopy')
                with trial.open('rb') as stream:
                    trial_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
                if trial_hash != request['trial_sha256']:
                    raise Rejected('QUANTITY_FORMULA_TEST_HASH_MISMATCH', 'The test copy differs from the reviewed snapshot')
            if 'trial_content_sha256' in request:
                verify_content_trial(request, meta['workcopy_path'])
            if 'trial_price_components_sha256' in request:
                verify_content_trial({'trial_content_sha256':request['trial_price_components_sha256']},meta['workcopy_path'])
            directory = Path(runtime_root).resolve() / 'material-edit' / uuid.uuid4().hex
            bridge = build_material_bridge(directory, command, meta, profile)
            before = bridge.call('inspect', timeout=25)
            path = request['path']
            parent = path.rsplit('/', 1)[0]
            budget = table(before, '工程量表达式')
            original = rows(budget)
            if formula_edit and request.get('variables'):
                from .native_quantity_variables import VARIABLE_HEADERS, literal_variables, unique_table
                variable_table = unique_table(before, VARIABLE_HEADERS)
                def variables_from_live(snapshot):
                    cols = [snapshot['headers'].index(v) for v in VARIABLE_HEADERS]
                    return [dict(zip(('name','description','unit','formula','value'),
                                     (row['values'][c] for c in cols),strict=True))
                            for row in snapshot['rows']]
                live_values = literal_variables(request['value'], variables_from_live(variable_table))
                if set(live_values) != set(request['variables']) or any(
                        Decimal(v) != Decimal(request['variables'][k]) for k,v in live_values.items()):
                    raise Rejected('QUANTITY_FORMULA_VARIABLE_DRIFT', 'A referenced live variable differs from the review')
            if resource_edit and request.get('select_quota'):
                owner = original.get(request['select_quota'], {}).get('values', [])
                if (len(owner) != 13 or owner[:4] != [request['quota_code'], owner[1],
                        request.get('quota_name'), request.get('quota_unit')] or owner[1] not in ('定', '换')
                        or owner[6] != request['quota_quantity'] or owner[12] != request['quota_note']):
                    raise Rejected('RESOURCE_TARGET_MISMATCH', 'Selected path does not match the requested owner')
                bridge.call('material.focus', expected_target=dict(path=request['select_quota'], quota=owner), timeout=25)
                before = bridge.call('inspect', timeout=25)
                budget = table(before, '工程量表达式')
                if rows(budget) != original or budget['current'].get('row_path_session_only') != request['select_quota']:
                    raise Rejected('RESOURCE_TARGET_MISMATCH', 'Could not verify selection and unchanged budget')
            if resource_edit:
                resources = table(before, '单位')
                current = budget['current']
                quota = current.get('values', [])
                material = rows(resources).get(path, {}).get('values', [])
                if (not current.get('verified') or len(quota) != 13 or quota[0] != request['quota_code']
                        or quota[1] not in ('定', '换')
                        or quota[6] != request['quota_quantity'] or quota[12] != request['quota_note']
                        or quota[2] != request.get('quota_name', quota[2]) or quota[3] != request.get('quota_unit', quota[3])
                        or len(material) != 13 or material[0] != request['material_code']
                        or material[resource_text_column if resource_text else 6] != request['expected'] or material[10] != 'false'):
                    raise Rejected('RESOURCE_TARGET_MISMATCH', 'Check the selected quota and current resource row')
            material = original.get(path, {}).get('values', [])
            quota = original.get(parent, {}).get('values', [])
            column = {'name': 2, 'quantity': 5 if is_budget else 4, 'quantity-expression': 4, 'content': 5, 'resource-content': 6,
                      'quota-name': 2, 'quota-note': 12, 'section-name': 2, 'resource-specification': 3, 'resource-name': 2,
                      'project-name': 0, 'unit-name': 0, 'concrete-grade': 2, 'quota-price': 7}[request['field']]
            if tree_edit:
                if not request['expected'].strip() or request['expected'] == request['value']:
                    raise Rejected('PROJECT_NAME_INVALID', 'Provide the exact current project name and a different new name')
                material = [request['expected']]
            elif resource_edit:
                quota = budget['current']['values']
                material = rows(resources)[path]['values']
                expected_quantity = Decimal(material[7].replace(',', '')) if resource_text else Decimal(quota[6].replace(',', '')) * Decimal(request['value'])
                if observe:
                    if material[1] != '材' or material[10:12] != ['false','true']:
                        raise Rejected('RESOURCE_PRECISION_TEST_ONLY','Only active unfixed ordinary material rows')
                    observation = observation_plan(request['value'],request['trial_expected_effective'],quota[6],material[8])
                    expected_quantity = Decimal(observation['expected_quantity'])
                if request.get('native_content_round4'):
                    plan = native_content_plan(request['requested_content'], quota[6], material[8])
                    if plan['effective_content'] != request['value']:
                        raise Rejected('RESOURCE_PRECISION_MODE_INVALID','Reviewed rounding plan changed')
            elif section_edit:
                if (len(material) != 13 or material[:3] != ['', '部', request['expected']]
                        or request['value'] == request['expected']):
                    raise Rejected('SECTION_TARGET_MISMATCH', 'Use a section path and its exact current name')
                for sibling_path, sibling in original.items():
                    if (sibling_path.rsplit('/', 1)[0] == parent
                            and sibling['values'][:3] == ['', '部', request['value']]):
                        raise Rejected('SECTION_NAME_EXISTS', 'A sibling section already uses this name')
                expected_quantity = Decimal(material[6])
            elif concrete_edit:
                replacement = re.fullmatch(r'(\d{10})  预拌混凝土 (C\d+)', request['value'])
                if (len(material) != 13 or material[:4] != [request['quota_code'], material[1],
                        request.get('quota_name'), request.get('quota_unit')]
                        or material[1] not in ('定', '换') or material[6] != request['quota_quantity']
                        or material[12] != request['quota_note'] or not replacement or not check_only
                        or not re.fullmatch(r'C\d+', request['expected'])
                        or not re.fullmatch(r'\d{10}', request['material_code'])
                        or replacement[1] == request['material_code'] or replacement[2] == request['expected']):
                    raise Rejected('CONCRETE_TARGET_MISMATCH', 'Use --check-only with the exact selected quota and candidate material')
            elif quota_text:
                if (len(material) != 13 or material[1] not in ('定', '换', '补')
                        or material[:4] != [request['quota_code'], material[1],
                        request.get('quota_name'), request.get('quota_unit')]
                        or material[6] != request['quota_quantity'] or material[12] != request['quota_note']
                        or material[column] != request['expected']):
                    raise Rejected('QUOTA_TARGET_MISMATCH', 'The quota differs from the reviewed snapshot')
                expected_quantity = Decimal(material[6])
            elif quota_price:
                if (len(material) != 13 or material[1] != '补'
                        or material[0] != request['quota_code'] or material[2] != request['quota_name']
                        or material[3] != request['quota_unit'] or material[6] != request['quota_quantity']
                        or material[12] != request['quota_note'] or material[7] != request['expected']):
                    raise Rejected('QUOTA_PRICE_TARGET_MISMATCH', 'Only an exact supplemental item may receive a reviewed unit price')
                expected_quantity = Decimal(material[6])
                if 'price_components' in request:
                    selected=budget.get('current',{})
                    if not selected.get('verified') or selected.get('row_path_session_only')!=path:
                        bridge.call('material.focus',expected_target=dict(path=path,quota=material),timeout=25)
                        focused=bridge.call('inspect',timeout=25)
                        focused_budget=table(focused,'工程量表达式')
                        if rows(focused_budget)!=original or not focused_budget.get('current',{}).get('verified') or focused_budget['current']['row_path_session_only']!=path:
                            raise Rejected('SUPPLEMENT_COMPONENTS_INVALID','The original supplemental owner was not uniquely selected')
                        before=focused;budget=focused_budget
                    if table(before,'单位')['rows']:
                        raise Rejected('SUPPLEMENT_COMPONENTS_INVALID','The zero-price supplementary item already has resource rows')
            elif quota_edit:
                if is_budget:
                    from .native_bootstrap import budget_rows_sha256, verify_budget_stage
                    check_budget_quantity(material,request)
                    if sum(row['values'][:5]==material[:5] for row in budget['rows'])!=1:
                        raise Rejected('BUDGET_QUANTITY_SCOPE','The target code, category, name and unit must be unique')
                    verify_budget_stage(meta,ctx,runtime_root,before)
                elif (len(material) != 13 or material[1] not in ('定', '换', '补')
                        or material[:4] != [request['quota_code'], material[1],
                        request['quota_name'], request['quota_unit']]
                        or material[4] != request['expected'] or material[12] != request['quota_note']):
                    raise Rejected('QUOTA_TARGET_MISMATCH', 'The quota differs from the reviewed snapshot')
                expected_quantity = Decimal(displayed_quantity(material[4 if is_budget else 3], request.get('evaluated_quantity', request['value'])))
            elif (len(material) != 13 or len(quota) != 13 or material[:2] != [request['material_code'], '主']
                    or quota[0] != request['quota_code'] or quota[1] not in ('定', '换')
                    or quota[6] != request['quota_quantity']
                    or quota[2] != request.get('quota_name', quota[2])
                    or quota[3] != request.get('quota_unit', quota[3])
                    or material[column] != request['expected']
                    or quota[12] != request['quota_note']):
                raise Rejected('MATERIAL_TARGET_MISMATCH', 'The quota or material differs from the reviewed snapshot')
            elif column == 5:
                expected_quantity = main_material_quantity(quota[6], request['value'])
            else:
                expected_quantity = Decimal(material[6])
            price_headers = (resources if resource_text else budget)['headers'][price_slice]
            if expect_unpriced:
                try:
                    if (not material[price_slice] or len(price_headers) != len(material[price_slice])
                            or any(display_decimal(cell) not in (None, Decimal(0)) for cell in material[price_slice])):
                        raise ValueError('The reviewed material is not verifiably unpriced')
                except (ValueError, ArithmeticError) as exc:
                    raise Rejected('MATERIAL_EXPECTED_UNPRICED', str(exc)) from exc
            target = dict(path=path, material=material, quota=quota, column=column, value=request['value'])
            if 'price_components' in request:
                target['price_components']=request['price_components']
            if is_budget:
                from .native_worker_support import GBQ_HEADERS
                target['budget_headers'] = GBQ_HEADERS
            if tree_edit:
                target['project_name'] = request.get('project_name', request['expected'])
            if unit_edit:
                target['unit_name'] = request['expected']
                if 'unit_path' in request:
                    target['unit_path'] = request['unit_path']
            if concrete_edit:
                target.update(concrete_grade=request['expected'], concrete_code=request['material_code'])
            if resource_edit:
                target['quota_path'] = budget['current']['row_path_session_only']
            checked = bridge.call('material.check', expected_target=target, timeout=25)
            if not checked.get('editable'):
                raise Rejected('MATERIAL_NOT_EDITABLE', 'GCCP did not expose the field as editable')
            if check_only:
                result = dict(status='checked', material=material, runtime=str(directory), business_dispatches=0)
                if observe:
                    result['observation_plan'] = observation
                if concrete_edit:
                    result['conversion'] = checked['conversion']
                if request.get('native_content_round4'):
                    result['native_precision_plan'] = plan
                return result
            intent = 'intent.' + uuid.uuid4().hex
            proof = store.put_evidence(project_id, ctx.session_id, 'native_material_edit_preflight',
                                       dict(request=request, capture=before, intent_id=intent))
            result = dict(command_id=command, status='armed_unknown', runtime=str(directory),
                          preflight_evidence_id=proof, save_dispatches=0)
            with store._transaction():
                store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                                 (command, project_id, signature, 'armed_unknown', encoded(result), int(time.time()*1000)))
            try:
                action = bridge.call('material.edit', intent, expected_target=target, timeout=25)
                after = bridge.call('inspect', timeout=25)
                current = rows(table(after, '工程量表达式'))
                if formula_edit and request.get('variables'):
                    from .native_quantity_variables import verify_formula
                    actual_variables = variables_from_live(unique_table(after, VARIABLE_HEADERS))
                    verify_formula(table(after, '工程量表达式'), actual_variables, path,
                                   request['value'],request['reviewed_result'])
                    if variables_from_live(variable_table) != actual_variables:
                        raise ValueError('A live quantity variable changed during the formula edit')
                if tree_edit:
                    actual = [action.get('tree_name')]
                    identity_matches = current == original
                    edited_path = ''
                    read_quantity = expected_quantity = None
                elif resource_edit:
                    actual = rows(table(after, '单位'))[path]['values']
                    current_owner = table(after, '工程量表达式')['current']
                    same_resource = ((actual[1:column] + actual[column+1:]) == (material[1:column] + material[column+1:])
                                     if resource_text else actual[:6] == material[:6] and actual[8] == material[8])
                    if request['field'] == 'resource-specification' and native_spec_replacement(material, actual, request['value']):
                        same_resource = True
                    identity_matches = (same_resource
                                        and current_owner['row_path_session_only'] == target['quota_path'])
                    read_quantity = Decimal(actual[7].replace(',', ''))
                    edited_path = target['quota_path']
                elif text_edit:
                    actual = current[path]['values']
                    identity_matches = (actual[:column] + actual[column+1:]
                                        == material[:column] + material[column+1:])
                    read_quantity = Decimal(actual[6])
                    edited_path = path
                elif quota_price:
                    actual = current[path]['values']
                    identity_matches = actual[:7] + actual[9:] == material[:7] + material[9:]
                    read_quantity = Decimal(actual[6])
                    edited_path = path
                elif quota_edit:
                    actual = current[path]['values']
                    if is_budget:
                        identity_matches = actual[:5] == material[:5] and actual[9:] == material[9:]
                    else:
                        identity_matches = (actual[:4] == material[:4] and actual[5] == material[5]
                                            and actual[11:] == material[11:])
                    read_quantity = Decimal(actual[6])
                    edited_path = path
                else:
                    actual = current[path]['values']
                    identity_matches = actual[1] == '主' and actual[3:5] == material[3:5]
                    read_quantity = Decimal(actual[6])
                    edited_path = path
                if identity_edit and action.get('setter_accepted') is True and len(actual) == len(material) == 13:
                    # Preserve existing catalog replacement behavior unless explicitly requiring pending pricing.
                    recognized_reset = (request['field'] == 'resource-specification' and not expect_unpriced
                                        and native_spec_replacement(material, actual, request['value']))
                    if not recognized_reset:
                        require_unchanged(price_headers, material[price_slice], actual[price_slice])
                        if resource_text:
                            require_unchanged(budget['headers'][7:10], quota[7:10],
                                              current[edited_path]['values'][7:10])
                value_matches = (exact_decimal_display(actual[column], request['value'])
                                 if 'trial_content_sha256' in request else
                                 (actual[column] if text_edit or tree_edit or resource_text else actual[column].replace(',', '')) == request['value'])
                if observe:
                    result['precision_observation'] = observe_content(observation, actual)
                    value_matches = value_matches or exact_decimal_display(actual[column], observation['effective_hypothesis'])
                if (action.get('business_dispatches') != 1 or action.get('setter_accepted') is not True
                        or not value_matches
                        or read_quantity != expected_quantity
                        or not identity_matches or (not (tree_edit or resource_edit or quota_price) and actual[7] != material[7])
                        or current.keys() != original.keys()):
                    raise ValueError('Material edit readback differs from the requested result')
                for key, previous in original.items():
                    if key == edited_path and not resource_edit:
                        continue
                    previous_values = previous['values']
                    actual_values = current[key]['values']
                    if edited_path.startswith(key + '/') or (resource_edit and key == edited_path):
                        previous_values = previous_values[:7] + previous_values[10:]
                        actual_values = actual_values[:7] + actual_values[10:]
                    if resource_edit and key == edited_path and actual_values[1] == '换':
                        actual_values = actual_values[:1] + previous_values[1:2] + actual_values[2:]
                    if request['field'] == 'resource-specification' and key == edited_path:
                        actual_values = normalize_spec_owner(previous_values, actual_values, material[2], request['value'])
                    if quota_edit and key.startswith(path + '/'):
                        previous_values = previous_values[:6] + previous_values[7:8] + previous_values[9:]
                        actual_values = actual_values[:6] + actual_values[7:8] + actual_values[9:]
                    if actual_values != previous_values:
                        raise ValueError('Material edit changed an unrelated budget field')
                if 'price_components' in request:
                    from .native_supplement import verify_component_resources
                    component_totals=verify_component_resources(after,dict(code=request['quota_code'],
                        quantity=request['quota_quantity'],fee_components=request['price_components']))
                evidence = store.put_evidence(project_id, ctx.session_id, 'native_material_edit_readback',
                                              dict(capture=after, dispatch=action, preflight_evidence_id=proof))
                status = 'native_quota_quantity_verified_not_saved' if quota_edit else 'native_material_edit_verified_not_saved'
                if observe:
                    status = 'native_precision_observed_not_saved'
                if section_edit:
                    status = 'native_section_rename_verified_not_saved'
                if tree_edit:
                    status = 'native_unit_rename_verified_not_saved' if unit_edit else 'native_project_rename_verified_not_saved'
                result.update(status=status, evidence_id=evidence, business_dispatches=1,
                              target_path=path, ipc_records=bridge.records)
                result['quota' if quota_edit else 'material'] = actual
                if 'price_components' in request:
                    result['allocation_requested']=request['price_components']
                    result['component_totals']=component_totals
                    result['component_persistence_verified_in_live_model']=True
                if request.get('native_content_round4'):
                    if Decimal(actual[9].replace(',','')) != Decimal(plan['effective_amount']):
                        raise ValueError('Native amount differs from the reviewed four-decimal plan')
                    result['native_precision_plan'] = plan
                    result['native_precision_plan']['actual_content'] = actual[6]
                    result['native_precision_plan']['actual_quantity'] = actual[7]
                    result['native_precision_plan']['actual_amount'] = actual[9]
                if is_budget:
                    meta['budget_edited_sha256'] = budget_rows_sha256(after)
                    manager._metadata(project_id,meta)
                if formula_edit:
                    result.update(expression_verified=True, expression=request['value'],
                                  evaluated_quantity=request['evaluated_quantity'])
                save_result(store, result, 'readback_verified')
                return result
            except PriceStateChanged as exc:
                evidence = store.put_evidence(project_id, ctx.session_id, 'native_material_price_changed',
                    dict(capture=after, dispatch=action, preflight_evidence_id=proof))
                result.update(error=str(exc), blocker='MATERIAL_PRICE_STATE_CHANGED',
                              price_change=exc.detail, evidence_id=evidence, ipc_records=bridge.records)
                save_result(store, result)
                raise Rejected('MATERIAL_PRICE_STATE_CHANGED', str(exc)) from exc
            except (ArithmeticError, ValueError, OSError, RuntimeError, KeyError) as exc:
                result.update(error=str(exc), ipc_records=bridge.records)
                save_result(store, result)
                raise Rejected('NEEDS_RECONCILIATION', 'Read back the original material edit before any retry') from exc


def verify_unit_selection(selection, snapshot, ctx, unit_name, expected_section, *,
                          unit_path=None, expected_section_path=None):
    """Require native path readback and the expected section in the active budget."""
    from .native_runtime import find_section_path
    budget = table(snapshot, '工程量表达式')
    sections = [row['values'][2] for row in budget['rows']
                if row['depth'] == 1 and row['values'][1] == '部']
    if (selection.get('tree_name') != unit_name or selection.get('application_selection_changed') is not True
            or selection.get('business_dispatches') != 0 or snapshot.get('business_dispatches') != 0
            or str(snapshot['created_filetime']) != str(ctx.created_filetime) or snapshot['pid'] != ctx.pid
            or (unit_path is not None and selection.get('unit_path_after') != unit_path)):
        raise Rejected('PROJECT_UNIT_VIEW_NOT_VERIFIED', 'The selected unit path changed or was not uniquely verified')
    if expected_section_path is not None:
        if expected_section_path[-1] != expected_section:
            raise Rejected('PROJECT_UNIT_INVALID', 'Expected section path must end with the exact expected section')
        find_section_path(budget['rows'], expected_section_path)
    elif sections.count(expected_section) != 1:
        raise Rejected('PROJECT_UNIT_VIEW_NOT_VERIFIED', 'The selected budget did not uniquely show its expected section')
    return sections


def select_project_unit(state, runtime_root, project_id, project_name, unit_name, expected_section,
                        *, reviewed_file_sha256=None, unit_path=None, expected_section_path=None):
    """Select a verified project tree path and confirm its active budget without business writes."""
    if not all(name.strip() for name in (project_name, unit_name, expected_section)):
        raise Rejected('PROJECT_UNIT_INVALID', 'Provide the exact project, unit, and one known budget section')
    if unit_path is not None:
        validate_unit_path(unit_path, project_name, unit_name)
    if expected_section_path is not None and (
            not isinstance(expected_section_path,list) or not 1<=len(expected_section_path)<=11
            or expected_section_path[-1]!=expected_section
            or any(not isinstance(v,str) or not v.strip() or len(v)>160 or any(ord(c)<32 for c in v)
                   for v in expected_section_path)):
        raise Rejected('PROJECT_UNIT_INVALID', 'Provide the exact nested expected section path')
    if reviewed_file_sha256 is not None:
        if not re.fullmatch(r'[0-9a-fA-F]{64}', reviewed_file_sha256):
            raise Rejected('DISK_DIGEST_INVALID', 'Provide the current reviewed workcopy SHA-256')
        reviewed_file_sha256 = reviewed_file_sha256.lower()
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if project is None:
            raise Rejected('PROJECT_NOT_BOUND', 'Bind the current project first')
        with execution_lock(store.root, project['file_id']):
            meta = json.loads(project['metadata'])
            if not meta.get('session'):
                raise Rejected('PROJECT_NOT_BOUND', 'Bind the current project first')
            ctx = SessionContext(**meta['session'])
            profile = profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
            if (meta.get('dirty') or store.load_pending(project_id) or NativeSaveAttempts(store).active(project_id)
                    or store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                        (project_id,)).fetchone()):
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve the pending command before changing views')
            if reviewed_file_sha256 is None:
                meta = manager.validate_session(ctx)
            else:
                previous = manager.inspect_saved_open_identity(ctx, reviewed_file_sha256)
            command = 'unit-select-' + uuid.uuid4().hex
            directory = Path(runtime_root).resolve() / 'material-edit' / command
            bridge = build_material_bridge(directory, command, meta, profile)
            target = dict(project_name=project_name, unit_name=unit_name)
            if unit_path is not None:
                target['unit_path'] = unit_path
            selection = bridge.call('material.select-unit', expected_target=target, timeout=25)
            snapshot = bridge.call('inspect', timeout=25)
            sections = verify_unit_selection(selection, snapshot, ctx, unit_name, expected_section,
                                             unit_path=unit_path, expected_section_path=expected_section_path)
            if (reviewed_file_sha256 is not None
                    and manager.inspect_saved_open_identity(ctx, reviewed_file_sha256) != previous):
                raise Rejected('PROJECT_IDENTITY_MISMATCH', 'The reviewed file changed while selecting the unit view')
            result = dict(status='native_unit_view_verified', unit_name=unit_name, sections=sections,
                          business_dispatches=0, ipc_records=bridge.records)
            if unit_path is not None:
                result['unit_path_after'] = selection['unit_path_after']
            if expected_section_path is not None:
                result['expected_section_path'] = expected_section_path
            return result


def cancel_pending_quantity_edit(state, command_id):
    """Cancel the original quantity detail warning and verify the budget snapshot."""
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        record = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
        if record is None or record['phase'] != 'armed_unknown':
            raise Rejected('COMMAND_CHANGED', 'The original unresolved quantity command is required')
        project_id = record['project_id']
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        with execution_lock(state, project['file_id']):
            if dict(store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()) != dict(record):
                raise Rejected('COMMAND_CHANGED', 'The original quantity command changed')
            result = json.loads(record['result'])
            evidence = store.read_evidence(result['preflight_evidence_id'], project_id)
            data = evidence['data']
            request = data['request']
            ctx = SessionContext(**json.loads(project['metadata'])['session'])
            if (evidence['kind'] != 'native_material_edit_preflight' or evidence['session_id'] != ctx.session_id
                    or request['field'] not in ('quantity', 'quantity-expression') or digest(request) != record['request_digest']):
                raise Rejected('QUANTITY_CANCEL_EVIDENCE_MISMATCH', 'The original quantity edit preflight is required')
            runtime = Path(result['runtime'])
            records = [json.loads(Path(path).read_text(encoding='utf-8')) for path in result['ipc_records']]
            dispatches = [entry for entry in records if entry['operation'] == 'material.edit']
            if len(dispatches) != 1:
                raise Rejected('QUANTITY_CANCEL_EVIDENCE_MISMATCH', 'One original setter dispatch is required')
            dispatch = dispatches[0]
            intent = dispatch['request']
            nonce = intent['nonce']
            if (not re.fullmatch(r'[a-f0-9]{32}', nonce) or dispatch.get('receipt') is not None
                    or intent.get('outer_intent_id') != data['intent_id']
                    or intent.get('pid') != ctx.pid or intent.get('created_filetime') != ctx.created_filetime):
                raise Rejected('QUANTITY_CANCEL_EVIDENCE_MISMATCH', 'The original setter result must still be unresolved')
            stage = runtime / 'build' / f'{nonce}.prepare-01-before-material-edit.stage'
            if not stage.is_file() or stage.read_text(encoding='utf-8').strip() != '01-before-material-edit':
                raise Rejected('QUANTITY_CANCEL_EVIDENCE_MISMATCH', 'The original native setter checkpoint is missing')
            profile = profile_path(ctx.profile_id)
            meta = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile)).validate_session(ctx)
            recovery = runtime.parent / ('cancel-' + uuid.uuid4().hex)
            bridge = build_material_bridge(recovery, command_id, meta, profile)
            cancelled = bridge.call('material.cancel-quantity', expected_target=intent['expected_target'], timeout=25)
            after = bridge.call('inspect', timeout=25)
            before_budget = table(data['capture'], '工程量表达式')
            after_budget = table(after, '工程量表达式')
            if (not cancelled.get('quantity_detail_cancelled') or after['pid'] != ctx.pid
                    or after['created_filetime'] != ctx.created_filetime
                    or rows(after_budget) != rows(before_budget)):
                raise Rejected('QUANTITY_CANCEL_NOT_VERIFIED', 'Readback did not verify the original unchanged budget')
            proof = store.put_evidence(project_id, ctx.session_id, 'native_quantity_cancel_readback',
                dict(capture=after, cancellation=cancelled, preflight_evidence_id=result['preflight_evidence_id']))
            result.update(status='native_quantity_cancelled_readback_verified', evidence_id=proof,
                          new_business_dispatches=0, cancellation_ipc_records=bridge.records)
            result.pop('error', None)
            save_result(store, result, 'cancelled_verified')
            return result


def verify_batch_amounts(budget, path):
    """Bound batches to simple additive quotas and directly proportional main materials."""
    owner = budget[path]['values']
    for key, row in budget.items():
        if key != path and not key.startswith(path + '/'):
            continue
        values = row['values']
        if key != path and (key.rsplit('/', 1)[0] != path or values[1] != '主'
                            or _parse_decimal(values[6]) != main_material_quantity(owner[6], values[5])):
            raise Rejected('QUANTITY_CHILD_MISMATCH', f'Unverified child quantity at {key}')
        amount = (_parse_decimal(values[6]) * _parse_decimal(values[7])).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if not amount.is_finite() or _parse_decimal(values[8]) != amount:
            raise Rejected('QUANTITY_AMOUNT_MISMATCH', f'Quantity and unit price do not verify the amount at {key}')


def verify_quantity_readback(ctx, request, target, original, current, after):
    path = request['path']
    old = original[path]['values']
    actual = current[path]['values']
    if (after['pid'] != ctx.pid or after['created_filetime'] != ctx.created_filetime
            or target['path'] != path or target['material'] != old
            or target['column'] != 4 or target['value'] != request['value']
            or old[4] != request['expected'] or actual[4] != request['value']
            or _parse_decimal(actual[6]) != Decimal(displayed_quantity(old[3], request.get('evaluated_quantity', request['value'])))
            or actual[:4] + actual[5:6] + actual[7:8] + actual[9:] !=
               old[:4] + old[5:6] + old[7:8] + old[9:]
            or original.keys() != current.keys()):
        raise Rejected('QUANTITY_READBACK_MISMATCH', 'Original quantity write is not verified')
    if 'batch_id' in request:
        verify_batch_amounts(current, path)
        delta = _parse_decimal(actual[8]) - _parse_decimal(old[8])
    for key, row in original.items():
        if key == path:
            continue
        previous, observed = row['values'], current[key]['values']
        if path.startswith(key + '/'):
            if 'batch_id' in request and (observed[7] != previous[7] or observed[9] != previous[9]
                                          or _parse_decimal(observed[8]) - _parse_decimal(previous[8]) != delta):
                raise Rejected('QUANTITY_AMOUNT_MISMATCH', f'Ancestor amount did not follow the quota at {key}')
            previous, observed = previous[:7] + previous[10:], observed[:7] + observed[10:]
        elif key.startswith(path + '/'):
            previous = previous[:6] + previous[7:8] + previous[9:]
            observed = observed[:6] + observed[7:8] + observed[9:]
        if previous != observed:
            raise Rejected('QUANTITY_READBACK_MISMATCH', 'An unrelated budget field changed')
    return actual


def batch_quantity_dispatch(result, data, ctx, *, allow_blocked_no_dispatch=False):
    """Recover a completed native receipt even if the CLI stopped before updating its ledger."""
    runtime = Path(result['runtime'])
    request = data['request']
    matches = []
    for path in (runtime / 'ipc').glob('*.result.json'):
        entry = json.loads(path.read_bytes())
        sent = entry.get('request', {})
        if sent.get('outer_intent_id') == data['intent_id']:
            matches.append(entry)
    if len(matches) != 1:
        raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'One original batch row receipt required')
    record = matches[0]
    sent = record['request']
    receipt = record.get('receipt') or {}
    nonce = sent.get('nonce', '')
    before = rows(table(data['capture'], '工程量表达式'))
    path = request['path']
    expected = dict(path=path, value=request['value'], column=4, material=before[path]['values'],
                    quota=before[path.rsplit('/', 1)[0]]['values'])
    accepted = (receipt.get('status') == 'observed' and receipt.get('business_dispatches') == 1
                and receipt.get('setter_accepted') is True)
    blocked_no_dispatch = (allow_blocked_no_dispatch and receipt.get('status') == 'blocked'
                           and receipt.get('business_dispatches') == 0
                           and receipt.get('setter_accepted') is not True)
    if (not re.fullmatch('[0-9a-f]{32}', nonce) or record.get('operation') != 'material.edit'
            or sent.get('operation') != 'material.edit' or sent.get('command_id') != request['batch_id']
            or result['command_id'] != request['command_id'] or sent.get('expected_target') != expected
            or any(r.get('pid') != ctx.pid or r.get('created_filetime') != ctx.created_filetime for r in (sent, receipt))
            or receipt.get('nonce') != nonce or receipt.get('callback_on_app_thread') is not True
            or not (accepted or blocked_no_dispatch)):
        raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'Batch quantity receipt does not identify this edit')
    base = runtime / 'build' / nonce
    if (json.loads(base.with_suffix('.native.intent').read_bytes()) != sent
            or json.loads(base.with_suffix('.json').read_bytes()) != receipt):
        raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'Native and client evidence disagree')
    return record


def reconcile_resource_edit(state, command_id, *, inspector=None):
    """Verify a resource edit from its original dispatch and fresh native snapshot."""
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        record = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
        if record is None:
            raise Rejected('COMMAND_CHANGED', 'The original unresolved resource command is required')
        if record['phase'] in ('readback_verified', 'no_dispatch_verified') and record['result']:
            return verify_terminal_reentry(
                store, record,
                allowed_statuses=_RESOURCE_REENTRY_STATUSES,
                allowed_preflight_kinds=('native_material_edit_preflight',),
                error_code='COMMAND_CHANGED',
                message='The terminal command is not a verified resource/quantity edit',
            )
        if record['phase'] != 'armed_unknown':
            raise Rejected('COMMAND_CHANGED', 'The original unresolved resource command is required')
        project_id = record['project_id']
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        with execution_lock(state, project['file_id']):
            if dict(store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()) != dict(record):
                raise Rejected('COMMAND_CHANGED', 'The original resource command changed')
            result = json.loads(record['result'])
            evidence = store.read_evidence(result['preflight_evidence_id'], project_id)
            data = evidence['data']
            request = data['request']
            ctx = SessionContext(**json.loads(project['metadata'])['session'])
            if (evidence['kind'] != 'native_material_edit_preflight' or evidence['session_id'] != ctx.session_id
                    or request['field'] not in ('name', 'content', 'resource-content', 'resource-name',
                                                'resource-specification', 'quota-name', 'quota-note', 'concrete-grade',
                                                'quantity', 'quantity-expression')
                    or digest(request) != record['request_digest']):
                raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'The verified original resource intent is required')
            profile = profile_path(ctx.profile_id)
            desktop = WindowsDesktop()
            runtime_profile = RuntimeProfile.load(profile)
            if request['field'] == 'resource-content':
                SessionManager(store, desktop, runtime_profile).validate_session(ctx)
            else:
                # Reconcile the original write even if an application save replaced the disk file.
                # This branch only reads the original live session and updates its receipt.
                metadata = json.loads(project['metadata'])
                runtime_profile.verify()
                windows = [window for window in desktop.windows()
                           if window['hwnd'] == ctx.hwnd and window['pid'] == ctx.pid
                           and exact_project_window(window, metadata['workcopy_path'])]
                if (not metadata.get('owned_workcopy') or len(windows) != 1
                        or desktop.process(ctx.pid)['created_filetime'] != ctx.created_filetime):
                    raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'The original project window is required')
            blocked_batch_no_dispatch = False
            if request.get('batch_id'):
                dispatches = [batch_quantity_dispatch(result, data, ctx, allow_blocked_no_dispatch=True)]
                receipt = dispatches[0].get('receipt') or {}
                blocked_batch_no_dispatch = (receipt.get('status') == 'blocked'
                                             and receipt.get('business_dispatches') == 0
                                             and receipt.get('setter_accepted') is not True)
            else:
                dispatches = [json.loads(Path(p).read_text(encoding='utf-8')) for p in result['ipc_records']]
                dispatches = [p for p in dispatches if p['operation'] == 'material.edit']
            if (len(dispatches) != 1 or dispatches[0]['request'].get('outer_intent_id') != data['intent_id']
                    or (not blocked_batch_no_dispatch and (dispatches[0]['receipt'].get('setter_accepted') is not True
                        or dispatches[0]['receipt'].get('business_dispatches') != 1))):
                raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'One accepted original resource dispatch is required')
            target = dispatches[0]['request']['expected_target']
            before = data['capture']
            if inspector is None:
                bridge = load_bridge(result['runtime'])
                after = bridge.call('inspect', timeout=25)
            else:
                if request['field'] not in ('quota-name', 'quota-note', 'name', 'content', 'quantity', 'quantity-expression'):
                    raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'A separate inspector is for budget rows only')
                _, worker = runtime_config(inspector)
                capture = subprocess.run([sys.executable, '-X', 'utf8', str(worker), '--inspect'],
                                         capture_output=True, text=True, encoding='utf-8', timeout=120, check=True)
                after = json.loads(capture.stdout)
                if (after.get('status') != 'observed' or not after.get('callback_on_app_thread')
                        or after.get('business_dispatches') != 0):
                    raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'The read-only inspector capture is incomplete')
            source_budget = table(before, '工程量表达式')
            target_budget = table(after, '工程量表达式')
            if request.get('batch_id') and (after.get('callback_on_app_thread') is not True
                    or after.get('business_dispatches') != 0 or any(target_budget[k] != source_budget[k]
                        for k in ('headers', 'model_id_session_only', 'widget_id_session_only'))):
                raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'Original batch budget view required')
            original = rows(source_budget)
            current = rows(target_budget)
            if request['field'] in ('quantity', 'quantity-expression'):
                if blocked_batch_no_dispatch:
                    if (after['pid'] != ctx.pid or after['created_filetime'] != ctx.created_filetime
                            or current != original):
                        raise Rejected('QUANTITY_READBACK_MISMATCH', 'Unchanged budget required for blocked batch step')
                    from .native_quantity_batch import reconcile_batch_no_dispatch
                    return reconcile_batch_no_dispatch(
                        store, ctx, result, data, dispatches[0], after, expected_child_result=record['result']
                    )
                path = request['path']
                actual = verify_quantity_readback(ctx, request, target, original, current, after)
                if request.get('batch_id'):
                    from .native_quantity_batch import reconcile_batch_step
                    return reconcile_batch_step(
                        store, ctx, result, data, dispatches[0], after, actual, expected_child_result=record['result']
                    )
                return record_reconciled_material(
                    store, project_id, ctx, result, after, dispatches[0], actual, path, expected_result=record['result']
                )
            if request['field'] == 'concrete-grade':
                path = request['path']
                dispatch = dispatches[0]['receipt']
                original_quota = original[path]['values']
                observed_quota = current[path]['values']
                replacement_grade = request['value'].rsplit(' ', 1)[1]
                expected_label = original_quota[2].replace(replacement_grade, '')
                rule = request['material_code'] + '  预拌混凝土 ' + request['expected']
                conversions = [model for model in after['tables']
                               if model['complete'] and model['headers'] == ['换算列表', '换算列表', '换算内容']]
                if (dispatch.get('error') != 'concrete_conversion_outcome_not_verified'
                        or dispatch.get('conversion') != rule or target.get('path') != path
                        or target.get('material') != original_quota or after['pid'] != ctx.pid
                        or after['created_filetime'] != ctx.created_filetime
                        or observed_quota[:2] + observed_quota[3:] != original_quota[:2] + original_quota[3:]
                        or observed_quota[2] not in (original_quota[2], expected_label)
                        or original.keys() != current.keys()
                        or any(current[key] != value for key, value in original.items() if key != path)
                        or len(conversions) != 1
                        or sum(row['values'][2] == rule for row in conversions[0]['rows']) != 1):
                    raise Rejected('CONCRETE_READBACK_MISMATCH', 'The original concrete rule and quantity must still match')
                proof = store.put_evidence(project_id, ctx.session_id, 'native_concrete_no_replacement_readback',
                    dict(capture=after, dispatch=dispatch, preflight_evidence_id=result['preflight_evidence_id']))
                result.update(status='native_concrete_grade_not_changed_verified', evidence_id=proof,
                              quota=observed_quota, new_business_dispatches=0)
                result.pop('error', None)
                cas_update_command(
                    store, command_id, expected_phase='armed_unknown', new_phase='readback_verified',
                    new_result=result, expected_result=record['result'], project_id=project_id,
                    error_code='COMMAND_CHANGED', message='The original resource command changed concurrently',
                )
                return result
            if request['field'] in ('quota-name', 'quota-note'):
                path = request['path']
                column = 2 if request['field'] == 'quota-name' else 12
                old = original[path]['values']
                actual = current[path]['values']
                expected = old.copy()
                expected[column] = request['value']
                if (after['pid'] != ctx.pid or after['created_filetime'] != ctx.created_filetime
                        or target['path'] != path or target['material'] != old
                        or target['column'] != column or target['value'] != request['value']
                        or old[column] != request['expected'] or actual != expected
                        or original.keys() != current.keys()
                        or any(current[key]['values'] != row['values']
                               for key, row in original.items() if key != path)):
                    raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'The quota text readback differs')
                return record_reconciled_material(
                    store, project_id, ctx, result, after, dispatches[0], actual, path, expected_result=record['result']
                )
            if request['field'] == 'name':
                path = request['path']
                owner = path.rsplit('/', 1)[0]
                old = original[path]['values']
                actual = current[path]['values']
                if (after['pid'] != ctx.pid or after['created_filetime'] != ctx.created_filetime
                        or original.keys() != current.keys() or target['path'] != path
                        or target['material'] != old or target['quota'] != original[owner]['values']
                        or target['column'] != 2 or target['value'] != request['value']
                        or old[1] != '主' or old[2] != request['expected']
                        or actual != old[:2] + [request['value']] + old[3:]
                        or any(current[key]['values'] != row['values']
                               for key, row in original.items() if key != path)):
                    raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH',
                                   'Verify the renamed material and restore its reviewed pricing before reconciliation')
                return record_reconciled_material(
                    store, project_id, ctx, result, after, dispatches[0], actual, path, expected_result=record['result']
                )
            if request['field'] == 'content':
                path = request['path']
                owner = path.rsplit('/', 1)[0]
                original_material = original[path]['values']
                actual = current[path]['values']
                if (after['pid'] != ctx.pid or after['created_filetime'] != ctx.created_filetime
                        or original.keys() != current.keys() or target['path'] != path
                        or target['material'] != original_material or target['quota'] != original[owner]['values']
                        or target['column'] != 5 or target['value'] != request['value']
                        or actual[:5] != original_material[:5] or actual[7:] != original_material[7:]
                        or actual[5] != request['value']
                        or Decimal(actual[6]) != main_material_quantity(original[owner]['values'][6], request['value'])):
                    raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'The main-material readback differs')
                for key, row in original.items():
                    if key == path:
                        continue
                    old, new = row['values'], current[key]['values']
                    if path.startswith(key + '/'):
                        old, new = old[:7] + old[10:], new[:7] + new[10:]
                    if old != new:
                        raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'An unrelated budget field changed')
                return record_reconciled_material(
                    store, project_id, ctx, result, after, dispatches[0], actual, path, expected_result=record['result']
                )
            owner = target['quota_path']
            old_resource = rows(table(before, '单位'))[request['path']]['values']
            actual = rows(table(after, '单位'))[request['path']]['values']
            column = {'resource-name': 2, 'resource-specification': 3}.get(request['field'], 6)
            if column == 6:
                matches = (actual[:6] == old_resource[:6] and actual[8] == old_resource[8]
                           and (exact_decimal_display(actual[6], request['value']) if 'trial_content_sha256' in request
                                else actual[6].replace(',', '') == request['value'])
                           and Decimal(actual[7].replace(',', '')) ==
                               Decimal(original[owner]['values'][6].replace(',', '')) * Decimal(request['value']))
            else:
                matches = (actual[column] == request['value']
                           and actual[1:column] + actual[column+1:] == old_resource[1:column] + old_resource[column+1:])
                if request['field'] == 'resource-specification' and native_spec_replacement(old_resource, actual, request['value']):
                    matches = True
                if (result.get('blocker') == 'MATERIAL_PRICE_STATE_CHANGED' and
                        (old_resource[8:10] != actual[8:10] or
                         original[owner]['values'][7:10] != current[owner]['values'][7:10])):
                    raise Rejected('MATERIAL_PRICE_STATE_CHANGED', 'Restore reviewed pricing before reconciliation')
            if (after['pid'] != ctx.pid or after['created_filetime'] != ctx.created_filetime
                    or target_budget['current']['row_path_session_only'] != owner
                    or target['column'] != column or target['material'] != old_resource
                    or original.keys() != current.keys() or not matches):
                raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'The resource readback differs')
            for key, row in original.items():
                old, new = row['values'], current[key]['values']
                if key == owner:
                    if request['field'] == 'resource-specification':
                        new = normalize_spec_owner(old, new, old_resource[2], request['value'])
                    if new[1] == '换':
                        new = new[:1] + old[1:2] + new[2:]
                    old, new = old[:7] + old[10:], new[:7] + new[10:]
                elif owner.startswith(key + '/'):
                    old, new = old[:7] + old[10:], new[:7] + new[10:]
                if old != new:
                    raise Rejected('RESOURCE_EDIT_EVIDENCE_MISMATCH', 'An unrelated budget field changed')
            return record_reconciled_material(
                store, project_id, ctx, result, after, dispatches[0], actual, request['path'],
                expected_result=record['result'],
            )


def record_reconciled_material(store, project_id, ctx, result, after, dispatch, actual, path, *, expected_result=None):
    proof = store.put_evidence(project_id, ctx.session_id, 'native_material_edit_readback',
        dict(capture=after, dispatch=dispatch['receipt'], preflight_evidence_id=result['preflight_evidence_id']))
    result.update(status='native_material_edit_verified_not_saved', evidence_id=proof,
                  material=actual, target_path=path, readonly_reconciled=True,
                  new_business_dispatches=0)
    result.pop('error', None)
    result.pop('blocker', None)
    if expected_result is not None:
        cas_update_command(
            store, result['command_id'], expected_phase='armed_unknown', new_phase='readback_verified',
            new_result=result, expected_result=expected_result, project_id=project_id,
            error_code='COMMAND_CHANGED', message='The original resource command changed concurrently',
        )
    else:
        save_result(store, result, 'readback_verified')
    return result


def reconcile_component_price(state,command,inspector):
    """Read back an already dispatched component-bearing supplement price, no native setter."""
    from .native_supplement import verify_component_resources
    with closing(Ledger(state)) as store:
        record=store.db.execute('select * from native_cli_commands where command_id=?',(command,)).fetchone()
        if not record or record['phase']!='armed_unknown':
            raise Rejected('PRICE_COMPONENT_TRIAL_REQUIRED','One original unresolved component-price command is required')
        pid=record['project_id']
        with execution_lock(store.root,pid):
            result=json.loads(record['result'])
            project=store.db.execute('select * from projects where project_id=?',(pid,)).fetchone()
            preflight=store.read_evidence(result['preflight_evidence_id'],pid)
            meta=json.loads(project['metadata']);ctx=SessionContext(**meta['session'])
            request=preflight['data']['request']
            if (not request.get('price_components') or request['field']!='quota-price'
                    or preflight['kind']!='native_material_edit_preflight' or digest(request)!=record['request_digest']
                    or preflight['session_id']!=ctx.session_id):
                raise Rejected('PRICE_COMPONENT_TRIAL_REQUIRED','The recorded component request differs')
            manager=SessionManager(store,WindowsDesktop(),RuntimeProfile.load(profile_path(ctx.profile_id)))
            manager.validate_session(ctx)
            packets=[json.loads(Path(p).read_text(encoding='utf8')) for p in result['ipc_records']]
            actions=[p for p in packets if p['operation']=='material.edit']
            if (len(actions)!=1 or actions[0]['request'].get('outer_intent_id')!=preflight['data']['intent_id']
                    or not actions[0]['receipt'].get('setter_accepted') or actions[0]['receipt'].get('business_dispatches')!=1):
                raise Rejected('PRICE_COMPONENT_TRIAL_REQUIRED','Exact one original accepted setter receipt required')
            config,worker=runtime_config(inspector)
            if config.get('runtime_kind')!='inspector':
                raise Rejected('INSPECTOR_REQUIRED','Use the original bound inspector')
            observed=subprocess.run([sys.executable,'-X','utf8',str(worker),'--inspect'],
                                    capture_output=True,text=True,encoding='utf-8',timeout=50,check=True)
            after=json.loads(observed.stdout)
            if (after.get('pid')!=ctx.pid or after.get('created_filetime')!=ctx.created_filetime
                    or after.get('business_dispatches')!=0 or not after.get('callback_on_app_thread')):
                raise Rejected('PRICE_COMPONENT_SESSION_CHANGED','Fresh original zero-write evidence required')
            before=preflight['data']['capture']
            old,revised=rows(table(before,'工程量表达式')),rows(table(after,'工程量表达式'))
            path=request['path']
            if old.keys()!=revised.keys() or path not in old:
                raise Rejected('PRICE_COMPONENT_SESSION_CHANGED','Budget topology changed')
            a,b=old[path]['values'],revised[path]['values']
            if (a[:7]+a[9:]!=b[:7]+b[9:] or a[1]!='补' or a[0]!=request['quota_code']
                    or Decimal(a[7])!=Decimal(request['expected']) or Decimal(b[7])!=Decimal(request['value'])
                    or Decimal(b[8])!=(Decimal(b[6])*Decimal(request['value'])).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)):
                raise Rejected('PRICE_COMPONENT_MISMATCH','Original supplemental price/quantity differs')
            for k in old:
                if k==path:continue
                a,b=old[k]['values'],revised[k]['values']
                if path.startswith(k+'/'):a,b=a[:7]+a[10:],b[:7]+b[10:]
                if a!=b:raise Rejected('PRICE_COMPONENT_MISMATCH','Unrelated budget data changed')
            totals=verify_component_resources(after,dict(code=request['quota_code'],quantity=request['quota_quantity'],
                                                          fee_components=request['price_components']))
            manager.validate_session(ctx)
            proof=store.put_evidence(pid,ctx.session_id,'native_supplement_component_price_reconciled',
                 dict(capture=after,original_dispatch=actions[0],preflight_evidence_id=result['preflight_evidence_id']))
            result.update(status='native_supplement_component_price_verified_not_saved',evidence_id=proof,
                          component_totals=totals,component_persistence_verified_in_live_model=True,
                          new_business_dispatches=0,business_dispatches=1)
            result.pop('error',None)
            save_result(store,result,'readback_verified')
            return result
