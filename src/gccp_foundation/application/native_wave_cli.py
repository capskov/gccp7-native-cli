"""Practical offline CLI orchestration for >=20-item cross-unit / multi-section
quota insertion campaigns, strictly preserving the 1-5 item single-batch cap.

Zero native business dispatches are ever executed by this module.
"""
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import time

from .native_cli import Rejected, digest
from .native_lookup import verified_match
from .native_quantity_batch import budget_snapshot, observed_rows
from .native_runtime import (
    candidate_identity,
    displayed_quantity,
    normalize_quantity,
    quota_name_and_scope,
    quota_trace_note,
)
from .native_section_run import (
    reconcile_section_child,
    section_status,
    section_tail,
    view_key,
)
from .ports import SessionContext
from .vendor_catalog import candidate_groups
from gccp_foundation.domain.json_values import loads
from gccp_foundation.storage import Ledger
from gccp_foundation.storage.ledger import encoded


CAMPAIGN_SCHEMA = 'gccp.section-wave-campaign.v1'
DEFAULT_UNIT_PATH = ['默认单位工程']
MAX_INPUT_BYTES = 10 * 1024 * 1024
CONTINUATION_TABLE = 'native_wave_continuations'
MAX_CONTINUATION_HOPS = 10
CONTINUATION_EXTRA_COLUMNS = (
    ('expected_disk_sha256', 'TEXT'),
    ('expected_candidate_evidence', 'TEXT'),
    ('expected_session_id', 'TEXT'),
    ('expected_model', 'TEXT'),
    ('expected_widget', 'TEXT'),
    ('unit_path_json', 'TEXT'),
    ('execution_digest', 'TEXT'),
)
ALLOWED_CHILD_EVIDENCE_KINDS = (
    'new_quota_quantity_and_resources_verified',
    'native_cli_open_save_readback',
)


def _require(ok, message, code='SECTION_WAVE_INVALID'):
    if not ok:
        raise Rejected(code, message)


def _table_exists(store, name):
    return bool(store.db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone())


def _validate_unit_path(unit_path):
    _require(
        isinstance(unit_path, list)
        and 1 <= len(unit_path) <= 10
        and all(
            isinstance(part, str)
            and part.strip() == part
            and 0 < len(part) <= 240
            and all(ord(c) >= 32 for c in part)
            for part in unit_path
        ),
        'Provide a valid unit_path hierarchy of 1-10 non-empty strings',
    )
    return list(unit_path)


def _unwrap_capture(payload):
    if isinstance(payload, dict) and payload.get('schema') == 'gccp.native-cli.v0.1':
        _require(payload.get('status') == 'ok' and isinstance(payload.get('data'), dict),
                 'Snapshot envelope must have status=ok and a capture object')
        payload = payload['data']
    _require(isinstance(payload, dict), 'Snapshot must be a JSON object')
    return payload


def _read_json_file(path, *, max_bytes=MAX_INPUT_BYTES, label='input'):
    resolved = Path(path)
    _require(resolved.is_file(), f'Missing {label} file: {resolved}')
    _require(resolved.stat().st_size <= max_bytes, f'Oversize {label} file')
    return loads(resolved.read_text(encoding='utf-8-sig'))


def _write_json_no_overwrite(path, payload):
    target = Path(path)
    if target.parent and not target.parent.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')
    try:
        with target.open('xb') as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise Rejected('OUTPUT_EXISTS', f'Refusing to overwrite existing file: {target}') from exc
    return str(target)


def load_unit_snapshots(snapshot_path=None, unit_snapshots_path=None, unit_path=None):
    """Load single-unit or multi-unit offline inspection snapshots.

    Returns an ordered list of (unit_path_list, capture_dict) tuples.
    """
    _require(bool(snapshot_path) != bool(unit_snapshots_path),
             'Provide exactly one of --snapshot or --unit-snapshots')
    if snapshot_path is not None:
        resolved_unit = _validate_unit_path(unit_path if unit_path else list(DEFAULT_UNIT_PATH))
        capture = _unwrap_capture(_read_json_file(snapshot_path, label='snapshot'))
        return [(resolved_unit, capture)]

    _require(not unit_path, 'Do not combine --unit-path with --unit-snapshots')
    raw = _read_json_file(unit_snapshots_path, label='unit-snapshots')
    _require(isinstance(raw, list) and 1 <= len(raw) <= 20,
             'Provide 1-20 unit snapshot entries in --unit-snapshots')
    seen = set()
    entries = []
    for index, entry in enumerate(raw, 1):
        _require(isinstance(entry, dict) and set(entry) == {'unit_path', 'snapshot'},
                 f'Unit snapshot entry {index} must contain exactly unit_path and snapshot')
        upath = _validate_unit_path(entry['unit_path'])
        key = tuple(upath)
        _require(key not in seen, f'Duplicate unit_path in --unit-snapshots: {upath}')
        seen.add(key)
        snap_val = entry['snapshot']
        if isinstance(snap_val, str):
            snap_path = Path(snap_val)
            if not snap_path.is_absolute():
                snap_path = Path(unit_snapshots_path).parent / snap_path
            capture = _unwrap_capture(_read_json_file(snap_path, label=f'unit snapshot {index}'))
        else:
            capture = _unwrap_capture(snap_val)
        entries.append((upath, capture))
    return entries


def _load_project_ctx(store, project_id):
    project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
    _require(project is not None, 'Bind this project first', code='PROJECT_NOT_BOUND')
    meta = loads(project['metadata'])
    ctx = SessionContext(**meta['session'])
    _require(ctx.project_id == project_id and ctx.project_file_id == project['file_id'],
             'Project binding mismatch', code='PROJECT_BINDING_MISMATCH')
    return project, meta, ctx


def _active_save_attempt(store, project_id):
    if not _table_exists(store, 'native_save_attempts'):
        return None
    return store.db.execute(
        'SELECT attempt_id FROM native_save_attempts WHERE project_id=? AND resolved=0',
        (project_id,),
    ).fetchone()


def _armed_unknown_commands(store, project_id):
    if not _table_exists(store, 'native_cli_commands'):
        return []
    rows = store.db.execute(
        "SELECT command_id FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown' ORDER BY command_id",
        (project_id,),
    ).fetchall()
    return [r['command_id'] for r in rows]


def canonical_execution_items(items):
    """Canonical item projection shared by wave manifests, section_insert_plan, and continuations."""
    canonical = []
    for it in items:
        cand = it['candidate']
        label = it['item_label'] if 'item_label' in it else quota_name_and_scope('', it.get('note', ''))[1]
        canonical.append(dict(
            vendor_id=it['vendor_id'],
            candidate=dict(
                code=cand['code'],
                name=cand['name'],
                unit=cand['unit'],
                specialty=cand['specialty'],
            ),
            quantity=it['quantity'],
            displayed=it['displayed'],
            item_label=label,
            path=it['path'],
            section=list(it['section']),
        ))
    return canonical


def execution_items_digest(items):
    return digest(canonical_execution_items(items))


def _initialize_continuations(store):
    with store._transaction():
        store.db.execute(f'''CREATE TABLE IF NOT EXISTS {CONTINUATION_TABLE}(
            continuation_command_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            campaign_id TEXT NOT NULL,
            campaign_sha256 TEXT NOT NULL,
            wave_command_id TEXT NOT NULL,
            parent_command_id TEXT NOT NULL,
            recovery_suffix TEXT NOT NULL,
            settled_offset INTEGER NOT NULL,
            remaining_count INTEGER NOT NULL,
            expected_budget_sha256 TEXT NOT NULL,
            items_digest TEXT NOT NULL,
            emitted_path TEXT,
            created_ms INTEGER NOT NULL,
            expected_disk_sha256 TEXT,
            expected_candidate_evidence TEXT,
            expected_session_id TEXT,
            expected_model TEXT,
            expected_widget TEXT,
            unit_path_json TEXT,
            execution_digest TEXT,
            UNIQUE(project_id, campaign_sha256, parent_command_id)
        )''')
        existing_cols = {
            r['name'] for r in store.db.execute(f'PRAGMA table_info({CONTINUATION_TABLE})').fetchall()
        }
        for col_name, col_type in CONTINUATION_EXTRA_COLUMNS:
            if col_name not in existing_cols:
                store.db.execute(f'ALTER TABLE {CONTINUATION_TABLE} ADD COLUMN {col_name} {col_type}')


def _reserved_continuation_parent(store, command_id):
    m = re.fullmatch(r'(.+)\.i([0-9]{2})', command_id)
    if not m:
        return None
    parent_cont, slot = m.group(1), int(m.group(2))
    row = store.db.execute(
        f'SELECT remaining_count FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
        (parent_cont,),
    ).fetchone()
    if row and 1 <= slot <= row['remaining_count']:
        return parent_cont
    return None


