"""Independent offline positive & negative regression suite for NC-005 batch
transactions, interruption recovery, idempotent re-entry, and identity safety.

Offline only: uses synthetic temporary ledgers and stub bridges (never touches
real Windows hosts, live GCCP7, dongles, or real project files).
"""
from contextlib import closing
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from gccp_foundation.application import native_material_edit as mat
from gccp_foundation.application import native_price as price
from gccp_foundation.application import native_quantity_batch as qbatch
from gccp_foundation.application import native_resource_scan as rscan
from gccp_foundation.application import native_section_run as srun
from gccp_foundation.application.native_bootstrap import budget_rows_sha256
from gccp_foundation.application.native_cli import (
    Rejected,
    digest,
    encoded,
    initialize_commands,
    reconcile,
)
from gccp_foundation.application.native_quantity_plan import quantity_plan
from gccp_foundation.application.ports import SessionContext
from gccp_foundation.execution.session import SessionManager
from gccp_foundation.storage import Ledger


def _row(path, values):
    return dict(row_path_session_only=path, depth=path.count('/') - 1, values=values)


def _fmt_comma(val):
    """Format a Decimal with thousands commas like GCCP7 grid cells (e.g. '1,234.50')."""
    d = Decimal(str(val))
    if d == d.to_integral_value():
        return f'{int(d):,}'
    return f'{d:,.2f}'


def _build_20row_capture(quantities, *, comma_format=False, pid=42, cft='43', model_id='4', widget_id='5'):
    """Build a synthetic 20-row (2 sections x 10 quotas) budget capture."""
    assert len(quantities) == 20
    sec_totals = [Decimal('0'), Decimal('0')]
    sec_rows = [[], []]
    for idx, q_raw in enumerate(quantities):
        sec = 0 if idx < 10 else 1
        slot = idx if idx < 10 else idx - 10
        q_dec = Decimal(str(q_raw).replace(',', ''))
        amt = q_dec * Decimal('2')
        mat_q = q_dec * Decimal('3')
        mat_amt = mat_q * Decimal('1')
        sec_totals[sec] += amt
        q_str = _fmt_comma(q_dec) if comma_format else str(q_dec)
        amt_str = _fmt_comma(amt) if comma_format else str(amt)
        mat_q_str = _fmt_comma(mat_q) if comma_format else str(mat_q)
        mat_amt_str = _fmt_comma(mat_amt) if comma_format else str(mat_amt)
        path = f'/0/{sec}/{slot}'
        sec_rows[sec].append(_row(
            path,
            [f'3-{idx + 1}', '定', f'定额{idx + 1}', '个', str(q_dec), '0', q_str, '2', amt_str, '', '0', '', f'n{idx + 1}'],
        ))
        sec_rows[sec].append(_row(
            f'{path}/0',
            [f'M{idx + 1}', '主', f'主材{idx + 1}', '个', '', '3', mat_q_str, '1', mat_amt_str, '', '', '', ''],
        ))
    grand = sec_totals[0] + sec_totals[1]
    grand_str = _fmt_comma(grand) if comma_format else str(grand)
    rows = [_row('/0', ['', '', '整个项目', '', '', '', '0', '', grand_str, '', '0', '', ''])]
    for sec, title in enumerate(('给水管道', '雨水管道')):
        st_str = _fmt_comma(sec_totals[sec]) if comma_format else str(sec_totals[sec])
        rows.append(_row(f'/0/{sec}', ['', '部', title, '', '', '', '0', '', st_str, '', '0', '', '']))
        rows.extend(sec_rows[sec])
    return dict(
        status='observed',
        pid=pid,
        created_filetime=cft,
        business_dispatches=0,
        callback_on_app_thread=True,
        tables=[dict(
            complete=True,
            headers=qbatch.HEADERS,
            model_id_session_only=model_id,
            widget_id_session_only=widget_id,
            current=dict(
                verified=True,
                row_path_session_only='/0/0/0',
                values=rows[2]['values'],
            ),
            rows=rows,
        )],
    )


