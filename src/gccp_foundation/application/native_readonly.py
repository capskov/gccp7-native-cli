"""Separate, fail-closed open-document observation; never grants write readiness."""
from dataclasses import asdict
import importlib.util
import json
from pathlib import Path
import uuid
from zipfile import ZipFile, BadZipFile
import configparser
import re
from time import perf_counter_ns

from .native_cli import Rejected, digest
from .native_build import TEMPLATES, profile_path, compile_bridge, BUDGET_PROFILE
from .native_runtime import render_transport
from .ports import SessionContext
from gccp_foundation.execution.profiles import RuntimeProfile, file_sha256
from gccp_foundation.execution.session import exact_project_window, file_identity, PROJECT_TITLES
from gccp_foundation.adapters.native_windows.desktop import WindowsDesktop


def document_format(path):
    suffix = path.suffix.lower()
    if suffix not in ('.gpb6', '.gpb7', '.gbq7'):
        raise Rejected('READ_FORMAT_UNSUPPORTED', 'Only GPB6, GPB7 and BJ2021 GBQ7 are supported')
    budget = suffix == '.gbq7'
    try:
        with ZipFile(path) as archive:
            names = set(archive.namelist())
            if budget:
                entries = archive.infolist()
                if (len(names)!=len(entries) or len(entries)>2048 or path.stat().st_size>128<<20
                        or sum(i.file_size for i in entries)>256<<20
                        or any(i.flag_bits&1 or i.compress_type not in (0,8) for i in entries)
                        or not {'GSPFiles/Config.ini','GSPFiles/BidEditorGBQ.GSP'} <= names
                        or not any(re.fullmatch(r'GSPFiles/GBQ_\d+\.GSP',n) for n in names)
                        or set(re.findall(rb'(?m)^ClassificationID=([^\r\n]*)',archive.read('GSPFiles/Config.ini')))!={b'BJ2021'}):
                    raise Rejected('READ_FORMAT_INVALID','Expected an unencrypted BJ2021 budget archive')
            if not {'Overview.ini', 'GSPFiles/Config.ini', 'GSPFiles/Bid.GSP'} <= names or archive.testzip():
                raise Rejected('READ_FORMAT_INVALID', 'Archive identity or CRC invalid; no injection')
            raw = archive.read('Overview.ini')
            try:
                overview = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                overview = raw.decode('gb18030')
    except (BadZipFile,OSError) as exc:
        raise Rejected('READ_FORMAT_INVALID', 'Not a verified project archive; no injection') from exc
    ini = configparser.ConfigParser(interpolation=None)
    try:
        ini.read_string(overview)
        fields = dict(ini['General'])
    except (configparser.Error,KeyError) as exc:
        raise Rejected('READ_FORMAT_INVALID','Invalid project metadata') from exc
    major = '6.' if suffix == '.gpb6' else '7.'
    if budget:
        if (fields.get('version') not in ('7.5000.2.3','7.5000.2.4') or fields.get('region')!='BeiJing'
                or fields.get('gbqfiletype')!='2500' or ini.get('PrivateData','Encrypt',fallback=None)!='0'):
            raise Rejected('READ_DOCUMENT_TYPE_UNVERIFIED','Budget metadata does not match BJ2021 GBQ7')
    elif not fields.get('version', '').startswith(major) or fields.get('gbqfiletype') != '1000':
        raise Rejected('READ_DOCUMENT_TYPE_UNVERIFIED', 'Archive version/type does not match validated estimate documents; no injection')
    return dict(extension=suffix, archive_version=fields['version'], region=fields.get('region'),
                file_type=fields['gbqfiletype'], description=fields.get('description'), overview=overview,
                type_source='archive metadata plus live library labels; not inferred from host profile')


def unique_window(desktop, profile, path):
    windows = [w for w in desktop.windows() if exact_project_window(w, path)]
    if len(windows) != 1 or not windows[0]['enabled']:
        raise Rejected('READ_WINDOW_NOT_UNIQUE', 'Exactly one enabled full-path project window required')
    window = windows[0]
    proc = desktop.process(window['pid'])
    if Path(proc['executable']).resolve() != Path(profile.process_executable).resolve():
        raise Rejected('READ_HOST_UNSUPPORTED', 'Window executable is not the fingerprint-verified host')
    if any(w['pid'] == proc['pid'] and w['hwnd'] != window['hwnd'] and not w['owner']
           and w['title'].removesuffix(' (Injected by GammaRay)').endswith(PROJECT_TITLES) for w in desktop.windows()):
        raise Rejected('READ_SHARED_HOST', 'Multiple project windows in one process are unsupported')
    return window, proc