def verify_continuation_preflight(store, project_id, command_id, plan):
    """Strictly read-only pre-write preflight guard for prepare_section and run_section.

    Enforces continuation identity, full project/unit/session/disk/view binding,
    budget cursor continuity, canonical item identity, ancestor chain integrity,
    and anti-duplicate / split-brain rejection before any batch_progress row is armed.
    Supports both current (20-column) and legacy 395790a (13-column) continuation rows.
    """
    if not _table_exists(store, CONTINUATION_TABLE):
        return None

    cont_row = store.db.execute(
        f'SELECT * FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
        (command_id,),
    ).fetchone()

    if cont_row is None:
        issued = store.db.execute(
            f'SELECT continuation_command_id FROM {CONTINUATION_TABLE} WHERE parent_command_id=?',
            (command_id,),
        ).fetchone()
        if issued is not None:
            raise Rejected(
                'DUPLICATE_EXECUTION_DETECTED',
                f'Command {command_id} already issued continuation {issued["continuation_command_id"]}',
            )
        reserved_parent = _reserved_continuation_parent(store, command_id)
        if reserved_parent is not None:
            raise Rejected(
                'COMMAND_ALREADY_EXISTS',
                f'Command {command_id} collides with reserved continuation child slot of {reserved_parent}',
            )
        for item in plan.get('items', ()):
            cid = item['command_id']
            if store.db.execute(
                f'SELECT 1 FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
                (cid,),
            ).fetchone():
                raise Rejected(
                    'COMMAND_ALREADY_EXISTS',
                    f'Child command {cid} collides with registered continuation {cid}',
                )
            rp = _reserved_continuation_parent(store, cid)
            if rp is not None:
                raise Rejected(
                    'COMMAND_ALREADY_EXISTS',
                    f'Child command {cid} collides with reserved continuation child slot of {rp}',
                )
        return None

    rec = dict(cont_row)
    _require(
        rec['project_id'] == project_id,
        f'Continuation {command_id} belongs to project {rec["project_id"]}, not {project_id}',
        code='FOREIGN_PROJECT',
    )
    if _table_exists(store, 'native_cli_commands'):
        _require(
            not store.db.execute('SELECT 1 FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone(),
            f'Continuation {command_id} already exists in command ledger; do not replay',
            code='COMMAND_ALREADY_EXISTS',
        )
    _require(
        not store.db.execute(
            'SELECT 1 FROM jobs WHERE project_id=? AND job_key=?', (project_id, command_id)
        ).fetchone(),
        f'Continuation {command_id} already exists in job ledger; do not replay',
        code='COMMAND_ALREADY_EXISTS',
    )
    child_cont = store.db.execute(
        f'SELECT continuation_command_id FROM {CONTINUATION_TABLE} WHERE parent_command_id=?',
        (command_id,),
    ).fetchone()
    _require(
        child_cont is None,
        f'Continuation {command_id} already has child continuation '
        f'{child_cont["continuation_command_id"] if child_cont else ""}',
        code='WAVE_CONTINUATION_INVALID',
    )

    # Walk full ancestor parent chain (supports multi-hop continuations and legacy 13-col rows)
    seen = {command_id}
    parent_id = rec['parent_command_id']
    immediate_parent_report = None
    immediate_parent_remaining = None
    for hop in range(MAX_CONTINUATION_HOPS):
        _require(
            parent_id not in seen,
            f'Cyclic continuation chain detected at {parent_id}',
            code='WAVE_CONTINUATION_INVALID',
        )
        seen.add(parent_id)
        prow = (
            store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (parent_id,)).fetchone()
            if _table_exists(store, 'native_cli_commands') else None
        )
        _require(
            prow is not None,
            f'Missing parent command {parent_id} for continuation {command_id}',
            code='WAVE_CONTINUATION_INVALID',
        )
        _require(
            prow['project_id'] == project_id,
            f'Foreign project on parent {parent_id} for continuation {command_id}',
            code='FOREIGN_PROJECT',
        )
        if prow['phase'] == 'readback_verified':
            raise Rejected(
                'DUPLICATE_EXECUTION_DETECTED',
                f'Parent command {parent_id} is already readback_verified; refusing continuation {command_id}',
            )
        _require(
            prow['phase'] == 'batch_progress',
            f'Parent command {parent_id} is in phase {prow["phase"]} instead of batch_progress',
            code='WAVE_CONTINUATION_INVALID',
        )
        p_result = loads(prow['result'])
        active_child = p_result.get('active_command_id')
        if active_child:
            ac_row = store.db.execute(
                'SELECT phase FROM native_cli_commands WHERE command_id=?', (active_child,)
            ).fetchone()
            ac_phase = ac_row['phase'] if ac_row else 'not_started'
            _require(
                ac_phase in ('not_started', 'no_dispatch_verified'),
                f'Parent command {parent_id} advanced active child {active_child} to {ac_phase} '
                f'after continuation {command_id} was issued',
                code='DUPLICATE_EXECUTION_DETECTED',
            )
        p_report = section_status(store, dict(prow, result=p_result))
        active_child = p_result['active_command_id']
        active_child_phase = p_report['child_phases'].get(active_child, 'not_started')
        _require(
            active_child_phase in ('not_started', 'no_dispatch_verified'),
            f'Parent command {parent_id} advanced active child {active_child} to {active_child_phase} '
            f'after continuation {command_id} was issued',
            code='DUPLICATE_EXECUTION_DETECTED',
        )
        if hop == 0:
            immediate_parent_report = p_report
            settled_in_parent = len(p_report['verified'])
            immediate_parent_remaining = p_report['plan']['items'][settled_in_parent:]
        anc = store.db.execute(
            f'SELECT project_id, parent_command_id, expected_budget_sha256 '
            f'FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
            (parent_id,),
        ).fetchone()
        if anc is None:
            break
        _require(
            anc['project_id'] == project_id,
            f'Foreign project on ancestor continuation {parent_id}',
            code='FOREIGN_PROJECT',
        )
        _require(
            p_report['plan']['scope']['view']['budget_sha256'] == anc['expected_budget_sha256'],
            f'Ancestor continuation {parent_id} baseline budget differs from registered cursor',
            code='BUDGET_CURSOR_MISMATCH',
        )
        parent_id = anc['parent_command_id']
    else:
        raise Rejected(
            'WAVE_CONTINUATION_INVALID',
            f'Continuation ancestor chain exceeded {MAX_CONTINUATION_HOPS} hops for {command_id}',
        )

    parent_plan = immediate_parent_report['plan']
    parent_scope = parent_plan['scope']
    plan_scope = plan['scope']

    _require(
        immediate_parent_report['budget_sha256'] == rec['expected_budget_sha256']
        and plan_scope['view']['budget_sha256'] == rec['expected_budget_sha256'],
        f'Live or settled budget cursor differs from continuation {command_id} expected_budget_sha256',
        code='BUDGET_CURSOR_MISMATCH',
    )
    _require(
        plan_scope['view']['model'] == parent_scope['view']['model']
        and plan_scope['view']['widget'] == parent_scope['view']['widget']
        and (rec.get('expected_model') is None or plan_scope['view']['model'] == rec['expected_model'])
        and (rec.get('expected_widget') is None or plan_scope['view']['widget'] == rec['expected_widget']),
        f'Unit view (model/widget) differs from continuation {command_id} binding',
        code='VIEW_MISMATCH',
    )
    _require(
        plan_scope['session']['session_id'] == parent_scope['session']['session_id']
        and plan_scope['session']['pid'] == parent_scope['session']['pid']
        and plan_scope['session']['created_filetime'] == parent_scope['session']['created_filetime']
        and (rec.get('expected_session_id') is None
             or plan_scope['session']['session_id'] == rec['expected_session_id']),
        f'Session binding differs from continuation {command_id}',
        code='SESSION_MISMATCH',
    )
    _require(
        plan_scope['disk'] == parent_scope['disk']
        and plan['candidate_evidence'] == parent_plan['candidate_evidence']
        and (rec.get('expected_disk_sha256') is None or plan_scope['disk'] == rec['expected_disk_sha256'])
        and (rec.get('expected_candidate_evidence') is None
             or plan['candidate_evidence'] == rec['expected_candidate_evidence']),
        f'Disk SHA256 or candidate evidence differs from continuation {command_id}',
        code='WAVE_CONTINUATION_MISMATCH',
    )
    _require(
        len(immediate_parent_remaining) == rec['remaining_count']
        and len(plan['items']) == rec['remaining_count'],
        f'Continuation {command_id} item count differs from remaining_count {rec["remaining_count"]}',
        code='WAVE_CONTINUATION_MISMATCH',
    )

    expected_exec_digest = execution_items_digest(immediate_parent_remaining)
    if rec.get('execution_digest') is not None:
        _require(
            rec['execution_digest'] == expected_exec_digest,
            f'Stored execution_digest for continuation {command_id} differs from parent settled state',
            code='WAVE_CONTINUATION_MISMATCH',
        )
    actual_exec_digest = execution_items_digest(plan['items'])
    _require(
        actual_exec_digest == expected_exec_digest,
        f'Continuation {command_id} items differ from expected remaining sub-batch',
        code='ITEM_IDENTITY_MISMATCH',
    )
    for slot_idx, plan_item in enumerate(plan['items'], 1):
        exp_child = f'{command_id}.i{slot_idx:02}'
        exp_note = quota_trace_note(exp_child, plan_item['item_label'])
        _require(
            plan_item['command_id'] == exp_child and plan_item['note'] == exp_note,
            f'Continuation child command_id or trace note mismatch at {exp_child}',
            code='ITEM_IDENTITY_MISMATCH',
        )

    return dict(
        continuation_command_id=command_id,
        parent_command_id=rec['parent_command_id'],
        wave_command_id=rec['wave_command_id'],
        expected_budget_sha256=rec['expected_budget_sha256'],
        execution_digest=actual_exec_digest,
    )


