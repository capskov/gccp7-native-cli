"""Unit budget read receipts are inputs to offline projection only."""
import json
from unittest import TestCase
from gccp_foundation.application.native_quantity_plan import load_plan_snapshot, Rejected
from gccp_foundation.domain.errors import ContractError


class QuantitySnapshotTest(TestCase):
    def setUp(self):
        path = ['root', 'group', 'unit']
        self.sha = 'c' * 64
        self.frame = dict(status='observed', pid=2, created_filetime=5, business_dispatches=0,
                          callback_on_app_thread=True, active_menu_actions=[],
                          navigation_inventory=dict(
                              trees=[dict(complete=True, rows=[dict(current=True, path=path)])],
                              tabs=[dict(text='预算书', enabled=True, current=True)]))
        doc = dict(description='root', sha256=self.sha, file_id='k', workcopy_path='copy')
        self.data = dict(capture=self.frame, navigation=dict(selected_path=path, selected_tab='预算书'),
                         target_identity=dict(document=doc, window=dict(pid=2),
                                              process=dict(pid=2, created_filetime=5)),
                         entry_contract_version='gccp.entry-identity.v1', capabilities=dict(write=False),
                         business_dispatches=0, sha256=self.sha, file_id='k', document='copy',
                         timing_ms=dict(file_host_identity=0.1, bridge_prepare=3.5, total=5,
                                        view_navigation_and_snapshot=1, identity_and_schema_readback=0.4))
        self.receipt = dict(schema='gccp.native-cli.v0.1', status='ok', data=self.data)

    def read(self):
        return load_plan_snapshot(json.dumps(self.receipt), self.sha)

    def test_timing_removed_only(self):
        self.assertEqual(self.read(), dict(status='ok', data=self.frame))
        self.assertEqual(load_plan_snapshot('{"amount":"2.12"}', self.sha), {'amount':'2.12'})

    def test_strict_business_fields(self):
        for text in ['{"k":1,"k":1}', '{"qty":1.1}', '{"qty":NaN}']:
            with self.assertRaises((Rejected, ContractError)):
                load_plan_snapshot(text, self.sha)
        self.frame['qty'] = 0.1
        with self.assertRaises((Rejected, ContractError)):
            self.read()

    def test_not_a_live_write_or_cross_session(self):
        for obj, key, value in [
                (self.data, 'sha256', 'f'*64), (self.frame, 'pid', 7),
                (self.frame, 'created_filetime', 4), (self.data, 'file_id', 'changed'),
                (self.data['capabilities'], 'write', True), (self.frame, 'business_dispatches', True),
                (self.data['timing_ms'], 'total', -1), (self.data['timing_ms'], 'total', True),
                (self.data['timing_ms'], 'total', float('inf')),
                (self.frame['navigation_inventory']['tabs'][0], 'current', False),
                (self.data['navigation'], 'selected_path', ['root','group','sibling'])]:
            old, obj[key] = obj[key], value
            with self.subTest(key=key), self.assertRaises(Rejected):
                self.read()
            obj[key] = old
        self.data['timing_ms']['amount'] = 0.01
        with self.assertRaises(Rejected):
            self.read()
