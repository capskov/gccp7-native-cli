"""Open and submit a GCCP supplemental item with zero fee fields."""

from contextlib import closing
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from .native_build import TEMPLATES, compile_bridge, profile_path
from .native_cli import Rejected, digest, encoded, initialize_commands, runtime_config
from .native_delete import load_bridge, save_result
from .native_runtime import _replace, find_section_path, is_blank_quota, normalize_quantity, render_transport
from .native_worker_support import Ledger, RuntimeProfile, SessionManager, WindowsDesktop, execution_lock, project_window_prefix, table
from .ports import SessionContext
from gccp_foundation.execution.session import exact_project_window
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


def reviewed_components(value):
    if not isinstance(value, dict) or set(value) != {'labor', 'material', 'machine'}:
        raise Rejected('SUPPLEMENT_COMPONENTS_INVALID', 'Provide exactly labor, material and machine direct unit costs')
    result = {key: normalize_quantity(raw, allow_zero=True) for key, raw in value.items()}
    if any(Decimal(raw).as_tuple().exponent < -2 for raw in result.values()):
        raise Rejected('SUPPLEMENT_COMPONENTS_INVALID', 'Direct unit costs require at most two decimal places')
    total = sum(Decimal(raw) for raw in result.values())
    if total <= 0 or total > 1000000:
        raise Rejected('SUPPLEMENT_COMPONENTS_INVALID', 'Reviewed direct unit cost sum must be positive and bounded')
    return result


def reconcile_zero_price_supplement(state, command, inspector):
    """Certify the partial zero-price insertion, never retry or claim a price was applied."""
    with closing(Ledger(state)) as store:
        record = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command,)).fetchone()
        if not record or record['phase'] != 'armed_unknown':
            raise Rejected('SUPPLEMENT_ORIGINAL_REQUIRED', 'One original pending supplemental intent is required')
        project_id = record['project_id']
        with execution_lock(store.root, project_id):
            project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
            meta = json.loads(project['metadata']); ctx = SessionContext(**meta['session'])
            result = json.loads(record['result']); proof = store.read_evidence(result['preflight_evidence_id'], project_id)
            data = proof['data']; request = data['request']
            if (proof['kind'] != 'native_supplement_preflight' or proof['session_id'] != ctx.session_id
                    or digest(request) != record['request_digest']):
                raise Rejected('SUPPLEMENT_ORIGINAL_REQUIRED', 'Original supplemental preflight differs')
            desktop = WindowsDesktop(); profile = RuntimeProfile.load(profile_path(ctx.profile_id))
            profile.verify()
            def same_window():
                windows = [w for w in desktop.windows() if w['hwnd'] == ctx.hwnd and w['pid'] == ctx.pid
                           and exact_project_window(w, meta['workcopy_path'])]
                if (not meta.get('owned_workcopy') or len(windows) != 1
                        or desktop.process(ctx.pid)['created_filetime'] != ctx.created_filetime):
                    raise Rejected('SUPPLEMENT_SESSION_CHANGED', 'Original process and project window required')
            same_window()
            packets = [json.loads(Path(p).read_text(encoding='utf-8')) for p in result['ipc_records']]
            commits = [p for p in packets if p['operation'] == 'supplement.commit']
            if (len(commits) != 1 or commits[0]['request'].get('outer_intent_id') != data['intent_id']
                    or commits[0]['receipt'].get('business_dispatches') != 1
                    or commits[0]['receipt'].get('pid') != ctx.pid
                    or commits[0]['receipt'].get('created_filetime') != ctx.created_filetime
                    or any(p['operation'] not in ('inspect', 'supplement.open', 'supplement.select', 'supplement.commit') for p in packets)):
                raise Rejected('SUPPLEMENT_ORIGINAL_REQUIRED', 'One matching original dispatch required')
            config, worker = runtime_config(inspector)
            if config.get('runtime_kind') != 'inspector':
                raise Rejected('INSPECTOR_REQUIRED', 'Use the bound read-only inspector')
            observed = subprocess.run([sys.executable, '-X', 'utf8', str(worker), '--inspect'],
                                      capture_output=True, text=True, encoding='utf-8', check=True, timeout=50)
            after = json.loads(observed.stdout)
            if (after.get('pid') != ctx.pid or after.get('created_filetime') != ctx.created_filetime
                    or after.get('business_dispatches') != 0 or not after.get('callback_on_app_thread')):
                raise Rejected('SUPPLEMENT_SESSION_CHANGED', 'Fresh same-process zero-write readback required')
            original = table(data['capture'], '工程量表达式')
            parent = find_section_path(original['rows'], request['parent_sections'])['row_path_session_only']
            zero_request = {key: value for key, value in request.items() if key != 'fee_components'}
            actual = verify_supplement(original, table(after, '工程量表达式'), zero_request, parent)
            same_window()
            evidence = store.put_evidence(project_id, ctx.session_id, 'native_supplement_zero_price_reconciled',
                                          dict(capture=after, original_dispatch=commits[0], preflight_evidence_id=result['preflight_evidence_id']))
            result.update(status='native_supplement_zero_price_insert_verified_price_not_applied', evidence_id=evidence,
                          quota=actual, price_applied=False, new_business_dispatches=0,
                          remaining_work='Set and verify the reviewed unit price with a new distinct price-edit intent')
            result.pop('error', None); save_result(store, result, 'readback_verified')
            return result


