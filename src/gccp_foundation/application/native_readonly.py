"""Separate, fail-closed open-document observation; never grants write readiness."""
from dataclasses import asdict
import hashlib
import importlib.util
import json
from pathlib import Path
import uuid
from zipfile import ZipFile, BadZipFile
import configparser
import re
from time import perf_counter_ns

from .native_cli import Rejected
from .native_build import TEMPLATES, profile_path, compile_bridge
from .native_runtime import render_transport
from .ports import SessionContext
from gccp_foundation.execution.profiles import RuntimeProfile, file_sha256
from gccp_foundation.execution.session import exact_project_window, file_identity
from gccp_foundation.adapters.native_windows.desktop import WindowsDesktop


def document_format(path):
    suffix = path.suffix.lower()
    if suffix not in ('.gpb6', '.gpb7'):
        raise Rejected('READ_FORMAT_UNSUPPORTED', 'Only validated GPB6/GPB7 archives may be observed')
    try:
        with ZipFile(path) as archive:
            names = set(archive.namelist())
            if not {'Overview.ini', 'GSPFiles/Config.ini', 'GSPFiles/Bid.GSP'} <= names or archive.testzip():
                raise Rejected('READ_FORMAT_INVALID', 'Archive identity or CRC invalid; no injection')
            raw = archive.read('Overview.ini')
            try:
                overview = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                overview = raw.decode('gb18030')
    except BadZipFile as exc:
        raise Rejected('READ_FORMAT_INVALID', 'Not a verified project archive; no injection') from exc
    ini = configparser.ConfigParser()
    ini.read_string(overview)
    fields = dict(ini['General'])
    major = '6.' if suffix == '.gpb6' else '7.'
    if not fields.get('version', '').startswith(major) or fields.get('gbqfiletype') != '1000':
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
           and w['title'].endswith(' - 广联达概算计价') for w in desktop.windows()):
        raise Rejected('READ_SHARED_HOST', 'Multiple project windows in one process are unsupported')
    return window, proc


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


def navigate_unit_budget(bridge, path):
    """Go through the exact tree before locating the budget tab. Never acquires write readiness."""
    tree = bridge.call('read.navigate', expected_target=dict(unit_path=path, tab='', ribbon=''))
    capture = bridge.call('inspect', timeout=30)
    if tree.get('selected_path') != path or not tree.get('application_selection_changed'):
        raise Rejected('READ_UNIT_PATH_NOT_VERIFIED', 'The native tree selection was not verified')
    verify_selected_unit(capture, path)
    if not is_unique_budget(capture):
        tabs = capture.get('navigation_inventory', {}).get('tabs', [])
        if sum(row.get('text') == '预算书' and row.get('enabled') is True for row in tabs) != 1:
            raise Rejected('READ_UNIT_BUDGET_TAB_NOT_UNIQUE',
                           'The unit is selected but the budget tab is unavailable or ambiguous; do not bind')
        tab = bridge.call('read.navigate', expected_target=dict(unit_path=[], tab='预算书', ribbon=''))
        if tab.get('selected_tab') != '预算书':
            raise Rejected('READ_UNIT_BUDGET_TAB_NOT_VERIFIED', 'The native budget tab was not verified')
        capture = bridge.call('inspect', timeout=30)
        verify_selected_unit(capture, path)
        if not is_unique_budget(capture):
            raise Rejected('READ_VIEW_SCHEMA_UNSUPPORTED', 'Selected unit has no unique verified budget table; do not bind')
    return dict(selected_path=path, selected_tab='预算书', application_selection_changed=True), capture


def read_open(workcopy, expected_sha256, runtime_root, *, unit_path=None, tab=None, ribbon=None, unit_budget=None):
    started = perf_counter_ns()
    previous = started
    timing = {}

    def stage(label):
        nonlocal previous
        now = perf_counter_ns()
        timing[label] = round((now - previous) / 1_000_000, 2)
        previous = now

    if not re.fullmatch(r'[0-9a-fA-F]{64}', expected_sha256):
        raise Rejected('DISK_DIGEST_INVALID', 'Expected SHA256 must contain 64 hex characters')
    if sum(bool(x) for x in (unit_path, tab, ribbon, unit_budget)) > 1:
        raise Rejected('READ_NAVIGATION_AMBIGUOUS', 'Select one navigation target per observed step')
    if unit_budget is not None and (not 2 <= len(unit_budget) <= 12
            or any(not isinstance(name, str) or not name.strip() or len(name) > 160
                   or any(ord(c) < 32 for c in name) for name in unit_budget)):
        raise Rejected('READ_UNIT_PATH_INVALID', 'Repeat --unit-budget for the exact project and each child level')
    path = workcopy.resolve(strict=True)
    if file_sha256(path) != expected_sha256.lower():
        raise Rejected('READ_FILE_CHANGED', 'Reviewed SHA256 mismatch')
    fmt = document_format(path)
    profile_file = profile_path()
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
    for name, content in files.items():
        (directory / name).write_text(content, encoding='utf-8')
    compile_bridge(directory)
    spec = importlib.util.spec_from_file_location('readonly_' + uuid.uuid4().hex, directory / 'cli_bridge.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    bridge = module.NativeBridge()
    stage('bridge_prepare')
    navigation = None
    if unit_budget:
        navigation, capture = navigate_unit_budget(bridge, unit_budget)
    else:
        if unit_path or tab or ribbon:
            navigation = bridge.call('read.navigate', expected_target=dict(unit_path=unit_path or [], tab=tab or '', ribbon=ribbon or ''))
        capture = bridge.call('inspect', timeout=30)
    stage('view_navigation_and_snapshot')
    window_after, process_after = unique_window(desktop, profile, path)
    if (window_after != window or process_after['created_filetime'] != proc['created_filetime']
            or file_identity(path) != identity or file_sha256(path) != expected_sha256.lower()
            or capture['pid'] != ctx.pid or capture['created_filetime'] != ctx.created_filetime):
        raise Rejected('READ_IDENTITY_CHANGED', 'Document/window/process changed during observation')
    profile.verify()
    if any(not table['complete'] for table in capture['tables']):
        raise Rejected('READ_TABLE_INCOMPLETE', 'Table exceeded observation bounds; partial data is not certified')
    validate_view_schema(tab, capture)
    inventories = capture.get('navigation_inventory', {})
    schemas = [t['headers'] for t in capture['tables']]
    stage('identity_and_schema_readback')
    timing['total'] = round((previous - started) / 1_000_000, 2)
    return dict(document=str(path), sha256=expected_sha256.lower(), file_id=identity, format=fmt,
                live_context=dict(labels=inventories.get('labels', []), schemas=schemas,
                                  library_source='live labels; profile library is not project authority'),
                host=dict(executable=proc['executable'], profile=profile.profile_id, components=components),
                capabilities=dict(read=True, table_count=len(schemas), budget=any('工程量表达式' in h for h in schemas),
                                  navigate=['exact tree path', 'unique tab text', 'pinned ribbon page title'], write=False,
                                  unsupported='Unknown hosts/formats; unnamed, ambiguous or unavailable views'),
                navigation=navigation, capture=capture, ipc_records=bridge.records,
                timing_ms=timing, business_dispatches=0)
