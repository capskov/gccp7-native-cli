from dataclasses import asdict
from unittest import TestCase
from unittest.mock import Mock, patch

from gccp_foundation.application.native_cli import Rejected, digest, execute
from gccp_foundation.application.native_section_run import review_rows, section_status, view_key, verify_live
from gccp_foundation.application.native_quantity_batch import HEADERS
from gccp_foundation.application.ports import SessionContext


class SectionTests(TestCase):
    def setUp(self):
        self.ctx = SessionContext('project','session',2,'3',4,'file','profile')
        def row(path,name,kind='',code=''):
            return dict(row_path_session_only=path,depth=path.count('/')-1,
                        values=[code,kind,name,'个']+['']*9)
        rows = [row('/0','整个项目'),row('/0/0','甲','部'),row('/0/0/0','原项','定','1-1'),
                row('/0/1','乙','部'),row('/0/1/0','原项','定','2-2')]
        table = dict(headers=HEADERS,complete=True,model_id_session_only='M',widget_id_session_only='W',
                     current=dict(rows[-1],verified=True),rows=rows)
        self.cap = dict(tables=[table],business_dispatches=0,status='observed',callback_on_app_thread=True,
                        pid=2,created_filetime='3')
        self.guard = dict(session=asdict(self.ctx),view=view_key(self.cap),disk='a'*64)

    @patch('gccp_foundation.application.native_section_run.verified_match')
    def test_revisit_section_tracks_each_tail_and_duplicate_scope(self,match):
        match.return_value=dict(code='3-1',name='管件',specialty='管网',unit='个')
        def review(items):
            return review_rows(items,None,'cmd',{1:'entry'},dict(vendors=['entry']),self.ctx,self.cap)
        a=dict(section=['甲'],vendor_id=1,expect_unit='个',quantity='3',item_label='用途')
        b=dict(a,section=['乙'])
        rows=review([a,b,dict(a,item_label='另一个用途')])
        self.assertEqual([r['path'] for r in rows],['/0/0/1','/0/1/1','/0/0/2'])
        for bad in (a,dict(b,section='乙'),dict(b,section=['不存在']),dict(b,quantity='0'),
                    dict(b,expect_unit='台'),dict(b,item_label='[CLI:abc]')):
            with self.assertRaises(Rejected):
                review([a,bad])
        self.cap['tables'][0]['rows'][2]['row_path_session_only']='/0/0/3'
        with self.assertRaises(Rejected):
            review([a])

    def test_manifest_cannot_execute_a_section_child_alone(self):
        request=dict(section_guard=dict(plan_sha256='s'))
        with patch('gccp_foundation.application.native_cli.runtime_config',return_value=(
                dict(approved_request=request),None)), self.assertRaisesRegex(Rejected,'separately'):
            execute(None,None,None,request)

    def test_same_values_new_view_or_disk_stops(self):
        manager=Mock()
        manager.inspect_saved_open_identity.return_value=dict(file_id='file')
        verify_live(manager,self.ctx,self.guard,self.cap)
        manager.inspect_saved_open_identity.return_value=dict(file_id='other')
        with self.assertRaises(Rejected):
            verify_live(manager,self.ctx,self.guard,self.cap)
        manager.inspect_saved_open_identity.return_value=dict(file_id='file')
        self.cap['tables'][0]['widget_id_session_only']='new'
        with self.assertRaises(Rejected):
            verify_live(manager,self.ctx,self.guard,self.cap)

    def test_derived_usage_preserves_legacy_receipts_and_rejects_changed_aggregates(self):
        from gccp_foundation.application.native_resource_scan import summarize
        key='cmd.i01'
        plan=dict(command_id='cmd',project_id='project',scope=self.guard,items=[dict(command_id=key)])
        store=Mock()
        store.read_evidence.return_value=dict(kind='section_insert_plan',session_id='session',
                                              data=dict(plan=plan,capture=self.cap))
        store.db.execute.return_value.fetchone.return_value=dict(project_id='project',phase='readback_verified')
        step=dict(after_sha256='end',budget_delta='6',evidence_id='e')
        values=['A','主','管件','DN100','个','0','1','1','6','6','false','true','2']
        detail=dict(path='/0/1',rows=[dict(row_path_session_only='/0',values=values)])
        old=summarize([detail])
        self.assertNotIn('main_usage_review',old)
        parent=dict(command_id='cmd',project_id='project',kind='section_insert',
                    status='native_section_insert_verified_not_saved',child_ids=[key],active_command_id=None,
                    verified=[step],save_dispatches=0,plan_sha256=digest(plan),plan_evidence_id='ref',
                    budget_sha256='end',evidence_id='e',budget_delta='6',resource_review=old)
        command=dict(command_id='cmd',project_id='project',phase='readback_verified',request_digest=digest(plan),
                     result=parent)
        with patch('gccp_foundation.application.native_section_run.checked_step',return_value=(step,None,detail)):
            audit=section_status(store,command)
            self.assertEqual(audit['main_usage_review'][0]['status'],'different')
            self.assertNotIn('main_usage_review',parent['resource_review'])
            old['identity_count']=99
            with self.assertRaisesRegex(Rejected,'Aggregate receipt mismatch'):
                section_status(store,command)

    def test_crash_after_child_commit_exposes_prefix_without_replay(self):
        keys=['cmd.i01','cmd.i02']
        plan=dict(command_id='cmd',project_id='project',scope=self.guard,items=[dict(command_id=k) for k in keys])
        store=Mock()
        store.read_evidence.return_value=dict(kind='section_insert_plan',session_id='session',
                                              data=dict(plan=plan,capture=self.cap))
        parent=dict(command_id='cmd',project_id='project',kind='section_insert',status='section_insert_incomplete',
                    child_ids=keys,active_command_id=keys[0],verified=[],save_dispatches=0,
                    plan_sha256=digest(plan),plan_evidence_id='ref')
        command=dict(command_id='cmd',project_id='project',phase='batch_progress',request_digest=digest(plan),
                     result=parent)
        receipt=dict(project_id='project',phase='readback_verified')
        steps=store.db.execute.return_value.fetchone
        steps.side_effect=[receipt,None]
        with patch('gccp_foundation.application.native_section_run.checked_step',return_value=(
                dict(after_sha256='end',budget_delta='6'),None,dict(rows=[]))):
            audit=section_status(store,command)
            self.assertFalse(audit['complete'])
            self.assertEqual(audit['budget_delta'],'6')
            self.assertEqual(audit['child_phases'][keys[1]],'not_started')
            for states in ([None,receipt],[receipt,dict(receipt,phase='armed_unknown')]):
                steps.side_effect=states
                with self.assertRaises(Rejected):
                    section_status(store,command)
            steps.side_effect=[receipt,None]
            with self.assertRaises(Rejected):
                section_status(store,dict(command,phase='readback_verified'))
