from pathlib import Path
from io import BytesIO, StringIO
import json
from gccp_foundation.application.native_read_session import run_session
from gccp_foundation.domain.json_values import loads
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from gccp_foundation.application import native_readonly as read
from gccp_foundation.application.native_cli import Rejected


class BudgetBatchTests(TestCase):
    paths = [['工程', '单位甲'], ['工程', '单位乙']]

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.work = self.root / 'example.gpb7'
        self.work.write_bytes(b'fixture')
        self.sha = read.file_sha256(self.work)
        self.build = self.enterContext(patch.object(read, 'compile_bridge'))
        self.enterContext(patch.object(read, 'document_format', return_value={}))
        self.enterContext(patch.object(read, 'profile_path', return_value=self.root / 'profile'))
        profile = Mock(profile_id='test')
        self.verify = profile.verify
        self.enterContext(patch.object(read.RuntimeProfile, 'load', return_value=profile))
        self.enterContext(patch.object(read, 'WindowsDesktop'))
        self.enterContext(patch.object(read, 'unique_window', return_value=(
            dict(hwnd=1, title='fixture'), dict(pid=2, created_filetime='3', executable='test'))))
        self.bridge = Mock(records=[])
        module = Mock()
        module.NativeBridge.return_value = self.bridge
        self.enterContext(patch.object(read.importlib.util, 'module_from_spec', return_value=module))
        self.enterContext(patch.object(read.importlib.util, 'spec_from_file_location', return_value=Mock()))

    def observe(self, **kwargs):
        return read.read_open(self.work, self.sha, self.root, **kwargs)

    def response(self, op, **kwargs):
        self.bridge.records.append(str(len(self.bridge.records)))
        if op == 'read.navigate':
            self.target = kwargs['expected_target']['unit_path']
            return dict(selected_path=self.target, application_selection_changed=True,
                        business_dispatches=0, callback_on_app_thread=True)
        self.assertEqual(op, 'inspect')
        tree = dict(complete=True, rows=[dict(current=True, path=self.target)])
        return dict(status='observed', pid=2, created_filetime='3', callback_on_app_thread=True, business_dispatches=0,
                    tables=[dict(complete=True, headers=list(read.BUDGET_HEADERS))],
                    navigation_inventory=dict(trees=[tree]))

    def test_batch_builds_once_and_certifies_each_path(self):
        self.bridge.call.side_effect = self.response
        result = self.observe(unit_budgets=self.paths)
        self.build.assert_called_once()
        self.assertEqual(self.verify.call_count, 3)
        self.assertFalse(result['capabilities']['write'])
        self.assertNotIn('capture', result)
        self.assertEqual([b['navigation']['selected_path'] for b in result['budgets']], self.paths)
        self.assertEqual([b['ipc_records'] for b in result['budgets']], [['0','1'], ['2','3']])

    def test_session_wire_compatible_with_strict_quantity_snapshot_loader(self):
        self.bridge.call.side_effect = self.response
        request = dict(id='a', op='unit-budget', unit_path=self.paths[0])
        output = StringIO()
        self.assertEqual(run_session(self.work, self.sha, self.root, BytesIO(json.dumps(request).encode()), output), 0)
        self.assertEqual(loads(output.getvalue())['data']['source'], 'live')

    def test_single_shape_is_unchanged(self):
        self.bridge.call.side_effect = self.response
        result = self.observe(unit_budget=self.paths[0])
        self.assertNotIn('budgets', result)
        self.assertTrue(result['capture']['tables'][0]['complete'])
        self.assertEqual(result['capabilities']['table_count'], 1)

    def test_compare_matches_inline_and_rechecks_changed_unit(self):
        self.verify.return_value = []
        def full(op, **kwargs):
            response = self.response(op, **kwargs)
            if op == 'inspect':
                model = response['tables'][0]
                model.update(headers=sorted(read.BUDGET_HEADERS), rows=[dict(depth=0, row_path_session_only='/0',
                              values=[self.target[-1]]+['']*5)])
            return response
        self.bridge.call.side_effect = full
        baseline = self.observe(unit_budgets=self.paths)
        reference = self.root / 'prior.json'
        reference.write_text(json.dumps(dict(status='ok', data=baseline)))
        self.bridge.records.clear()

        def inline(op, **kwargs):
            nav = full(op, **kwargs)
            if op == 'read.navigate':
                self.bridge.records.pop()
                cap = full('inspect')
                nav.update(cap, unit_budget_snapshot=True)
            if self.target == self.paths[1]:
                nav['tables'][0]['rows'][0]['values'][0]='changed'
            return nav

        self.bridge.call.side_effect = inline
        result = self.observe(compare_units=reference)
        self.assertEqual([x['comparison']['status'] for x in result['budgets']], ['unchanged','changed'])
        self.assertEqual([x['navigation']['readback'] for x in result['budgets']], ['inline_match','independent'])
        self.assertEqual(len(result['ipc_records']),3)
        self.assertEqual(result['budgets'][1]['comparison']['cells'][0]['new'], 'changed')

    def test_malformed_or_foreign_reference_rejected_before_navigation(self):
        reference = self.root / 'foreign.json'
        for obj in ({}, dict(status='ok', data=dict(document='other.gpb7', business_dispatches=0,
                                                     capabilities=dict(write=False)))):
            reference.write_text(json.dumps(obj))
            with self.assertRaises(Rejected):
                self.observe(compare_units=reference)
        self.build.assert_not_called()

    def test_invalid_final_path_or_duplicate_rejected_before_build(self):
        for paths in ([], self.paths * 2, [self.paths[0], '单位乙'], [['工程', '']], [['工程']],
                      [['工程', str(i)] for i in range(13)]):
            with self.subTest(paths=paths), self.assertRaises(Rejected):
                self.observe(unit_budgets=paths)
        with self.assertRaises(Rejected):
            self.observe(unit_budgets=self.paths, tab='预算书')
        self.build.assert_not_called()
        read.validate_unit_paths([['工程', str(i)] for i in range(12)])

    def test_changed_file_stops_before_next_navigation(self):
        def change(op, **kwargs):
            if op == 'inspect':
                self.work.write_bytes(b'swapped')
            return self.response(op, **kwargs)
        self.bridge.call.side_effect = change
        with self.assertRaisesRegex(Rejected, 'Unit 1'):
            self.observe(unit_budgets=self.paths)
        self.assertEqual(self.bridge.call.call_count, 2)

    def test_native_failure_identifies_unit_and_evidence_directory(self):
        self.bridge.call.side_effect = ValueError('readonly_tree_path_not_unique')
        with self.assertRaisesRegex(Rejected, 'Unit 1/2.*readonly_tree_path_not_unique.*read-') as caught:
            self.observe(unit_budgets=self.paths)
        self.assertEqual(caught.exception.code, 'READ_UNIT_OBSERVATION_FAILED')
        self.bridge.call.assert_called_once()

    def test_incomplete_secondary_table_on_second_unit_stops_batch(self):
        def incomplete(op, **kwargs):
            response = self.response(op, **kwargs)
            if op == 'inspect' and self.target == self.paths[1]:
                response['tables'].append(dict(complete=False, headers=[]))
            return response
        self.bridge.call.side_effect = incomplete
        with self.assertRaisesRegex(Rejected, 'Unit 2'):
            self.observe(unit_budgets=self.paths + [['工程', '单位丙']])
        self.assertEqual(self.bridge.call.call_count, 4)