def supplement_quota(state, runtime_root, inspector, request, *, check_only=False):
    command = request['command_id']
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', command):
        raise Rejected('IDENTIFIER_INVALID', 'Provide a bounded command ID')
    if not re.fullmatch(r'补[A-Za-z0-9-]{1,24}', request['code']):
        raise Rejected('SUPPLEMENT_CODE_INVALID', 'Provide 补 followed by a distinct supplemental code')
    if not request['name'].strip() or len(request['name']) > 100 or any(ord(c) < 32 for c in request['name']):
        raise Rejected('SUPPLEMENT_NAME_INVALID', 'Provide one nonempty supplemental item name')
    if 'unit' in request:
        unit = request['unit']
        if not isinstance(unit, str) or not unit.strip() or len(unit) > 20 or any(ord(c) < 32 for c in unit):
            raise Rejected('SUPPLEMENT_UNIT_INVALID', 'Provide one nonempty supplemental unit')
    request['quantity'] = normalize_quantity(request['quantity'])
    if 'fee_components' in request:
        if not check_only and not request.get('trial_components_sha256'):
            raise Rejected('SUPPLEMENT_COMPONENTS_DISABLED', 'Component persistence remains disabled; use --check-only to observe the form or an explicit reviewed test copy')
        request['fee_components']=reviewed_components(request['fee_components'])
    project_id = request['project_id']
    signature = digest(request)
    config, observer = runtime_config(inspector)
    if config.get('runtime_kind') != 'inspector':
        raise Rejected('INSPECTOR_REQUIRED', 'Use the bound read-only inspector')
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if project is None:
            raise Rejected('PROJECT_NOT_BOUND', 'Current project must be bound first')
        with execution_lock(store.root, project['file_id']):
            prior = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command,)).fetchone()
            if prior:
                if prior['request_digest'] != signature:
                    raise Rejected('IDEMPOTENCY_CONFLICT', 'Command parameters changed')
                if prior['phase'] != 'readback_verified':
                    raise Rejected('NEEDS_RECONCILIATION', 'Inspect the prior supplement outcome without dispatching again')
                return {**json.loads(prior['result']), 'receipt_only': True, 'new_business_dispatches': 0}
            ctx = SessionContext(**json.loads(project['metadata'])['session'])
            profile = profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
            meta = manager.validate_session(ctx)
            if (meta.get('dirty') or store.load_pending(project_id) or NativeSaveAttempts(store).active(project_id)
                    or store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'", (project_id,)).fetchone()):
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve existing intent before supplementing')
            if request.get('trial_components_sha256'):
                from .native_material_edit import verify_content_trial
                verify_content_trial({'trial_content_sha256':request['trial_components_sha256']},meta['workcopy_path'])
            observed = subprocess.run([sys.executable, '-X', 'utf8', str(observer), '--inspect'], capture_output=True,
                                      text=True, encoding='utf-8', timeout=50, check=True)
            snapshot = json.loads(observed.stdout)
            budget = table(snapshot, '工程量表达式')
            parent = find_section_path(budget['rows'], request['parent_sections'])['row_path_session_only']
            current = budget['current']
            anchor = current.get('row_path_session_only', '')
            navigate = False
            if (snapshot['pid'] != ctx.pid or snapshot['created_filetime'] != ctx.created_filetime
                    or not snapshot['callback_on_app_thread']):
                raise Rejected('SUPPLEMENT_SESSION_CHANGED', 'The original application session is required')
            def eligible_anchor(values):
                return (values[1] in ('定', '换', '补') and bool(values[0])
                        or values[:5] == ['', '定', '', '', ''] and values[6:9] == ['0', '0', '0'])

            if (not current.get('verified') or anchor.rsplit('/', 1)[0] != parent
                    or not eligible_anchor(current['values'])):
                anchors = [row for row in budget['rows']
                           if row['row_path_session_only'].rsplit('/', 1)[0] == parent
                           and eligible_anchor(row['values'])]
                if not request.get('navigate_anchor') or not anchors:
                    raise Rejected('SUPPLEMENT_SECTION_NOT_SELECTED', 'Select a direct quota in the requested section')
                current = anchors[-1]
                anchor = current['row_path_session_only']
                navigate = True
            if any(r['values'][0] == request['code'] or r['values'][2] == request['name'] for r in budget['rows']):
                raise Rejected('SUPPLEMENT_EXISTS', 'This supplemental code or name is already present')
            directory = Path(runtime_root).resolve()/'supplement'/uuid.uuid4().hex
            generated = render_transport(TEMPLATES, directory, command, meta['session'], profile,
                                         project_window_prefix(meta['workcopy_path']))
            constants = dict(kAnchor=anchor, kCode=request['code'], kName=request['name'],
                             kUnit=request['unit'], kQuantity=request['quantity'])
            components = request.get('fee_components', dict(labor='0', material='0', machine='0'))
            constants.update(kLabor=components['labor'], kMaterial=components['material'],
                             kMachine=components['machine'],
                             kDirectPrice=str(sum(Decimal(v) for v in components.values())))
            header = ''.join(f'static const QString {key} = QStringLiteral({json.dumps(value, ensure_ascii=False)});\n'
                             for key, value in constants.items())
            generated['operations.h'] = header + (TEMPLATES/'supplement.h.in').read_text(encoding='utf-8')
            original_guard = 'QStringList{"insert","material.confirm","note.commit","quantity.commit","name.set","quantity.set","quantity.normal.zero","quantity.normal.one","save"}.contains(op)'
            generated['bridge.cpp'] = _replace(generated['bridge.cpp'], original_guard, 'op == "supplement.commit"')
            directory.mkdir(parents=True)
            for name, source in generated.items():
                (directory/name).write_text(source, encoding='utf-8', newline='\n')
            compile_bridge(directory)
            bridge = load_bridge(directory)
            if navigate:
                bridge.call('supplement.select', timeout=25, expected_target=current['values'])
                budget = {**budget, 'current': current}
            before, opened = prepare_form(bridge, budget, check_only)
            if check_only:
                checked = bridge.call('supplement.check', timeout=25, expected_target=current['values'])
                after = bridge.call('inspect', timeout=25)
                if (not checked['supplement_fields_checked'] or checked['business_dispatches']
                        or checked.get('direct_cost_components')!=components
                        or checked.get('direct_price')!=constants['kDirectPrice']
                        or after['supplement_dialogs'] or after['other_modals']
                        or table(after, '工程量表达式')['rows'] != budget['rows']):
                    raise Rejected('SUPPLEMENT_CHECK_MISMATCH', 'Review the original form check and current budget')
                return dict(status='native_supplement_form_checked', command_id=command, runtime=str(directory),
                            opened_by_cli=opened, ipc_records=bridge.records, business_dispatches=0, save_dispatches=0,
                            fee_components=components, direct_price=constants['kDirectPrice'],
                            component_persistence_verified=False)
            intent = 'intent.'+uuid.uuid4().hex
            evidence = store.put_evidence(project_id, ctx.session_id, 'native_supplement_preflight',
                                          dict(request=request, capture=before, intent_id=intent))
            result = dict(command_id=command, status='armed_unknown', runtime=str(directory),
                          preflight_evidence_id=evidence, opened_by_cli=opened, save_dispatches=0)
            with store._transaction():
                store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                                 (command, project_id, signature, 'armed_unknown', encoded(result), int(time.time()*1000)))
            try:
                dispatched = bridge.call('supplement.commit', intent, timeout=30, expected_target=current['values'])
                after = bridge.call('inspect', timeout=25)
                result.update(ipc_records=bridge.records, business_dispatches=dispatched['business_dispatches'])
                if after['supplement_dialogs'] or after['other_modals'] or dispatched['business_dispatches'] != 1:
                    raise ValueError('Supplement confirmation requires a closed form and one native dispatch')
                target = verify_supplement(budget, table(after, '工程量表达式'), request, parent)
                if 'fee_components' in request:
                    verify_component_resources(after,request)
                proof = store.put_evidence(project_id, ctx.session_id, 'native_supplement_readback',
                                           dict(capture=after, dispatch=dispatched, preflight_evidence_id=evidence))
                result.update(status='native_supplement_readback_verified_not_saved', quota=target, evidence_id=proof,
                              fee_components=components, direct_price=constants['kDirectPrice'])
                if 'fee_components' in request:
                    result['component_persistence_verified']=True
                save_result(store, result, 'readback_verified')
                return result
            except (InvalidOperation, ValueError, OSError, RuntimeError) as exc:
                result.update(error=str(exc), ipc_records=bridge.records)
                save_result(store, result)
                raise Rejected('NEEDS_RECONCILIATION', 'Inspect the original supplemental command without dispatching again') from exc


