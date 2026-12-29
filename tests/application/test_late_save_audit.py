from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from gccp_foundation.application.native_cli import digest, Rejected
from gccp_foundation.application.native_save_audit import verify_pair, audit


class ReceiptTests(TestCase):
    def setUp(self):
        session = dict(pid=21,created_filetime='123',project_id='project.a')
        sig = digest(dict(operation='project-save',command_id='save1',project_id='project.a'))
        command = dict(command_id='save1',project_id='project.a',phase='armed_unknown',
                       request_digest=sig,created_ms=100)
        table = dict(headers=['工程量表达式'],complete=True,rows=[dict(row_path_session_only='/0',values=['1'])])
        common = dict(pid=21,created_filetime='123')
        pre = dict(common,nonce='check',status='observed',business_dispatches=0,callback_on_app_thread=True,
                   save_action_name='ToolbarSave',enabled_save_action_count=1,tables=[table],started_ms=96)
        late = dict(pre,nonce='saved',business_dispatches=1,started_ms=105,tables=[])
        proof = dict(sha256='a'*64,intent_id='intent.1',capture=pre)
        def record(op,nonce):
            req = dict(common,operation=op,nonce=nonce,command_id='save1',window_title='test - Project',
                       expires_ms=110,fingerprints={'app':'sha'})
            return dict(operation=op,replay_allowed=False,pid=21,request=req)
        check = dict(record('save.check','check'),receipt=pre)
        save = dict(record('save','saved'),error='PermissionError: busy')
        save['request']['outer_intent_id'] = 'intent.1'
        final = dict(deepcopy(pre),pid=42,created_filetime='125',started_ms=130)
        reopened = dict(status='ok',data=dict(business_dispatches=0,navigation=dict(selected_tab='预算书'),
                        sha256='b'*64,capture=final,host=dict(components=[dict(path='app',sha256='sha')])))
        self.args = [command,session,proof,[check,save],late,reopened,'b'*64,'test - ']

    def test_linked_batch_late_save_needs_original_complete_projection(self):
        from unittest.mock import patch
        from gccp_foundation.application.native_bootstrap import budget_rows_sha256
        args = deepcopy(self.args)
        for frame in (args[2]['capture'], args[5]['data']['capture']):
            tab = frame['tables'][0]
            tab['headers'] = ['编码','类别','名称','单位','工程量表达式']
            tab['rows'][0]['values'] = ['1-2','定','挖方','m3','1']
        args[2]['after_batch'] = 'qty-a'
        with self.assertRaises(Rejected):
            verify_pair(*args, state='ledger')
        args[0]['request_digest'] = digest(dict(operation='project-save', command_id='save1',
                                                 project_id='project.a', after_batch='qty-a'))
        with self.assertRaises(Rejected):
            verify_pair(*args)
        proof = dict(command_id='qty-a', disk_sha256='a'*64, status='quantity_evidence_verified',
                     final_sha256=budget_rows_sha256(args[2]['capture']), verified_steps=12,
                     projection_sha256='e'*64, business_dispatches=0, save_dispatches=0, remaining_request=None)
        with patch('gccp_foundation.application.native_quantity_batch.audit_quantity_batch') as audit_batch:
            audit_batch.return_value = proof
            result = verify_pair(*args, state='ledger')
            audit_batch.assert_called_once_with('ledger','project.a','qty-a',dict(status='ok',data=args[2]['capture']))
            self.assertEqual((result['after_batch'], result['verified_steps']), ('qty-a',12))
            self.assertEqual((result['new_dispatches'], result['ledger_updated'], result['retry_allowed']), (0,False,False))
            for field,value in [('command_id','wrong'),('status','quantity_prefix_verified'),
                                ('disk_sha256','f'*64),('final_sha256','b'*64),('verified_steps',0),
                                ('projection_sha256',''),('remaining_request',{}),('save_dispatches',1)]:
                audit_batch.return_value=dict(proof,**{field:value})
                with self.assertRaises(Rejected):
                    verify_pair(*args, state='ledger')
            args[2]['after_batch']='qty-b'
            with self.assertRaises(Rejected):
                verify_pair(*args,state='ledger')

    def test_only_correlates(self):
        prior = deepcopy(self.args)
        out = verify_pair(*self.args)
        self.assertEqual((out['new_dispatches'],out['ledger_updated'],out['retry_allowed']),(0,False,False))
        self.assertEqual(self.args, prior)

    def test_no_identity_or_replay_shortcuts(self):
        for field,value in [('pid',22),('created_filetime','124'),('business_dispatches',2),
                            ('business_dispatches',True),('nonce','other'),('started_ms',111),
                            ('callback_on_app_thread',False),('enabled_save_action_count',0)]:
            with self.subTest(field=field):
                a = deepcopy(self.args)
                a[4][field] = value
                with self.assertRaises(Rejected):verify_pair(*a)
        for field,value in [('command_id','other'),('operation','save.check'),('outer_intent_id','other')]:
            a = deepcopy(self.args)
            a[3][1]['request'][field] = value
            with self.assertRaises(Rejected):verify_pair(*a)

    def test_distinct_reopen_and_equal_projection(self):
        for mode in ('stale','same','snapshot','extra','phase','host'):
            a = deepcopy(self.args)
            data = a[5]['data']
            if mode=='stale':data['sha256']='c'*64
            if mode=='same':data['capture']['pid']=21
            if mode=='snapshot':data['capture']['tables'][0]['rows'][0]['values']=['2']
            if mode=='extra':a[3].append(a[3][-1])
            if mode=='phase':a[0]['phase']='readback_verified'
            if mode=='host':data['host']['components'][0]['sha256']='changed'
            with self.assertRaises(Rejected):verify_pair(*a)

    def test_missing_state_never_creates_ledger(self):
        import sqlite3
        with TemporaryDirectory() as tmp:
            with self.assertRaises(sqlite3.OperationalError):audit(tmp,'absent','no.json')
            self.assertEqual(list(Path(tmp).iterdir()),[])
