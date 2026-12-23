from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import asdict
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from gccp_foundation.application.native_cli import Rejected, main
from gccp_foundation.application.native_insert_audit import verify_insert
from gccp_foundation.application.native_lookup import (
    budget_matches, evidence_candidate,
    query_batch, query_single, verified_match,
)
from gccp_foundation.application.native_quantity_batch import HEADERS
from gccp_foundation.application.native_resource_scan import RESOURCE_HEADERS
from gccp_foundation.application.native_runtime import quota_trace_note
from gccp_foundation.application.ports import SessionContext
from gccp_foundation.application.vendor_catalog import candidate_groups


CTX = SessionContext('proj','session',22,'333',44,'file','profile')


def capture(*tables):
    return dict(pid=22, created_filetime='333', callback_on_app_thread=True,
                business_dispatches=0, status='observed', tables=list(tables))


class CandidateBatchTests(TestCase):
    def setUp(self):
        self.vendors, self.groups = candidate_groups([6618, 10019, 6613])
        rows = [dict(values=[code,name,'个','1',trade])
                for code, identities in self.groups['3-19'].items() for name,trade in identities]
        model = dict(headers=['编码','名称','单位','单价','专业'], complete=True, rows=rows)
        self.frame = dict(capture(model), query_windows=1, query_search_ready=True, query_close_ready=True,
                          query_text='3-19', candidate_library=self.vendors[0]['library'])
        self.data = dict(groups=self.groups, vendors=self.vendors, session=asdict(CTX),
                         frames={'3-19':self.frame}, runtime='path')

    def test_grouping_preserves_input_order_and_other_trades(self):
        self.assertEqual(list(self.groups), ['3-19'])
        self.assertEqual([v['vendor_id'] for v in self.vendors], [6618,10019,6613])
        self.assertEqual(len(self.groups['3-19']['3-194']), 3)
        for vendor in self.vendors:
            self.assertEqual(verified_match(vendor,self.data,CTX)['name'], vendor['name'])

    def test_invalid_ids_rejected_before_open(self):
        for ids in ([],[0],[True],[6613,6613],[999999],list(range(1,22))):
            with self.assertRaises(Rejected):
                candidate_groups(ids)

    def test_stale_partial_and_duplicate_candidates(self):
        rows = self.frame['tables'][0]['rows']
        original = deepcopy(rows)
        for invalid in ([],original[:-1],original + original[:1]):
            rows[:] = invalid
            with self.assertRaises(Rejected):
                verified_match(self.vendors[0],self.data,CTX)
        rows[:] = original
        for changes in (dict(query_text='3-18'),dict(query_windows=2),dict(business_dispatches=1),
                        dict(candidate_library='另一库'),dict(pid=23),dict(query_close_ready=False)):
            with self.assertRaises(Rejected):
                verified_match(self.vendors[0], dict(self.data, frames={'3-19':dict(self.frame,**changes)}),CTX)

    @patch('gccp_foundation.application.native_lookup.time.sleep')
    def test_delayed_refresh_only_polls_inspect(self, sleep):
        bridge = Mock(records=[])
        closed = dict(query_windows=0)
        bridge.call.side_effect = [{},self.frame,dict(query_text='3-19',business_dispatches=0),
                                   dict(self.frame,tables=[]),self.frame,self.frame,{},closed]
        frames, after = query_batch(bridge,self.groups,CTX)
        self.assertEqual(after,closed)
        self.assertEqual(frames['3-19'], self.frame)
        self.assertEqual([c.args[0] for c in bridge.call.call_args_list],
                         ['open','probe','search','inspect','inspect','inspect','close','probe'])

    @patch('gccp_foundation.application.native_lookup.time.sleep')
    def test_partial_keeps_only_completely_observed_group_and_closes(self, sleep):
        bridge = Mock(records=[])
        closed = dict(query_windows=0)
        missing = dict(self.frame, tables=[], query_text='1-1')
        bridge.call.side_effect = [{},self.frame,
                                   dict(query_text='1-1',business_dispatches=0),
                                   *([missing] * 8),
                                   dict(query_text='3-19',business_dispatches=0),self.frame,self.frame,{},closed]
        groups = {'1-1':{'1-1':[['样本','园林']]}, **self.groups}
        frames, after = query_batch(bridge,groups,CTX,allow_partial=True)
        self.assertEqual(list(frames), ['3-19'])
        self.assertEqual(after, closed)
        self.assertEqual([c.args[0] for c in bridge.call.call_args_list][-2:], ['close','probe'])

    @patch('gccp_foundation.application.native_lookup.time.sleep')
    def test_partial_still_rejects_changed_native_context(self, sleep):
        bridge = Mock(records=[])
        bridge.call.side_effect = [{},self.frame,dict(query_text='3-19',business_dispatches=0),
                                   dict(self.frame,pid=99),{},dict(query_windows=0)]
        with self.assertRaises(Rejected):
            query_batch(bridge,self.groups,CTX,allow_partial=True)
        self.assertEqual([c.args[0] for c in bridge.call.call_args_list][-2:], ['close','probe'])

    @patch('gccp_foundation.application.native_lookup.time.sleep')
    def test_single_exact_search_requires_second_matching_frame(self,sleep):
        bridge=Mock(records=[])
        closed=dict(query_windows=0)
        bridge.call.side_effect=[{},self.frame,dict(query_text='3-19',business_dispatches=0),
                                 dict(self.frame,tables=[]),self.frame,self.frame,{},closed]
        candidates,library,after=query_single(bridge,'3-19',self.vendors[0]['code'],CTX)
        self.assertTrue(candidates)
        self.assertEqual(library,self.vendors[0]['library'])
        self.assertEqual(after,closed)
        self.assertEqual([c.args[0] for c in bridge.call.call_args_list],
                         ['open','probe','search','inspect','inspect','inspect','close','probe'])

    def test_foreign_binding_and_changed_index(self):
        store = Mock()
        store.db.execute.return_value.fetchone.return_value = dict(metadata=json.dumps(dict(session=asdict(CTX))))
        store.read_evidence.return_value = dict(kind='quota_candidate_batch',session_id='session',data=self.data)
        v = self.vendors[0]
        self.assertEqual(evidence_candidate(store,'proj','ref',v), ('个','path'))
        with self.assertRaises(Rejected):
            evidence_candidate(store,'proj','ref',dict(v,index_sha256='changed'))
        self.data['session']['hwnd'] = 55
        with self.assertRaises(Rejected):
            evidence_candidate(store,'proj','ref',v)