class BatchQuantity20RowRecoveryTests(TestCase):
    """20-row batch quantity: comma-formatted amounts, mid-batch pre-write block,
    no_dispatch_verified recovery, repeated idempotent reconcile, partial audit,
    and negative drift/foreign-project guards.
    """

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ctx = SessionContext('proj-20', 'sess-20', 42, '43', 12, 'file-20', 'prof-20')
        with closing(Ledger(self.root)) as db:
            db.register_project('proj-20', 'file-20', dict(
                session=asdict(self.ctx), initial_sha256='1' * 64,
                owned_workcopy=True, workcopy_path=str(self.root / 'proj20.gpb7'),
            ))
        self.enterContext(patch.object(qbatch, 'profile_path'))
        self.enterContext(patch.object(qbatch.RuntimeProfile, 'load'))
        self.enterContext(patch.object(qbatch, 'WindowsDesktop'))
        self.manager = self.enterContext(patch.object(qbatch, 'SessionManager')).return_value
        self.manager.inspect_saved_open_identity.return_value = dict(file_id='file-20')
        self.builder = self.enterContext(patch.object(qbatch, 'build_material_bridge'))
        self.bridge = self.builder.return_value
        self.bridge.records = []

        self.enterContext(patch.object(mat, 'profile_path'))
        self.enterContext(patch.object(mat.RuntimeProfile, 'load'))
        self.mat_desktop = self.enterContext(patch.object(mat, 'WindowsDesktop')).return_value
        self.mat_desktop.windows.return_value = [dict(hwnd=12, pid=42, enabled=True, owner=0, title='proj20')]
        self.mat_desktop.process.return_value = dict(created_filetime='43')
        self.enterContext(patch.object(mat, 'exact_project_window', return_value=True))
        self.mat_manager = self.enterContext(patch.object(mat, 'SessionManager')).return_value
        self.mat_manager.validate_session.return_value = {}
        self.mat_manager.inspect_saved_open_identity.return_value = dict(file_id='file-20')

        self.initial_q = ['1000'] * 20
        self.target_q = [str(1001 + i) for i in range(20)]
        self.items = [
            dict(
                path=f'/0/{0 if i < 10 else 1}/{i if i < 10 else i - 10}',
                quota_code=f'3-{i + 1}',
                expected='1000',
                value=self.target_q[i],
            )
            for i in range(20)
        ]
        self.request = dict(items=self.items)

    def _commands(self):
        with closing(Ledger(self.root)) as db:
            return {
                r['command_id']: (r['phase'], json.loads(r['result']))
                for r in db.db.execute('SELECT * FROM native_cli_commands')
            }

    def test_20row_full_batch_with_comma_formatted_amounts_and_audit(self):
        snap_data = _build_20row_capture(self.initial_q, comma_format=True)
        snapshot = dict(status='ok', data=snap_data)
        plan = dict(status='ok', data=quantity_plan(snapshot, self.request, 'proj-20', '2' * 64))
        self.assertEqual(len(plan['data']['steps']), 20)

        # Build sequential bridge responses for all 20 rows (comma-formatted amounts).
        check = dict(snap_data, checked_count=20, quantity_snapshot='quantity.check-batch')
        action = dict(
            business_dispatches=1,
            setter_accepted=True,
            callback_on_app_thread=True,
            quantity_snapshot='material.edit',
        )
        cur = list(self.initial_q)
        responses = [check]
        step_receipts = []
        for i in range(20):
            cur[i] = self.target_q[i]
            resp = dict(_build_20row_capture(cur, comma_format=True), **action)
            responses.append(resp)
            step_receipts.append(dict(receipt=resp))
        final_inspect = _build_20row_capture(cur, comma_format=True)
        responses.append(final_inspect)
        self.bridge.call.side_effect = responses

        res = qbatch.quantity_batch(
            self.root, self.root, 'proj-20', 'batch20', snapshot, self.request, '2' * 64
        )
        self.assertEqual(res['status'], 'native_quantity_batch_verified_not_saved')
        self.assertEqual(len(res['verified']), 20)
        self.assertEqual(res['save_dispatches'], 0)

        with patch.object(qbatch, 'batch_quantity_dispatch', side_effect=step_receipts):
            audit = qbatch.audit_quantity_batch(
                self.root, 'proj-20', 'batch20', dict(status='ok', data=final_inspect)
            )
        self.assertEqual(audit['verified_steps'], 20)
        self.assertEqual(len(audit['reverse_request']['items']), 20)
        self.assertEqual(audit['reverse_request']['items'][19]['value'], '1000')
        self.assertEqual(audit['reverse_request']['items'][19]['expected'], '1020')

    def test_20row_midbatch_prewrite_blocked_no_dispatch_repeated_recovery_and_partial_audit(self):
        snap_data = _build_20row_capture(self.initial_q, comma_format=False)
        snapshot = dict(status='ok', data=snap_data)
        check = dict(snap_data, checked_count=20, quantity_snapshot='quantity.check-batch')
        action = dict(
            business_dispatches=1,
            setter_accepted=True,
            callback_on_app_thread=True,
            quantity_snapshot='material.edit',
        )
        cur = list(self.initial_q)
        responses = [check]
        settled_receipts = []
        # Succeed on rows 1..11 (indices 0..10), then block before write on row 12 (index 11).
        for i in range(11):
            cur[i] = self.target_q[i]
            resp = dict(_build_20row_capture(cur), **action)
            responses.append(resp)
            settled_receipts.append(dict(receipt=resp))
        after_11 = _build_20row_capture(cur)
        blocked_12 = dict(
            after_11,
            status='blocked',
            error='quantity_cell_locked_guard',
            business_dispatches=0,
            setter_accepted=False,
            callback_on_app_thread=True,
            quantity_snapshot='material.edit',
        )
        responses.append(blocked_12)
        self.bridge.call.side_effect = responses

        with self.assertRaisesRegex(Rejected, '12/20'):
            qbatch.quantity_batch(
                self.root, self.root, 'proj-20', 'batch20-mid', snapshot, self.request, '2' * 64
            )

        cmds = self._commands()
        self.assertEqual(cmds['batch20-mid'][0], 'batch_progress')
        self.assertEqual(len(cmds['batch20-mid'][1]['verified']), 11)
        self.assertEqual(cmds['batch20-mid'][1]['active_command_id'], 'batch20-mid.q12')
        self.assertEqual(cmds['batch20-mid.q12'][0], 'armed_unknown')
        self.assertNotIn('batch20-mid.q13', cmds)

        # Safety interlock: partial audit MUST reject while row 12 is still armed_unknown.
        with self.assertRaises(Rejected):
            qbatch.audit_quantity_batch(
                self.root, 'proj-20', 'batch20-mid', dict(status='ok', data=after_11), allow_partial=True
            )

        # Materialize original native pre-write blocked IPC evidence for row 12.
        child12 = cmds['batch20-mid.q12'][1]
        with closing(Ledger(self.root)) as db:
            pre12 = db.read_evidence(child12['preflight_evidence_id'], 'proj-20')['data']
        rt = Path(child12['runtime'])
        (rt / 'ipc').mkdir(parents=True, exist_ok=True)
        (rt / 'build').mkdir(parents=True, exist_ok=True)
        nonce = 'c' * 32
        sent12 = dict(
            operation='material.edit',
            command_id='batch20-mid',
            pid=42,
            created_filetime='43',
            nonce=nonce,
            outer_intent_id=pre12['intent_id'],
            expected_target=self.bridge.call.call_args.kwargs['expected_target'],
        )
        receipt12 = dict(
            status='blocked',
            error='quantity_cell_locked_guard',
            business_dispatches=0,
            setter_accepted=False,
            callback_on_app_thread=True,
            pid=42,
            created_filetime='43',
            nonce=nonce,
        )
        rec12 = dict(operation='material.edit', request=sent12, receipt=receipt12)
        (rt / 'ipc' / 'q12.result.json').write_text(json.dumps(rec12), encoding='utf-8')
        (rt / 'build' / f'{nonce}.native.intent').write_text(json.dumps(sent12), encoding='utf-8')
        (rt / 'build' / f'{nonce}.json').write_text(json.dumps(receipt12), encoding='utf-8')

        # Negative check: if fresh budget readback drifted, reconcile MUST reject and stay armed_unknown.
        drifted = deepcopy(after_11)
        drifted['tables'][0]['rows'][0]['values'][8] = '999999'
        live_bridge = Mock()
        live_bridge.call.return_value = drifted
        with patch.object(mat, 'load_bridge', return_value=live_bridge):
            with self.assertRaises(Rejected) as caught:
                mat.reconcile_resource_edit(self.root, 'batch20-mid.q12')
            self.assertEqual(caught.exception.code, 'QUANTITY_READBACK_MISMATCH')
        self.assertEqual(self._commands()['batch20-mid.q12'][0], 'armed_unknown')

        # Positive check: unchanged fresh readback transitions child 12 to no_dispatch_verified.
        live_bridge.call.reset_mock()
        live_bridge.call.return_value = after_11
        with patch.object(mat, 'load_bridge', return_value=live_bridge):
            rec_res = mat.reconcile_resource_edit(self.root, 'batch20-mid.q12')
        self.assertEqual(rec_res['status'], 'native_quota_quantity_no_dispatch_verified')
        self.assertEqual(rec_res['business_dispatches'], 0)
        self.assertEqual(rec_res['new_business_dispatches'], 0)
        self.assertTrue(rec_res['readonly_reconciled'])
        live_bridge.call.assert_called_once_with('inspect', timeout=25)

        cmds = self._commands()
        self.assertEqual(cmds['batch20-mid.q12'][0], 'no_dispatch_verified')
        self.assertEqual(cmds['batch20-mid'][0], 'batch_progress')
        self.assertIsNone(cmds['batch20-mid'][1]['active_command_id'])
        self.assertEqual(cmds['batch20-mid'][1]['last_stopped_no_dispatch'], 'batch20-mid.q12')

        # Repeated recovery idempotency (2nd and 3rd calls): zero bridge calls, zero dispatches.
        live_bridge.call.reset_mock()
        with patch.object(mat, 'load_bridge', return_value=live_bridge):
            r2 = mat.reconcile_resource_edit(self.root, 'batch20-mid.q12')
            r3 = mat.reconcile_resource_edit(self.root, 'batch20-mid.q12')
        for rx in (r2, r3):
            self.assertTrue(rx['idempotent_reentry'])
            self.assertTrue(rx['receipt_only'])
            self.assertEqual(rx['new_business_dispatches'], 0)
            self.assertEqual(rx['status'], 'native_quota_quantity_no_dispatch_verified')
        live_bridge.call.assert_not_called()

        # Partial audit now succeeds and emits exact remaining 9 items (rows 12..20).
        with patch.object(qbatch, 'batch_quantity_dispatch', side_effect=settled_receipts):
            partial = qbatch.audit_quantity_batch(
                self.root, 'proj-20', 'batch20-mid', dict(status='ok', data=after_11), allow_partial=True
            )
        self.assertEqual(partial['status'], 'quantity_prefix_verified')
        self.assertEqual(partial['verified_steps'], 11)
        self.assertEqual(len(partial['remaining_request']['items']), 9)
        self.assertEqual(partial['remaining_request']['items'], self.items[11:])
        self.assertEqual(len(partial['reverse_request']['items']), 11)

        # Negative check: foreign project_id on child 12 must be rejected by audit_quantity_batch.
        with closing(Ledger(self.root)) as db:
            with db._transaction():
                db.db.execute(
                    "UPDATE native_cli_commands SET project_id='foreign-proj' WHERE command_id='batch20-mid.q12'"
                )
        with patch.object(qbatch, 'batch_quantity_dispatch', side_effect=settled_receipts):
            with self.assertRaises(Rejected):
                qbatch.audit_quantity_batch(
                    self.root, 'proj-20', 'batch20-mid', dict(status='ok', data=after_11), allow_partial=True
                )


