from contextlib import closing
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from gccp_foundation.application import native_quantity_batch as batch
from gccp_foundation.application.native_quantity_plan import quantity_plan
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_material_edit import batch_quantity_dispatch
from gccp_foundation.application.ports import SessionContext
from gccp_foundation.storage import Ledger


def row(path, values):
    return dict(row_path_session_only=path, depth=path.count('/')-1, values=values)


def capture(quantities=('1', '1', '1')):
    total = str(sum(Decimal(q)*2 for q in quantities))
    rows = [row(path, ['', kind, '测试', '', '', '', '0', '', total, '', '0', '', ''])
            for path, kind in [('/0', ''), ('/0/0', '部')]]
    for i, q in enumerate(quantities):
        path = f'/0/0/{i}'
        rows.append(row(path, ['3-1', '定', '示例', '个', q, '0', q, '2', str(Decimal(q)*2), '', '0', '', str(i)]))
        rows.append(row(path+'/0', ['A', '主', '材料', '个', '', '3', str(Decimal(q)*3),
                                    '1', str(Decimal(q)*3), '', '', '', '']))
    return dict(status='observed', pid=42, created_filetime='43', business_dispatches=0, callback_on_app_thread=True,
                tables=[dict(complete=True, headers=batch.HEADERS, model_id_session_only='4',
                             widget_id_session_only='5', rows=rows)])


class QuantityBatchTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ctx = SessionContext('project', 'session', 42, '43', 12, 'file', 'profile')
        with closing(Ledger(self.root)) as db:
            db.register_project('project', 'file', dict(session=asdict(self.ctx), initial_sha256='1'*64))
        self.enterContext(patch.object(batch, 'profile_path'))
        self.enterContext(patch.object(batch.RuntimeProfile, 'load'))
        self.enterContext(patch.object(batch, 'WindowsDesktop'))
        self.manager = self.enterContext(patch.object(batch, 'SessionManager')).return_value
        self.manager.inspect_saved_open_identity.return_value = dict(file_id='file')
        self.builder = self.enterContext(patch.object(batch, 'build_material_bridge'))
        self.bridge = self.builder.return_value
        self.bridge.records = []
        self.snapshot = dict(status='ok', data=capture())
        self.request = dict(items=[dict(path=f'/0/0/{i}', quota_code='3-1', expected='1', value=str(i+2))
                                   for i in range(3)])
        self.check = dict(capture(), checked_count=3, quantity_snapshot='quantity.check-batch')
        self.action = dict(business_dispatches=1, setter_accepted=True, callback_on_app_thread=True,
                           quantity_snapshot='material.edit')
        self.responses = [self.check, dict(capture(('2','1','1')), **self.action),
                          dict(capture(('2','3','1')), **self.action), dict(capture(('2','3','4')), **self.action),
                          capture(('2','3','4'))]
        self.bridge.call.side_effect = self.responses

    def execute(self, check=False):
        return batch.quantity_batch(self.root, self.root, 'project', 'test', self.snapshot, self.request, '2'*64,
                                    check_only=check)

    def commands(self):
        with closing(Ledger(self.root)) as db:
            return {r['command_id']: (r['phase'], json.loads(r['result']))
                    for r in db.db.execute('SELECT * FROM native_cli_commands')}

    def test_verified_rows_use_one_build_and_each_own_intent(self):
        result = self.execute()
        self.assertEqual(len(result['verified']), 3)
        calls = [c for c in self.bridge.call.call_args_list if c.args[0] == 'material.edit']
        self.assertEqual(len(calls), 3)
        self.assertEqual(len({c.args[1] for c in calls}), 3)
        self.assertEqual(calls[1].kwargs['expected_target']['quota'][8], '8')
        commands = self.commands()
        self.assertEqual(len(commands), 4)
        self.assertTrue(all(c[0]=='readback_verified' for c in commands.values()))
        with closing(Ledger(self.root)) as db:
            for call, key in zip(calls, result['child_ids'], strict=True):
                saved = commands[key][1]
                proof = db.read_evidence(saved['preflight_evidence_id'], 'project')['data']
                self.assertEqual(proof['intent_id'], call.args[1])
                self.assertEqual(proof['request']['command_id'], key)
                self.assertEqual(db.read_evidence(saved['evidence_id'])['data']['dispatch'],
                                 self.responses[calls.index(call)+1])
        self.assertEqual(self.execute()['new_business_dispatches'], 0)
        self.request['items'][0]['value'] = '9'
        with self.assertRaises(Rejected):
            self.execute()
        self.builder.assert_called_once()
        self.assertEqual(self.bridge.call.call_count, 5)
        self.assertEqual(self.bridge.call.call_args.args, ('inspect',))

    def test_read_only_check_builds_no_edit_intents(self):
        self.assertEqual(self.execute(True)['business_dispatches'], 0)
        self.assertEqual(self.commands(), {})
        self.assertEqual(self.bridge.call.call_count, 1)
        self.assertTrue(all(not step['intent'] for step in self.builder.call_args.kwargs['quantity_plan']))

    def test_bad_last_item_or_duplicate_prevents_any_build(self):
        valid = deepcopy(self.request['items'][-1])
        for override in [dict(path='/0/0/0'), dict(value='0'), dict(value='1+1'), dict(value='1'),
                         dict(expected='3'), dict(quota_code='wrong'), dict(field='name'), dict(value=5)]:
            self.request['items'][-1] = dict(valid, **override)
            with self.subTest(override=override), self.assertRaises(Rejected):
                self.execute()
        self.builder.assert_not_called()

    def test_reject_stale_snapshot_or_other_model(self):
        self.responses[0]['tables'][0]['rows'][-1]['values'][2] = 'changed'
        with self.assertRaisesRegex(Rejected, 'no longer matches'):
            self.execute()
        other = dict(capture(), checked_count=3, quantity_snapshot='quantity.check-batch')
        other['tables'][0]['model_id_session_only'] = '6'
        self.bridge.call.side_effect = [other]
        with self.assertRaisesRegex(Rejected, 'budget view'):
            self.execute()
        self.assertEqual(self.commands(), {})

    def test_unverified_check_stops_before_first_command(self):
        self.check['checked_count'] = 2
        with self.assertRaisesRegex(Rejected, 'every target'):
            self.execute()
        self.assertEqual(self.commands(), {})
        self.assertEqual(self.bridge.call.call_count, 1)

    def test_drift_after_event_loop_holds_last_step(self):
        self.responses[-1]['tables'][0]['rows'][0]['values'][8] = '1'
        with self.assertRaisesRegex(Rejected, '3/3'):
            self.execute()
        self.assertEqual(self.commands()['test.q03'][0], 'armed_unknown')
        self.assertEqual(len(self.commands()['test'][1]['verified']), 2)

    def test_combined_response_cannot_be_submitted_as_inspection(self):
        with self.assertRaises(Rejected):
            batch.budget_snapshot(self.responses[1])

    def test_missing_inline_marker_stops_without_retry(self):
        del self.responses[1]['quantity_snapshot']
        with self.assertRaisesRegex(Rejected, '1/3'):
            self.execute()
        self.assertEqual(self.bridge.call.call_count, 2)
        self.assertEqual(self.commands()['test.q01'][0], 'armed_unknown')

    def test_timeout_records_only_uncertain_step_never_advances_or_replays(self):
        self.responses[2] = TimeoutError('no response')
        with self.assertRaisesRegex(Rejected, '2/3'):
            self.execute()
        commands = self.commands()
        self.assertEqual(commands['test'][1]['active_command_id'], 'test.q02')
        self.assertEqual(commands['test.q01'][0], 'readback_verified')
        self.assertEqual(commands['test.q02'][0], 'armed_unknown')
        self.assertNotIn('test.q03', commands)
        with self.assertRaises(Rejected):
            self.execute()
        self.assertEqual(self.bridge.call.call_count, 3)

    def test_process_interruption_leaves_durable_prefix_and_active_intent(self):
        self.responses[2] = SystemExit()
        with self.assertRaises(SystemExit):
            self.execute()
        commands = self.commands()
        self.assertEqual(len(commands['test'][1]['verified']), 1)
        self.assertEqual(commands['test.q02'][0], 'armed_unknown')
        self.assertNotIn('test.q03', commands)

    def test_recover_only_original_native_receipt_after_client_exit(self):
        self.responses[2] = SystemExit()
        with self.assertRaises(SystemExit):
            self.execute()
        child = self.commands()['test.q02'][1]
        with closing(Ledger(self.root)) as db:
            data = db.read_evidence(child['preflight_evidence_id'], 'project')['data']
        runtime = Path(child['runtime'])
        (runtime / 'ipc').mkdir(parents=True)
        (runtime / 'build').mkdir()
        nonce = 'a'*32
        sent = dict(operation='material.edit', command_id='test', pid=42, created_filetime='43', nonce=nonce,
                    outer_intent_id=data['intent_id'], expected_target=self.bridge.call.call_args.kwargs['expected_target'])
        receipt = dict(self.action, pid=42, created_filetime='43', nonce=nonce, status='observed')
        record = dict(operation='material.edit', request=sent, receipt=receipt)
        (runtime/'ipc'/'step.result.json').write_text(json.dumps(record))
        (runtime/'build'/f'{nonce}.native.intent').write_text(json.dumps(sent))
        native = runtime/'build'/f'{nonce}.json'
        native.write_text(json.dumps(receipt))
        self.assertEqual(batch_quantity_dispatch(child, data, self.ctx), record)
        native.write_text('{}')
        with self.assertRaises(Rejected):
            batch_quantity_dispatch(child, data, self.ctx)
        native.write_text(json.dumps(receipt))
        (runtime/'ipc'/'duplicate.result.json').write_text(json.dumps(record))
        with self.assertRaises(Rejected):
            batch_quantity_dispatch(child, data, self.ctx)

    def test_quantity_validation_includes_supported_scale_and_rejects_unknown_multiplier(self):
        values = self.snapshot['data']['tables'][0]['rows'][2]['values']
        values[3:5] = ['100m2', '100']
        item = self.request['items'][0]
        item.update(expected='100', value='105')
        self.assertEqual(batch.review_items(self.snapshot, self.request)[1][0]['value'], '105')
        values[3] = '1000m2'
        with self.assertRaises(Rejected):
            self.execute()
        self.builder.assert_not_called()

    def test_oversized_batch_rejected_before_dispatch(self):
        self.request['items'] *= 7
        with self.assertRaisesRegex(Rejected, '1 to 20'):
            self.execute()
        self.builder.assert_not_called()

    def test_amount_child_parent_or_unrelated_row_drift_stops_before_second_write(self):
        for index, column in [(0,8), (1,8), (2,7), (2,8), (3,6), (3,8), (5,2)]:
            with self.subTest(index=index, column=column):
                rows = self.responses[1]['tables'][0]['rows']
                old = batch.rows(self.responses[0]['tables'][0])
                new = deepcopy(self.responses[1])
                new['tables'][0]['rows'][index]['values'][column] = '999'
                target = batch.review_items(self.snapshot, self.request)[1][0]
                request = dict(self.request['items'][0], batch_id='test')
                with self.assertRaises(Rejected):
                    batch.verify_quantity_readback(self.ctx, request, target, old, batch.rows(new['tables'][0]), new)
        rows[1]['values'][8] = '999'
        with self.assertRaisesRegex(Rejected, '1/3'):
            self.execute()
        self.assertEqual(self.bridge.call.call_count, 2)
        self.assertEqual(self.commands()['test.q01'][0], 'armed_unknown')

    def test_replaced_disk_file_rejected_before_build(self):
        self.manager.inspect_saved_open_identity.return_value = dict(file_id='different')
        with self.assertRaisesRegex(Rejected, 'replaced'):
            self.execute()
        self.builder.assert_not_called()
        self.manager.inspect_saved_open_identity.assert_called_once_with(self.ctx, '2'*64)

    def test_session_only_full_live_frames_accepted(self):
        frame = dict(schema='gccp.read-session.v1', status='ok', data=dict(
            op='inspect', source='live', business_dispatches=0, capture=self.snapshot['data']))
        self.assertEqual(batch.review_items(frame, self.request)[1], batch.review_items(self.snapshot, self.request)[1])
        for change in (dict(source='snapshot'), dict(op='query'), dict(op='changes'), dict(business_dispatches=1)):
            with self.assertRaises(Rejected):
                batch.review_items(dict(frame, data=dict(frame['data'], **change)), self.request)

    def audit(self):
        with patch.object(batch, 'batch_quantity_dispatch', side_effect=[
                dict(receipt=response) for response in self.responses[1:4]]):
            return batch.audit_quantity_batch(self.root, 'project', 'test', dict(status='ok', data=self.responses[-1]))

    def test_audit_proposes_inverse_without_dispatch_and_detects_tampered_evidence(self):
        parent = self.execute()
        proposal = self.audit()
        self.assertEqual(proposal['verified_steps'], 3)
        self.assertEqual(proposal['reverse_request']['items'], [
            dict(item, value=item['expected'], expected=item['value']) for item in self.request['items']])
        self.assertFalse(proposal['live_revalidated'])
        self.assertEqual(self.bridge.call.call_count, 5)
        (self.root / 'evidence' / (parent['verified'][1]['evidence_id'] + '.json')).write_text('{}')
        with self.assertRaisesRegex(ValueError, 'Immutable evidence'):
            self.audit()

    def test_offline_audit_needs_verified_parent_and_matching_final_budget(self):
        self.responses[2] = TimeoutError()
        with self.assertRaises(Rejected):
            self.execute()
        with self.assertRaises(Rejected):
            self.audit()

    def test_offline_audit_rejects_other_snapshot(self):
        self.execute()
        self.responses[-1] = capture()
        with self.assertRaises(Rejected):
            self.audit()

    def test_no_reverse_proposal_if_literal_cannot_roundtrip(self):
        for cap in [self.snapshot['data'], self.check]:
            cap['tables'][0]['rows'][2]['values'][4] = '1.00'
        self.request['items'][0]['expected'] = '1.00'
        self.execute()
        self.assertIsNone(self.audit()['reverse_request'])

    def plan(self, request=None):
        return dict(status='ok', data=quantity_plan(self.snapshot, request or self.request, 'project', '2'*64))

    def planned(self, plan, **kwargs):
        return batch.quantity_batch(self.root, self.root, 'project', 'test', self.snapshot, None, '2'*64,
                                    projection=plan, **kwargs)

    def test_recreated_budget_view_is_not_a_save_authorization(self):
        self.planned(self.plan())
        self.responses[-1]['tables'][0]['widget_id_session_only'] = 'new'
        with self.assertRaises(Rejected) as changed:
            self.audit()
        self.assertEqual(changed.exception.code, 'QUANTITY_VIEW_CHANGED')
        self.assertEqual(self.bridge.call.call_count, 5)

    def test_audit_uses_final_independent_readback_without_new_calls(self):
        plan = self.plan()
        with patch.object(batch, 'batch_quantity_dispatch', side_effect=[
                dict(receipt=response) for response in self.responses[1:4]]):
            result = self.planned(plan, audit=True)
        self.assertEqual(result['audit']['verified_steps'], 3)
        self.assertEqual(result['audit']['final_sha256'], result['budget_sha256'])
        self.assertEqual(self.bridge.call.call_count, 5)
        self.assertNotIn('audit', self.planned(plan, audit=True))

    def test_audit_failure_never_rearms_committed_rows(self):
        plan = self.plan()
        with patch.object(batch, 'audit_quantity_batch', side_effect=OSError('fixture')):
            with self.assertRaisesRegex(Rejected, 'already committed'):
                self.planned(plan, audit=True)
        self.assertEqual(self.commands()['test'][0], 'readback_verified')
        self.assertEqual(self.planned(plan, audit=True)['new_business_dispatches'], 0)
        self.assertEqual(self.bridge.call.call_count, 5)

    def test_check_only_cannot_audit(self):
        with self.assertRaises(Rejected):
            self.planned(self.plan(), check_only=True, audit=True)
        self.builder.assert_not_called()

    def test_projection_matches_every_verified_budget_and_audit(self):
        plan = self.plan()
        self.assertEqual(plan['data']['quota_delta'], '12')
        self.assertEqual(len(plan['data']['cells']), 17)
        self.assertEqual([s['budget_sha256'] for s in plan['data']['steps']],
                         [batch.budget_rows_sha256(c) for c in self.responses[1:4]])
        self.builder.assert_not_called()
        receipt = self.planned(plan)
        self.assertEqual(receipt['budget_sha256'], plan['data']['projected_sha256'])
        self.assertEqual(self.audit()['projection_sha256'], receipt['projection_sha256'])
        self.assertTrue(self.planned(plan)['receipt_only'])
        with self.assertRaises(Rejected):
            self.execute()

    def test_identity_must_be_unique_without_using_quantity(self):
        item = dict(section=['测试'], quota_code='3-1', unit='个', expected='1', value='2')
        self.snapshot['data']['tables'][0]['rows'][4]['values'][4] = '3'
        with self.assertRaisesRegex(Rejected, 'matched 3'):
            self.plan(dict(items=[item]))
        item.update(note='0', material='材料', name='示例')
        self.assertEqual(self.plan(dict(items=[item]))['data']['request']['items'][0], self.request['items'][0])
        for attrs in [dict(note='unknown'), dict(section=['测试','测试']), dict(material='料'),
                      dict(unit='吨'), dict(expected='2'), dict(extra='x')]:
            with self.assertRaises(Rejected):
                self.plan(dict(items=[dict(item, **attrs)]))
        self.builder.assert_not_called()

    def test_plan_tampering_prevents_build(self):
        for key in ('cells', 'steps', 'source', 'pid', 'disk', 'project_id', 'request', 'quota_delta'):
            plan = self.plan()
            plan['data'][key] = None
            with self.assertRaises(Rejected):
                self.planned(plan)
        self.builder.assert_not_called()

    def test_rounded_display_and_material_amount_are_projected(self):
        self.snapshot['data']['tables'][0]['rows'][2]['values'][3] = 'm'
        item = dict(self.request['items'][0], value='2.345')
        step = self.plan(dict(items=[item]))['data']['steps'][0]
        self.assertEqual([x['new'] for x in step['changes']][:5], ['2.345', '2.35', '4.7', '7.05', '7.05'])

    def test_projection_detects_unexpected_formatting_or_row_order(self):
        self.responses[1]['tables'][0]['rows'].reverse()
        with self.assertRaisesRegex(Rejected, '1/3'):
            self.planned(self.plan())
        self.assertEqual(self.bridge.call.call_count, 2)
        self.assertEqual(self.commands()['test.q01'][0], 'armed_unknown')

    def interrupt_and_reconcile(self, index, *, drift=False):
        accepted = self.responses[index]
        self.responses[index] = SystemExit()
        with self.assertRaises(SystemExit):
            self.planned(self.plan())
        self.responses[index] = accepted
        fresh = dict(accepted, business_dispatches=0)
        del fresh['setter_accepted'], fresh['quantity_snapshot']
        if drift:
            fresh = deepcopy(fresh)
            fresh['tables'][0]['rows'][0]['values'][8] = '999'
        key = f'test.q{index:02}'
        child = self.commands()[key][1]
        with closing(Ledger(self.root)) as db:
            pre = db.read_evidence(child['preflight_evidence_id'], 'project')['data']
            actual = batch.rows(fresh['tables'][0])[pre['request']['path']]['values']
            result = batch.reconcile_batch_step(db, self.ctx, child, pre, dict(receipt=accepted), fresh, actual)
            self.assertEqual(result['new_business_dispatches'], 0)
        return dict(status='ok', data=fresh)

    def test_reconciled_final_child_finishes_parent_and_audits(self):
        self.interrupt_and_reconcile(3)
        self.assertEqual(self.commands()['test'][0], 'readback_verified')
        self.assertEqual(self.audit()['verified_steps'], 3)
        self.assertEqual(self.bridge.call.call_count, 4)

    def test_settled_prefix_only_proposes_unstarted_and_inverse_in_separate_lists(self):
        snapshot = self.interrupt_and_reconcile(2)
        self.assertNotIn('test.q03', self.commands())
        self.assertIsNone(self.commands()['test'][1]['active_command_id'])
        with self.assertRaises(Rejected):
            batch.audit_quantity_batch(self.root, 'project', 'test', snapshot)
        with patch.object(batch, 'batch_quantity_dispatch', side_effect=[
                dict(receipt=response) for response in self.responses[1:3]]):
            result = batch.audit_quantity_batch(self.root, 'project', 'test', snapshot, allow_partial=True)
        self.assertEqual(result['status'], 'quantity_prefix_verified')
        self.assertEqual(result['remaining_request']['items'], self.request['items'][2:])
        self.assertEqual(len(result['reverse_request']['items']), 2)
        self.assertEqual(self.bridge.call.call_count, 3)

    def test_partial_never_hides_uncertain_step(self):
        with self.assertRaises(Rejected):
            self.interrupt_and_reconcile(1, drift=True)
        self.assertEqual(self.commands()['test.q01'][0], 'armed_unknown')
        with self.assertRaises(Rejected):
            batch.audit_quantity_batch(self.root, 'project', 'test', self.snapshot, allow_partial=True)

    def test_parent_update_failure_rolls_back_child_transition(self):
        with closing(Ledger(self.root)) as db:
            batch.initialize_commands(db)
            db.db.execute("CREATE TRIGGER stop_update BEFORE UPDATE ON native_cli_commands "
                          "WHEN NEW.phase='readback_verified' AND NEW.command_id='test' "
                          "BEGIN SELECT RAISE(ABORT, 'failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'failure'):
            self.interrupt_and_reconcile(3)
        self.assertEqual(self.commands()['test.q03'][0], 'armed_unknown')