def prepare_form(bridge, budget, check_only):
    before = bridge.call('inspect', timeout=25)
    if before['other_modals'] or before['supplement_dialogs'] > 1:
        raise Rejected('SUPPLEMENT_DIALOG_CONFLICT', 'Close the unrelated modal before supplementing')
    if check_only and before['supplement_dialogs']:
        raise Rejected('SUPPLEMENT_CHECK_FORM_ALREADY_OPEN', 'Close the existing form so the CLI can verify its own open and cancel')
    opened = not before['supplement_dialogs']
    if table(before, '工程量表达式')['rows'] != budget['rows']:
        raise Rejected('SUPPLEMENT_BUDGET_CHANGED', 'Budget changed during preparation')
    if opened:
        queued = bridge.call('supplement.open', timeout=25, expected_target=budget['current']['values'])
        if not queued['supplement_open_queued'] or queued['business_dispatches']:
            raise Rejected('SUPPLEMENT_OPEN_NOT_QUEUED', 'The original supplement action was not queued')
        for _ in range(3):
            before = bridge.call('inspect', timeout=10)
            if before['supplement_dialogs'] or before['other_modals']:
                break
    if (before['supplement_dialogs'] != 1 or before['other_modals']
            or table(before, '工程量表达式')['rows'] != budget['rows']):
        raise Rejected('SUPPLEMENT_DIALOG_REQUIRED', 'Expected one original form and unchanged budget. Inspect the original action.')
    return before, opened


