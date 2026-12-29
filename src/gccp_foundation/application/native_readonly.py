"""Separate, fail-closed open-document observation; never grants write readiness."""
from dataclasses import asdict
import importlib.util
import json
from pathlib import Path, PureWindowsPath
import sqlite3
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


ENTRY_CONTRACT_VERSION = 'gccp.entry-identity.v1'


def build_entry_identity(path, sha256, identity, fmt, profile, components, window, proc, session_info):
    """Build a versioned, cross-verifiable target identity block without touching unrelated windows."""
    extension = fmt.get('extension') or path.suffix.lower()
    document_kind = 'budget' if extension == '.gbq7' else 'estimate'
    sha = sha256.lower()
    document = dict(
        workcopy_path=str(path),
        file_name=path.name,
        extension=extension,
        document_kind=document_kind,
        file_id=identity,
        sha256=sha,
        archive_version=fmt.get('archive_version'),
        file_type=fmt.get('file_type'),
        region=fmt.get('region'),
        description=fmt.get('description'),
    )
    document_fingerprint = digest(dict(
        workcopy_path=document['workcopy_path'],
        file_id=document['file_id'],
        sha256=document['sha256'],
        extension=document['extension'],
        archive_version=document['archive_version'],
        file_type=document['file_type'],
        region=document['region'],
    ))
    profile_exec = getattr(profile, 'process_executable', None)
    raw_exec = proc['executable'] if proc and proc.get('executable') else profile_exec
    # Cross-host fixtures still carry Windows identities. Do not publish the
    # replay machine's cwd as part of the producer's executable path.
    executable_path = host_executable = None
    if isinstance(raw_exec, (str, Path)) and str(raw_exec):
        win = PureWindowsPath(raw_exec)
        executable_path = (str(win) if win.is_absolute() and not Path(raw_exec).is_absolute()
                           else str(Path(raw_exec).resolve()))
        host_executable = win.name
    matched_components = len(components) if isinstance(components, (list, tuple, dict, set)) else 0
    application = dict(
        profile_id=profile.profile_id,
        host_executable=host_executable,
        executable_path=executable_path,
        matched_components=matched_components,
        document_kind=document_kind,
    )
    window_info = None if window is None else dict(
        title=window['title'],
        hwnd=window['hwnd'],
        pid=window.get('pid', proc['pid'] if proc else None),
        enabled=bool(window.get('enabled', True)),
        owner=window.get('owner', 0),
    )
    process_info = None if proc is None else dict(
        pid=proc['pid'],
        executable_path=proc['executable'],
        created_filetime=proc['created_filetime'],
    )
    session = dict(
        state_status=session_info['state_status'],
        project_id=session_info.get('project_id'),
        session_id=session_info.get('session_id'),
        bound=bool(session_info.get('bound', False)),
        consistent=session_info.get('consistent'),
        provenance=session_info.get('provenance'),
        budget_unit=session_info.get('budget_unit'),
    )
    project_fingerprint = None
    if window_info is not None and process_info is not None:
        project_fingerprint = digest(dict(
            document_fingerprint=document_fingerprint,
            profile_id=application['profile_id'],
            executable_path=application['executable_path'],
            hwnd=window_info['hwnd'],
            pid=process_info['pid'],
            created_filetime=process_info['created_filetime'],
            title=window_info['title'],
            project_id=session['project_id'],
            session_id=session['session_id'],
        ))
    return dict(
        application=application,
        window=window_info,
        process=process_info,
        document=document,
        session=session,
        document_fingerprint=document_fingerprint,
        project_fingerprint=project_fingerprint,
    )


