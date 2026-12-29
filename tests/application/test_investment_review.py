from copy import deepcopy
from types import SimpleNamespace as NS
from decimal import Decimal
from gccp_foundation.application.native_transfer_evidence import verify_root
from unittest import TestCase

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_handoff_preflight import _verify_declared_measures, _check_plan
from gccp_foundation.application.native_investment_review import (
    investment_summary, HEADERS, BASES, CODES, ROOT)


def fixture():
    rows = []
    layout = [ROOT[0],('/0/0','','甲',''),('/0/1','','乙',''),('/0/2','A2','设备购置费','SBGZF'),*ROOT[1:]]
    for path, key, label, expr in layout:
        amount = {'甲':30,'乙':70}.get(label,{'A':100,'B':400,'D':500,'E':500,'':500}.get(key,0))
        parts = [amount if path.startswith('/0') else 0,0,0,amount if key=='B' else 0,amount]
        v = ['',key,label,expr,'0' if key=='C1_1' else '',*map(str,parts)]+['']*8
        rows.append(dict(depth=path.count('/')-1,row_path_session_only=path,values=v))
    bases = [dict(depth=0,row_path_session_only=f'/{i}',values=[k,name,
             str({'JAGCF':100,'JZGCF':100,'GCJSQTF':400}.get(k,0))]) for i,(k,name) in enumerate(CODES.items())]
    frame = dict(status='observed',callback_on_app_thread=True,business_dispatches=0,active_menu_actions=[],
                 navigation_inventory=dict(tabs=[dict(text='概算汇总',enabled=True,current=True)],
                     trees=[dict(complete=True,rows=[dict(path=['工程'],current=True)])]),
                 tables=[dict(complete=True,root_rows=6,headers=HEADERS,rows=rows),
                         dict(complete=True,root_rows=7,headers=BASES,rows=bases)])
    return frame,dict(region='BeiJing',file_type='1000',description='工程',overview='ProjectAmount=500')


class InvestmentTests(TestCase):
    def test_nonzero_other_fees(self):
        r=investment_summary(*fixture())
        self.assertTrue(r['summary_numeric_match'])
        self.assertEqual(r['amounts']['B'],'400')
        self.assertFalse(r['write'])

    def test_stale_overview_or_child_or_fee_basis(self):
        for case in ('meta','child','basis','subtotal'):
            f,m=fixture()
            if case=='meta':
                m['overview']='ProjectAmount=100'
            elif case=='child':
                f['tables'][0]['rows'][1]['values'][5:10]=['40','0','0','0','40']
            elif case=='basis':
                f['tables'][1]['rows'][5]['values'][2]='0'
            else:
                f['tables'][0]['rows'][-2]['values'][9]='0'
            with self.subTest(case=case):
                self.assertFalse(investment_summary(f,m)['summary_numeric_match'])

    def test_wrong_tree_or_duplicate_or_wrong_formula(self):
        for case in ('root','duplicate','formula','truncated','side_effect'):
            f,m=fixture()
            rows=f['tables'][0]['rows']
            if case=='root':m['description']='工程2'
            if case=='duplicate':rows[2]['values'][2]='甲'
            if case=='formula':rows[-1]['values'][3]='A'
            if case=='truncated':f['tables'][1]['complete']=False
            if case=='side_effect':f['business_dispatches']=1
            with self.subTest(case=case), self.assertRaises(Rejected):
                investment_summary(f,m)

    def test_handoff_project_plan_cannot_be_stripped_or_substituted(self):
        plan=dict(reserve='0',source='示例',confirmed=False,items=[])
        src=dict(format='LiteCost/work/1',units=[dict(name='a')],investment=plan)
        _check_plan(plan)
        _verify_declared_measures(src,deepcopy(src))
        for replacement in (None,dict(plan,reserve='1'),dict(plan,confirmed=True)):
            with self.assertRaises(Rejected):
                _verify_declared_measures(src,dict(src,investment=replacement))
        with self.assertRaises(Rejected):
            _check_plan(dict(plan,items=[dict(name='a',mode='fixed',value='1')]*2))

    def test_join_rejects_different_reopen_or_another_project_branch(self):
        f,m=fixture()
        f.update(pid=7,created_filetime='200')
        receipt=dict(status='ok',data=dict(business_dispatches=0,capabilities=dict(write=False),
                     sha256='a'*64,file_id='id',document='doc',capture=f,format=m))
        identity=dict(parent=f,file_id='id',document='doc')
        archive=NS(sha256='a'*64,rules=NS(calculate=lambda base:dict(values={k:Decimal(v) for k,v in
                       investment_summary(f,m)['amounts'].items()})))
        with self.assertRaises(Rejected):
            verify_root(receipt,archive,['工程','甲'],Decimal(30),identity)
        rows=f['tables'][0]['rows']
        del rows[2]
        rows[1]['values'][5]=rows[1]['values'][9]='100'
        rows[2]['row_path_session_only']='/0/1'
        result=verify_root(receipt,archive,['工程','甲'],Decimal(100),identity)
        self.assertTrue(result['summary_numeric_match'])
        with self.assertRaises(Rejected):
            verify_root(receipt,archive,['工程','甲'],Decimal(100),dict(identity,parent=dict(f,pid=8)))