def assert_tx_continuation_guard(store, project_id, command_id, *, section_parent=None):
    """Transaction-level anti-duplicate / split-brain guard called inside execute()
    right before arming an armed_unknown row in native_cli_commands.
    """
    if not _table_exists(store, CONTINUATION_TABLE):
        return
    if section_parent is not None:
        issued = store.db.execute(
            f'SELECT continuation_command_id FROM {CONTINUATION_TABLE} WHERE parent_command_id=?',
            (section_parent,),
        ).fetchone()
        if issued is not None:
            raise Rejected(
                'DUPLICATE_EXECUTION_DETECTED',
                f'Parent section {section_parent} already issued continuation '
                f'{issued["continuation_command_id"]}; refusing to dispatch child {command_id}',
            )
        cont = store.db.execute(
            f'SELECT * FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
            (section_parent,),
        ).fetchone()
        if cont is not None:
            _require(
                cont['project_id'] == project_id,
                f'Foreign project on continuation {section_parent}',
                code='FOREIGN_PROJECT',
            )
            prow = store.db.execute(
                'SELECT project_id, phase, result FROM native_cli_commands WHERE command_id=?',
                (cont['parent_command_id'],),
            ).fetchone()
            _require(
                prow is not None and prow['project_id'] == project_id and prow['phase'] == 'batch_progress',
                f'Continuation parent {cont["parent_command_id"]} is no longer in batch_progress',
                code='DUPLICATE_EXECUTION_DETECTED',
            )
            p_result = loads(prow['result'])
            active_child = p_result['active_command_id']
            ac_row = store.db.execute(
                'SELECT phase FROM native_cli_commands WHERE command_id=?',
                (active_child,),
            ).fetchone()
            ac_phase = ac_row['phase'] if ac_row else 'not_started'
            _require(
                ac_phase in ('not_started', 'no_dispatch_verified'),
                f'Continuation parent {cont["parent_command_id"]} active child {active_child} '
                f'advanced to {ac_phase}',
                code='DUPLICATE_EXECUTION_DETECTED',
            )
        return

    if store.db.execute(
        f'SELECT 1 FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
        (command_id,),
    ).fetchone():
        raise Rejected(
            'CONTINUATION_REQUIRES_SECTION_RUN',
            f'Continuation {command_id} must be executed via section quota-run, not standalone dispatch',
        )
    reserved_parent = _reserved_continuation_parent(store, command_id)
    if reserved_parent is not None:
        raise Rejected(
            'CONTINUATION_REQUIRES_SECTION_RUN',
            f'Command {command_id} is a reserved child slot of continuation {reserved_parent}',
        )


def _command_exists(store, project_id, command_id):
    if _table_exists(store, 'native_cli_commands'):
        if store.db.execute('SELECT 1 FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone():
            return True
    if store.db.execute('SELECT 1 FROM jobs WHERE project_id=? AND job_key=?', (project_id, command_id)).fetchone():
        return True
    if _table_exists(store, CONTINUATION_TABLE):
        if store.db.execute(
            f'SELECT 1 FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?', (command_id,)
        ).fetchone():
            return True
        m = re.fullmatch(r'(.+)\.i([0-9]{2})', command_id)
        if m:
            parent_cont, slot = m.group(1), int(m.group(2))
            row = store.db.execute(
                f'SELECT remaining_count FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
                (parent_cont,),
            ).fetchone()
            if row and 1 <= slot <= row['remaining_count']:
                return True
    return False


def _load_campaign_continuations(store, project_id, manifest):
    if not _table_exists(store, CONTINUATION_TABLE):
        return {}, {}
    wave_cmds = {w['command_id'] for w in manifest['waves']}
    placeholders = ','.join('?' for _ in wave_cmds)
    rows = store.db.execute(
        f'SELECT * FROM {CONTINUATION_TABLE} WHERE wave_command_id IN ({placeholders}) '
        'ORDER BY created_ms, continuation_command_id',
        tuple(sorted(wave_cmds)),
    ).fetchall()
    by_parent = {}
    by_wave = {}
    for row in rows:
        rec = dict(row)
        _require(rec['project_id'] == project_id,
                 f'Foreign project on continuation {rec["continuation_command_id"]}',
                 code='FOREIGN_PROJECT')
        _require(
            rec['campaign_id'] == manifest['campaign_id']
            and rec['campaign_sha256'] == manifest['campaign_sha256'],
            f'Continuation {rec["continuation_command_id"]} does not match campaign manifest digest',
            code='WAVE_CONTINUATION_MISMATCH',
        )
        _require(
            rec['parent_command_id'] not in by_parent,
            f'Duplicate continuation parent {rec["parent_command_id"]} in ledger',
            code='WAVE_CONTINUATION_INVALID',
        )
        by_parent[rec['parent_command_id']] = rec
        by_wave.setdefault(rec['wave_command_id'], []).append(rec)
    return by_parent, by_wave


def _verify_snapshot_for_session(capture, ctx):
    _require(
        capture.get('pid') == ctx.pid and capture.get('created_filetime') == ctx.created_filetime,
        'Snapshot session differs from bound project session',
        code='SESSION_MISMATCH',
    )
    budget = budget_snapshot(capture)
    data = observed_rows(capture, ctx, budget)
    cursor = budget['current']
    _require(
        data['/0']['values'][2] == '整个项目'
        and cursor.get('verified') is True
        and cursor.get('row_path_session_only') in data
        and data[cursor['row_path_session_only']]['values'] == cursor['values'],
        'A complete budget and verified selection are required',
    )
    return budget, data, view_key(capture)


def _verify_manifest_integrity(manifest):
    _require(isinstance(manifest, dict) and manifest.get('schema') == CAMPAIGN_SCHEMA,
             'Invalid section wave campaign manifest')
    body = {k: v for k, v in manifest.items() if k != 'campaign_sha256'}
    _require(manifest.get('campaign_sha256') == digest(body),
             'Section wave campaign manifest digest mismatch',
             code='MANIFEST_DIGEST_MISMATCH')
    _require(
        type(manifest.get('wave_size')) is int and 1 <= manifest['wave_size'] <= 5,
        'wave_size must be between 1 and 5',
    )
    _require(
        isinstance(manifest.get('expected_sha256'), str)
        and re.fullmatch(r'[0-9a-f]{64}', manifest['expected_sha256']),
        'Invalid expected_sha256 in wave campaign manifest',
    )
    waves = manifest.get('waves')
    units = manifest.get('units')
    _require(isinstance(waves, list) and len(waves) == manifest.get('total_waves') and len(waves) >= 1,
             'Wave count mismatch in campaign manifest')
    _require(isinstance(units, list) and len(units) == manifest.get('total_units') and len(units) >= 1,
             'Unit count mismatch in campaign manifest')
    unit_keys = set()
    for unit in units:
        uk = tuple(_validate_unit_path(unit['unit_path']))
        _require(uk not in unit_keys, 'Duplicate unit in campaign manifest')
        unit_keys.add(uk)
    total_items = 0
    for idx, wave in enumerate(waves, 1):
        w_body = {k: v for k, v in wave.items() if k != 'wave_sha256'}
        _require(wave.get('wave_sha256') == digest(w_body),
                 f'Wave {idx} digest mismatch',
                 code='WAVE_DIGEST_MISMATCH')
        _require(wave.get('wave_index') == idx, f'Nonsequential wave_index at wave {idx}')
        _require(tuple(_validate_unit_path(wave['unit_path'])) in unit_keys,
                 f'Wave {idx} references unknown unit_path')
        w_items = wave.get('items')
        _require(isinstance(w_items, list) and 1 <= len(w_items) <= 5
                 and len(w_items) == wave.get('item_count'),
                 f'Wave {idx} item count violates 1-5 single-batch cap')
        _require(wave.get('child_ids') == [it['command_id'] for it in w_items],
                 f'Wave {idx} child_ids mismatch')
        for slot_idx, item in enumerate(w_items, 1):
            it_body = {k: v for k, v in item.items() if k != 'item_sha256'}
            _require(item.get('item_sha256') == digest(it_body),
                     f'Item digest mismatch at wave {idx} item {slot_idx}',
                     code='ITEM_DIGEST_MISMATCH')
        total_items += len(w_items)
    _require(total_items == manifest.get('total_items'), 'Total items mismatch in campaign manifest')
    return unit_keys


def plan_wave_campaign(
    state,
    project_id,
    campaign_id,
    expected_sha256,
    candidate_evidence,
    items,
    unit_snapshots,
    *,
    wave_size=5,
    output=None,
    vendor_resolver=None,
):
    """Plan an offline >=20-item cross-unit / multi-section wave campaign.

    Strictly read-only on Ledger, strictly preserves the 1-5 single-batch cap,
    keeps every wave isolated to a single unit_path, and blocks collisions with
    any prior command_id or job_key.
    """
    _require(isinstance(campaign_id, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,84}', campaign_id),
             'Provide a bounded campaign_id (1-84 safe characters)')
    _require(isinstance(expected_sha256, str) and re.fullmatch(r'[0-9a-fA-F]{64}', expected_sha256),
             'Provide a 64-hex expected_sha256')
    _require(type(wave_size) is int and 1 <= wave_size <= 5,
             'wave_size must be between 1 and 5')
    _require(isinstance(items, list) and 1 <= len(items) <= 100,
             'Provide 1 to 100 reviewed section items')
    _require(isinstance(unit_snapshots, list) and 1 <= len(unit_snapshots) <= 20,
             'Provide 1 to 20 unit snapshots')

    expected_disk = expected_sha256.lower()
    multi_unit = len(unit_snapshots) > 1
    default_unit = list(unit_snapshots[0][0])

    with closing(Ledger(state, read_only=True)) as store:
        _, meta, ctx = _load_project_ctx(store, project_id)
        _require(
            not meta.get('dirty')
            and not store.load_pending(project_id)
            and not _active_save_attempt(store, project_id)
            and not _armed_unknown_commands(store, project_id),
            'Reconcile pending activity before planning a wave campaign',
            code='PENDING_ACTIVITY',
        )
        artifact = store.read_evidence(candidate_evidence, project_id)
        _require(
            artifact['kind'] == 'quota_candidate_batch'
            and artifact['session_id'] == ctx.session_id
            and artifact['data']['session'] == asdict(ctx),
            'Obtain fresh candidate evidence for this project binding',
            code='CANDIDATE_EVIDENCE_INVALID',
        )
        evidence_data = artifact['data']

        unit_states = {}
        unit_order = []
        for raw_upath, capture in unit_snapshots:
            upath = _validate_unit_path(raw_upath)
            uk = tuple(upath)
            _require(uk not in unit_states, f'Duplicate unit snapshot for {upath}')
            budget, data, vkey = _verify_snapshot_for_session(capture, ctx)
            unit_states[uk] = dict(
                unit_path=upath,
                initial_view=vkey,
                budget=budget,
                data=data,
                tails={},
                seen_notes={r['values'][12] for r in data.values()},
                items=[],
                wave_indices=[],
            )
            unit_order.append(uk)

        base_fields = {'vendor_id', 'expect_unit', 'quantity', 'item_label', 'section'}
        allowed_fields = base_fields | {'unit_path'}
        for index, raw_item in enumerate(items, 1):
            _require(isinstance(raw_item, dict), f'Item {index} must be a JSON object')
            keys = set(raw_item)
            _require(base_fields <= keys <= allowed_fields and type(raw_item['vendor_id']) is int,
                     f'Item {index} has invalid fields or non-integer vendor_id')
            if multi_unit:
                _require('unit_path' in raw_item, f'Item {index} requires unit_path in multi-unit mode')
                item_upath = _validate_unit_path(raw_item['unit_path'])
            else:
                item_upath = _validate_unit_path(raw_item['unit_path']) if 'unit_path' in raw_item else default_unit
            uk = tuple(item_upath)
            _require(uk in unit_states, f'Item {index} references unit_path without a snapshot: {item_upath}')
            unit_states[uk]['items'].append(raw_item)

        distinct_vendor_ids = list(dict.fromkeys(r['vendor_id'] for r in items))
        if vendor_resolver is not None:
            resolved_vendors = vendor_resolver(distinct_vendor_ids)
        else:
            vendor_rows, _ = candidate_groups(distinct_vendor_ids)
            resolved_vendors = {v['vendor_id']: v for v in vendor_rows}

        waves = []
        global_notes = set()
        wave_idx = 0
        for uk in unit_order:
            ustate = unit_states[uk]
            u_items = ustate['items']
            if not u_items:
                continue
            _require(len(ustate['data']) + len(u_items) <= 500,
                     f'Budget too large for complete readback in unit {ustate["unit_path"]}')
            for offset in range(0, len(u_items), wave_size):
                wave_idx += 1
                chunk = u_items[offset:offset + wave_size]
                wave_cmd = f'{campaign_id}.w{wave_idx:02}'
                _require(
                    not _command_exists(store, project_id, wave_cmd),
                    f'Command {wave_cmd} already exists; inspect original command instead of restarting',
                    code='COMMAND_ALREADY_EXISTS',
                )
                wave_rows = []
                payload_rows = []
                for slot_idx, item in enumerate(chunk, 1):
                    section = item['section']
                    _require(
                        isinstance(section, list)
                        and 1 <= len(section) <= 10
                        and all(
                            isinstance(s, str) and s.strip() == s and 0 < len(s) <= 240
                            and all(ord(c) >= 32 for c in s)
                            for s in section
                        ),
                        'Provide the exact section hierarchy',
                    )
                    branch = tuple(section)
                    if branch not in ustate['tails']:
                        ustate['tails'][branch] = section_tail(ustate['budget'], ustate['data'], section)
                    parent, existing, slot = ustate['tails'][branch]
                    _require(slot < 100, 'Too many direct children in this section across waves')
                    ustate['tails'][branch] = (parent, existing, slot + 1)

                    label = item['item_label']
                    quantity = item['quantity']
                    _require(
                        isinstance(label, str)
                        and label.strip() == label
                        and re.fullmatch(r'[^\x00-\x1f\x7f\[\]"\\]{1,40}', label),
                        'Each item requires a specific work scope of 1-40 characters',
                    )
                    _require(
                        isinstance(quantity, str)
                        and re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,4})?', quantity),
                        'Each quantity must be a positive decimal string in natural units',
                    )
                    _require(item['vendor_id'] in resolved_vendors,
                             f'Unknown vendor_id {item["vendor_id"]}')
                    vendor = resolved_vendors[item['vendor_id']]
                    _require(evidence_data['vendors'].count(vendor) == 1,
                             'Entry or source differs from the candidate batch')
                    live = verified_match(vendor, evidence_data, ctx)
                    candidate_identity(live, quantity, name=live['name'], specialty=live['specialty'])
                    _require(item['expect_unit'] == live['unit'],
                             f'Unit mismatch at wave {wave_idx} item {slot_idx}')
                    scope_key = (live['code'], live['name'], live['unit'], label)
                    _require(scope_key not in existing,
                             f'Duplicate scope in unit {ustate["unit_path"]} at wave {wave_idx} item {slot_idx}',
                             code='DUPLICATE_SCOPE')
                    existing.add(scope_key)

                    child_cmd = f'{wave_cmd}.i{slot_idx:02}'
                    _require(
                        not _command_exists(store, project_id, child_cmd),
                        f'Child command {child_cmd} already exists; inspect original command instead of restarting',
                        code='COMMAND_ALREADY_EXISTS',
                    )
                    note = quota_trace_note(child_cmd, label)
                    _require(note not in ustate['seen_notes'] and note not in global_notes,
                             'Trace note already exists')
                    ustate['seen_notes'].add(note)
                    global_notes.add(note)

                    norm_qty = normalize_quantity(quantity)
                    item_record = dict(
                        command_id=child_cmd,
                        vendor_id=item['vendor_id'],
                        candidate=live,
                        quantity=norm_qty,
                        displayed=displayed_quantity(live['unit'], norm_qty),
                        item_label=label,
                        note=note,
                        path=f'{parent}/{slot}',
                        section=list(section),
                        unit_path=list(ustate['unit_path']),
                    )
                    item_record['item_sha256'] = digest(item_record)
                    wave_rows.append(item_record)
                    payload_rows.append(dict(
                        vendor_id=item['vendor_id'],
                        expect_unit=live['unit'],
                        quantity=norm_qty,
                        item_label=label,
                        section=list(section),
                    ))

                wave_body = dict(
                    wave_index=wave_idx,
                    command_id=wave_cmd,
                    unit_path=list(ustate['unit_path']),
                    child_ids=[r['command_id'] for r in wave_rows],
                    item_count=len(wave_rows),
                    items=wave_rows,
                    section_items_payload=payload_rows,
                )
                wave_body['wave_sha256'] = digest(wave_body)
                waves.append(wave_body)
                ustate['wave_indices'].append(wave_idx)

        units_summary = []
        for uk in unit_order:
            ustate = unit_states[uk]
            if not ustate['items']:
                continue
            units_summary.append(dict(
                unit_path=ustate['unit_path'],
                initial_view=ustate['initial_view'],
                wave_indices=ustate['wave_indices'],
                item_count=len(ustate['items']),
            ))
        _require(len(units_summary) >= 1 and len(waves) >= 1, 'No waves planned')

        manifest = dict(
            schema=CAMPAIGN_SCHEMA,
            campaign_id=campaign_id,
            project_id=project_id,
            expected_sha256=expected_disk,
            candidate_evidence=candidate_evidence,
            wave_size=wave_size,
            total_units=len(units_summary),
            total_waves=len(waves),
            total_items=len(items),
            session=asdict(ctx),
            units=units_summary,
            waves=waves,
        )
        manifest['campaign_sha256'] = digest(manifest)

    output_path = _write_json_no_overwrite(output, manifest) if output is not None else None
    return dict(
        manifest=manifest,
        campaign_sha256=manifest['campaign_sha256'],
        output_path=output_path,
        business_dispatches=0,
        save_dispatches=0,
    )