def _supplement_decimal(value):
    if not isinstance(value, str):
        raise ValueError('Expected a decimal cell string')
    text = value.strip()
    if not re.fullmatch(r'-?(?:[0-9]{1,16}|[0-9]{1,3}(?:,[0-9]{3}){1,4})(?:\.[0-9]{1,20})?', text):
        raise ValueError(f'Invalid decimal cell: {value!r}')
    return Decimal(text.replace(',', ''))


def verify_supplement(before, after, request, parent):
    matches = [r for r in after['rows'] if r['values'][0] == request['code']]
    if len(matches) != 1:
        raise ValueError('Expected one supplemental row with the approved code')
    row = matches[0]
    values = row['values']
    price = sum(Decimal(v) for v in request.get('fee_components', {}).values())
    amount = (Decimal(request['quantity']) * price).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    if (row['row_path_session_only'].rsplit('/', 1)[0] != parent
            or values[1] != '补'
            or values[2:4] != [request['name'], request['unit']]
            or _supplement_decimal(values[4]) != Decimal(request['quantity'])
            or _supplement_decimal(values[6]) != Decimal(request['quantity'])
            or _supplement_decimal(values[7]) != price or _supplement_decimal(values[8]) != amount):
        raise ValueError('Supplemental row identity, quantities or reviewed direct costs differ')

    def normalized(model, exclude=None):
        result = []
        for r in model['rows']:
            if r is exclude or is_blank_quota(r['values']):
                continue
            v = r['values']
            # Only monetary totals of the inserted row's ancestors may change.
            if row['row_path_session_only'].startswith(r['row_path_session_only'] + '/'):
                v = v[:7] + v[10:]
            result.append((r['depth'], v))
        return result

    if normalized(before) != normalized(after, row):
        raise ValueError('Unrelated budget data changed during supplementation')
    before_ancestors = {
        r['row_path_session_only']: r['values']
        for r in before['rows']
        if row['row_path_session_only'].startswith(r['row_path_session_only'] + '/')
    }
    for r in after['rows']:
        path = r['row_path_session_only']
        if path in before_ancestors:
            old_total, new_total = before_ancestors[path][8], r['values'][8]
            if old_total.strip() or new_total.strip():
                if _supplement_decimal(new_total) - _supplement_decimal(old_total) != amount:
                    raise ValueError('Ancestor subtotal delta differs from supplemental amount')
    return values