def check_binding(workcopy, expected_sha256):
    """Inspect the archive and installed profile without starting a worker or a session."""
    path = workcopy.resolve(strict=True)
    if path.suffix.lower() not in ('.gpb7','.gbq7') or not re.fullmatch(r'[0-9a-fA-F]{64}',expected_sha256):
        raise Rejected('BIND_INPUT_INVALID','Expected GPB7 or GBQ7 and its SHA256')
    if file_sha256(path)!=expected_sha256.lower():
        raise Rejected('READ_FILE_CHANGED','Reviewed SHA256 mismatch')
    fmt = document_format(path)
    budget = fmt['extension']=='.gbq7'
    profile = RuntimeProfile.load(profile_path(BUDGET_PROFILE,allow_budget=True) if budget else profile_path())
    components = profile.verify()
    desktop = WindowsDesktop()
    window_status = 'not_open'
    if any(exact_project_window(w,path) for w in desktop.windows()):
        unique_window(desktop,profile,path)
        window_status = 'matched'
    if file_sha256(path)!=expected_sha256.lower():
        raise Rejected('READ_FILE_CHANGED','File changed during preflight')
    return dict(status='checked',archive_version=fmt['archive_version'],file_type=fmt['file_type'],
                sha256=expected_sha256.lower(),profile=profile.profile_id,host=Path(profile.process_executable).name,
                matched_components=len(components),window=window_status,license='not_checked',
                business_dispatches=0,write_ready=False)


def checked_budget(capture, unit):
    """Match the selected leaf, not a unit mentioned anywhere in the project tree."""
    trees = capture.get('navigation_inventory',{}).get('trees',[])
    paths = [r for t in trees if t.get('complete') for r in t['rows']
             if r.get('path') and r['path'][-1]==unit and len(r['path'])>=2]
    if (not unit or len(paths)!=1 or not paths[0].get('current')
            or any(r is not paths[0] and r.get('path',[])[:len(paths[0]['path'])]==paths[0]['path']
                   for t in trees for r in t.get('rows',[]))):
        raise Rejected('BUDGET_UNIT_MISMATCH','Select one verified budget unit before binding')
    from .native_worker_support import GBQ_HEADERS as headers
    tables = [t for t in capture['tables'] if t['headers']==headers and t['complete']]
    if (len(tables)!=1 or not tables[0]['rows'] or any(len(r['values'])!=len(headers) for r in tables[0]['rows'])
            or len({r['row_path_session_only'] for r in tables[0]['rows']})!=len(tables[0]['rows'])):
        raise Rejected('BUDGET_SCHEMA_UNVERIFIED','The budget columns differ from the supported quantity schema')
    return tables[0]


def validate_view_schema(tab, capture):
    required = {
        '预算书': {'编码', '类别', '名称', '单位', '工程量表达式', '工程量'},
        '人材机汇总': {'编码', '类别', '名称', '单位', '数量', '价格来源'},
        '措施项目': {'序号', '名称', '工程量', '合价', '措施类别'},
        '费用汇总': {'费用代码', '费用名称', '费用金额'},
        '取费设置': {'名称', '内容'},
        '工程概况': {'名称', '内容'},
    }
    if tab and tab in required and not any(required[tab] <= set(t['headers']) for t in capture['tables']):
        raise Rejected('READ_VIEW_SCHEMA_UNSUPPORTED', 'Selected view does not expose its verified table schema')


BUDGET_HEADERS = {'编码', '类别', '名称', '单位', '工程量表达式', '工程量'}


def verify_selected_unit(capture, path):
    trees = capture.get('navigation_inventory', {}).get('trees', [])
    if any(not tree.get('complete') and any(row.get('path') == path for row in tree['rows']) for tree in trees):
        raise Rejected('READ_UNIT_PATH_NOT_VERIFIED', 'The tree capture for the requested unit is incomplete')
    matching = [row for tree in trees if tree.get('complete') for row in tree['rows']
                if row.get('path') == path]
    if len(matching) != 1 or not matching[0].get('current'):
        raise Rejected('READ_UNIT_PATH_NOT_VERIFIED', 'The exact requested unit is not uniquely selected; no budget bind')


def is_unique_budget(capture):
    return sum(BUDGET_HEADERS <= set(model['headers']) and model.get('complete')
               for model in capture['tables']) == 1


