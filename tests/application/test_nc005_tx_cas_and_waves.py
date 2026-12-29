"""Independent positive & negative tests for NC-005 continuation:
1. Strict thousands-comma decimal parsing (parse_grid_decimal + material/price wrappers)
2. Terminal-state identity & cross-command misidentification guards
3. Same-phase optimistic CAS & parent-child atomic transaction rollback
4. Auditable >=20-quota multi-wave continuation plan & audit (preserving 1-5 batch cap)
"""
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import tempfile
import time
from unittest import TestCase
from unittest.mock import patch

from gccp_foundation.application.native_batch_tx import (
    cas_update_command,
    parse_grid_decimal,
    verify_terminal_reentry,
)
from gccp_foundation.application.native_bootstrap import budget_rows_sha256
from gccp_foundation.application.native_cli import Rejected, digest, encoded, initialize_commands, reconcile
from gccp_foundation.application.native_material_edit import _parse_decimal, reconcile_resource_edit
from gccp_foundation.application.native_price import _decimal as price_decimal, reconcile_price, record_price_batch
from gccp_foundation.application.native_quantity_batch import HEADERS, record_progress
from gccp_foundation.application.native_section_run import (
    audit_section_waves,
    plan_section_waves,
    reconcile_section_child,
    view_key,
)
from gccp_foundation.application.native_worker_support import Ledger
from gccp_foundation.application.ports import SessionContext


def _make_store(root: Path, project_id: str = 'proj-1', session_id: str = 'sess-1') -> tuple[Ledger, SessionContext]:
    store = Ledger(root)
    initialize_commands(store)
    ctx = SessionContext(project_id, session_id, 1234, '5678', 9999, 'file-1', 'profile-1')
    meta = dict(session=asdict(ctx), workcopy_path='/tmp/fake.gpb7', owned_workcopy=True, dirty=False)
    store.register_project(project_id, 'file-1', metadata=meta)
    return store, ctx


def _make_budget_capture(rows_list, *, pid=1234, birth='5678', model='M1', widget='W1'):
    table = dict(
        headers=HEADERS,
        complete=True,
        model_id_session_only=model,
        widget_id_session_only=widget,
        current=dict(rows_list[-1], verified=True),
        rows=rows_list,
    )
    return dict(
        tables=[table],
        business_dispatches=0,
        status='observed',
        callback_on_app_thread=True,
        pid=pid,
        created_filetime=birth,
    )


def _row(path, name, kind='', code='', unit='个', expr='', qty='', price='', total='', note=''):
    return dict(
        row_path_session_only=path,
        depth=path.count('/') - 1,
        values=[code, kind, name, unit, expr, '', qty, price, total, total, '', '', note],
    )


