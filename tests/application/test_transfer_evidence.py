from copy import deepcopy
from unittest import TestCase
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_transfer_evidence import check_chain,tree
from gccp_foundation.application.native_handoff_preflight import _green_measure_issues


class EvidenceTests(TestCase):
    def test_same_command_then_new_process(self):
        saved=dict(status='native_project_save_verified',command_id='cmd',save_dispatches=1,ipc_records=[1,2,3])
        budget=dict(pid=9,created_filetime='200',tables=[])
        records=[]
        for op in ('save.check','save','inspect'):
            q=dict(operation=op,command_id='cmd',pid=3,created_filetime='100',nonce=op)
            c=dict(pid=3,created_filetime='100',nonce=op,status='observed',callback_on_app_thread=True,
                   business_dispatches=int(op=='save'),tables=[],save_action_name='ToolbarSave',enabled_save_action_count=1)
            records.append(dict(pid=3,operation=op,request=q,receipt=c))
        self.assertEqual(check_chain(saved,records,budget),3)
        for case in ('same','nonce','mixed','duplicate','unknown'):
            bad=deepcopy(records)
            b=deepcopy(budget)
            if case=='same':b['created_filetime']='100'
            if case=='nonce':bad[2]['receipt']['nonce']='other'
            if case=='mixed':bad[1]['request']['command_id']='wrong'
            if case=='duplicate':bad[0]['receipt']['business_dispatches']=1
            if case=='unknown':bad[1]['receipt']['status']='armed_unknown'
            with self.subTest(case=case), self.assertRaises(Rejected):
                check_chain(saved,bad,b)

    def test_tree_refuses_reparenting_or_duplicate(self):
        rows=[dict(depth=0,row_path_session_only='/0',values=['root']),
              dict(depth=1,row_path_session_only='/0/0',values=['leaf'])]
        f=dict(tables=[dict(headers=['name'],complete=True,root_rows=1,rows=rows)])
        self.assertEqual(len(tree(f,['name'])),2)
        for path in ('/1/0','/0/1','/0'):
            rows[1]['row_path_session_only']=path
            with self.assertRaises(Rejected):
                tree(f,['name'])

    def test_trial_rejects_wrong_basis_amount_or_fee_group(self):
        rates=[[1,dict(measure=0,expr='RGF+JXF',percent='1.5')]]
        basis=dict(mode='bj2025.green.v1',declared={},rates=rates,measure_labels={'0':'夜间施工增加费'},
                   measures=[[0,dict(kind=0,code=100,parent=None)]])
        fees=dict(confirmed=False,rates=rates,measures=[dict(id=0,name='夜间施工增加费',base='17779.2',amount='266.69')],
                  rows=[dict(code=k,amount=v) for k,v in [('A1','4206.3'),('A2','13572.9'),('B','0'),('C','0'),('D','266.69')]])
        unit=dict(name='unit',basis=basis,fee_checked=False,fees=fees)
        self.assertEqual(_green_measure_issues(unit)[0]['amount'],'266.69')
        for key in ('confirmed','base','amount','group'):
            bad=deepcopy(unit)
            if key=='confirmed':bad['fees']['confirmed']=True
            elif key=='group':bad['fees']['rows'][-1]['amount']='0'
            else:bad['fees']['measures'][0][key]='0'
            with self.subTest(case=key),self.assertRaises(Rejected):
                _green_measure_issues(bad)