def budget_view(capture):
    if not is_unique_budget(capture):
        raise Rejected('READ_VIEW_SCHEMA_UNSUPPORTED', 'Expected one complete budget')
    model = next(t for t in capture['tables'] if BUDGET_HEADERS <= set(t['headers']))
    seen = set()
    for row in model['rows']:
        path = row['row_path_session_only']
        if (path in seen or row['depth'] != path.count('/')-1 or len(row['values']) != len(model['headers'])
                or not all(isinstance(v, str) for v in row['values'])):
            raise Rejected('READ_VIEW_SCHEMA_UNSUPPORTED', 'Malformed or duplicate budget path')
        seen.add(path)
    return model


def table_content(capture):
    return sorted(digest([t['headers'],t['rows']]) for t in capture['tables'])


def unit_delta(old, new):
    left, right = budget_view(old), budget_view(new)
    a = [row['row_path_session_only'] for row in left['rows']]
    b = [row['row_path_session_only'] for row in right['rows']]
    if left['headers'] != right['headers'] or a != b:
        return dict(status='structure_changed', before_rows=len(a), after_rows=len(b), cells=None)
    cells = [dict(path=x['row_path_session_only'], column=i, header=left['headers'][i], old=value, new=other)
             for x, y in zip(left['rows'], right['rows'], strict=True)
             for i, (value, other) in enumerate(zip(x['values'], y['values'], strict=True)) if value != other]
    return dict(status='changed' if cells else 'unchanged', cells=cells, changed_cells=len(cells))


def comparison_inputs(file, document):
    source = json.loads(file.read_text(encoding='utf-8-sig'))
    data = source['data']
    if (source.get('status') != 'ok' or data.get('business_dispatches') != 0
            or data.get('capabilities', {}).get('write') is not False
            or Path(data['document']).resolve() != document):
        raise Rejected('READ_REFERENCE_INVALID', 'Use a previous complete read-open result from this document')
    paths = [b['navigation']['selected_path'] for b in data['budgets']]
    validate_unit_paths(paths)
    references = {}
    for path, item in zip(paths, data['budgets'], strict=True):
        cap = item['capture']
        if (cap.get('business_dispatches') != 0 or cap.get('status') != 'observed'
                or cap.get('callback_on_app_thread') is not True or cap.get('active_menu_actions')
                or not all(t['complete'] for t in cap['tables'])):
            raise Rejected('READ_REFERENCE_INVALID', 'Reference observations are incomplete')
        verify_selected_unit(cap, path)
        budget_view(cap)
        references[tuple(path)] = cap
    return paths, references


def navigate_unit_budget(bridge, path, *, reference=None, allow_inline=False):
    """Go through the exact tree before locating the budget tab. Never acquires write readiness."""
    target = dict(unit_path=path, tab='', ribbon='')
    if reference is not None and allow_inline:
        target['compare_budget'] = True
    tree = bridge.call('read.navigate', expected_target=target)
    if (tree.get('selected_path') != path or not tree.get('application_selection_changed')
            or tree.get('business_dispatches') != 0 or tree.get('callback_on_app_thread') is not True):
        raise Rejected('READ_UNIT_PATH_NOT_VERIFIED', 'The native tree selection was not verified')
    if (reference is not None and allow_inline and tree.get('unit_budget_snapshot') is True
            and tree.get('status') == 'observed' and not tree.get('active_menu_actions')
            and all(t['complete'] for t in tree['tables']) and table_content(tree) == table_content(reference)):
        verify_selected_unit(tree, path)
        return dict(selected_path=path, selected_tab='预算书', application_selection_changed=True,
                    readback='inline_match'), tree
    capture = bridge.call('inspect', timeout=30)
    verify_selected_unit(capture, path)
    if not is_unique_budget(capture):
        tabs = capture.get('navigation_inventory', {}).get('tabs', [])
        if sum(row.get('text') == '预算书' and row.get('enabled') is True for row in tabs) != 1:
            raise Rejected('READ_UNIT_BUDGET_TAB_NOT_UNIQUE',
                           'The unit is selected but the budget tab is unavailable or ambiguous; do not bind')
        tab = bridge.call('read.navigate', expected_target=dict(unit_path=[], tab='预算书', ribbon=''))
        if (tab.get('selected_tab') != '预算书' or tab.get('business_dispatches') != 0
                or tab.get('callback_on_app_thread') is not True):
            raise Rejected('READ_UNIT_BUDGET_TAB_NOT_VERIFIED', 'The native budget tab was not verified')
        capture = bridge.call('inspect', timeout=30)
        verify_selected_unit(capture, path)
        if not is_unique_budget(capture):
            raise Rejected('READ_VIEW_SCHEMA_UNSUPPORTED', 'Selected unit has no unique verified budget table; do not bind')
    return dict(selected_path=path, selected_tab='预算书', application_selection_changed=True), capture