def _expected_child_identity(segment_cmd, slot_idx, expected_item, *, is_continuation):
    if not is_continuation:
        return expected_item['command_id'], expected_item['note']
    child_cmd = f'{segment_cmd}.i{slot_idx:02}'
    return child_cmd, quota_trace_note(child_cmd, expected_item['item_label'])


def _verify_segment_items_and_evidence(
    store,
    project_id,
    manifest,
    expected_items,
    segment_cmd,
    report,
    *,
    is_continuation=False,
):
    plan = report['plan']
    _require(plan['scope']['disk'] == manifest['expected_sha256'],
             f'Wave {segment_cmd} disk SHA256 differs from campaign manifest')
    _require(plan['candidate_evidence'] == manifest['candidate_evidence'],
             f'Wave {segment_cmd} candidate evidence differs from campaign manifest')
    _require(len(plan['items']) == len(expected_items),
             f'Wave {segment_cmd} item count mismatch',
             code='WAVE_CONTINUATION_MISMATCH' if is_continuation else 'SECTION_WAVE_INVALID')
    expected_child_ids = []
    for slot_idx, (expected_item, plan_item) in enumerate(zip(expected_items, plan['items'], strict=True), 1):
        exp_cmd, exp_note = _expected_child_identity(
            segment_cmd, slot_idx, expected_item, is_continuation=is_continuation
        )
        expected_child_ids.append(exp_cmd)
        _require(
            plan_item['command_id'] == exp_cmd
            and plan_item['vendor_id'] == expected_item['vendor_id']
            and plan_item['section'] == expected_item['section']
            and plan_item['path'] == expected_item['path']
            and plan_item['note'] == exp_note
            and plan_item['quantity'] == expected_item['quantity']
            and plan_item['displayed'] == expected_item['displayed']
            and ('item_label' not in plan_item or plan_item['item_label'] == expected_item['item_label'])
            and all(
                plan_item['candidate'].get(k) == expected_item['candidate'].get(k)
                for k in ('code', 'name', 'unit', 'specialty')
            ),
            f'Item identity mismatch at {exp_cmd}',
            code='ITEM_IDENTITY_MISMATCH',
        )
    _require(len(report['verified']) <= len(expected_items),
             f'Wave {segment_cmd} verified count exceeds planned items')
    for exp_cmd, verified_step in zip(expected_child_ids, report['verified']):
        _require(verified_step['command_id'] == exp_cmd,
                 f'Verified child order mismatch at {exp_cmd}',
                 code='ITEM_IDENTITY_MISMATCH')
        ev = store.read_evidence(verified_step['evidence_id'], project_id)
        _require(
            ev['kind'] in ALLOWED_CHILD_EVIDENCE_KINDS
            and ev['session_id'] == manifest['session']['session_id'],
            f'Unexpected child readback evidence kind at {exp_cmd}',
            code='EVIDENCE_KIND_MISMATCH',
        )