class SectionInsertRecoveryAndAutosaveTests(TestCase):
    """Section-insert child reconciliation advancing/promoting parent batch,
    idempotent child reconcile, partial-receipt safety, and autosave baseline
    preservation across repeated recovery.
    """

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ctx = SessionContext('proj-sec', 'sess-sec', 77, '88', 12, 'file-sec', 'prof-sec')
        with closing(Ledger(self.root)) as db:
            initialize_commands(db)
            db.register_project('proj-sec', 'file-sec', dict(session=asdict(self.ctx), initial_sha256='a' * 64))

    def _make_capture(self, count, *, pid=77, cft='88'):
        rows = [
            _row('/0', ['', '', '整个项目', '', '', '', '0', '', str(count * 10), '', '0', '', '']),
            _row('/0/0', ['', '部', '管道工程', '', '', '', '0', '', str(count * 10), '', '0', '', '']),
        ]
        for i in range(count):
            rows.append(_row(
                f'/0/0/{i}',
                [f'4-{i + 1}', '定', f'管道安装{i + 1}', 'm', '1', '0', '1', '10', '10', '', '0', '', f'tag-{i + 1}'],
            ))
        cur_row = rows[-1]
        res_rows = [
            _row('/0', ['R1', '主材', '主材管', 'DN100', 'm', '0', '1', '1', '10', '10', 'false', 'true', '1']),
        ]
        return dict(
            status='observed',
            pid=pid,
            created_filetime=cft,
            business_dispatches=0,
            callback_on_app_thread=True,
            tables=[
                dict(
                    complete=True,
                    headers=qbatch.HEADERS,
                    model_id_session_only='m1',
                    widget_id_session_only='w1',
                    current=dict(verified=True, row_path_session_only=cur_row['row_path_session_only'], values=cur_row['values']),
                    rows=rows,
                ),
                dict(
                    complete=True,
                    headers=rscan.RESOURCE_HEADERS,
                    model_id_session_only='r1',
                    widget_id_session_only='rw1',
                    rows=res_rows,
                ),
            ],
        )

    def _seed_section_batch(self, total=5, verified_count=3, *, child_verified_in_db=4):
        base_cap = self._make_capture(1)
        scope = dict(
            session=asdict(self.ctx),
            disk='a' * 64,
            view=srun.view_key(base_cap),
        )
        items = []
        for idx in range(1, total + 1):
            cid = f'sec-wave4.i{idx:02}'
            items.append(dict(
                command_id=cid,
                vendor_id=100 + idx,
                candidate=dict(code=f'4-{idx + 1}', name=f'管道安装{idx + 1}', unit='m', specialty='市政'),
                quantity='1',
                displayed='1',
                item_label=f'段{idx}',
                note=f'tag-{idx + 1}',
                path=f'/0/0/{idx}',
                section=['管道工程'],
            ))
        plan = dict(
            command_id='sec-wave4',
            project_id='proj-sec',
            section=['管道工程'],
            candidate_evidence='ev-cand-1',
            scope=scope,
            items=items,
        )
        plan_sha = digest(plan)
        with closing(Ledger(self.root)) as db:
            plan_ev = db.put_evidence('proj-sec', 'sess-sec', 'section_insert_plan', dict(plan=plan, capture=base_cap))
            verified_steps = []
            prev_sha = scope['view']['budget_sha256']
            for idx in range(1, child_verified_in_db + 1):
                item = items[idx - 1]
                after_cap = self._make_capture(idx + 1)
                after_sha = budget_rows_sha256(after_cap)
                ev_id = db.put_evidence(
                    'proj-sec',
                    'sess-sec',
                    'new_quota_quantity_and_resources_verified',
                    dict(capture=after_cap, target_path=item['path']),
                )
                child_res = dict(
                    status='native_insert_quantity_readback_verified_not_saved',
                    command_id=item['command_id'],
                    target_path=item['path'],
                    quota=after_cap['tables'][0]['rows'][-1]['values'],
                    evidence_id=ev_id,
                    resource_rows=1,
                    vendor_entry=dict(vendor_id=item['vendor_id'], **item['candidate']),
                    candidate_evidence='ev-cand-1',
                    section_plan_sha256=plan_sha,
                )
                db.db.execute(
                    'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                    (item['command_id'], 'proj-sec', digest(dict(c=item['command_id'])), 'readback_verified', encoded(child_res), idx),
                )
                if idx <= verified_count:
                    verified_steps.append(dict(
                        command_id=item['command_id'],
                        path=item['path'],
                        quota=child_res['quota'],
                        evidence_id=ev_id,
                        budget_delta='10',
                        after_sha256=after_sha,
                        resource_rows=1,
                        review=[],
                    ))
                prev_sha = after_sha
            parent_res = dict(
                kind='section_insert',
                command_id='sec-wave4',
                project_id='proj-sec',
                status='section_insert_incomplete',
                plan_evidence_id=plan_ev,
                plan_sha256=plan_sha,
                child_ids=[it['command_id'] for it in items],
                active_command_id=items[verified_count]['command_id'],
                verified=verified_steps,
                save_dispatches=0,
            )
            db.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                ('sec-wave4', 'proj-sec', plan_sha, 'batch_progress', encoded(parent_res), 0),
            )
        return plan, plan_sha

    def _mock_audit_insert(self, plan):
        def _fake(store, key):
            idx = next(i for i, it in enumerate(plan['items']) if it['command_id'] == key)
            before_cap = self._make_capture(idx + 1)
            after_cap = self._make_capture(idx + 2)
            return dict(
                before_sha256=budget_rows_sha256(before_cap),
                after_sha256=budget_rows_sha256(after_cap),
                section=['管道工程'],
                target_path=plan['items'][idx]['path'],
                expression='1',
                quantity='1',
                budget_delta='10',
                resource_review=dict(review=[]),
                resources=dict(rows=after_cap['tables'][1]['rows']),
            )
        return _fake

    def test_reconcile_section_child_advances_midbatch_and_promotes_final_child(self):
        plan, plan_sha = self._seed_section_batch(total=5, verified_count=3, child_verified_in_db=4)
        req4 = dict(
            project_id='proj-sec',
            command_id='sec-wave4.i04',
            section_guard=dict(parent='sec-wave4', plan_sha256=plan_sha),
        )
        with closing(Ledger(self.root)) as db, patch.object(srun, 'audit_insert', side_effect=self._mock_audit_insert(plan)):
            upd4 = srun.reconcile_section_child(db, req4, 'readback_verified')
            self.assertEqual(upd4['parent_phase'], 'batch_progress')
            self.assertEqual(upd4['verified_count'], 4)
            parent4 = json.loads(db.db.execute("SELECT result FROM native_cli_commands WHERE command_id='sec-wave4'").fetchone()[0])
            self.assertEqual(parent4['active_command_id'], 'sec-wave4.i05')

            # Now record child 5 as readback_verified and reconcile -> promotes parent!
            item5 = plan['items'][4]
            cap5 = self._make_capture(6)
            ev5 = db.put_evidence('proj-sec', 'sess-sec', 'new_quota_quantity_and_resources_verified', dict(capture=cap5, target_path=item5['path']))
            res5 = dict(
                status='native_insert_quantity_readback_verified_not_saved',
                command_id=item5['command_id'],
                target_path=item5['path'],
                quota=cap5['tables'][0]['rows'][-1]['values'],
                evidence_id=ev5,
                resource_rows=1,
                vendor_entry=dict(vendor_id=item5['vendor_id'], **item5['candidate']),
                candidate_evidence='ev-cand-1',
                section_plan_sha256=plan_sha,
            )
            db.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                (item5['command_id'], 'proj-sec', digest(dict(c=item5['command_id'])), 'readback_verified', encoded(res5), 5),
            )
            req5 = dict(
                project_id='proj-sec',
                command_id='sec-wave4.i05',
                section_guard=dict(parent='sec-wave4', plan_sha256=plan_sha),
            )
            upd5 = srun.reconcile_section_child(db, req5, 'readback_verified')
            self.assertEqual(upd5['parent_phase'], 'readback_verified')
            self.assertEqual(upd5['verified_count'], 5)

            # Repeated call is a safe no-op (parent already readback_verified).
            self.assertIsNone(srun.reconcile_section_child(db, req5, 'readback_verified'))

            # section_status and check_section_save must both pass!
            prow = db.db.execute("SELECT * FROM native_cli_commands WHERE command_id='sec-wave4'").fetchone()
            self.assertEqual(prow['phase'], 'readback_verified')
            status = srun.section_status(db, dict(prow, result=json.loads(prow['result'])))
            self.assertTrue(status['complete'])
            self.assertEqual(status['budget_delta'], '50')

            mgr = Mock()
            mgr.inspect_saved_open_identity.return_value = dict(file_id='file-sec')
            save_check = srun.check_section_save(db, mgr, self.ctx, cap5, 'sec-wave4')
            self.assertEqual(save_check['disk_sha256'], 'a' * 64)

            # Autosave reviewed_baseline_reference must map section_insert to
            # new_quota_quantity_and_resources_verified (NOT native_section_insert_readback).
            sm = SessionManager(db, None, None)
            proj_row = db.db.execute("SELECT * FROM projects WHERE project_id='proj-sec'").fetchone()
            ref1 = sm.reviewed_baseline_reference(proj_row)
            ref2 = sm.reviewed_baseline_reference(proj_row)
            self.assertEqual(ref1, ref2)
            self.assertEqual(ref1, (ev5, 'new_quota_quantity_and_resources_verified'))

    def test_partial_rounded_child_without_resource_readback_does_not_promote_parent(self):
        plan, plan_sha = self._seed_section_batch(total=5, verified_count=3, child_verified_in_db=4)
        req4 = dict(
            project_id='proj-sec',
            command_id='sec-wave4.i04',
            section_guard=dict(parent='sec-wave4', plan_sha256=plan_sha),
        )
        with closing(Ledger(self.root)) as db, patch.object(
            srun, 'audit_insert', side_effect=Rejected('RESOURCE_EVIDENCE_UNAVAILABLE', 'missing resources')
        ):
            self.assertIsNone(srun.reconcile_section_child(db, req4, 'readback_verified'))
            prow = db.db.execute("SELECT phase, result FROM native_cli_commands WHERE command_id='sec-wave4'").fetchone()
            self.assertEqual(prow['phase'], 'batch_progress')
            self.assertEqual(json.loads(prow['result'])['active_command_id'], 'sec-wave4.i04')

    def test_blank_section_insert_keeps_native_section_insert_readback_kind(self):
        with closing(Ledger(self.root)) as db:
            ev = db.put_evidence('proj-sec', 'sess-sec', 'native_section_insert_readback', dict(capture=self._make_capture(1)))
            db.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                (
                    'blank-sec-1',
                    'proj-sec',
                    'd' * 64,
                    'readback_verified',
                    encoded(dict(status='native_section_insert_verified_not_saved', evidence_id=ev)),
                    99,
                ),
            )
            sm = SessionManager(db, None, None)
            proj_row = db.db.execute("SELECT * FROM projects WHERE project_id='proj-sec'").fetchone()
            ref = sm.reviewed_baseline_reference(proj_row)
            self.assertEqual(ref, (ev, 'native_section_insert_readback'))