def _inspect_ledger_readonly(state, path, identity, profile, window, proc):
    """Inspect existing ledger binding/session strictly read-only; never create directories or DB files."""
    if state is None:
        return dict(state_status='not_checked', project_id=None, session_id=None, bound=False,
                    consistent=None, provenance=None, budget_unit=None, blocking_reasons=[])
    db_path = Path(state).resolve() / 'ledger.sqlite3'
    if not db_path.is_file():
        return dict(state_status='not_initialized', project_id=None, session_id=None, bound=False,
                    consistent=None, provenance=None, budget_unit=None, blocking_reasons=[])
    from gccp_foundation.storage import Ledger
    try:
        store = Ledger(state, read_only=True)
    except sqlite3.DatabaseError as exc:
        raise Rejected('LEDGER_UNREADABLE', 'Existing state ledger could not be opened read-only') from exc
    try:
        store.db.execute('PRAGMA query_only=ON')
        tables = {row[0] for row in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'projects' not in tables:
            raise Rejected('LEDGER_UNREADABLE', 'Existing state ledger lacks projects table')
        matches = []
        for row in store.db.execute('SELECT project_id,file_id,owner,metadata FROM projects'):
            meta = json.loads(row['metadata'])
            raw_path = meta.get('workcopy_path')
            same_path = bool(raw_path) and Path(raw_path).resolve() == path
            same_file = row['file_id'] == identity
            if same_path or same_file:
                matches.append((row, meta, same_path, same_file))
        if not matches:
            return dict(state_status='unbound', project_id=None, session_id=None, bound=False,
                        consistent=None, provenance=None, budget_unit=None, blocking_reasons=[])
        if len(matches) > 1:
            raise Rejected('PROJECT_IDENTITY_MISMATCH', 'Multiple conflicting ledger registrations match this workcopy')
        row, meta, same_path, same_file = matches[0]
        if not same_path:
            raise Rejected('PROJECT_IDENTITY_MISMATCH', 'Ledger file identity belongs to a different workcopy path')
        if not same_file:
            raise Rejected('WORKCOPY_FILE_REPLACED',
                           'Workcopy file identity changed since ledger registration; check command-status or recover-autosave')
        project_id = row['project_id']
        pending_actions = len(store.load_pending(project_id)) if {'actions', 'jobs'} <= tables else 0
        active_saves = (
            store.db.execute('SELECT COUNT(*) FROM native_save_attempts WHERE project_id=? AND resolved=0',
                             (project_id,)).fetchone()[0]
            if 'native_save_attempts' in tables else 0
        )
        unresolved_commands = (
            store.db.execute(
                "SELECT COUNT(*) FROM native_cli_commands WHERE project_id=? AND phase IN ('armed_unknown','batch_progress')",
                (project_id,),
            ).fetchone()[0]
            if 'native_cli_commands' in tables else 0
        )
        if meta.get('dirty') or pending_actions or active_saves or unresolved_commands:
            raise Rejected('PROJECT_NEEDS_RECONCILIATION',
                           'Ledger has dirty, pending, or unresolved command/save state; reconcile before entry')
        session = meta.get('session')
        if not session:
            return dict(state_status='registered_unbound', project_id=project_id, session_id=None, bound=False,
                        consistent=None, provenance=meta.get('provenance'), budget_unit=meta.get('budget_unit'),
                        blocking_reasons=[])
        if window is None or proc is None:
            return dict(state_status='session_stale_window_closed', project_id=project_id,
                        session_id=session.get('session_id'), bound=True, consistent=False,
                        provenance=meta.get('provenance'), budget_unit=meta.get('budget_unit'),
                        blocking_reasons=['SESSION_WINDOW_NOT_OPEN'])
        expected = dict(
            project_id=project_id,
            project_file_id=identity,
            profile_id=profile.profile_id,
            pid=proc['pid'],
            created_filetime=proc['created_filetime'],
            hwnd=window['hwnd'],
        )
        if any(session.get(k) != v for k, v in expected.items()) or not session.get('session_id'):
            raise Rejected('ENTRY_SESSION_MISMATCH',
                           'Live window, process, or profile differs from ledger session; rebind or reconcile required')
        return dict(state_status='session_matched', project_id=project_id, session_id=session['session_id'],
                    bound=True, consistent=True, provenance=meta.get('provenance'),
                    budget_unit=meta.get('budget_unit'), blocking_reasons=[])
    except (sqlite3.DatabaseError, json.JSONDecodeError, TypeError) as exc:
        raise Rejected('LEDGER_UNREADABLE', 'Existing state ledger is corrupt or unreadable') from exc
    finally:
        store.close()


def check_binding(workcopy, expected_sha256, *, state=None):
    """Inspect the archive, host, unique window and optional read-only ledger without writes or state creation."""
    path = workcopy.resolve(strict=True)
    if path.suffix.lower() not in ('.gpb7','.gbq7') or not re.fullmatch(r'[0-9a-fA-F]{64}',expected_sha256):
        raise Rejected('BIND_INPUT_INVALID','Expected GPB7 or GBQ7 and its SHA256')
    if file_sha256(path)!=expected_sha256.lower():
        raise Rejected('READ_FILE_CHANGED','Reviewed SHA256 mismatch')
    identity = file_identity(path)
    fmt = document_format(path)
    budget = fmt['extension']=='.gbq7'
    profile = RuntimeProfile.load(profile_path(BUDGET_PROFILE,allow_budget=True) if budget else profile_path())
    components = profile.verify()
    desktop = WindowsDesktop()
    window_status = 'not_open'
    window = proc = None
    if any(exact_project_window(w,path) for w in desktop.windows()):
        window, proc = unique_window(desktop,profile,path)
        if (not window.get('title') or not window.get('hwnd') or not proc.get('pid')
                or not proc.get('created_filetime') or not proc.get('executable')):
            raise Rejected('READ_IDENTITY_INCOMPLETE', 'Target window or process lacks required identity fields')
        window_status = 'matched'
    session_info = _inspect_ledger_readonly(state, path, identity, profile, window, proc)
    if file_sha256(path)!=expected_sha256.lower() or file_identity(path)!=identity:
        raise Rejected('READ_FILE_CHANGED','File changed during preflight')
    if window is not None:
        window_after, proc_after = unique_window(desktop, profile, path)
        if (window_after != window or proc_after['pid'] != proc['pid']
                or proc_after['created_filetime'] != proc['created_filetime']):
            raise Rejected('READ_IDENTITY_CHANGED', 'Window or process changed during preflight')
    target_identity = build_entry_identity(
        path, expected_sha256, identity, fmt, profile, components, window, proc, session_info,
    )
    matched = window_status == 'matched'
    bound_session_verified = matched and session_info['state_status'] == 'session_matched'
    if not matched:
        entry_state = 'window_not_open'
        blocking_reasons = ['WINDOW_NOT_OPEN'] + list(session_info['blocking_reasons'])
    else:
        entry_state = 'ready_bound' if bound_session_verified else 'ready_unbound'
        blocking_reasons = []
    return dict(status='checked',archive_version=fmt['archive_version'],file_type=fmt['file_type'],
                sha256=expected_sha256.lower(),profile=profile.profile_id,host=Path(profile.process_executable).name,
                matched_components=len(components),window=window_status,license='not_checked',
                business_dispatches=0,write_ready=False,
                entry_contract_version=ENTRY_CONTRACT_VERSION,
                check_only=True,read_only=True,save_dispatches=0,authorizes_actions=False,
                entry_state=entry_state,identity_verified=matched,readonly_entry_ready=matched,
                bound_session_verified=bound_session_verified,blocking_reasons=blocking_reasons,
                target_identity=target_identity)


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
              recheck_estimate=None, fee_transfer_review=False):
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
    if sum(x is not None for x in targets) + int(estimate_review) + int(fee_transfer_review) > 1:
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
    if is_budget and (estimate_review or fee_transfer_review or recheck_estimate is not None or session is not None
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
    if estimate_review or prior or fee_transfer_review:
        if fee_transfer_review:
            from .native_estimate_review import scope, require
            from .native_fee_capture import collect
            require(fmt['region']=='BeiJing' and fmt['file_type']=='1000'
                    and fmt['archive_version']=='7.5000.2.4','Unsupported project fee read profile')
            paths = scope(observe(None)['capture'])
            from .native_fee_capture import supported_scope
            supported_scope(paths,fmt)
        payload = estimate(prior)
        if fee_transfer_review:
            payload['fee_capture'] = collect(bridge,observe,verify_host,ctx,fmt,payload)
            stage('fee_capture')
        stage('estimate_reconciliation')
        capabilities = dict(read=True, estimate_review=True, write=False)
    elif unit_budgets is None:
        payload = observe(unit_budget)
        if tab == '措施项目' or (not tab and any(t.get('current') and t.get('text')=='措施项目'
                for t in payload['capture'].get('navigation_inventory',{}).get('tabs',[]))):
            from .native_fee_capture import measure_context
            try:
                payload['measure_context'] = measure_context(payload['capture'])
            except (Rejected, KeyError, TypeError, ValueError, IndexError, ArithmeticError):
                payload['measure_context'] = dict(status='unsupported_view',authorizes_insert=False)
        if tab == '概算汇总':
            from .native_investment_review import investment_summary
            try:
                payload['investment_review'] = investment_summary(payload['capture'], fmt)
            except (Rejected, KeyError, TypeError, ValueError, IndexError, ArithmeticError):
                # Preserve the raw read even on an unknown layout, never certify the values.
                payload['investment_review'] = dict(summary_numeric_match=False, write=False,
                                                    status='unsupported_summary')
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
    target_identity = build_entry_identity(
        path, expected_sha256, identity, fmt, profile, components, window, proc,
        dict(state_status='ephemeral_readonly', project_id=ctx.project_id, session_id=ctx.session_id,
             bound=False, consistent=True, provenance='read_open', budget_unit=None),
    )
    return dict(document=str(path), sha256=expected_sha256.lower(), file_id=identity, format=fmt,
                host=dict(executable=proc['executable'], profile=profile.profile_id, components=components),
                capabilities=capabilities, ipc_records=bridge.records, timing_ms=timing, business_dispatches=0,
                entry_contract_version=ENTRY_CONTRACT_VERSION, target_identity=target_identity,
                **payload)