def _check_no_orphan_children(store, has_cmd_table, child_ids, parent_cmd):
    if not has_cmd_table:
        return
    for cid in child_ids:
        crow = store.db.execute(
            'SELECT command_id FROM native_cli_commands WHERE command_id=?', (cid,)
        ).fetchone()
        _require(crow is None,
                 f'Orphan child command {cid} without parent wave {parent_cmd}',
                 code='WAVE_OUT_OF_ORDER')


def _walk_wave_chain(store, project_id, manifest, wave, before_cursor, by_parent, has_cmd_table):
    """Walk a wave and any durable Case C continuation chain, verifying continuity,
    item/evidence identity, and split-brain duplicate-execution guards at every hop.
    """
    wave_cmd = wave['command_id']
    seg_cmd = wave_cmd
    offset = 0
    cursor = before_cursor
    is_continuation = False
    current_cont = None
    segments = []
    continuation_phases = {}
    seen_cmds = set()

    for _ in range(MAX_CONTINUATION_HOPS + 1):
        _require(seg_cmd not in seen_cmds,
                 f'Cyclic continuation chain detected at {seg_cmd}',
                 code='WAVE_CONTINUATION_INVALID')
        seen_cmds.add(seg_cmd)

        row = (
            store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (seg_cmd,)).fetchone()
            if has_cmd_table else None
        )
        if row is not None:
            _require(row['project_id'] == project_id,
                     f'Foreign project on wave {seg_cmd}',
                     code='FOREIGN_PROJECT')
        phase = row['phase'] if row else 'not_started'
        if is_continuation:
            continuation_phases[seg_cmd] = phase
        cont_row = by_parent.get(seg_cmd)

        if phase == 'not_started':
            expected_count = wave['item_count'] - offset
            expected_cids = (
                [f'{seg_cmd}.i{i:02}' for i in range(1, expected_count + 1)]
                if is_continuation else wave['child_ids']
            )
            _check_no_orphan_children(store, has_cmd_table, expected_cids, seg_cmd)
            if cont_row is not None:
                raise Rejected(
                    'WAVE_CONTINUATION_INVALID',
                    f'Continuation {cont_row["continuation_command_id"]} exists for unstarted command {seg_cmd}',
                )
            if not is_continuation:
                return dict(
                    kind='not_started',
                    phase='not_started',
                    cursor=cursor,
                    settled_count=0,
                    segments=segments,
                    continuation_phases=continuation_phases,
                )
            return dict(
                kind='continuation_issued_not_started',
                phase='batch_progress',
                tip_cmd=seg_cmd,
                tip_continuation=current_cont,
                cursor=cursor,
                settled_count=offset,
                segments=segments,
                continuation_phases=continuation_phases,
                total_budget_delta=str(sum((Decimal(s['budget_delta']) for s in segments), Decimal('0'))),
            )

        if phase == 'readback_verified':
            if cont_row is not None:
                raise Rejected(
                    'WAVE_CONTINUATION_INVALID',
                    f'Unexpected continuation {cont_row["continuation_command_id"]} after completed command {seg_cmd}',
                )
            report = section_status(store, dict(row, result=loads(row['result'])))
            expected_items = wave['items'][offset:]
            expected_cids = (
                [f'{seg_cmd}.i{i:02}' for i in range(1, len(expected_items) + 1)]
                if is_continuation else wave['child_ids']
            )
            _require(
                report['complete']
                and report['plan']['scope']['view']['budget_sha256'] == cursor
                and [it['command_id'] for it in report['plan']['items']] == expected_cids,
                f'Wave {seg_cmd} continuity or item identity mismatch',
                code='WAVE_CONTINUATION_MISMATCH' if is_continuation else 'WAVE_CONTINUITY_MISMATCH',
            )
            _verify_segment_items_and_evidence(
                store, project_id, manifest, expected_items, seg_cmd, report, is_continuation=is_continuation
            )
            seg_verified = len(report['verified'])
            segments.append(dict(
                command_id=seg_cmd,
                is_continuation=is_continuation,
                phase=phase,
                settled_items=seg_verified,
                before_budget_sha256=cursor,
                after_budget_sha256=report['budget_sha256'],
                budget_delta=report['budget_delta'],
                settled_command_ids=[s['command_id'] for s in report['verified']],
            ))
            cursor = report['budget_sha256']
            offset += seg_verified
            _require(offset == wave['item_count'],
                     f'Wave {wave_cmd} chain settled {offset} items instead of {wave["item_count"]}',
                     code='WAVE_CONTINUATION_MISMATCH')
            return dict(
                kind='complete',
                phase='readback_verified',
                tip_cmd=seg_cmd,
                cursor=cursor,
                settled_count=offset,
                segments=segments,
                continuation_phases=continuation_phases,
                total_budget_delta=str(sum((Decimal(s['budget_delta']) for s in segments), Decimal('0'))),
                last_report=report,
            )

        if phase == 'batch_progress':
            parent_result = loads(row['result'])
            report = section_status(store, dict(row, result=parent_result))
            expected_items = wave['items'][offset:]
            _require(
                report['plan']['scope']['view']['budget_sha256'] == cursor
                and report['plan']['scope']['disk'] == manifest['expected_sha256']
                and report['plan']['candidate_evidence'] == manifest['candidate_evidence'],
                f'Incomplete wave {seg_cmd} baseline mismatch',
                code='WAVE_CONTINUATION_MISMATCH' if is_continuation else 'WAVE_CONTINUITY_MISMATCH',
            )
            _verify_segment_items_and_evidence(
                store, project_id, manifest, expected_items, seg_cmd, report, is_continuation=is_continuation
            )
            seg_verified = len(report['verified'])
            active_child = parent_result['active_command_id']
            active_child_phase = report['child_phases'].get(active_child, 'not_started')
            segments.append(dict(
                command_id=seg_cmd,
                is_continuation=is_continuation,
                phase=phase,
                settled_items=seg_verified,
                before_budget_sha256=cursor,
                after_budget_sha256=report['budget_sha256'],
                budget_delta=report['budget_delta'],
                settled_command_ids=[s['command_id'] for s in report['verified']],
                active_command_id=active_child,
                active_child_phase=active_child_phase,
            ))
            cursor = report['budget_sha256']
            new_offset = offset + seg_verified

            if cont_row is None:
                return dict(
                    kind='incomplete_tip',
                    phase='batch_progress',
                    tip_cmd=seg_cmd,
                    tip_is_continuation=is_continuation,
                    tip_row=row,
                    tip_result=parent_result,
                    tip_report=report,
                    tip_offset=offset,
                    settled_count=new_offset,
                    active_command_id=active_child,
                    active_child_phase=active_child_phase,
                    cursor=cursor,
                    segments=segments,
                    continuation_phases=continuation_phases,
                    total_budget_delta=str(sum((Decimal(s['budget_delta']) for s in segments), Decimal('0'))),
                )

            # A continuation was already issued from seg_cmd: ensure seg_cmd did not advance
            # or arm an unknown child afterwards (split-brain / duplicate execution guard).
            _require(
                active_child_phase in ('not_started', 'no_dispatch_verified'),
                f'Parent command {seg_cmd} advanced to {active_child_phase} after continuation '
                f'{cont_row["continuation_command_id"]} was issued',
                code='DUPLICATE_EXECUTION_DETECTED',
            )
            rem_items = wave['items'][new_offset:]
            expected_items_digest = digest([it['item_sha256'] for it in rem_items])
            expected_exec_digest = execution_items_digest(rem_items)
            unit_meta = next(u for u in manifest['units'] if tuple(u['unit_path']) == tuple(wave['unit_path']))
            _require(
                cont_row['wave_command_id'] == wave_cmd
                and cont_row['settled_offset'] == new_offset
                and cont_row['remaining_count'] == len(rem_items)
                and cont_row['expected_budget_sha256'] == cursor
                and cont_row['items_digest'] == expected_items_digest
                and (cont_row.get('expected_disk_sha256') is None
                     or cont_row['expected_disk_sha256'] == manifest['expected_sha256'])
                and (cont_row.get('expected_candidate_evidence') is None
                     or cont_row['expected_candidate_evidence'] == manifest['candidate_evidence'])
                and (cont_row.get('expected_session_id') is None
                     or cont_row['expected_session_id'] == manifest['session']['session_id'])
                and (cont_row.get('expected_model') is None
                     or cont_row['expected_model'] == unit_meta['initial_view']['model'])
                and (cont_row.get('expected_widget') is None
                     or cont_row['expected_widget'] == unit_meta['initial_view']['widget'])
                and (cont_row.get('unit_path_json') is None
                     or loads(cont_row['unit_path_json']) == wave['unit_path'])
                and (cont_row.get('execution_digest') is None
                     or cont_row['execution_digest'] == expected_exec_digest),
                f'Continuation {cont_row["continuation_command_id"]} metadata differs from settled wave state',
                code='WAVE_CONTINUATION_MISMATCH',
            )
            seg_cmd = cont_row['continuation_command_id']
            offset = new_offset
            is_continuation = True
            current_cont = cont_row
            continue

        raise Rejected('SECTION_WAVE_INVALID', f'Unexpected wave phase {phase} at {seg_cmd}')

    raise Rejected('WAVE_CONTINUATION_INVALID', f'Continuation chain exceeded {MAX_CONTINUATION_HOPS} hops for {wave_cmd}')