class BatchPrice20ItemRecoveryTests(TestCase):
    """20-item batch pricing interruption recovery: zero-completed no_dispatch_verified,
    repeated read-only idempotency, confirm_staged rejection contract, and comma-formatted numbers.
    """

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ctx = SessionContext('proj-p', 'sess-p', 123, '456', 8, 'file-p', 'prof-p')
        self.rows_zero = [
            [f'{i + 1:03}', '材', f'管材{i + 1}', f'DN{50 + i}', 'm', '1,000', '0', '0', '', 'false', 'true'] + [''] * 7
            for i in range(20)
        ]
        self.items = [
            dict(target=r[:5], price='1020.00', source='审核价', quote=dict(ex_tax='1020', incl_tax='1152.6'))
            for r in self.rows_zero[:8]
        ]
        self.live = Mock()
        self.enterContext(patch.object(price, 'load_bridge', return_value=self.live))
        self.compile = self.enterContext(patch.object(price, 'build_price_bridge'))
        self.enterContext(patch.object(price, 'WindowsDesktop'))
        self.enterContext(patch.object(price, 'profile_path'))
        self.enterContext(patch.object(price.RuntimeProfile, 'load'))
        mgr = self.enterContext(patch.object(price, 'SessionManager')).return_value
        mgr.inspect_saved_open_identity.return_value = dict(sha256='a' * 64)
        mgr.validate_session.return_value = {}

    def _capture(self, rows):
        return dict(
            pid=123,
            created_filetime='456',
            callback_on_app_thread=True,
            tables=[dict(headers=price.SUMMARY_HEADERS, complete=True, rows=[dict(values=r) for r in rows])],
        )

    def _arm_20(self):
        client = self.root / 'rec.json'
        client.write_text(encoded(dict(operation='inspect')), encoding='utf-8')
        with closing(Ledger(self.root)) as db:
            initialize_commands(db)
            db.register_project('proj-p', 'file-p', dict(session=asdict(self.ctx), workcopy_path=str(client)))
            before = dict(
                requests=self.items,
                identities=[r[:6] for r in self.rows_zero[:8]],
                intent_id='intent.' + 'a' * 32,
                capture=self._capture(self.rows_zero),
                native_direct=False,
            )
            proof = db.put_evidence('proj-p', 'sess-p', 'native_price_batch_preflight', before)
            result = dict(
                command_id='price-20',
                preflight_evidence_id=proof,
                runtime=str(self.root),
                ipc_records=[str(client)],
                error='interrupted',
            )
            db.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                ('price-20', 'proj-p', digest(dict(project_id='proj-p', items=self.items)), 'armed_unknown', encoded(result), 1),
            )

    def test_refresh_view_zero_completed_marks_no_dispatch_and_blocks_replay(self):
        self._arm_20()
        # Refreshed summary view shows all 20 targets still at 0 (no write landed).
        unchanged = self._capture(self.rows_zero)
        self.live.call.side_effect = [{}, unchanged, {}]

        res = price.reconcile_price(self.root, 'price-20', refresh_view=True)
        self.assertEqual(res['status'], 'native_price_batch_no_dispatch_verified')
        self.assertEqual(res['items'], [])
        self.assertTrue(res['readonly_reconciled'])
        self.assertEqual(res['new_business_dispatches'], 0)

        with closing(Ledger(self.root)) as db:
            phase = db.db.execute("SELECT phase FROM native_cli_commands WHERE command_id='price-20'").fetchone()[0]
            self.assertEqual(phase, 'no_dispatch_verified')

        # Repeated read-only reconcile is idempotent with zero bridge calls.
        self.live.call.reset_mock()
        r2 = price.reconcile_price(self.root, 'price-20')
        self.assertTrue(r2['idempotent_reentry'])
        self.assertTrue(r2['receipt_only'])
        self.assertEqual(r2['new_business_dispatches'], 0)
        self.live.call.assert_not_called()

        # confirm_staged=True on closed command still raises Rejected('PRICE_COMMAND_CHANGED').
        with self.assertRaises(Rejected) as caught:
            price.reconcile_price(self.root, 'price-20', confirm_staged=True)
        self.assertEqual(caught.exception.code, 'PRICE_COMMAND_CHANGED')

        # Re-submitting same command_id via price_command is rejected (no replay).
        with self.assertRaises(Rejected) as replay_err:
            price.price_command(
                self.root, self.root, 'proj-p', operation='apply', command_id='price-20', items=self.items
            )
        self.assertEqual(replay_err.exception.code, 'PRICE_COMMAND_CHANGED')
        self.compile.assert_not_called()


