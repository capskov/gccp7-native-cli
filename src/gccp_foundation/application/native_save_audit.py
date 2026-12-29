"""Read-only adjudication for ordinary and quantity-batch project-save with a late receipt.

No UI, no Ledger initialisation / DDL, no rewriting history. The original
armed_unknown continues to block dispatch even if corroboration succeeds.
"""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from .native_cli import Rejected, digest
from .native_worker_support import file_sha256, project_window_prefix


def require(ok, detail):
    if not ok:
        raise Rejected('SAVE_AUDIT_MISMATCH', detail)


def projection(capture):
    tabs = [t for t in capture['tables'] if '工程量表达式' in t['headers']]
    require(len(tabs) == 1 and tabs[0]['complete'] is True and tabs[0]['rows'], 'Incomplete budget')
    tab = tabs[0]
    rows = [(x['row_path_session_only'], x['values']) for x in tab['rows']]
    require(len({p for p, _ in rows}) == len(rows) and
            all(p and len(v) == len(tab['headers']) and all(isinstance(c, str) for c in v)
                for p, v in rows), 'Invalid budget identities')
    return tab['headers'], rows


def observed(frame, dispatches):
    require(frame['status'] == 'observed' and not frame.get('error') and
            frame['callback_on_app_thread'] is True and not frame.get('active_menu_actions') and
            type(frame['business_dispatches']) is int and frame['business_dispatches'] == dispatches,
            'Unexpected callback or dispatch count')


def verify_pair(command, session, proof, records, late, reopened, saved_hash, prefix, *, state=None):
    """Compare the captured preflight, original IPC and independent reopen."""
    cid = command['command_id']
    binding = {}
    if 'after_batch' in proof:
        batch = proof['after_batch']
        require(state is not None and isinstance(batch, str) and batch != cid and
                re.fullmatch(r'[A-Za-z0-9_.:-]{1,92}', batch), 'Original batch ledger required')
        binding['after_batch'] = batch
    require(command['project_id'] == session['project_id'] and command['phase'] == 'armed_unknown'
            and command['request_digest'] == digest(dict(operation='project-save',
                command_id=cid, project_id=session['project_id'], **binding)), 'Expected original unresolved save signature')
    require(set(proof) == {'capture', 'intent_id', 'sha256'} | set(binding) and proof['intent_id']
            and re.fullmatch('[a-f0-9]{64}', proof['sha256']) and proof['sha256'] != saved_hash,
            'Original save proof or disk change missing')
    require(len(records) == 2 and records[0]['receipt'] == proof['capture'] and
            'receipt' not in records[1] and records[1]['error'].startswith('PermissionError:'),
            'Expected original save.check and one failed receipt read')
    check, save = [x['request'] for x in records]
    require(save['outer_intent_id'] == proof['intent_id'] and check['nonce'] != save['nonce']
            and check['fingerprints'] == save['fingerprints'] and check['fingerprints']
            and check['window_title'] == save['window_title'] and save['window_title'].startswith(prefix),
            'Intent, window or component mismatch')
    for record, op, frame, n in zip(records, ('save.check', 'save'), (proof['capture'], late), (0, 1)):
        request = record['request']
        observed(frame, n)
        require(record['operation'] == request['operation'] == op and record['replay_allowed'] is False
                and request['command_id'] == cid and record['pid'] == request['pid'] == frame['pid'] == session['pid']
                and request['created_filetime'] == frame['created_filetime'] == session['created_filetime']
                and request['nonce'] == frame['nonce'] and frame['started_ms'] <= request['expires_ms']
                and frame['enabled_save_action_count'] == 1 and frame['save_action_name'] == 'ToolbarSave',
                'Original IPC identity or Save action differs')
    require(proof['capture']['started_ms'] <= command['created_ms'] <= late['started_ms'],
            'Save is outside the intent sequence')
    view = reopened['data']
    final = view['capture']
    observed(final, 0)
    require(reopened['status'] == 'ok' and view['business_dispatches'] == 0
            and view['navigation']['selected_tab'] == '预算书' and view['sha256'] == saved_hash
            and final['pid'] != session['pid'] and int(final['created_filetime']) > int(session['created_filetime'])
            and final['started_ms'] > late['started_ms'] and
            {x['path']: x['sha256'] for x in view['host']['components']} == save['fingerprints'],
            'Require independent reopen of saved bytes with identical components')
    expected = projection(proof['capture'])
    require(expected == projection(final), 'Budget changed on reopen')
    if binding:
        from .native_bootstrap import budget_rows_sha256
        from .native_quantity_batch import audit_quantity_batch
        # Never treat an ordinary or partial save as a completed quantity batch.
        evidence = audit_quantity_batch(state, session['project_id'], batch,
                                        dict(status='ok', data=proof['capture']))
        require(evidence.get('status') == 'quantity_evidence_verified'
                and evidence.get('command_id') == batch
                and evidence.get('disk_sha256') == proof['sha256']
                and evidence.get('final_sha256') == budget_rows_sha256(proof['capture'])
                and evidence.get('remaining_request') is None
                and type(evidence.get('verified_steps')) is int and 1 <= evidence['verified_steps'] <= 20
                and re.fullmatch('[a-f0-9]{64}', evidence.get('projection_sha256') or '')
                and evidence.get('business_dispatches') == evidence.get('save_dispatches') == 0,
                'Original projected quantity batch not independently verified')
        binding.update(verified_steps=evidence['verified_steps'], projection_sha256=evidence['projection_sha256'])
    return dict(**binding, status='late_save_evidence_correlated', command_id=cid, original_phase='armed_unknown',
                original_dispatches=1, new_dispatches=0, ledger_updated=False, retry_allowed=False,
                before_sha256=proof['sha256'], saved_sha256=saved_hash, budget_rows=len(expected[1]),
                budget_digest=digest(expected), scope='Single budget snapshot only; no permission to resume writes')


