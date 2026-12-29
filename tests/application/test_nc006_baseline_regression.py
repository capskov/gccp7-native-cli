"""NC-BASELINE-006 offline regression tests for historical debt verification and fixes."""

from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from gccp_foundation.application.native_cli import Rejected, digest, encoded, initialize_commands
from gccp_foundation.application.native_lookup import query_batch, query_single
from gccp_foundation.application.native_material_edit import reconcile_resource_edit
from gccp_foundation.application.native_quantity_batch import HEADERS
from gccp_foundation.application.native_resource_scan import RESOURCE_HEADERS
from gccp_foundation.application.native_runtime import quota_name_and_scope, quota_trace_note
from gccp_foundation.application.ports import SessionContext
from gccp_foundation.domain.errors import FoundationError
from gccp_foundation.execution.session import SessionManager
from gccp_foundation.storage import Ledger


CTX = SessionContext('proj', 'session-nc006', 22, '333', 44, 'file-old', 'profile')


class BaselineReferenceRegressionTests(TestCase):
    """Ensure auto-save recovery recognizes all verified readback statuses from 0.2.0b8..0.5.2."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        self.meta = dict(
            workcopy_path=str(self.root / 'test.GPB7'),
            session=asdict(CTX),
            owned_workcopy=True,
            keep_open=True,
            provenance='explicit_user_selected_open_workcopy',
        )

    def _assert_baseline_resolves(self, status, expected_kind):
        state = self.root / f'state-{status}'
        with closing(Ledger(state)) as store:
            initialize_commands(store)
            store.register_project('proj', 'file-old', self.meta)
            ev_id = store.put_evidence('proj', CTX.session_id, expected_kind, dict(capture={}))
            payload = dict(status=status, evidence_id=ev_id)
            store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                ('cmd-1', 'proj', 'sig', 'readback_verified', encoded(payload), 1000),
            )
            store.db.commit()
            project = store.db.execute("SELECT * FROM projects WHERE project_id='proj'").fetchone()
            manager = SessionManager(store, Mock(), Mock())
            self.assertEqual(manager.reviewed_baseline_reference(project), (ev_id, expected_kind))

    def test_interrupted_quota_clone_partial_readback_resolves_for_autosave_recovery(self):
        # Historical commit 1a98e70 writes native_quota_clone_partial_readback_verified.
        self._assert_baseline_resolves(
            'native_quota_clone_partial_readback_verified',
            'native_quota_clone_partial_readback',
        )

    def test_project_and_unit_rename_readbacks_resolve_for_autosave_recovery(self):
        # Historical commit 65a2444 writes native_project_rename / native_unit_rename statuses.
        self._assert_baseline_resolves('native_project_rename_verified_not_saved', 'native_material_edit_readback')
        self._assert_baseline_resolves('native_unit_rename_verified_not_saved', 'native_material_edit_readback')

    def test_reconciled_rounded_quantity_and_supplement_statuses_resolve(self):
        self._assert_baseline_resolves(
            'native_insert_quantity_budget_readback_verified_not_saved',
            'native_rounded_quantity_readback',
        )
        self._assert_baseline_resolves(
            'native_supplement_unit_price_verified_not_saved',
            'native_material_edit_readback',
        )
        self._assert_baseline_resolves(
            'native_supplement_component_price_verified_not_saved',
            'native_supplement_component_price_reconciled',
        )
        self._assert_baseline_resolves(
            'native_supplement_zero_price_insert_verified_price_not_applied',
            'native_supplement_zero_price_reconciled',
        )
        self._assert_baseline_resolves(
            'native_concrete_grade_not_changed_verified',
            'native_concrete_no_replacement_readback',
        )

    def test_unknown_status_still_rejected(self):
        with closing(Ledger(self.state)) as store:
            initialize_commands(store)
            store.register_project('proj', 'file-old', self.meta)
            store.db.execute(
                'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                ('cmd-bad', 'proj', 'sig', 'readback_verified', encoded(dict(status='unknown_status', evidence_id='e1')), 1000),
            )
            store.db.commit()
            project = store.db.execute("SELECT * FROM projects WHERE project_id='proj'").fetchone()
            manager = SessionManager(store, Mock(), Mock())
            with self.assertRaises(FoundationError) as ctx:
                manager.reviewed_baseline_reference(project)
            self.assertEqual(ctx.exception.detail.code, 'EVIDENCE_MISMATCH')


class LookupCleanupRegressionTests(TestCase):
    """Ensure exact candidate lookup preserves QUOTA_QUERY_NOT_READY without masking in finally."""

    @patch('gccp_foundation.application.native_lookup.time.sleep')
    def test_query_single_not_ready_when_window_never_opened_preserves_original_error(self, _sleep):
        bridge = Mock(records=[])
        not_open = dict(query_windows=0, query_search_ready=False, query_close_ready=False)
        # 1 open + 12 probe retries + 1 finally probe (sees query_close_ready=False, so no close call).
        bridge.call.side_effect = [{}] + [not_open] * 13
        with self.assertRaises(Rejected) as ctx:
            query_single(bridge, '3-19', '3-194', CTX)
        self.assertEqual(ctx.exception.code, 'QUOTA_QUERY_NOT_READY')
        ops = [c.args[0] for c in bridge.call.call_args_list]
        self.assertNotIn('close', ops)

    @patch('gccp_foundation.application.native_lookup.time.sleep')
    def test_query_batch_not_ready_with_close_button_closes_cleanly_and_raises_not_ready(self, _sleep):
        bridge = Mock(records=[])
        partial_open = dict(query_windows=1, query_search_ready=False, query_close_ready=True)
        closed = dict(query_windows=0, query_search_ready=False, query_close_ready=False)
        # 1 open + 12 probe retries + 1 finally probe + 1 close + 1 close-verify probe.
        bridge.call.side_effect = [{}] + [partial_open] * 13 + [{}, closed]
        with self.assertRaises(Rejected) as ctx:
            query_batch(bridge, {'3-19': {'3-194': [['管件', '安装']]}}, CTX)
        self.assertEqual(ctx.exception.code, 'QUOTA_QUERY_NOT_READY')
        ops = [c.args[0] for c in bridge.call.call_args_list]
        self.assertEqual(ops[-2:], ['close', 'probe'])


class RemarkAndConvertedRowPreservationTests(TestCase):
    """Verify historical 81ca7a1/bf69b22/e19fe06 vendor name and converted-row remark semantics."""

    def test_vendor_name_preserved_and_legacy_plus_remark_scopes_recognized(self):
        note = quota_trace_note('cmd-bj2025-1', '明挖段')
        self.assertTrue(note.startswith('[用途:明挖段] [CLI:'))
        # New format: original vendor name untouched, tracking in remark.
        self.assertEqual(quota_name_and_scope('铸铁管安装 DN500', note), ('铸铁管安装 DN500', '明挖段'))
        # Legacy 0.2.0b1 format: tracking embedded in name, empty remark.
        self.assertEqual(
            quota_name_and_scope('铸铁管安装 DN500 [用途:明挖段] [CLI:1234abcd]', ''),
            ('铸铁管安装 DN500', '明挖段'),
        )

    def test_material_edit_bridge_permits_converted_quota_remarks(self):
        template = (
            Path(__file__).resolve().parents[2]
            / 'src/gccp_foundation/resources/native/material_edit.h.in'
        ).read_text(encoding='utf-8')
        self.assertIn('if ((col == 2 || col == 4 || col == 12) && expectedKind == "换") editKind = "换";', template)


class ResourceEditReconcileRegressionTests(TestCase):
    """Verify comma-formatted parent quantity and quantity-expression reconciliation."""

    def test_reconcile_resource_content_with_comma_formatted_quota_quantity(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            runtime = root / 'runtime'
            (runtime / 'ipc').mkdir(parents=True)
            workcopy = root / 'test.GPB7'
            workcopy.write_bytes(b'stub')

            quota_row = ['3-1', '定', '管件安装', '个', '1,200', '', '1,200', '10', '12000', '', '', '', '']
            res_before = ['M01', '主', '球墨铸铁管', 'DN500', 'm', '1.0', '1.0', '1200', '100', '120000', 'false', 'true', '1.0']
            res_after = ['M01', '主', '球墨铸铁管', 'DN500', 'm', '1.0', '1.5', '1,800', '100', '180000', 'false', 'true', '1.0']
            budget_before = dict(
                headers=HEADERS,
                complete=True,
                current=dict(verified=True, row_path_session_only='/0/0/0', values=quota_row),
                rows=[
                    dict(row_path_session_only='/0', depth=0, values=['', '', '整个项目', '', '', '', '', '', '12000', '', '', '', '']),
                    dict(row_path_session_only='/0/0', depth=1, values=['', '部', '管网', '', '', '', '0', '', '12000', '', '', '', '']),
                    dict(row_path_session_only='/0/0/0', depth=2, values=quota_row),
                ],
            )
            quota_after = quota_row[:7] + ['15', '18000', ''] + quota_row[10:]
            budget_after = dict(
                headers=HEADERS,
                complete=True,
                current=dict(verified=True, row_path_session_only='/0/0/0', values=quota_after),
                rows=[
                    dict(row_path_session_only='/0', depth=0, values=['', '', '整个项目', '', '', '', '', '', '18000', '', '', '', '']),
                    dict(row_path_session_only='/0/0', depth=1, values=['', '部', '管网', '', '', '', '0', '', '18000', '', '', '', '']),
                    dict(row_path_session_only='/0/0/0', depth=2, values=quota_after),
                ],
            )
            cap_before = dict(
                pid=22, created_filetime='333', callback_on_app_thread=True, business_dispatches=0, status='observed',
                tables=[budget_before, dict(headers=RESOURCE_HEADERS, complete=True, rows=[dict(row_path_session_only='/0', values=res_before)])],
            )
            cap_after = dict(
                pid=22, created_filetime='333', callback_on_app_thread=True, business_dispatches=0, status='observed',
                tables=[budget_after, dict(headers=RESOURCE_HEADERS, complete=True, rows=[dict(row_path_session_only='/0', values=res_after)])],
            )
            request = dict(
                command_id='cmd-comma-res',
                project_id='proj',
                field='resource-content',
                path='/0',
                value='1.5',
                expected='1.0',
                quota_code='3-1',
                quota_quantity='1,200',
                quota_note='',
                material_code='M01',
            )
            intent_id = 'intent.' + 'a' * 32
            ipc_file = runtime / 'ipc' / '01.json'
            ipc_file.write_text(json.dumps(dict(
                operation='material.edit',
                request=dict(
                    outer_intent_id=intent_id,
                    expected_target=dict(path='/0', column=6, material=res_before, quota=quota_row, quota_path='/0/0/0', value='1.5'),
                ),
                receipt=dict(setter_accepted=True, business_dispatches=1),
            )), encoding='utf-8')

            meta = dict(workcopy_path=str(workcopy), session=asdict(CTX), owned_workcopy=True, keep_open=True,
                        provenance='explicit_user_selected_open_workcopy')
            with closing(Ledger(state)) as store:
                initialize_commands(store)
                store.register_project('proj', 'file-old', meta)
                preflight = store.put_evidence('proj', CTX.session_id, 'native_material_edit_preflight',
                                               dict(request=request, capture=cap_before, intent_id=intent_id))
                rec = dict(command_id='cmd-comma-res', status='armed_unknown', runtime=str(runtime),
                           preflight_evidence_id=preflight, ipc_records=[str(ipc_file)])
                store.db.execute(
                    'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                    ('cmd-comma-res', 'proj', digest(request), 'armed_unknown', encoded(rec), 1000),
                )
                store.db.commit()

            fake_bridge = Mock()
            fake_bridge.call.return_value = cap_after
            with patch('gccp_foundation.application.native_material_edit.profile_path', return_value=root / 'p.json'), \
                 patch('gccp_foundation.application.native_material_edit.RuntimeProfile.load', return_value=Mock()), \
                 patch('gccp_foundation.application.native_material_edit.WindowsDesktop', return_value=Mock()), \
                 patch('gccp_foundation.application.native_material_edit.SessionManager.validate_session', return_value=meta), \
                 patch('gccp_foundation.application.native_material_edit.load_bridge', return_value=fake_bridge):
                out = reconcile_resource_edit(state, 'cmd-comma-res')
            self.assertEqual(out['status'], 'native_material_edit_verified_not_saved')
            self.assertEqual(out['material'][7], '1,800')

    def test_reconcile_resource_edit_allows_quantity_expression_field(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            runtime = root / 'runtime'
            (runtime / 'ipc').mkdir(parents=True)
            workcopy = root / 'test.GPB7'
            workcopy.write_bytes(b'stub')

            quota_before = ['3-1', '定', '管件安装', '个', '2', '', '2', '10', '20', '', '', '', '']
            quota_after = ['3-1', '定', '管件安装', '个', '1+2', '', '3', '10', '30', '', '', '', '']
            budget_before = dict(
                headers=HEADERS, complete=True,
                rows=[
                    dict(row_path_session_only='/0', depth=0, values=['', '', '整个项目', '', '', '', '', '', '20', '', '', '', '']),
                    dict(row_path_session_only='/0/0', depth=1, values=['', '部', '管网', '', '', '', '0', '', '20', '', '', '', '']),
                    dict(row_path_session_only='/0/0/0', depth=2, values=quota_before),
                ],
            )
            budget_after = dict(
                headers=HEADERS, complete=True,
                rows=[
                    dict(row_path_session_only='/0', depth=0, values=['', '', '整个项目', '', '', '', '', '', '30', '', '', '', '']),
                    dict(row_path_session_only='/0/0', depth=1, values=['', '部', '管网', '', '', '', '0', '', '30', '', '', '', '']),
                    dict(row_path_session_only='/0/0/0', depth=2, values=quota_after),
                ],
            )
            cap_before = dict(pid=22, created_filetime='333', callback_on_app_thread=True, business_dispatches=0, status='observed', tables=[budget_before])
            cap_after = dict(pid=22, created_filetime='333', callback_on_app_thread=True, business_dispatches=0, status='observed', tables=[budget_after])
            request = dict(
                command_id='cmd-qexpr',
                project_id='proj',
                field='quantity-expression',
                path='/0/0/0',
                value='1+2',
                evaluated_quantity='3',
                expected='2',
            )
            intent_id = 'intent.' + 'b' * 32
            ipc_file = runtime / 'ipc' / '01.json'
            ipc_file.write_text(json.dumps(dict(
                operation='material.edit',
                request=dict(
                    outer_intent_id=intent_id,
                    expected_target=dict(path='/0/0/0', column=4, material=quota_before, quota=budget_before['rows'][1]['values'], value='1+2'),
                ),
                receipt=dict(setter_accepted=True, business_dispatches=1),
            )), encoding='utf-8')
            meta = dict(workcopy_path=str(workcopy), session=asdict(CTX), owned_workcopy=True, keep_open=True,
                        provenance='explicit_user_selected_open_workcopy')
            with closing(Ledger(state)) as store:
                initialize_commands(store)
                store.register_project('proj', 'file-old', meta)
                preflight = store.put_evidence('proj', CTX.session_id, 'native_material_edit_preflight',
                                               dict(request=request, capture=cap_before, intent_id=intent_id))
                rec = dict(command_id='cmd-qexpr', status='armed_unknown', runtime=str(runtime),
                           preflight_evidence_id=preflight, ipc_records=[str(ipc_file)])
                store.db.execute(
                    'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                    ('cmd-qexpr', 'proj', digest(request), 'armed_unknown', encoded(rec), 1000),
                )
                store.db.commit()

            fake_bridge = Mock()
            fake_bridge.call.return_value = cap_after
            fake_desktop = Mock()
            fake_desktop.windows.return_value = [dict(hwnd=44, pid=22, owner=0, enabled=True, title=f'{workcopy.stem} - {workcopy.parent.resolve().as_posix()} - 广联达概算计价')]
            fake_desktop.process.return_value = dict(pid=22, created_filetime='333')
            with patch('gccp_foundation.application.native_material_edit.profile_path', return_value=root / 'p.json'), \
                 patch('gccp_foundation.application.native_material_edit.RuntimeProfile.load', return_value=Mock()), \
                 patch('gccp_foundation.application.native_material_edit.WindowsDesktop', return_value=fake_desktop), \
                 patch('gccp_foundation.application.native_material_edit.load_bridge', return_value=fake_bridge):
                out = reconcile_resource_edit(state, 'cmd-qexpr')
            self.assertEqual(out['status'], 'native_material_edit_verified_not_saved')
            self.assertEqual(out['material'][4], '1+2')
            self.assertEqual(out['material'][6], '3')
