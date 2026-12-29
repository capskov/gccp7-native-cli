"""Join an existing quota-run, normal Save and independent reopen. Never dispatch."""
import json
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from gccp_foundation.storage import Ledger
from .native_bootstrap import budget_rows_sha256
from .native_cli import digest
from .native_insert_audit import audit_insert, require
from .native_worker_support import file_sha256, table


def verified(frame, count):
    require(frame['status'] == 'observed' and not frame.get('active_menu_actions')
            and not frame.get('error') and frame['callback_on_app_thread'] is True
            and type(frame['business_dispatches']) is int and frame['business_dispatches'] == count,
            'Unverified observation or dispatch count')
    return frame['pid'], int(frame['created_filetime'])


def check_reopen(audit, result, pre, post, save, view, detail):
    first, last, dispatch = pre['capture'], post['capture'], post['dispatch']
    old = verified(first, 0)
    new = verified(view['capture'], 0)
    require(verified(dispatch, 1) == verified(last, 0) == old and verified(detail, 0) == new
            and old[0] != new[0] and old[1] < new[1] and first['started_ms'] <= dispatch['started_ms']
            <= last['started_ms'] < view['capture']['started_ms'] <= detail['started_ms'],
            'Expected original save and a later independent reload')
    require(pre['sha256'] != post['sha256'] == save['sha256'] == view['sha256']
            and post['preflight_evidence_id'] == save['preflight_evidence_id']
            and dispatch['enabled_save_action_count'] == 1 and dispatch['save_action_name'] == 'ToolbarSave'
            and save['status'] == 'native_project_save_verified' and save['save_dispatches'] == 1
            and view['document'] == save['path'] and view['business_dispatches'] == 0
            and view['navigation']['selected_tab'] == '预算书', 'Wrong disk or save identity')
    require(all(budget_rows_sha256(f) == audit['after_sha256'] for f in
                (first, last, view['capture'], detail)), 'Budget differs between insertion, save and reopen')
    budget = table(detail, '工程量表达式')
    current = budget['current']
    require(current['verified'] is True and current['row_path_session_only'] == audit['target_path']
            and current['model_session_id'] == budget['model_id_session_only']
            and current['values'] == result['quota'] and len(budget['rows']) == save['budget_rows'],
            'Inserted quota is not current')
    resources = table(detail, '单位')
    require(resources['headers'] == audit['resources']['headers']
            and resources['rows'] == audit['resources']['rows'], 'Resource detail differs on reopen')
    mains = [v['values'] for v in resources['rows'] if v['values'][1] == '主']
    require(len(mains) == len(audit['main_materials']) >= 2
            and len({v[0] for v in mains if v[0]}) == len(mains), 'Require distinct complete main-material codes')
    for row in mains:
        match = [v for v in audit['main_materials'] if v[0] == row[0]]
        require(len(match) == 1 and match[0][:4] == row[:3]+row[4:5] and match[0][5:9] == row[6:10],
                'Main material identity, usage, quantity, price or amount differs')
    return dict(status='multi_main_reopen_verified', command_id=audit['command_id'],
                saved_by=save['command_id'], original_sha256=pre['sha256'], saved_sha256=post['sha256'],
                unit_path=view['navigation']['selected_path'], section=audit['section'], quota=result['quota'],
                budget_rows=len(budget['rows']), budget_digest=audit['after_sha256'],
                resources=[v['values'] for v in resources['rows']], main_materials=audit['main_materials'],
                original_save_dispatches=1, new_dispatches=0, independent_price_verified=False,
                scope='New standard quota only. Displayed rows do not establish resource ownership.')


def audit_reopened_insert(state, command_id, saved_by, budget_file, detail_file):
    with closing(Ledger(state, read_only=True)) as store:
        store.db.execute('BEGIN')
        audit = audit_insert(store, command_id)
        def record(key):
            row = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (key,)).fetchone()
            require(row and row['phase'] == 'readback_verified', 'Verified command required')
            return row, json.loads(row['result'])
        row, result = record(command_id)
        saved, save = record(saved_by)
        project = row['project_id']
        require(saved['project_id'] == project and save['command_id'] == saved_by
                and saved['created_ms'] >= row['created_ms'] and saved['request_digest'] == digest(dict(
                    operation='project-save', project_id=project, command_id=saved_by)), 'Save not linked to project')
        source = store.read_evidence(result['evidence_id'], project)
        def evidence(field, kind):
            obj = store.read_evidence(save[field], project)
            require(obj['kind'] == kind and obj['session_id'] == source['session_id'], 'Unrelated save evidence')
            return obj['data']
        pre = evidence('preflight_evidence_id', 'native_project_save_preflight')
        post = evidence('evidence_id', 'native_project_save_readback')
        prior = source['data']['capture']
        require(verified(prior, 0) == verified(pre['capture'], 0)
                and prior['started_ms'] <= pre['capture']['started_ms'], 'Interleaved session')
        path = Path(save['path'])
        require(path.suffix.lower() == '.gpb7' and file_sha256(path) == save['sha256'], 'Saved GPB7 changed')
        payloads = [Path(f).read_bytes() for f in (budget_file, detail_file)]
        budget, detail = [json.loads(raw) for raw in payloads]
        require(all(doc['status'] == 'ok' and doc['schema'] == 'gccp.native-cli.v0.1'
                    for doc in (budget,detail)), 'Use original read-open and native-inspect JSON')
        report = check_reopen(audit, result, pre, post, save, budget['data'], detail['data'])
        require(file_sha256(path) == report['saved_sha256'], 'Disk changed while reading')
        return dict(report, capture_sha256=[sha256(raw).hexdigest() for raw in payloads])