def audit_wave_campaign(
    state,
    manifest,
    unit_snapshots,
    *,
    emit_next_wave=None,
    diagnose_recovery=False,
):
    """Audit a multi-wave cross-unit campaign offline and optionally emit the
    exact next wave --section-items JSON payload.
    """
    manifest_unit_keys = _verify_manifest_integrity(manifest)
    project_id = manifest['project_id']
    campaign_cmd_ids = set()
    for w in manifest['waves']:
        campaign_cmd_ids.add(w['command_id'])
        campaign_cmd_ids.update(w['child_ids'])

    with closing(Ledger(state, read_only=True)) as store:
        _, _, ctx = _load_project_ctx(store, project_id)
        _require(manifest['session'] == asdict(ctx),
                 'Campaign manifest session differs from bound project session',
                 code='SESSION_MISMATCH')

        live_views = {}
        for raw_upath, capture in unit_snapshots:
            upath = _validate_unit_path(raw_upath)
            uk = tuple(upath)
            _require(uk not in live_views, f'Duplicate snapshot for unit {upath}')
            _, _, vkey = _verify_snapshot_for_session(capture, ctx)
            live_views[uk] = vkey
        _require(set(live_views) == manifest_unit_keys,
                 'Provided unit snapshots must match the exact set of units in the campaign manifest')

        unit_cursors = {}
        for unit in manifest['units']:
            uk = tuple(unit['unit_path'])
            _require(
                live_views[uk]['model'] == unit['initial_view']['model']
                and live_views[uk]['widget'] == unit['initial_view']['widget'],
                f'Current budget view differs from manifest for unit {unit["unit_path"]}',
                code='VIEW_MISMATCH',
            )
            unit_cursors[uk] = unit['initial_view']['budget_sha256']

        by_parent, by_wave = _load_campaign_continuations(store, project_id, manifest)
        for conts in by_wave.values():
            for c in conts:
                cid = c['continuation_command_id']
                campaign_cmd_ids.add(cid)
                for slot_idx in range(1, c['remaining_count'] + 1):
                    campaign_cmd_ids.add(f'{cid}.i{slot_idx:02}')

        armed_unknown = _armed_unknown_commands(store, project_id)
        foreign_armed = [c for c in armed_unknown if c not in campaign_cmd_ids]
        _require(not foreign_armed,
                 f'Foreign armed_unknown commands exist on project: {foreign_armed}',
                 code='PROJECT_NEEDS_RECONCILIATION')

        has_cmd_table = _table_exists(store, 'native_cli_commands')
        completed_waves = 0
        completed_items = 0
        active_wave_incomplete = None
        active_wave_unit = None
        recovery_actions = []
        wave_phases = {}
        continuation_phases = {}
        wave_reports = []

        for idx, wave in enumerate(manifest['waves']):
            cmd_id = wave['command_id']
            uk = tuple(wave['unit_path'])

            if active_wave_incomplete is not None or completed_waves < idx:
                row = (
                    store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (cmd_id,)).fetchone()
                    if has_cmd_table else None
                )
                if row is not None:
                    _require(row['project_id'] == project_id,
                             f'Foreign project on wave {cmd_id}',
                             code='FOREIGN_PROJECT')
                phase = row['phase'] if row else 'not_started'
                wave_phases[cmd_id] = phase
                _require(phase == 'not_started',
                         f'Out-of-order wave execution detected at {cmd_id}',
                         code='WAVE_OUT_OF_ORDER')
                _require(cmd_id not in by_wave,
                         f'Out-of-order continuation detected for wave {cmd_id}',
                         code='WAVE_OUT_OF_ORDER')
                _check_no_orphan_children(store, has_cmd_table, wave['child_ids'], cmd_id)
                continue

            before_cursor = unit_cursors[uk]
            chain = _walk_wave_chain(store, project_id, manifest, wave, before_cursor, by_parent, has_cmd_table)
            wave_phases[cmd_id] = chain['phase']
            continuation_phases.update(chain['continuation_phases'])

            if chain['kind'] == 'complete':
                unit_cursors[uk] = chain['cursor']
                completed_waves += 1
                completed_items += wave['item_count']
                cont_segments = [s for s in chain['segments'] if s['is_continuation']]
                wave_reports.append(dict(
                    wave_index=wave['wave_index'],
                    command_id=cmd_id,
                    unit_path=wave['unit_path'],
                    phase='readback_verified',
                    before_budget_sha256=before_cursor,
                    after_budget_sha256=chain['cursor'],
                    budget_delta=chain['total_budget_delta'],
                    verified_items=chain['settled_count'],
                    completed_via_continuation=bool(cont_segments),
                    continuation_chain=chain['segments'] if cont_segments else [],
                ))
            elif chain['kind'] == 'continuation_issued_not_started':
                tip_cont = chain['tip_continuation']
                unit_cursors[uk] = chain['cursor']
                active_wave_incomplete = cmd_id
                active_wave_unit = wave['unit_path']
                recovery_actions.append(dict(
                    action='execute_issued_continuation',
                    recommended_cli='quota-run',
                    wave_command_id=cmd_id,
                    target_command_id=tip_cont['continuation_command_id'],
                    continuation_command_id=tip_cont['continuation_command_id'],
                    parent_command_id=tip_cont['parent_command_id'],
                    unit_path=wave['unit_path'],
                    settled_items=chain['settled_count'],
                    remaining_items=tip_cont['remaining_count'],
                    total_wave_items=wave['item_count'],
                    settled_budget_sha256=chain['cursor'],
                    emitted_path=tip_cont['emitted_path'],
                ))
                wave_reports.append(dict(
                    wave_index=wave['wave_index'],
                    command_id=cmd_id,
                    unit_path=wave['unit_path'],
                    phase='batch_progress',
                    before_budget_sha256=before_cursor,
                    after_budget_sha256=chain['cursor'],
                    budget_delta=chain['total_budget_delta'],
                    verified_items=chain['settled_count'],
                    issued_continuation_command_id=tip_cont['continuation_command_id'],
                    continuation_chain=chain['segments'],
                ))
            elif chain['kind'] == 'incomplete_tip':
                active_child = chain['active_command_id']
                active_child_phase = chain['active_child_phase']
                if active_child_phase == 'readback_verified':
                    action_kind = 'sync_wave_parent'
                    recommended_cli = 'section-wave-recover'
                elif active_child_phase == 'armed_unknown':
                    action_kind = 'reconcile_active_child'
                    recommended_cli = 'command-reconcile'
                else:
                    action_kind = 'continue_remaining_subbatch'
                    recommended_cli = 'section-wave-recover'
                unit_cursors[uk] = chain['cursor']
                active_wave_incomplete = cmd_id
                active_wave_unit = wave['unit_path']
                recovery_actions.append(dict(
                    action=action_kind,
                    recommended_cli=recommended_cli,
                    wave_command_id=cmd_id,
                    target_command_id=chain['tip_cmd'],
                    active_command_id=active_child,
                    active_child_phase=active_child_phase,
                    unit_path=wave['unit_path'],
                    settled_items=chain['settled_count'],
                    total_wave_items=wave['item_count'],
                    settled_budget_sha256=chain['cursor'],
                ))
                wave_reports.append(dict(
                    wave_index=wave['wave_index'],
                    command_id=cmd_id,
                    unit_path=wave['unit_path'],
                    phase='batch_progress',
                    before_budget_sha256=before_cursor,
                    after_budget_sha256=chain['cursor'],
                    budget_delta=chain['total_budget_delta'],
                    verified_items=chain['settled_count'],
                    active_command_id=active_child,
                    active_child_phase=active_child_phase,
                    continuation_chain=chain['segments'] if len(chain['segments']) > 1 else [],
                ))
            elif chain['kind'] == 'not_started':
                pass

        # Verify live budget cursors for every unit not blocked by an armed_unknown child.
        armed_unit_keys = set()
        if active_wave_incomplete is not None and armed_unknown:
            armed_unit_keys.add(tuple(active_wave_unit))
        for unit in manifest['units']:
            uk = tuple(unit['unit_path'])
            if uk in armed_unit_keys:
                continue
            _require(
                live_views[uk]['budget_sha256'] == unit_cursors[uk],
                f'Live budget differs from continuous verified wave chain in unit {unit["unit_path"]}',
                code='BUDGET_CURSOR_MISMATCH',
            )

    recovery_required = (active_wave_incomplete is not None) or bool(armed_unknown)
    campaign_complete = (completed_waves == manifest['total_waves']) and not recovery_required
    can_continue_next_wave = (not campaign_complete) and (not recovery_required)

    next_wave = None
    if can_continue_next_wave:
        nw = manifest['waves'][completed_waves]
        nw_uk = tuple(nw['unit_path'])
        next_wave = dict(
            wave_index=nw['wave_index'],
            command_id=nw['command_id'],
            unit_path=nw['unit_path'],
            expected_budget_sha256=unit_cursors[nw_uk],
            wave_sha256=nw['wave_sha256'],
            item_count=nw['item_count'],
            child_ids=nw['child_ids'],
            section_items_payload=nw['section_items_payload'],
        )

    emitted_wave_items_path = None
    if emit_next_wave is not None:
        _require(not recovery_required,
                 'Resolve incomplete wave or armed_unknown command before emitting next wave',
                 code='WAVE_RECOVERY_REQUIRED')
        _require(not campaign_complete and next_wave is not None,
                 'All waves in this campaign are already verified',
                 code='CAMPAIGN_ALREADY_COMPLETE')
        emitted_wave_items_path = _write_json_no_overwrite(
            emit_next_wave, next_wave['section_items_payload']
        )

    if armed_unknown and not diagnose_recovery and active_wave_incomplete is None:
        raise Rejected('WAVE_RECOVERY_REQUIRED',
                       f'Reconcile armed_unknown commands before continuing: {armed_unknown}')

    return dict(
        schema=CAMPAIGN_SCHEMA,
        campaign_id=manifest['campaign_id'],
        campaign_sha256=manifest['campaign_sha256'],
        project_id=project_id,
        total_units=manifest['total_units'],
        total_waves=manifest['total_waves'],
        total_items=manifest['total_items'],
        completed_waves=completed_waves,
        completed_items=completed_items,
        remaining_items=manifest['total_items'] - completed_items,
        campaign_complete=campaign_complete,
        recovery_required=recovery_required,
        can_continue_next_wave=can_continue_next_wave,
        active_wave_incomplete=active_wave_incomplete,
        active_wave_unit=active_wave_unit,
        armed_unknown_commands=armed_unknown,
        recovery_actions=recovery_actions,
        unit_cursors=[
            dict(unit_path=u['unit_path'], budget_sha256=unit_cursors[tuple(u['unit_path'])])
            for u in manifest['units']
        ],
        wave_phases=wave_phases,
        continuation_phases=continuation_phases,
        wave_reports=wave_reports,
        next_wave=next_wave,
        emitted_wave_items_path=emitted_wave_items_path,
        business_dispatches=0,
        save_dispatches=0,
    )