class StrictDecimalParsingTests(TestCase):
    def test_valid_plain_and_grouped_thousands(self):
        cases = {
            '0': Decimal('0'),
            '-0': Decimal('0'),
            '42': Decimal('42'),
            '1234.56': Decimal('1234.56'),
            '-1234.5678': Decimal('-1234.5678'),
            '1,234': Decimal('1234'),
            '-1,234.50': Decimal('-1234.50'),
            '12,345,678.9012': Decimal('12345678.9012'),
            '1,000,000': Decimal('1000000'),
        }
        for raw, expected in cases.items():
            self.assertEqual(parse_grid_decimal(raw), expected)
            self.assertEqual(_parse_decimal(raw), expected)
            self.assertEqual(price_decimal(raw), expected)
        self.assertEqual(parse_grid_decimal(100), Decimal('100'))
        self.assertEqual(parse_grid_decimal(Decimal('3.14')), Decimal('3.14'))

    def test_rejects_malformed_commas_booleans_nonfinite_and_whitespace(self):
        bad_strings = [
            '',
            ' ',
            ' 100',
            '100 ',
            '1,2,3',
            '1,23',
            '12,34',
            ',100',
            '100,',
            '1,,000',
            '1000,000',
            '1,2345',
            '1,234,56',
            '1,234.5,6',
            'NaN',
            'Infinity',
            '-Infinity',
            '1e3',
            '+100',
            'abc',
        ]
        for raw in bad_strings:
            with self.assertRaises(InvalidOperation, msg=f'parse_grid_decimal should reject {raw!r}'):
                parse_grid_decimal(raw)
            with self.assertRaises(ValueError, msg=f'_parse_decimal should reject {raw!r}'):
                _parse_decimal(raw)
        for bad_obj in (True, False, None, 1.5, Decimal('NaN'), Decimal('Infinity')):
            with self.assertRaises(InvalidOperation, msg=f'parse_grid_decimal should reject {bad_obj!r}'):
                parse_grid_decimal(bad_obj)
            with self.assertRaises(ValueError, msg=f'_parse_decimal should reject {bad_obj!r}'):
                _parse_decimal(bad_obj)
        # price_decimal strips surrounding whitespace for compatibility but still rejects malformed commas
        for raw in ('1,2,3', '1,23', ',100', '100,', '1,,000', '1000,000', 'NaN', 'Infinity'):
            with self.assertRaises(ValueError, msg=f'price_decimal should reject {raw!r}'):
                price_decimal(raw)


class TerminalIdentityAndCrossCommandTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store, self.ctx = _make_store(self.root, 'proj-1', 'sess-1')
        # Add a second project for cross-project tests
        ctx2 = SessionContext('proj-2', 'sess-2', 9999, '8888', 7777, 'file-2', 'profile-1')
        meta2 = dict(session=asdict(ctx2), workcopy_path='/tmp/fake2.gpb7', owned_workcopy=True, dirty=False)
        self.store.register_project('proj-2', 'file-2', metadata=meta2)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def _insert_terminal(self, command_id, *, project_id='proj-1', phase='readback_verified',
                         status, kind=None, preflight_kind=None, attach_evidence=True,
                         evidence_project_id=None):
        ev_proj = evidence_project_id or project_id
        ev_id = None
        if attach_evidence:
            ev_id = self.store.put_evidence(ev_proj, 'sess-1', 'readback_proof', dict(ok=True))
        pre_id = None
        if preflight_kind:
            pre_id = self.store.put_evidence(ev_proj, 'sess-1', preflight_kind, dict(ok=True))
        payload = dict(command_id=command_id, status=status)
        if kind is not None:
            payload['kind'] = kind
        if ev_id is not None:
            payload['evidence_id'] = ev_id
        if pre_id is not None:
            payload['preflight_evidence_id'] = pre_id
        with self.store._transaction():
            self.store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                (command_id, project_id, digest(payload), phase, encoded(payload), int(time.time() * 1000)),
            )
        return payload

    def test_valid_same_family_terminal_reentry_succeeds(self):
        self._insert_terminal(
            'res-ok',
            status='native_quota_quantity_verified_not_saved',
            preflight_kind='native_material_edit_preflight',
        )
        res = reconcile_resource_edit(self.root, 'res-ok')
        self.assertTrue(res['idempotent_reentry'])
        self.assertTrue(res['receipt_only'])
        self.assertEqual(res['new_business_dispatches'], 0)

        self._insert_terminal(
            'price-ok',
            status='native_price_batch_verified_not_saved',
            preflight_kind='native_price_batch_preflight',
        )
        pr = reconcile_price(self.root, 'price-ok')
        self.assertTrue(pr['idempotent_reentry'])
        self.assertTrue(pr['receipt_only'])
        self.assertEqual(pr['new_business_dispatches'], 0)

    def test_cross_command_misidentification_is_rejected(self):
        # Price command passed to reconcile_resource_edit -> rejected
        self._insert_terminal(
            'price-cmd',
            status='native_price_batch_verified_not_saved',
            preflight_kind='native_price_batch_preflight',
        )
        with self.assertRaises(Rejected) as cm:
            reconcile_resource_edit(self.root, 'price-cmd')
        self.assertEqual(cm.exception.code, 'COMMAND_CHANGED')

        # Section insert command passed to reconcile_resource_edit -> rejected
        self._insert_terminal(
            'sec-cmd',
            status='native_section_insert_verified_not_saved',
            kind='section_insert',
            preflight_kind='section_insert_plan',
        )
        with self.assertRaises(Rejected) as cm:
            reconcile_resource_edit(self.root, 'sec-cmd')
        self.assertEqual(cm.exception.code, 'COMMAND_CHANGED')

        # Quantity/resource command passed to reconcile_price -> rejected
        self._insert_terminal(
            'qty-cmd',
            status='native_quota_quantity_verified_not_saved',
            preflight_kind='native_material_edit_preflight',
        )
        with self.assertRaises(Rejected) as cm:
            reconcile_price(self.root, 'qty-cmd')
        self.assertEqual(cm.exception.code, 'PRICE_COMMAND_CHANGED')

        # Section insert command passed to reconcile_price -> rejected
        with self.assertRaises(Rejected) as cm:
            reconcile_price(self.root, 'sec-cmd')
        self.assertEqual(cm.exception.code, 'PRICE_COMMAND_CHANGED')

    def test_terminal_receipt_missing_or_foreign_evidence_or_preflight_mismatch_rejected(self):
        # Missing evidence_id
        self._insert_terminal(
            'no-ev',
            status='native_material_edit_verified_not_saved',
            attach_evidence=False,
        )
        with self.assertRaises(Rejected) as cm:
            reconcile_resource_edit(self.root, 'no-ev')
        self.assertEqual(cm.exception.code, 'COMMAND_CHANGED')

        # Evidence owned by proj-2 while command belongs to proj-1
        self._insert_terminal(
            'foreign-ev',
            project_id='proj-1',
            status='native_material_edit_verified_not_saved',
            evidence_project_id='proj-2',
        )
        with self.assertRaises(Rejected) as cm:
            reconcile_resource_edit(self.root, 'foreign-ev')
        self.assertEqual(cm.exception.code, 'COMMAND_CHANGED')

        # Spoofed status with mismatched preflight evidence kind
        self._insert_terminal(
            'spoof-pre',
            status='native_price_batch_verified_not_saved',
            preflight_kind='native_material_edit_preflight',
        )
        with self.assertRaises(Rejected) as cm:
            reconcile_price(self.root, 'spoof-pre')
        self.assertEqual(cm.exception.code, 'PRICE_COMMAND_CHANGED')

    def test_native_cli_reconcile_rejects_cross_project_command(self):
        # Insert an armed_unknown command owned by proj-1, attempt reconcile with proj-2
        req = dict(command_id='cross-proj-cmd', project_id='proj-2')
        with self.store._transaction():
            self.store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                ('cross-proj-cmd', 'proj-1', digest(req), 'armed_unknown', encoded(dict(command_id='cross-proj-cmd')), 1),
            )
        cfg = {'approved_request': req, 'catalog_identity_digest': None}
        with patch('gccp_foundation.application.native_cli.runtime_config', return_value=(cfg, Path('/tmp/w.py'))):
            with self.assertRaises(Rejected) as cm:
                reconcile(self.root, None, Path('/tmp/runtime'), req)
        self.assertEqual(cm.exception.code, 'COMMAND_NOT_FOUND')


class SamePhaseCasAndAtomicRollbackTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store, self.ctx = _make_store(self.root, 'proj-1', 'sess-1')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_cas_update_command_detects_same_phase_concurrent_mutation(self):
        initial = dict(command_id='cas-1', step=1)
        initial_json = encoded(initial)
        with self.store._transaction():
            self.store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                ('cas-1', 'proj-1', 'dig-1', 'batch_progress', initial_json, 1),
            )
        # Concurrent writer mutates result while keeping phase='batch_progress'
        concurrent = dict(command_id='cas-1', step=2)
        cas_update_command(
            self.store, 'cas-1', expected_phase='batch_progress', new_phase='batch_progress',
            new_result=concurrent, expected_result=initial_json, request_digest='dig-1', project_id='proj-1',
        )
        # Stale writer still holds initial_json -> must fail same-phase CAS
        with self.assertRaises(Rejected) as cm:
            cas_update_command(
                self.store, 'cas-1', expected_phase='batch_progress', new_phase='batch_progress',
                new_result=dict(command_id='cas-1', step=99), expected_result=initial_json,
                request_digest='dig-1', project_id='proj-1',
            )
        self.assertEqual(cm.exception.code, 'COMMAND_CHANGED')
        row = self.store.db.execute('SELECT phase, result FROM native_cli_commands WHERE command_id=?', ('cas-1',)).fetchone()
        self.assertEqual(row['phase'], 'batch_progress')
        self.assertEqual(json.loads(row['result']), concurrent)

    def test_record_progress_rolls_back_child_when_parent_mutated_same_phase(self):
        parent_id = 'qb-1'
        child_id = 'qb-1.q01'
        sig = 'sig-qb-1'
        child_req = dict(command_id=child_id, project_id='proj-1', batch_id=parent_id)
        child_init = dict(command_id=child_id, status='armed_unknown')
        parent_init = dict(command_id=parent_id, project_id='proj-1', count=2, verified=[], active_command_id=child_id)
        stale_parent_json = encoded(parent_init)
        child_init_json = encoded(child_init)

        # Simulate concurrent writer already updated parent result in-place (still phase='batch_progress')
        concurrent_parent = dict(parent_init, concurrent_marker='writer-A')
        with self.store._transaction():
            self.store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                (child_id, 'proj-1', digest(child_req), 'armed_unknown', child_init_json, 1),
            )
            self.store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                (parent_id, 'proj-1', sig, 'batch_progress', encoded(concurrent_parent), 1),
            )

        updated_parent = dict(parent_init, verified=[dict(command_id=child_id)], active_command_id=None)
        updated_child = dict(child_init, status='native_quota_quantity_verified_not_saved')
        with self.assertRaises(Rejected) as cm:
            record_progress(
                self.store, updated_parent, sig,
                dict(request=child_req, result=updated_child), 'readback_verified',
                expected_parent_result=stale_parent_json,
                expected_child_result=child_init_json,
            )
        self.assertEqual(cm.exception.code, 'COMMAND_CHANGED')

        # Verify atomic rollback: child MUST remain armed_unknown and parent MUST retain concurrent_marker
        c_row = self.store.db.execute('SELECT phase, result FROM native_cli_commands WHERE command_id=?', (child_id,)).fetchone()
        p_row = self.store.db.execute('SELECT phase, result FROM native_cli_commands WHERE command_id=?', (parent_id,)).fetchone()
        self.assertEqual(c_row['phase'], 'armed_unknown')
        self.assertEqual(c_row['result'], child_init_json)
        self.assertEqual(p_row['phase'], 'batch_progress')
        self.assertEqual(json.loads(p_row['result'])['concurrent_marker'], 'writer-A')

    def test_record_price_batch_rejects_same_phase_armed_unknown_mutation(self):
        cmd = 'price-cas-1'
        init_res = dict(command_id=cmd, status='armed_unknown', preflight_evidence_id='pre-1')
        stale_json = encoded(init_res)
        concurrent_res = dict(init_res, error='concurrent_note')
        with self.store._transaction():
            self.store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                (cmd, 'proj-1', 'dig-p', 'armed_unknown', encoded(concurrent_res), 1),
            )
        row_vals = ['C1', '材', '钢管', 'DN50', 'm', '10', '50', '500', '市场', 'false', 'true', '', '', '', '', '', '', '']
        key = tuple(row_vals[:6])
        with self.assertRaises(Rejected) as cm:
            record_price_batch(
                self.store, 'proj-1', self.ctx, dict(init_res), dict(ok=True),
                {key: row_vals}, {key: ('50', '市场')}, None, {key: {}},
                expected_result=stale_json,
            )
        self.assertEqual(cm.exception.code, 'PRICE_COMMAND_CHANGED')
        saved = self.store.db.execute('SELECT phase, result FROM native_cli_commands WHERE command_id=?', (cmd,)).fetchone()
        self.assertEqual(saved['phase'], 'armed_unknown')
        self.assertEqual(json.loads(saved['result'])['error'], 'concurrent_note')

    def test_reconcile_section_child_rejects_same_phase_concurrent_parent_change(self):
        rows_list = [_row('/0', '整个项目'), _row('/0/0', '甲', '部'), _row('/0/0/0', '原项', '定', '1-1')]
        cap = _make_budget_capture(rows_list)
        guard = dict(session=asdict(self.ctx), view=view_key(cap), disk='a' * 64)
        plan = dict(
            command_id='sec-1', project_id='proj-1', section=['甲'], candidate_evidence='ce-1',
            scope=guard, items=[dict(command_id='sec-1.i01'), dict(command_id='sec-1.i02')],
        )
        plan_sha = digest(plan)
        plan_ev = self.store.put_evidence('proj-1', 'sess-1', 'section_insert_plan', dict(plan=plan, capture=cap))
        parent = dict(
            command_id='sec-1', project_id='proj-1', kind='section_insert', status='section_insert_incomplete',
            child_ids=['sec-1.i01', 'sec-1.i02'], active_command_id='sec-1.i01', verified=[],
            save_dispatches=0, plan_sha256=plan_sha, plan_evidence_id=plan_ev,
        )
        with self.store._transaction():
            self.store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                ('sec-1', 'proj-1', plan_sha, 'batch_progress', encoded(parent), 1),
            )

        step = dict(command_id='sec-1.i01', path='/0/0/1', quota=[], evidence_id='ev-1',
                    budget_delta='10', after_sha256='sha-1', resource_rows=0, review={})

        def _mutating_checked_step(store, _plan, _item, _cursor):
            # Simulate concurrent same-phase update to parent right before CAS commit
            mutated = dict(parent, concurrent_edit='race')
            with store._transaction():
                store.db.execute(
                    'UPDATE native_cli_commands SET result=? WHERE command_id=?',
                    (encoded(mutated), 'sec-1'),
                )
            return step, cap, dict(path='/0/0/1', rows=[])

        req = dict(command_id='sec-1.i01', project_id='proj-1',
                   section_guard=dict(parent='sec-1', plan_sha256=plan_sha))
        with patch('gccp_foundation.application.native_section_run.checked_step', side_effect=_mutating_checked_step):
            with self.assertRaises(Rejected) as cm:
                reconcile_section_child(self.store, req, 'readback_verified')
        self.assertEqual(cm.exception.code, 'COMMAND_CHANGED')
        saved = self.store.db.execute('SELECT phase, result FROM native_cli_commands WHERE command_id=?', ('sec-1',)).fetchone()
        self.assertEqual(saved['phase'], 'batch_progress')
        self.assertEqual(json.loads(saved['result'])['concurrent_edit'], 'race')


class MultiWaveContinuationTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store, self.ctx = _make_store(self.root, 'proj-1', 'sess-1')
        self.base_rows = [
            _row('/0', '整个项目'),
            _row('/0/0', '给排水', '部'),
            _row('/0/0/0', '锚点定额A', '定', '1-1'),
            _row('/0/1', '电气', '部'),
            _row('/0/1/0', '锚点定额B', '定', '2-1'),
        ]
        self.cap0 = _make_budget_capture(self.base_rows)
        self.vendors = {1: dict(vendor_id=1, code='10-1')}
        self.evidence = dict(vendors=[self.vendors[1]])
        self.items_22 = [
            dict(
                section=['给排水'] if i % 2 == 0 else ['电气'],
                vendor_id=1,
                expect_unit='个',
                quantity=str(i + 1),
                item_label=f'区域{i + 1:02d}',
            )
            for i in range(22)
        ]

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def _plan_22(self, *, wave_size=5, items=None):
        with patch('gccp_foundation.application.native_section_run.verified_match',
                   return_value=dict(code='10-1', name='阀门安装', specialty='安装', unit='个')):
            return plan_section_waves(
                'camp-22', 'proj-1', items if items is not None else self.items_22,
                None, self.vendors, self.evidence, self.ctx, self.cap0, wave_size=wave_size,
            )

    def _record_verified_wave(self, wave, before_cap, after_cap, *, project_id='proj-1'):
        plan = dict(
            command_id=wave['command_id'],
            project_id=project_id,
            section=None,
            candidate_evidence='ce-1',
            scope=dict(session=asdict(self.ctx), view=view_key(before_cap), disk='a' * 64),
            items=wave['items'],
        )
        plan_sha = digest(plan)
        plan_ev = self.store.put_evidence(project_id, 'sess-1', 'section_insert_plan', dict(plan=plan, capture=before_cap))
        after_sha = budget_rows_sha256(after_cap)
        parent = dict(
            command_id=wave['command_id'],
            project_id=project_id,
            kind='section_insert',
            status='native_section_insert_verified_not_saved',
            child_ids=wave['child_ids'],
            active_command_id=None,
            verified=[],
            save_dispatches=0,
            plan_sha256=plan_sha,
            plan_evidence_id=plan_ev,
            budget_sha256=after_sha,
            evidence_id='ev-wave',
            budget_delta='10',
            resource_review={},
        )
        with self.store._transaction():
            self.store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                (wave['command_id'], project_id, plan_sha, 'readback_verified', encoded(parent), 1),
            )
        return dict(
            complete=True,
            plan=plan,
            budget_sha256=after_sha,
        )

    def test_22_item_five_wave_plan_and_full_continuation_audit(self):
        manifest = self._plan_22(wave_size=5)
        self.assertEqual(manifest['schema'], 'gccp.section-wave-plan.v1')
        self.assertEqual(manifest['total_items'], 22)
        self.assertEqual(manifest['total_waves'], 5)
        self.assertEqual([w['item_count'] for w in manifest['waves']], [5, 5, 5, 5, 2])
        # Verify global slot numbering across waves without colliding paths
        all_paths = [it['path'] for w in manifest['waves'] for it in w['items']]
        self.assertEqual(len(all_paths), len(set(all_paths)))
        self.assertEqual(all_paths[0], '/0/0/1')
        self.assertEqual(all_paths[1], '/0/1/1')
        self.assertEqual(all_paths[2], '/0/0/2')

        # Audit at wave 0 (nothing executed yet)
        a0 = audit_section_waves(self.store, manifest, self.cap0)
        self.assertFalse(a0['campaign_complete'])
        self.assertEqual(a0['completed_waves'], 0)
        self.assertEqual(a0['completed_items'], 0)
        self.assertEqual(a0['remaining_items'], 22)
        self.assertEqual(a0['next_wave']['wave_index'], 1)
        self.assertEqual(a0['next_wave']['command_id'], 'camp-22.w01')
        self.assertEqual(a0['next_wave']['expected_budget_sha256'], budget_rows_sha256(self.cap0))

        # Simulate executing waves 1..5 sequentially with distinct synthetic budget snapshots
        caps = [self.cap0]
        reports = {}
        running_rows = list(self.base_rows)
        for wave in manifest['waves']:
            for it in wave['items']:
                running_rows.append(_row(it['path'], it['candidate']['name'], '定', it['candidate']['code'], note=it['note']))
            next_cap = _make_budget_capture(list(running_rows))
            reports[wave['command_id']] = self._record_verified_wave(wave, caps[-1], next_cap)
            caps.append(next_cap)

            # Audit mid-campaign at wave 2 and final at wave 5
            if wave['wave_index'] in (2, 5):
                with patch(
                    'gccp_foundation.application.native_section_run.section_status',
                    side_effect=lambda _s, cmd: reports[cmd['command_id']],
                ):
                    res = audit_section_waves(self.store, manifest, next_cap)
                if wave['wave_index'] == 2:
                    self.assertFalse(res['campaign_complete'])
                    self.assertEqual(res['completed_waves'], 2)
                    self.assertEqual(res['completed_items'], 10)
                    self.assertEqual(res['remaining_items'], 12)
                    self.assertEqual(res['next_wave']['wave_index'], 3)
                    self.assertEqual(res['next_wave']['expected_budget_sha256'], budget_rows_sha256(next_cap))
                else:
                    self.assertTrue(res['campaign_complete'])
                    self.assertEqual(res['completed_waves'], 5)
                    self.assertEqual(res['completed_items'], 22)
                    self.assertEqual(res['remaining_items'], 0)
                    self.assertIsNone(res['next_wave'])
                    self.assertEqual(res['business_dispatches'], 0)

    def test_wave_safety_guards_reject_cap_bypass_duplicates_tamper_and_out_of_order(self):
        # 1. Single-batch cap (<=5) cannot be relaxed
        with self.assertRaises(Rejected):
            self._plan_22(wave_size=6)
        with self.assertRaises(Rejected):
            self._plan_22(wave_size=0)

        # 2. Duplicate scope across wave 1 (index 0) and wave 4 (index 16) is rejected
        dup_items = list(self.items_22)
        dup_items[16] = dict(dup_items[0])
        with self.assertRaisesRegex(Rejected, 'Duplicate scope across waves'):
            self._plan_22(items=dup_items)

        # 3. Tampered campaign_sha256 / wave_sha256 rejected
        manifest = self._plan_22()
        bad_manifest = dict(manifest, campaign_sha256='0' * 64)
        with self.assertRaisesRegex(Rejected, 'digest mismatch'):
            audit_section_waves(self.store, bad_manifest, self.cap0)

        # 4. Out-of-order wave execution (wave 2 verified while wave 1 not_started) rejected
        running_rows = list(self.base_rows) + [_row('/0/0/1', '阀门安装', '定', '10-1')]
        cap1 = _make_budget_capture(running_rows)
        self._record_verified_wave(manifest['waves'][1], self.cap0, cap1)
        with self.assertRaisesRegex(Rejected, 'Out-of-order wave'):
            audit_section_waves(self.store, manifest, self.cap0)

        # 5. armed_unknown command blocks wave continuation
        with self.store._transaction():
            self.store.db.execute('DELETE FROM native_cli_commands')
            self.store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                ('blocker-1', 'proj-1', 'd', 'armed_unknown', encoded(dict(command_id='blocker-1')), 1),
            )
        with self.assertRaisesRegex(Rejected, 'armed_unknown'):
            audit_section_waves(self.store, manifest, self.cap0)

        # 6. Live budget drift rejected
        with self.store._transaction():
            self.store.db.execute('DELETE FROM native_cli_commands')
        with self.assertRaisesRegex(Rejected, 'continuous verified wave chain'):
            audit_section_waves(self.store, manifest, cap1)

        # 7. Foreign project_id on wave command rejected
        self.store.register_project('proj-foreign', 'file-foreign', metadata={})
        self._record_verified_wave(manifest['waves'][0], self.cap0, cap1, project_id='proj-foreign')
        with self.assertRaisesRegex(Rejected, 'Foreign project'):
            audit_section_waves(self.store, manifest, cap1)