def read_unit_paths(path):
    paths = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(paths, list):
        raise Rejected('READ_UNIT_BATCH_INVALID', 'Expected a JSON array of full unit paths')
    return paths


def validate_unit_paths(paths):
    # One tree selection + snapshot, at most one tab selection + snapshot. 48 calls per bridge.
    if not isinstance(paths, list) or not 1 <= len(paths) <= 12:
        raise Rejected('READ_UNIT_BATCH_INVALID', 'Provide 1 to 12 unit paths')
    seen = set()
    for path in paths:
        if (not isinstance(path, list) or not 2 <= len(path) <= 12
                or any(not isinstance(name, str) or not name.strip() or len(name) > 160
                       or any(ord(c) < 32 for c in name) for name in path)):
            raise Rejected('READ_UNIT_PATH_INVALID', 'Provide the exact project and each child level')
        if tuple(path) in seen:
            raise Rejected('READ_UNIT_BATCH_INVALID', 'Duplicate unit path')
        seen.add(tuple(path))


def read_open(workcopy, expected_sha256, runtime_root, *, unit_path=None, tab=None, ribbon=None,
              unit_budget=None, unit_budgets=None, session=None, compare_units=None, estimate_review=False,
              recheck_estimate=None):
    started = perf_counter_ns()
    previous = started
    timing = {}

    def stage(label):
        nonlocal previous
        now = perf_counter_ns()
        timing[label] = round(timing.get(label, 0) + (now - previous) / 1_000_000, 2)
        previous = now

    if not re.fullmatch(r'[0-9a-fA-F]{64}', expected_sha256):
        raise Rejected('DISK_DIGEST_INVALID', 'Expected SHA256 must contain 64 hex characters')
    targets = (unit_path, tab, ribbon, unit_budget, unit_budgets, session, compare_units, recheck_estimate)
    if sum(x is not None for x in targets) + int(estimate_review) > 1:
        raise Rejected('READ_NAVIGATION_AMBIGUOUS', 'Select one navigation target per observed step')
    if unit_budget is not None or unit_budgets is not None:
        validate_unit_paths(unit_budgets if unit_budgets is not None else [unit_budget])
    path = workcopy.resolve(strict=True)
    prior = None
    if recheck_estimate is not None:
        from .native_estimate_review import previous_review
        prior = previous_review(recheck_estimate, path)
    references = {}
    if compare_units is not None:
        try:
            unit_budgets, references = comparison_inputs(compare_units, path)
        except (KeyError, TypeError, IndexError, AttributeError) as exc:
            raise Rejected('READ_REFERENCE_INVALID', 'Incomplete read-open result') from exc
    fingerprints = [table_content(c) for c in references.values()]
    if file_sha256(path) != expected_sha256.lower():
        raise Rejected('READ_FILE_CHANGED', 'Reviewed SHA256 mismatch')
    fmt = document_format(path)
    is_budget = path.suffix.lower() == '.gbq7'
    if is_budget and (estimate_review or recheck_estimate is not None or session is not None
                      or unit_budgets is not None or compare_units is not None):
        raise Rejected('BUDGET_READ_SCOPE', 'GBQ7 supports a verified single-unit read, not estimate review or batch sessions')
    profile_file = profile_path(BUDGET_PROFILE, allow_budget=True) if is_budget else profile_path()
    profile = RuntimeProfile.load(profile_file)
    components = profile.verify()  # Must precede creation/loading of native bridge.
    desktop = WindowsDesktop()
    window, proc = unique_window(desktop, profile, path)
    identity = file_identity(path)
    ctx = SessionContext('readonly.' + uuid.uuid4().hex, 'session.' + uuid.uuid4().hex,
                         proc['pid'], proc['created_filetime'], window['hwnd'], identity, profile.profile_id)
    stage('file_host_identity')
    directory = runtime_root.resolve() / ('read-' + uuid.uuid4().hex)
    directory.mkdir(parents=True)
    files = render_transport(TEMPLATES, directory, 'read-' + uuid.uuid4().hex,
                             asdict(ctx), profile_file, window['title'])
    files['operations.h'] = (TEMPLATES / 'readonly.h').read_text(encoding='utf-8')
    if references or prior or session is not None:
        files['operations.h'] = '#define GCCP_COMPARE_UNITS\n' + files['operations.h']
    for name, content in files.items():
        (directory / name).write_text(content, encoding='utf-8')
    compile_bridge(directory)
    spec = importlib.util.spec_from_file_location('readonly_' + uuid.uuid4().hex, directory / 'cli_bridge.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    bridge = module.NativeBridge()
    stage('bridge_prepare')

    def verify_host():
        window_after, process_after = unique_window(desktop, profile, path)
        if (window_after != window or process_after['created_filetime'] != proc['created_filetime']
                or process_after['pid'] != proc['pid'] or file_identity(path) != identity
                or file_sha256(path) != expected_sha256.lower()):
            raise Rejected('READ_IDENTITY_CHANGED', 'Document or process changed')
        profile.verify()

    def observe(target):
        navigation = None
        if target:
            reference = references.get(tuple(target))
            unique = reference is not None and fingerprints.count(table_content(reference)) == 1
            navigation, capture = navigate_unit_budget(bridge, target, reference=reference, allow_inline=unique)
        else:
            if unit_path or tab or ribbon:
                navigation = bridge.call('read.navigate', expected_target=dict(
                    unit_path=unit_path or [], tab=tab or '', ribbon=ribbon or ''))
            capture = bridge.call('inspect', timeout=30)
        stage('view_navigation_and_snapshot')
        verify_host()
        if (capture['pid'] != ctx.pid or capture['created_filetime'] != ctx.created_filetime
                or capture.get('callback_on_app_thread') is not True or capture.get('business_dispatches') != 0):
            raise Rejected('READ_IDENTITY_CHANGED', 'Document, process or observation context changed')
        if any(not table['complete'] for table in capture['tables']):
            raise Rejected('READ_TABLE_INCOMPLETE', 'Table exceeded observation bounds; partial data is not certified')
        validate_view_schema(tab, capture)
        schemas = [t['headers'] for t in capture['tables']]
        live = dict(labels=capture.get('navigation_inventory', {}).get('labels', []), schemas=schemas,
                    library_source='live labels; profile library is not project authority')
        stage('identity_and_schema_readback')
        return dict(navigation=navigation, capture=capture, live_context=live)

    def estimate(base):
        from .native_estimate_review import review
        return review(bridge, observe, verify_host, ctx, fmt['overview'], base)

    if session is not None:
        def session_review(base):
            return dict(document=str(path), file_id=identity, sha256=expected_sha256.lower(), format=fmt,
                        capabilities=dict(read=True, estimate_review=True, write=False), **estimate(base))
        return session(verify_host, observe, bridge.records, dict(document=str(path), file_id=identity,
                       sha256=expected_sha256.lower(), profile=profile.profile_id, session_id=ctx.session_id,
                       write=False, runtime=str(directory), setup_ms=round((previous-started)/1_000_000)), session_review)
    if estimate_review or prior:
        payload = estimate(prior)
        stage('estimate_reconciliation')
        capabilities = dict(read=True, estimate_review=True, write=False)
    elif unit_budgets is None:
        payload = observe(unit_budget)
        schemas = payload['live_context']['schemas']
        capabilities = dict(read=True, table_count=len(schemas), budget=any('工程量表达式' in h for h in schemas),
                            navigate=['exact tree path', 'unique tab text', 'pinned ribbon page title'], write=False,
                            unsupported='Unknown hosts/formats; unnamed, ambiguous or unavailable views')
    else:
        budgets = []
        for index, target in enumerate(unit_budgets, 1):
            start, first = previous, len(bridge.records)
            try:
                item = observe(target)
                if references:
                    item['navigation'].setdefault('readback', 'independent')
                    item['comparison'] = unit_delta(references[tuple(target)], item['capture'])
            except (ValueError, OSError, RuntimeError, KeyError) as exc:
                code = getattr(exc, 'code', 'READ_UNIT_OBSERVATION_FAILED')
                raise Rejected(code, f'Unit {index}/{len(unit_budgets)} failed ({exc}). Runtime {directory}') from exc
            item.update(timing_ms=round((previous - start) / 1_000_000, 2), ipc_records=bridge.records[first:])
            budgets.append(item)
        payload = dict(budgets=budgets, unit_count=len(budgets))
        capabilities = dict(read=True, budget=True, write=False)
    timing['total'] = round((previous - started) / 1_000_000, 2)
    return dict(document=str(path), sha256=expected_sha256.lower(), file_id=identity, format=fmt,
                host=dict(executable=proc['executable'], profile=profile.profile_id, components=components),
                capabilities=capabilities, ipc_records=bridge.records, timing_ms=timing, business_dispatches=0,
                **payload)
