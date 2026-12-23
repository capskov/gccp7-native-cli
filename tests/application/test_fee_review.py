from copy import deepcopy
from unittest import TestCase
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_fee_review import compare_fee_review
from gccp_foundation.application.native_estimate_review import FEES


class FeeReviewTests(TestCase):
    def setUp(self):
        self.path=['工程','单项','管网']
        rows=[['1','A','费用甲','ZJF','','1.50','15','','',''],
              ['2','B','费用乙','RGF','','2','20','','','']]
        self.frame=dict(status='observed',callback_on_app_thread=True,business_dispatches=0,
                        navigation_inventory=dict(trees=[dict(complete=True,rows=[dict(path=self.path,current=True)])],
                           tabs=[dict(text='费用汇总',current=True,enabled=True)]),
                        tables=[dict(headers=FEES,complete=True,root_rows=2,rows=[
                         dict(values=row,depth=0,row_path_session_only=f'/{i}') for i,row in enumerate(rows)])])
        self.snapshot=dict(status='ok',data=dict(capture=self.frame))
        self.expected=dict(units=[dict(path=self.path,rows=[
            dict(code='A',name='费用甲',formula='ZJF',rate='1.5'),
            dict(code='B',name='费用乙',formula='ZJF',rate='3'),
            dict(code='C',name='缺项',formula='',rate='')])])

    def test_exact_formula_rate_and_missing_rows(self):
        out=compare_fee_review(self.snapshot,self.expected)
        self.assertEqual(out['difference_count'],2)
        self.assertEqual(out['units'][0]['differences'][0]['fields'],['formula','rate'])
        self.assertEqual(out['units'][0]['differences'][1]['kind'],'missing')
        self.assertFalse(out['native_rate_write_supported'])
        self.assertEqual(out['business_dispatches'],0)

    def test_duplicate_fee_and_wrong_unit_do_not_pass(self):
        f=self.frame['tables'][0]
        row=deepcopy(f['rows'][0]);row['row_path_session_only']='/2'
        f['rows'].append(row);f['root_rows']=3
        with self.assertRaises(Rejected):
            compare_fee_review(self.snapshot,self.expected)
        f['rows'].pop();f['root_rows']=2
        self.expected['units'][0]['path']=['工程','其他','管网']
        with self.assertRaises(Rejected):
            compare_fee_review(self.snapshot,self.expected)