class MultiUnitResourceScanTests(TestCase):
    """24-quota (>20) resource scan on a fresh ledger without pre-initialized
    native_cli_commands, plus mid-scan budget drift rejection.
    """

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ctx = SessionContext('proj-scan', 'sess-scan', 99, '100', 12, 'file-scan', 'prof-scan')
        with closing(Ledger(self.root)) as db:
            # Deliberately do NOT call initialize_commands(db) here!
            db.register_project('proj-scan', 'file-scan', dict(session=asdict(self.ctx), initial_sha256='f' * 64))
        self.enterContext(patch.object(rscan, 'profile_path'))
        self.enterContext(patch.object(rscan.RuntimeProfile, 'load'))
        self.enterContext(patch.object(rscan, 'WindowsDesktop'))
        mgr = self.enterContext(patch.object(rscan, 'SessionManager')).return_value
        mgr.validate_session.return_value = {}
        mgr.inspect_saved_open_identity.return_value = dict(file_id='file-scan')
        self.bridge = self.enterContext(patch.object(rscan, 'build_material_bridge')).return_value
        self.bridge.records = []

    def _build_24_quota_capture(self, *, selected='/0/0/0', drift_idx=None):
        rows = [
            _row('/0', ['', '', '整个项目', '', '', '', '0', '', '240', '', '0', '', '']),
            _row('/0/0', ['', '部', '单位一', '', '', '', '0', '', '120', '', '0', '', '']),
            _row('/0/1', ['', '部', '单位二', '', '', '', '0', '', '120', '', '0', '', '']),
        ]
        # Place 12 quotas under /0/0 and 12 under /0/1.
        u0, u1 = [], []
        for i in range(24):
            sec = 0 if i < 12 else 1
            slot = i if i < 12 else i - 12
            name = f'项目{i + 1}' if drift_idx != i else 'DRIFTED'
            r = _row(f'/0/{sec}/{slot}', [f'5-{i + 1}', '定', name, 'm', '1', '0', '1', '10', '10', '', '0', '', ''])
            (u0 if sec == 0 else u1).append(r)
        all_rows = [rows[0], rows[1], *u0, rows[2], *u1]
        cur_vals = next(r['values'] for r in all_rows if r['row_path_session_only'] == selected)
        res_rows = [_row('/0', ['M01', '主材', '测试管', 'DN100', 'm', '0', '1.02', '1.02', '10', '10.2', 'false', 'true', '1.02'])]
        return dict(
            status='observed',
            pid=99,
            created_filetime='100',
            business_dispatches=0,
            callback_on_app_thread=True,
            tables=[
                dict(
                    complete=True,
                    headers=qbatch.HEADERS,
                    model_id_session_only='bm1',
                    widget_id_session_only='bw1',
                    current=dict(verified=True, row_path_session_only=selected, values=cur_vals, model_session_id='bm1', column_session_only=0),
                    rows=all_rows,
                ),
                dict(
                    complete=True,
                    headers=rscan.RESOURCE_HEADERS,
                    model_id_session_only='rm1',
                    widget_id_session_only='rw1',
                    rows=res_rows,
                ),
            ],
        )

    def test_24_quota_all_ordinary_scan_succeeds_on_fresh_ledger(self):
        snap = self._build_24_quota_capture(selected='/0/0/0')
        paths = [f'/0/{0 if i < 12 else 1}/{i if i < 12 else i - 12}' for i in range(24)]

        def _fake_call(op, *args, **kwargs):
            if op == 'inspect':
                return snap
            if op == 'resource.observe':
                targets = kwargs['expected_target']['targets']
                nonce = 'e' * 32
                frames = [
                    dict(self._build_24_quota_capture(selected=t['path']), nonce=nonce, application_selection_changed=True)
                    for t in targets
                ]
                return dict(
                    status='observed',
                    pid=99,
                    created_filetime='100',
                    business_dispatches=0,
                    callback_on_app_thread=True,
                    nonce=nonce,
                    snapshots=frames,
                )
            if op == 'material.focus':
                return dict(
                    self._build_24_quota_capture(selected=kwargs['expected_target']['path']),
                    application_selection_changed=True,
                )
            raise AssertionError(f'unexpected op {op}')

        self.bridge.call.side_effect = _fake_call
        result = rscan.scan_resources(
            self.root,
            self.root,
            'proj-scan',
            'f' * 64,
            dict(status='ok', data=snap),
            None,
            all_ordinary=True,
            group_size=5,
        )
        self.assertEqual(result['quotas'], 24)
        self.assertEqual([it['path'] for it in result['items']], paths)
        self.assertEqual(result['business_dispatches'], 0)

    def test_24_quota_scan_rejects_midscan_budget_drift(self):
        snap = self._build_24_quota_capture(selected='/0/0/0')
        call_n = {'count': 0}

        def _drifting_call(op, *args, **kwargs):
            if op == 'inspect':
                return snap
            if op == 'resource.observe':
                call_n['count'] += 1
                targets = kwargs['expected_target']['targets']
                nonce = 'e' * 32
                frames = [
                    dict(
                        self._build_24_quota_capture(
                            selected=t['path'], drift_idx=12 if call_n['count'] == 3 else None
                        ),
                        nonce=nonce,
                        application_selection_changed=True,
                    )
                    for t in targets
                ]
                return dict(
                    status='observed',
                    pid=99,
                    created_filetime='100',
                    business_dispatches=0,
                    callback_on_app_thread=True,
                    nonce=nonce,
                    snapshots=frames,
                )
            return snap

        self.bridge.call.side_effect = _drifting_call
        with self.assertRaises(Rejected):
            rscan.scan_resources(
                self.root,
                self.root,
                'proj-scan',
                'f' * 64,
                dict(status='ok', data=snap),
                None,
                all_ordinary=True,
                group_size=5,
            )
