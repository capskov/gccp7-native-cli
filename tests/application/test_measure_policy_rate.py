from unittest import TestCase
from copy import deepcopy
from decimal import Decimal
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_measure_edit import HEADERS,verify_delta
from gccp_foundation.application.native_fee_policy import HEADERS as PH,verify_policy

def model(headers,rows):
    return dict(headers=headers,complete=True,root_rows=len(rows),rows=rows)

def frame(table):
    return dict(status='observed',callback_on_app_thread=True,business_dispatches=0,pid=4,created_filetime='5',tables=[table])

def measures(new=False):
    root=['','', 'root','','','','0','', '60' if new else '59','','','0','','','','']
    leaf=['1','','安全生产费','项','RGF+JXF','6' if new else '5.9','1','60' if new else '59',
          '60' if new else '59','59','','0','','','','']
    return frame(model(HEADERS,[dict(depth=0,row_path_session_only='/0',values=root),
                                 dict(depth=1,row_path_session_only='/0/0',values=leaf)]))

class MeasurePolicyTest(TestCase):
    def test_verified_actual_measure_amount(self):
        req=dict(path='/0/0',name='安全生产费',formula='RGF+JXF',expected='5.9',value='6')
        a,b=measures(),measures(True)
        self.assertEqual(verify_delta(a,b,req,Decimal('1000'))['delta'],'1')
        for index,value in ((4,'wrong'),(8,'60.01'),(15,'unrelated')):
            x=deepcopy(b);x['tables'][0]['rows'][1]['values'][index]=value
            with self.assertRaises(Rejected):verify_delta(a,x,req,Decimal('1000'))
    def test_policy_is_separate_and_exact(self):
        a=['市政工程','五环路以外','市政道路、桥梁、管道工程','2','6.3','7.3','6.5','5.9','4.37','6.22','10.49','1.7']
        b=a.copy();b[7]='6'
        def wrap(v):
            return frame(model(PH,[dict(depth=0,row_path_session_only='/0',values=v)]))
        req=dict(field=PH[7],policy_identity=a[:3],expected='5.9',value='6')
        self.assertTrue(verify_policy(wrap(a),wrap(b),req)['measures_followup_required'])
        b[8]='5'
        with self.assertRaises(Rejected):verify_policy(wrap(a),wrap(b),req)
