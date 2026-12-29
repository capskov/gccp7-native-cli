from unittest import TestCase
from copy import deepcopy
from gccp_foundation.application import native_fee_edit as edit
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_investment_review import investment_summary
from test_investment_review import fixture
from test_expense_selection_098 import capture, snapshot


class RootChanges(TestCase):
    def test_real_percent_not_displayed_zero(self):
        rows=snapshot()
        path='/0/9/1'
        req=dict(cell=dict(mode='percent',rows=deepcopy(rows)))
        rows[path][7]='0.37'
        rows[path][8]='0.37'
        rows[path][12]='(建筑安装工程费+设备购置费)*0.37%'
        rows['/0'][8]='303.37'
        rows['/0/9'][8]='202.37'
        self.assertEqual(edit.verify_project_edit(req,capture(rows))['amount_delta'],'-100.63')
        for c,v in [(7,'0'),(8,'0'),(12,edit.EXP_RULE),(10,'false')]:
            wrong=deepcopy(rows)
            wrong[path][c]=v
            with self.assertRaises(Rejected):
                edit.verify_project_edit(req,capture(wrong))

    def test_unchanged_line_when_enabled(self):
        rows=snapshot()
        original=deepcopy(rows)
        original['/0/9/1'][10]='false'
        original['/0/9'][8]='202'
        original['/0'][8]='303'
        req=dict(cell=dict(mode='enable',rows=original))
        self.assertEqual(edit.verify_project_edit(req,capture(rows))['amount_delta'],'101')
        rows['/0/1/6'][8]='1'
        with self.assertRaises(Rejected):
            edit.verify_project_edit(req,capture(rows))

    def test_equipment_and_manual_amount_never_share_an_input(self):
        for mode in ['equipment','equipment-row']:
            code,name,formula,_,__,old,new=edit.ROOT_CASES[mode]
            req=dict(code=code,name=name,formula=formula,trial_sha256='0'*64,unit=['root'],expected=old,value=new)
            with self.assertRaises(Rejected):
                edit.project_cell_request(req,mode,'not-read',False)
        self.assertNotEqual(edit.ROOT_CASES['equipment'][3],edit.ROOT_CASES['fixed'][3])

    def test_check_nonzero_reserve_and_reject_drift(self):
        frame,meta=fixture()
        meta['overview']='ProjectAmount=506.25'
        for row in frame['tables'][0]['rows']:
            v=row['values']
            if v[1]=='C1_1':
                v[4]='1.25'
            if v[1] in ('C1_1','C1','C'):
                v[9]='6.25'
            if v[1] in ('D','E') or row['row_path_session_only']=='/5':
                v[9]='506.25'
        self.assertTrue(investment_summary(frame,meta)['summary_numeric_match'])
        next(r for r in frame['tables'][0]['rows'] if r['values'][1]=='C1_1')['values'][9]='6.24'
        self.assertFalse(investment_summary(frame,meta)['summary_numeric_match'])
