from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from gccp_foundation.application import native_price as price
from gccp_foundation.application.native_cli import Rejected, digest, encoded, initialize_commands
from gccp_foundation.application.ports import SessionContext
from gccp_foundation.storage import Ledger


class PriceReconciliationTests(TestCase):
    """Real temporary ledger and native evidence layout, no live application."""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ctx = SessionContext('project', 'session', 123, '456', 8, 'file', 'test')
        self.row = ['001', '材', '管', 'DN80', 'm', '2', '0', '0', '', 'false', 'true'] + [''] * 7
        self.item = dict(target=self.row[:5], price='5', source='审核价', quote=dict(ex_tax='5', incl_tax='6'))
        self.request = dict(operation='price.direct', command_id='batch', pid=123, created_filetime='456',
                            outer_intent_id='intent.' + 'a'*32, nonce='b'*32,
                            expected_target=dict(row=self.row, price='5', source='审核价', replace=False))
        self.receipt = dict(status='observed', error='', business_dispatches=1, callback_on_app_thread=True,
                            pid=123, created_filetime='456', nonce='b'*32, setter_accepted=True, source_readback='自行询价')
        self.record = dict(operation='price.direct', pid=123, request=self.request, receipt=self.receipt)
        self.build = self.root / 'build'
        self.build.mkdir()
        self.intent = self.build / ('b'*32 + '.native.intent')
        self.response = self.build / ('b'*32 + '.json')
        self.client = self.root / 'result.json'
        self.live = Mock()
        self.live.call.return_value = self.capture(['5', '10', '自行询价'])
        self.load = self.enterContext(patch.object(price, 'load_bridge', return_value=self.live))
        self.compile = self.enterContext(patch.object(price, 'build_price_bridge'))
        self.enterContext(patch.object(price, 'WindowsDesktop'))
        self.enterContext(patch.object(price, 'profile_path'))
        self.enterContext(patch.object(price.RuntimeProfile, 'load'))
        manager = self.enterContext(patch.object(price, 'SessionManager')).return_value
        manager.inspect_saved_open_identity.return_value = dict(sha256='a'*64)
        manager.validate_session.return_value = {}

    def capture(self, values):
        row = self.row.copy()
        row[6:9] = values
        return dict(pid=123, created_filetime='456', callback_on_app_thread=True,
                    tables=[dict(headers=price.SUMMARY_HEADERS, complete=True, rows=[dict(values=row)])])

    def arm(self, *, direct=True, error='interrupted'):
        self.intent.write_text(encoded(self.request), encoding='utf-8')
        self.response.write_text(encoded(self.receipt), encoding='utf-8')
        self.client.write_text(encoded(self.record), encoding='utf-8')
        with closing(Ledger(self.root)) as db:
            initialize_commands(db)
            db.register_project('project', 'file', dict(session=asdict(self.ctx), workcopy_path=str(self.client)))
            before = dict(requests=[self.item], identities=[self.row[:6]], intent_id='intent.' + 'a'*32,
                          capture=self.capture(['0', '0', '']))
            if direct is not None:
                before['native_direct'] = direct
            proof = db.put_evidence('project', 'session', 'native_price_batch_preflight', before)
            result = dict(command_id='batch', preflight_evidence_id=proof, runtime=str(self.root),
                          ipc_records=[str(self.client)], error=error)
            db.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                          ('batch', 'project', digest(dict(project_id='project', items=[self.item])),
                           'armed_unknown', encoded(result), 1))

    def assert_pending(self):
        with closing(Ledger(self.root)) as db:
            self.assertEqual(db.db.execute('SELECT phase FROM native_cli_commands').fetchone()[0], 'armed_unknown')

    def test_legacy_direct_and_duplicate_receipt_without_new_build(self):
        self.arm(direct=None)
        result = price.reconcile_price(self.root, 'batch')
        self.assertTrue(result['quote_source_retained_in_evidence'])
        self.assertEqual(result['items'][0]['source'], '自行询价')
        self.live.call.assert_called_once_with('inspect')
        replay = price.price_command(self.root, self.root, 'project', operation='apply', command_id='batch',
                                     items=[self.item], native_direct=True)
        self.assertTrue(replay['receipt_only'])
        self.compile.assert_not_called()

    def test_other_intent_rejected_even_when_all_copies_agree(self):
        self.request['outer_intent_id'] = 'intent.' + 'f'*32
        self.arm(direct=None)
        with self.assertRaises(Rejected):
            price.reconcile_price(self.root, 'batch')
        self.load.assert_not_called()
        self.assert_pending()

    def test_other_target_rejected_before_bridge(self):
        self.request['expected_target']['price'] = '7'
        self.arm()
        with self.assertRaises(Rejected):
            price.reconcile_price(self.root, 'batch')
        self.load.assert_not_called()
        self.assert_pending()

    def test_native_files_must_be_present_and_equal(self):
        self.arm()
        self.response.write_text('{}')
        with self.assertRaises(Rejected):
            price.reconcile_price(self.root, 'batch')
        self.intent.unlink()
        with self.assertRaises(Rejected):
            price.reconcile_price(self.root, 'batch')
        self.load.assert_not_called()
        self.assert_pending()

    def test_direct_is_never_an_assistant_confirmation(self):
        self.arm()
        with self.assertRaises(Rejected) as caught:
            price.reconcile_price(self.root, 'batch', confirm_staged=True)
        self.assertEqual(caught.exception.code, 'PRICE_COMMIT_ALREADY_ARMED')
        self.load.assert_not_called()
        self.assert_pending()

    def test_blocked_setter_needs_corresponding_native_error(self):
        self.arm(error='Native request blocked: direct_price_setter_rejected')
        with self.assertRaises(Rejected):
            price.reconcile_price(self.root, 'batch')
        self.assert_pending()

    def test_verified_blocked_setter_still_requires_full_summary(self):
        self.receipt.update(status='blocked', error='direct_price_index_changed')
        self.arm(error='Native request blocked: direct_price_index_changed')
        self.live.call.return_value = self.capture(['5', '8', '自行询价'])
        with self.assertRaises(ValueError):
            price.reconcile_price(self.root, 'batch')
        self.assert_pending()
        self.live.call.return_value = self.capture(['5', '10', '自行询价'])
        result = price.reconcile_price(self.root, 'batch')
        self.assertEqual(len(result['items']), 1)

    def test_confirmation_needs_original_assistant_selection(self):
        self.record = dict(operation='inspect')
        self.arm(direct=False)
        with self.assertRaisesRegex(Rejected, 'assistant selections'):
            price.reconcile_price(self.root, 'batch', confirm_staged=True)
        self.load.assert_not_called()
        self.assert_pending()

    def test_exact_staged_assistant_selection_allows_one_confirmation(self):
        self.record = dict(operation='price.select', request=dict(
            operation='price.select', pid=123, created_filetime='456', command_id='batch',
            expected_target=dict(row=self.row, replace=False)))
        self.arm(direct=False)
        self.live.call.side_effect = [self.capture(['5', '0', '审核价']), dict(modal='确认'), {}, {}, {},
                                      self.capture(['5', '10', '审核价'])]
        result = price.reconcile_price(self.root, 'batch', confirm_staged=True)
        self.assertEqual(result['status'], 'native_price_batch_verified_not_saved')
        self.assertEqual([c.args[0] for c in self.live.call.call_args_list].count('price.confirm'), 1)
        with self.assertRaises(Rejected):
            price.reconcile_price(self.root, 'batch', confirm_staged=True)

    def test_confirmation_intent_survives_client_exit(self):
        with closing(Ledger(self.root)) as db:
            db.register_project('project', 'file', dict(session=asdict(self.ctx), workcopy_path=str(self.client)))
        bridge = self.compile.return_value
        bridge.call.side_effect = [self.capture(['0', '0', '']), dict(price_editable=True, source_editable=True),
                                   self.capture(['5', '0', '审核价']), dict(modal='确认'), SystemExit()]
        with patch.object(price, 'assistant_link'), patch.object(price, 'send_assistant_quote'), self.assertRaises(SystemExit):
            price.price_command(self.root, self.root, 'project', operation='apply', command_id='batch', items=[self.item])
        self.assertEqual(bridge.call.call_args.args[0], 'price.confirm')
        self.assert_pending()
        with closing(Ledger(self.root)) as db:
            result = json.loads(db.db.execute('SELECT result FROM native_cli_commands').fetchone()[0])
            self.assertEqual(result['confirmation_runtime'], result['runtime'])

    def test_missing_target_never_certified(self):
        derived = self.row.copy()
        derived[2:7] = ['其他材料', '占1%', '元', '2', '1']
        key = tuple(derived[:6])
        with self.assertRaises(ValueError):
            price.verify_price_batch({key: derived}, {key: derived}, {key: ('5', '审核价')})