def verify_component_resources(capture,request):
    """Require the live inserted owner and each original category's cent total.
    An equal aggregate alone is never evidence of correct fee allocation.
    """
    budget=table(capture,'工程量表达式')
    current=budget.get('current',{})
    current_values=current.get('values')
    if (not current.get('verified') or not isinstance(current_values, list) or not current_values
            or current_values[0]!=request['code']
            or (len(current_values)>=2 and current_values[1]!='补')):
        raise ValueError('Inserted supplement not current; component persistence unverified')
    resources=table(capture,'单位')
    if resources.get('headers')!=['编码','类别','名称','规格及型号','单位','损耗率','含量','数量','市场价','合价','锁定数量','是否计价','原始含量']:
        raise ValueError('Original component table not identified')
    kinds={'人':'labor','材':'material','机':'machine'}
    actual={key:Decimal(0) for key in kinds.values()}
    counts={key:0 for key in actual}
    components=request['fee_components']
    quantity=Decimal(request['quantity'])
    for rr in resources['rows']:
        v=rr.get('values') if isinstance(rr, dict) else None
        if (not isinstance(v, list) or len(v)!=13 or not all(isinstance(x, str) for x in v)
                or v[1] not in kinds or v[10]!='false' or v[11]!='true'):
            raise ValueError('Unrecognized supplemental resource category')
        key=kinds[v[1]];counts[key]+=1
        if (_supplement_decimal(v[6])!=1 or _supplement_decimal(v[7])!=quantity
                or _supplement_decimal(v[8])!=Decimal(components[key])):
            raise ValueError('Native component quantity or unit price differs: '+key)
        actual[key]+=_supplement_decimal(v[9])
    expected={key:(Decimal(value)*quantity).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
              for key,value in components.items()}
    if actual!=expected or any(counts[k]!=1 if Decimal(components[k])>0 else counts[k]>1 for k in counts):
        raise ValueError('Original supplemental component persistence differs: '+str(actual))
    return {key:str(value) for key,value in actual.items()}