class InsertAuditTests(TestCase):
    def setUp(self):
        def row(path, kind, name, amount, code='', quantity='', price='', content='', expression='', note=''):
            unit = '个' if code else ''
            return dict(row_path_session_only=path,depth=path.count('/')-1,
                        values=[code,kind,name,unit,expression,content,quantity,price,amount,'','','',note])
        def budget(*rows):
            return capture(dict(headers=HEADERS,complete=True,model_id_session_only='1',
                                widget_id_session_only='2',rows=list(rows)))
        path = '/0/0/0'
        root = row('/0','','整个项目','100')
        section = row('/0/0','部','甲','100')
        main = row(path+'/0','主','管','0','M','0','0','2')
        note = quota_trace_note('cmd')
        self.before = budget(root,section)
        self.zero = budget(root,section,row(path,'定','配件','0','3-1','0','3',note=note),main)
        quota = row(path,'定','配件','6','3-1','2','3',expression='2',note=note)
        self.final = budget(row('/0','','整个项目','106'),row('/0/0','部','甲','106'),quota,
                            row(path+'/0','主','管','0','M','4','0','2'))
        self.result = dict(target_path=path,quota=quota['values'],command_id='cmd')
        self.resources = dict(headers=RESOURCE_HEADERS,rows=[dict(row_path_session_only='/0',
            values=['M','主','管','','个','0','2','4','0','0','false','true','2'])])

    def audit(self):
        return verify_insert(CTX,self.before,self.zero,self.final,self.result,'2',self.resources)

    def test_post_commit_audit_error_never_repeats_execution(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as output, \
                patch('gccp_foundation.application.native_runtime.prepare_entry',
                      return_value=(Path(tmp)/'runtime.json',Path(tmp)/'request.json',{})), \
                patch('gccp_foundation.application.native_cli.execute', return_value=self.result) as execute, \
                patch('gccp_foundation.application.native_insert_audit.audit_insert',
                      side_effect=Rejected('MISMATCH','invalid evidence')):
            code = main(['quota-run','--command-id','cmd','--quantity','2','--project-id','proj',
                         '--state',tmp,'--runtime-root',tmp,'--inspector',tmp,'--parent-id','section',
                         '--vendor-id','6618','--no-save','--audit'])
            self.assertEqual(code,2)
            self.assertEqual(json.loads(output.getvalue())['error']['code'],'INSERT_COMMITTED_AUDIT_FAILED')
            execute.assert_called_once()

    def test_audit_rejects_save_before_preparing(self):
        with redirect_stdout(StringIO()) as output, patch('gccp_foundation.application.native_runtime.prepare_entry') as prepare:
            code = main(['quota-run','--command-id','cmd','--quantity','2','--project-id','proj',
                         '--state','.','--runtime-root','.','--inspector','.','--parent-id','section',
                         '--vendor-id','6618','--audit'])
            self.assertEqual(code,2)
            self.assertEqual(json.loads(output.getvalue())['error']['code'],'INSERT_AUDIT_INVALID')
            prepare.assert_not_called()

    def test_amounts_materials_and_zero_price(self):
        result = self.audit()
        self.assertEqual(result['budget_delta'],'6')
        self.assertEqual(result['resource_review']['review'][0]['flags'],['zero_price_with_quantity'])
        existing = budget_matches(self.final['tables'][0],[dict(code='3-1',name='配件',unit='个')])
        self.assertEqual(existing[0][0]['section'],['甲'])
        self.assertEqual(existing[0][0]['materials'][0][6],'4')

    def test_unrelated_amount_quantity_and_material_drift(self):
        rows = self.final['tables'][0]['rows']
        for r,col in [(0,8),(1,2),(2,6),(2,8),(3,6)]:
            saved = rows[r]['values'][col]
            rows[r]['values'][col] = '9'
            with self.assertRaises(Rejected):
                self.audit()
            rows[r]['values'][col] = saved
        self.resources['rows'][0]['values'][7] = '9'
        with self.assertRaises(Rejected):
            self.audit()