def audit(state, command_id, reopen):
    root = Path(state).resolve(strict=True)
    db_uri = (root / 'ledger.sqlite3').as_uri() + '?mode=ro'
    with closing(sqlite3.connect(db_uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        row = db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
        require(row is not None and row['phase'] == 'armed_unknown', 'Original unresolved command required')
        result = json.loads(row['result'])
        aid = result['preflight_evidence_id']
        require(result['command_id'] == command_id and result['status'] == 'armed_unknown'
                and re.fullmatch(r'artifact[.][a-f0-9]{32}', aid), 'Unexpected command record')
        info = db.execute('SELECT * FROM evidence WHERE artifact_id=? AND project_id=?',
                          (aid, row['project_id'])).fetchone()
        meta = json.loads(db.execute('SELECT metadata FROM projects WHERE project_id=?',
                                    (row['project_id'],)).fetchone()[0])
        payload = (root / 'evidence' / (aid + '.json')).read_bytes()
        evidence = json.loads(payload)
        require(info and sha256(payload).hexdigest() == info['sha256']
                and info['kind'] == evidence['kind'] == 'native_project_save_preflight'
                and evidence['project_id'] == row['project_id']
                and evidence['session_id'] == info['session_id'] == meta['session']['session_id'],
                'Preflight identity or hash changed')
        runtime = Path(result['runtime']).resolve(strict=True)
        files = [Path(p).resolve(strict=True) for p in result['ipc_records']]
        require(runtime.parent.name == 'project-save' and len(files) == len(set(files)) == 2
                and set(files) == set((runtime/'ipc').glob('*.result.json')), 'Unexpected IPC inventory')
        records = []
        for f in files:
            record = json.loads(f.read_bytes())
            nonce = record['request']['nonce']
            require(re.fullmatch('[a-f0-9]{32}', nonce) and f.name == nonce+'.result.json', 'Nonce mismatch')
            records.append(record)
        late_file = runtime/'build'/(nonce+'.json')
        require(repr(str(late_file)) in records[-1]['error'], 'Different failed receipt path')
        raw = late_file.read_bytes()
        snapshot = Path(reopen).read_bytes()
        path = Path(meta['workcopy_path'])
        require(path.suffix.lower() == '.gpb7', 'Only GPB7 supported')
        saved = file_sha256(path)
        reopened = json.loads(snapshot)
        if 'after_batch' in evidence['data'] or 'after_batch' in result:
            require('after_batch' in evidence['data'] and result.get('after_batch') == evidence['data']['after_batch']
                    and Path(reopened['data']['document']).resolve(strict=True) == path.resolve(strict=True),
                    'Batch or reopened file differs from original intent')
        report = verify_pair(row, meta['session'], evidence['data'], records, json.loads(raw),
                             reopened, saved, project_window_prefix(path), state=root)
        require(file_sha256(path) == saved, 'Workcopy changed during audit')
        return dict(report, receipt_sha256=sha256(raw).hexdigest(), reopen_sha256=sha256(snapshot).hexdigest())
