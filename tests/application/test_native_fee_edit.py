import copy
from decimal import Decimal,ROUND_HALF_UP
from unittest import TestCase
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_fee_edit import verify_fee_change,FORMULAS,rate
from gccp_foundation.application.native_estimate_review import FEES,BASES,NAMES,FORMULA


def model(headers,values):
    return dict(headers=headers,complete=True,root_rows=len(values),
                rows=[dict(depth=0,row_path_session_only=f'/{i}',values=row) for i,row in enumerate(values)])

def mock(rate_e):
    values={k:Decimal(x) for k,x in zip(('A','A1','A2','A3','B','C','D'),('1000','100','200','10','50','20','30'))}
    rates=dict(E=Decimal(rate_e),F=Decimal('6.3'),G=Decimal('7.3'),H=Decimal('6.5'),I=Decimal('9'))
    for k in 'EFGHI':
        base=sum(values[x] for x in ('A','B','C','D')+tuple('EFGH'[:'EFGHI'.index(k)]))
        if k in 'FGH':base-=values['A3']
        values[k]=(base*rates[k]/100).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
    values['']=sum(values[k] for k in 'ABCDEFGHI')
    rows=[[str(i),k,n,FORMULAS.get(k,FORMULA if k=='' else 'base'),
           'base',str(rates.get(k,0)),str(values[k].quantize(Decimal('.01'))),'category','','true']
          for i,(k,n) in enumerate(NAMES.items())]
    return dict(status='observed',callback_on_app_thread=True,business_dispatches=0,pid=2,created_filetime='3',
                active_menu_actions=[],tables=[model(FEES,rows),model(BASES,[['a','base','1000']])])

class FeeEdit(TestCase):
    def setUp(self):
        self.before=mock('2');self.after=mock('2.1')
        self.req=dict(code='E',name=NAMES['E'],formula=FORMULAS['E'],expected='2',value='2.1')
    def test_full_exact_chain(self):
        outcome=verify_fee_change(self.before,self.after,self.req)
        self.assertTrue(outcome['verified_calculation'])
        self.assertTrue(Decimal(outcome['amount_delta'])>0)
        self.assertIn('F',[d['code'] for d in outcome['changed_amounts']])
    def test_refuse_drift(self):
        for mutate in (lambda f:f.update(pid=3),
                       lambda f:f['tables'][0]['rows'][8]['values'].__setitem__(5,'7'),
                       lambda f:f['tables'][0]['rows'][7]['values'].__setitem__(6,'0'),
                       lambda f:f['tables'][0]['rows'][7]['values'].__setitem__(3,'A+B'),
                       lambda f:f['tables'][0]['rows'][0]['values'].__setitem__(6,'1100'),
                       lambda f:f['tables'][1]['rows'][0]['values'].__setitem__(0,'x')):
            a=copy.deepcopy(self.after);mutate(a)
            with self.assertRaises(Rejected):verify_fee_change(self.before,a,self.req)
    def test_rate_is_bounded(self):
        self.assertEqual(rate('2.1000'),Decimal('2.1'))
        for value in ('1e3','NaN','-1','101','1.12345'):
            with self.assertRaises(Rejected):rate(value)