def recover_wave_campaign(
    state,
    manifest,
    command_id,
    *,
    unit_snapshots=None,
    emit_remaining=None,
    reemit_remaining=None,
    recovery_suffix='r01',
):
    """Safely recover or diagnose an interrupted wave without replaying settled items.

    Case A (child readback_verified, parent batch_progress): CAS-syncs parent wave receipt.
    Case B (child armed_unknown): refuses to skip/replay and directs exact command-reconcile.
    Case C (settled partial prefix, next child not_started/no_dispatch_verified): verifies live
           budget cursor, durably binds a single non-overlapping continuation sub-batch (1..5 items)
           to prevent duplicate export/execution, and closes the campaign audit loop.
    Read-only re-emit (--reemit-remaining): recovers a lost/deleted exported JSON for an already
           issued unstarted continuation with zero Ledger writes.
    """
    _verify_manifest_integrity(manifest)
    _require(isinstance(recovery_suffix, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,12}', recovery_suffix),
             'Invalid recovery_suffix')
    _require(not (emit_remaining is not None and reemit_remaining is not None),
             'Do not combine --emit-remaining with --reemit-remaining')
    project_id = manifest['project_id']
    readonly_reemit = reemit_remaining is not None

    with closing(Ledger(state, read_only=readonly_reemit)) as store:
        _, _, ctx = _load_project_ctx(store, project_id)
        _require(manifest['session'] == asdict(ctx),
                 'Campaign manifest session differs from bound project session',
                 code='SESSION_MISMATCH')

        by_parent, by_wave = _load_campaign_continuations(store, project_id, manifest)
        target_wave = None
        for wave in manifest['waves']:
            if command_id == wave['command_id'] or command_id in wave['child_ids']:
                target_wave = wave
                break
            for cont in by_wave.get(wave['command_id'], ()):
                cid = cont['continuation_command_id']
                cont_children = [f'{cid}.i{i:02}' for i in range(1, cont['remaining_count'] + 1)]
                if command_id == cid or command_id in cont_children:
                    target_wave = wave
                    break
            if target_wave is not None:
                break
        _require(target_wave is not None,
                 f'Command {command_id} does not belong to campaign {manifest["campaign_id"]}',
                 code='COMMAND_NOT_IN_CAMPAIGN')

        wave_cmd = target_wave['command_id']
        has_cmd_table = _table_exists(store, 'native_cli_commands')
        _require(has_cmd_table,
                 f'Wave command {wave_cmd} has not been started',
                 code='COMMAND_NOT_FOUND')
        wave_row = store.db.execute(
            'SELECT * FROM native_cli_commands WHERE command_id=?', (wave_cmd,)
        ).fetchone()
        _require(wave_row is not None and wave_row['project_id'] == project_id,
                 f'Wave command {wave_cmd} not found for project {project_id}',
                 code='COMMAND_NOT_FOUND')

        base_report = section_status(store, dict(wave_row, result=loads(wave_row['result']) if wave_row['result'] else None))
        before_cursor = base_report['plan']['scope']['view']['budget_sha256']
        chain = _walk_wave_chain(store, project_id, manifest, target_wave, before_cursor, by_parent, has_cmd_table)

        if readonly_reemit:
            _require(
                chain['kind'] == 'continuation_issued_not_started',
                f'Cannot re-emit remaining items for {wave_cmd} in state {chain["kind"]}',
                code='CONTINUATION_REEMIT_UNAVAILABLE',
            )
            tip_cont = chain['tip_continuation']
            _require(
                recovery_suffix == tip_cont['recovery_suffix'],
                f'Requested --recovery-suffix {recovery_suffix} does not match issued continuation '
                f'suffix {tip_cont["recovery_suffix"]}',
                code='CONTINUATION_REEMIT_MISMATCH',
            )
            _require(
                not _armed_unknown_commands(store, project_id),
                'Reconcile armed_unknown commands before re-emitting remaining sub-batch',
                code='WAVE_RECOVERY_REQUIRED',
            )
            _require(
                unit_snapshots is not None and len(unit_snapshots) >= 1,
                'Provide --snapshot or --unit-snapshots to verify the settled live budget cursor',
                code='SNAPSHOT_REQUIRED',
            )
            target_uk = tuple(target_wave['unit_path'])
            snap_map = {tuple(_validate_unit_path(up)): cap for up, cap in unit_snapshots}
            _require(
                target_uk in snap_map,
                f'Missing live snapshot for unit {target_wave["unit_path"]}',
                code='SNAPSHOT_REQUIRED',
            )
            _, _, live_view = _verify_snapshot_for_session(snap_map[target_uk], ctx)
            unit_meta = next(u for u in manifest['units'] if tuple(u['unit_path']) == target_uk)
            _require(
                live_view['model'] == unit_meta['initial_view']['model']
                and live_view['widget'] == unit_meta['initial_view']['widget']
                and (tip_cont.get('expected_model') is None or live_view['model'] == tip_cont['expected_model'])
                and (tip_cont.get('expected_widget') is None or live_view['widget'] == tip_cont['expected_widget'])
                and live_view['budget_sha256'] == tip_cont['expected_budget_sha256'],
                'Live budget differs from issued continuation cursor',
                code='BUDGET_CURSOR_MISMATCH',
            )
            rem_items = target_wave['items'][tip_cont['settled_offset']:]
            expected_exec_digest = execution_items_digest(rem_items)
            _require(
                len(rem_items) == tip_cont['remaining_count']
                and digest([it['item_sha256'] for it in rem_items]) == tip_cont['items_digest']
                and (tip_cont.get('execution_digest') is None
                     or tip_cont['execution_digest'] == expected_exec_digest),
                f'Continuation {tip_cont["continuation_command_id"]} remaining items digest mismatch',
                code='WAVE_CONTINUATION_MISMATCH',
            )
            remaining_payload = [
                dict(
                    vendor_id=it['vendor_id'],
                    expect_unit=it['candidate']['unit'],
                    quantity=it['quantity'],
                    item_label=it['item_label'],
                    section=list(it['section']),
                )
                for it in rem_items
            ]
            reemitted_path = _write_json_no_overwrite(reemit_remaining, remaining_payload)
            return dict(
                status='continuation_reemitted_readonly',
                ledger_modified=False,
                wave_command_id=wave_cmd,
                parent_command_id=tip_cont['parent_command_id'],
                continuation_command_id=tip_cont['continuation_command_id'],
                recovery_suffix=tip_cont['recovery_suffix'],
                unit_path=target_wave['unit_path'],
                settled_count=tip_cont['settled_offset'],
                remaining_count=tip_cont['remaining_count'],
                expected_budget_sha256=tip_cont['expected_budget_sha256'],
                items_digest=tip_cont['items_digest'],
                execution_digest=expected_exec_digest,
                original_emitted_path=tip_cont['emitted_path'],
                reemitted_remaining_path=reemitted_path,
                remaining_section_items=remaining_payload,
                new_business_dispatches=0,
                save_dispatches=0,
            )

        if chain['kind'] == 'complete':
            return dict(
                status='wave_already_verified',
                idempotent_reentry=True,
                wave_command_id=wave_cmd,
                resolved_by_command_id=chain['tip_cmd'],
                unit_path=target_wave['unit_path'],
                verified_count=chain['settled_count'],
                total_items=target_wave['item_count'],
                budget_sha256=chain['cursor'],
                continuation_chain=chain['segments'] if len(chain['segments']) > 1 else [],
                new_business_dispatches=0,
                save_dispatches=0,
            )

        if chain['kind'] == 'continuation_issued_not_started':
            tip_cont = chain['tip_continuation']
            if emit_remaining is not None and Path(emit_remaining).exists():
                raise Rejected('OUTPUT_EXISTS', f'Refusing to overwrite existing file: {Path(emit_remaining)}')
            if emit_remaining is not None or recovery_suffix != tip_cont['recovery_suffix']:
                raise Rejected(
                    'CONTINUATION_ALREADY_ISSUED',
                    f'Continuation {tip_cont["continuation_command_id"]} was already issued for {wave_cmd} '
                    f'at settled offset {tip_cont["settled_offset"]}; execute it instead of exporting again',
                )
            rem_items = target_wave['items'][tip_cont['settled_offset']:]
            return dict(
                status='continuation_already_issued',
                idempotent_reentry=True,
                wave_command_id=wave_cmd,
                parent_command_id=tip_cont['parent_command_id'],
                continuation_command_id=tip_cont['continuation_command_id'],
                unit_path=target_wave['unit_path'],
                settled_count=tip_cont['settled_offset'],
                remaining_count=tip_cont['remaining_count'],
                expected_budget_sha256=tip_cont['expected_budget_sha256'],
                emitted_remaining_path=tip_cont['emitted_path'],
                remaining_section_items=[
                    dict(
                        vendor_id=it['vendor_id'],
                        expect_unit=it['candidate']['unit'],
                        quantity=it['quantity'],
                        item_label=it['item_label'],
                        section=list(it['section']),
                    )
                    for it in rem_items
                ],
                new_business_dispatches=0,
                save_dispatches=0,
            )

        _require(chain['kind'] == 'incomplete_tip',
                 f'Wave command {wave_cmd} is not recoverable from state {chain["kind"]}')

        tip_cmd = chain['tip_cmd']
        tip_result = chain['tip_result']
        tip_report = chain['tip_report']
        tip_offset = chain['tip_offset']
        active_child = chain['active_command_id']
        active_child_phase = chain['active_child_phase']

        # Case A: active child already committed readback_verified, parent lagging in batch_progress
        if active_child_phase == 'readback_verified':
            parent_update = reconcile_section_child(
                store,
                dict(
                    command_id=active_child,
                    project_id=project_id,
                    section_guard=dict(parent=tip_cmd, plan_sha256=tip_result['plan_sha256']),
                ),
                'readback_verified',
            )
            _require(parent_update is not None,
                     f'Unable to synchronize parent wave {tip_cmd} from child {active_child}',
                     code='WAVE_SYNC_FAILED')
            refreshed = store.db.execute(
                'SELECT * FROM native_cli_commands WHERE command_id=?', (tip_cmd,)
            ).fetchone()
            refreshed_report = section_status(store, dict(refreshed, result=loads(refreshed['result'])))
            return dict(
                status='wave_parent_synced',
                wave_command_id=wave_cmd,
                synced_command_id=tip_cmd,
                child_command_id=active_child,
                unit_path=target_wave['unit_path'],
                parent_phase=parent_update['parent_phase'],
                verified_count=parent_update['verified_count'],
                total_items=parent_update['total_items'],
                wave_verified_count=tip_offset + parent_update['verified_count'],
                wave_total_items=target_wave['item_count'],
                budget_sha256=refreshed_report['budget_sha256'],
                new_business_dispatches=0,
                save_dispatches=0,
            )

        # Case B: active child is armed_unknown -> refuse to fabricate or skip
        if active_child_phase == 'armed_unknown':
            active_slot = len(tip_report['verified'])
            expected_item = target_wave['items'][tip_offset + active_slot]
            _, expected_note = _expected_child_identity(
                tip_cmd, active_slot + 1, expected_item, is_continuation=chain['tip_is_continuation']
            )
            return dict(
                status='child_reconcile_required',
                wave_command_id=wave_cmd,
                target_command_id=tip_cmd,
                active_command_id=active_child,
                unit_path=target_wave['unit_path'],
                expected_path=expected_item['path'],
                expected_note=expected_note,
                settled_count=chain['settled_count'],
                total_items=target_wave['item_count'],
                next_command='command-reconcile',
                new_business_dispatches=0,
                save_dispatches=0,
            )

        # Case C: settled partial prefix, active child not_started or no_dispatch_verified
        _require(active_child_phase in ('not_started', 'no_dispatch_verified'),
                 f'Unexpected active child phase {active_child_phase} at {active_child}')
        _require(not _armed_unknown_commands(store, project_id),
                 'Reconcile armed_unknown commands before planning remaining sub-batch',
                 code='WAVE_RECOVERY_REQUIRED')
        _require(unit_snapshots is not None and len(unit_snapshots) >= 1,
                 'Provide --snapshot or --unit-snapshots to verify the settled live budget cursor',
                 code='SNAPSHOT_REQUIRED')
        target_uk = tuple(target_wave['unit_path'])
        snap_map = {tuple(_validate_unit_path(up)): cap for up, cap in unit_snapshots}
        _require(target_uk in snap_map,
                 f'Missing live snapshot for unit {target_wave["unit_path"]}',
                 code='SNAPSHOT_REQUIRED')
        _, _, live_view = _verify_snapshot_for_session(snap_map[target_uk], ctx)
        unit_meta = next(u for u in manifest['units'] if tuple(u['unit_path']) == target_uk)
        _require(
            live_view['model'] == unit_meta['initial_view']['model']
            and live_view['widget'] == unit_meta['initial_view']['widget']
            and live_view['budget_sha256'] == chain['cursor'],
            'Live budget differs from settled partial wave cursor',
            code='BUDGET_CURSOR_MISMATCH',
        )

        settled_count = chain['settled_count']
        remaining_items = target_wave['items'][settled_count:]
        _require(1 <= len(remaining_items) <= 5, 'Remaining sub-batch must contain 1-5 items')

        continuation_cmd = f'{wave_cmd}.{recovery_suffix}'
        _require(re.fullmatch(r'[A-Za-z0-9_.:-]{1,92}', continuation_cmd),
                 'Continuation command_id exceeds allowed format or length')
        _require(not _command_exists(store, project_id, continuation_cmd),
                 f'Continuation command {continuation_cmd} already exists; pick a fresh --recovery-suffix',
                 code='COMMAND_ALREADY_EXISTS')
        for slot_idx in range(1, len(remaining_items) + 1):
            c_id = f'{continuation_cmd}.i{slot_idx:02}'
            _require(not _command_exists(store, project_id, c_id),
                     f'Continuation child {c_id} already exists',
                     code='COMMAND_ALREADY_EXISTS')

        if emit_remaining is not None and Path(emit_remaining).exists():
            raise Rejected('OUTPUT_EXISTS', f'Refusing to overwrite existing file: {Path(emit_remaining)}')

        remaining_payload = [
            dict(
                vendor_id=it['vendor_id'],
                expect_unit=it['candidate']['unit'],
                quantity=it['quantity'],
                item_label=it['item_label'],
                section=list(it['section']),
            )
            for it in remaining_items
        ]
        items_digest = digest([it['item_sha256'] for it in remaining_items])
        exec_digest = execution_items_digest(remaining_items)
        settled_cmd_ids = [cid for seg in chain['segments'] for cid in seg['settled_command_ids']]

        _initialize_continuations(store)
        emitted_path = _write_json_no_overwrite(emit_remaining, remaining_payload) if emit_remaining is not None else None
        try:
            with store._transaction():
                store.db.execute(
                    f'''INSERT INTO {CONTINUATION_TABLE}(
                        continuation_command_id, project_id, campaign_id, campaign_sha256,
                        wave_command_id, parent_command_id, recovery_suffix,
                        settled_offset, remaining_count, expected_budget_sha256,
                        items_digest, emitted_path, created_ms,
                        expected_disk_sha256, expected_candidate_evidence,
                        expected_session_id, expected_model, expected_widget,
                        unit_path_json, execution_digest
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        continuation_cmd,
                        project_id,
                        manifest['campaign_id'],
                        manifest['campaign_sha256'],
                        wave_cmd,
                        tip_cmd,
                        recovery_suffix,
                        settled_count,
                        len(remaining_items),
                        chain['cursor'],
                        items_digest,
                        emitted_path,
                        int(time.time() * 1000),
                        manifest['expected_sha256'],
                        manifest['candidate_evidence'],
                        manifest['session']['session_id'],
                        unit_meta['initial_view']['model'],
                        unit_meta['initial_view']['widget'],
                        encoded(target_wave['unit_path']),
                        exec_digest,
                    ),
                )
        except BaseException:
            if emitted_path is not None:
                Path(emitted_path).unlink(missing_ok=True)
            raise

        return dict(
            status='remaining_subbatch_ready',
            wave_command_id=wave_cmd,
            parent_command_id=tip_cmd,
            continuation_command_id=continuation_cmd,
            continuation_registered=True,
            campaign_sha256=manifest['campaign_sha256'],
            wave_sha256=target_wave['wave_sha256'],
            items_digest=items_digest,
            execution_digest=exec_digest,
            remaining_item_digests=[it['item_sha256'] for it in remaining_items],
            unit_path=target_wave['unit_path'],
            settled_count=settled_count,
            settled_command_ids=settled_cmd_ids,
            remaining_count=len(remaining_items),
            expected_budget_sha256=chain['cursor'],
            remaining_section_items=remaining_payload,
            emitted_remaining_path=emitted_path,
            new_business_dispatches=0,
            save_dispatches=0,
        )


def plan_wave_campaign_cli(args):
    items = _read_json_file(args.items, label='items')
    unit_snapshots = load_unit_snapshots(
        snapshot_path=args.snapshot,
        unit_snapshots_path=args.unit_snapshots,
        unit_path=args.unit_path,
    )
    return plan_wave_campaign(
        args.state,
        args.project_id,
        args.campaign_id,
        args.expected_sha256,
        args.candidate_evidence,
        items,
        unit_snapshots,
        wave_size=args.wave_size,
        output=args.output,
    )


def audit_wave_campaign_cli(args):
    manifest = _read_json_file(args.manifest, label='manifest')
    unit_snapshots = load_unit_snapshots(
        snapshot_path=args.snapshot,
        unit_snapshots_path=args.unit_snapshots,
        unit_path=args.unit_path,
    )
    return audit_wave_campaign(
        args.state,
        manifest,
        unit_snapshots,
        emit_next_wave=args.emit_next_wave,
        diagnose_recovery=args.diagnose_recovery,
    )


def recover_wave_campaign_cli(args):
    manifest = _read_json_file(args.manifest, label='manifest')
    unit_snapshots = None
    if args.snapshot is not None or args.unit_snapshots is not None:
        unit_snapshots = load_unit_snapshots(
            snapshot_path=args.snapshot,
            unit_snapshots_path=args.unit_snapshots,
            unit_path=args.unit_path,
        )
    return recover_wave_campaign(
        args.state,
        manifest,
        args.command_id,
        unit_snapshots=unit_snapshots,
        emit_remaining=args.emit_remaining,
        reemit_remaining=getattr(args, 'reemit_remaining', None),
        recovery_suffix=args.recovery_suffix,
    )
