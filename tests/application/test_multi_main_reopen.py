from copy import deepcopy
from tempfile import TemporaryDirectory
from pathlib import Path
import sqlite3
from unittest import TestCase
from gccp_foundation.application.native_bootstrap import budget_rows_sha256
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_multi_main import audit_reopened_insert, check_reopen


class MultiMainReopen(TestCase):
    def setUp(self):
        quota = ['A','定','安装','个','2','0','2','12','24','','0','','']
        mains = [[code,'主','资源','个','','1','2','5','10','','','',''] for code in ('X','X@1')]
        details = [dict(values=v[:3]+['',v[3],'0']+v[5:9]+['false','true','1']) for v in mains]
        rows = [dict(values=v) for v in [quota,*mains]]
        book = dict(headers=['','','','','工程量表达式'],complete=True,rows=rows,model_id_session_only='1',
                    current=dict(verified=True,model_session_id='1',row_path_session_only='/0/1',values=quota))
        resources = dict(headers=['','','','','单位'],complete=True,rows=details)
        frame = dict(pid=11,created_filetime='50',started_ms=10,status='observed',
                     callback_on_app_thread=True,business_dispatches=0,tables=[book,resources])
        audit = dict(after_sha256=budget_rows_sha256(frame),target_path='/0/1',section=['S'],
                     resources=resources,main_materials=mains,command_id='insert')
        pre = dict(capture=frame,sha256='before')
        post = dict(capture=dict(frame,started_ms=20),sha256='saved',preflight_evidence_id='P',
                    dispatch=dict(frame,started_ms=15,business_dispatches=1,save_action_name='ToolbarSave',
                                  enabled_save_action_count=1))
        save = dict(status='native_project_save_verified',save_dispatches=1,budget_rows=3,command_id='save',
                    sha256='saved',path='test.GPB7',preflight_evidence_id='P')
        again = dict(deepcopy(frame),pid=12,created_filetime='60',started_ms=30)
        budget = dict(capture=again,document='test.GPB7',sha256='saved',business_dispatches=0,
                      navigation=dict(selected_path=['分项'],selected_tab='预算书'))
        self.args = [audit,dict(quota=quota),pre,post,save,budget,deepcopy(again)]

    def test_match_without_price_authority(self):
        a = check_reopen(*self.args)
        self.assertEqual(a['new_dispatches'],0)
        self.assertFalse(a['independent_price_verified'])

    def test_reject_wrong_evidence(self):
        for mode in ('wrong','same','duplicate','rate','side','save','time','selected'):
            a = deepcopy(self.args)
            if mode=='wrong':a[5]['sha256']='bad'
            if mode=='same':a[5]['capture']['pid']=11
            if mode=='duplicate':a[0]['main_materials'][0][0]='X@1'
            if mode=='rate':a[6]['tables'][1]['rows'][0]['values'][8]='0'
            if mode=='side':a[5]['capture']['tables'][0]['rows'][0]['values'][0]='B'
            if mode=='save':a[3]['dispatch']['business_dispatches']=2
            if mode=='time':a[6]['started_ms']=19
            if mode=='selected':a[6]['tables'][0]['current']['verified']=False
            with self.subTest(mode=mode),self.assertRaises(Rejected):check_reopen(*a)

    def test_no_ledger_creation(self):
        with TemporaryDirectory() as state:
            with self.assertRaises(sqlite3.OperationalError):
                audit_reopened_insert(state,'a','b','one','two')
            self.assertEqual(list(Path(state).iterdir()),[])
