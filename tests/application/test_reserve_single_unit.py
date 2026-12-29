"""Single-unit standard summary is one row shorter, never accept a truncated sibling."""
from copy import deepcopy
from unittest import TestCase
from gccp_foundation.application import native_fee_edit as edit
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_investment_review import HEADERS


def frame():
    paths = ['/0','/0/0','/0/0/0','/0/1','/1','/2','/2/0','/2/0/0','/2/0/1','/2/1','/2/2','/2/3','/3','/4','/5']
    codes = ['A','','','A2','B','C','C1','C1_1','C1_2','C2','C3','C4','D','E','']
    rows=[]
    for path,code in zip(paths,codes,strict=True):
        values=['']*len(HEADERS)
        values[1:4]=[code,{'/0/0':'group','/0/0/0':'unit','/2/0/0':'基本预备费'}.get(path,'test'),
                     {'/0/1':'SBGZF','/1':'GCJSQTF','/2/0/0':'A + B','/5':'A + B + C'}.get(path,'')]
        values[5:10]=['0']*5
        if path in paths[:3]:
            values[6]=values[9]='6290.62'
        if path=='/1':
            values[8]=values[9]='23.28'
        if path in paths[-3:]:
            values[9]='6313.9'
        if code=='C1_1':
            values[4]='0'
        rows.append(dict(row_path_session_only=path,values=values))
    table=dict(headers=HEADERS,root_rows=6,model_class='GLDGridDataSourceModel',complete=True,rows=rows)
    tree=dict(complete=True,rows=[dict(path=['project','group','unit'][:i],current=i==1) for i in (1,2,3)])
    return dict(tables=[table],navigation_inventory=dict(trees=[tree]),business_dispatches=0,
                callback_on_app_thread=True,status='observed')


class SingleReserve(TestCase):
    def test_rounding_and_readback(self):
        before=frame()
        _,old=edit.project_view(before,'reserve')
        edit._reserve_tree(before,['project'],old)
        post=deepcopy(before)
        _,rows=edit.project_view(post,'reserve')
        rows['/2/0/0'][4]='1.25'
        for k in ('/2','/2/0','/2/0/0'):
            rows[k][8]=rows[k][9]='78.92'
        for k in ('/3','/4','/5'):
            rows[k][8]='78.92'
            rows[k][9]='6392.82'
        req=dict(cell=dict(mode='reserve',rows=old))
        self.assertEqual(edit.verify_project_edit(req,post)['amount_delta'],'78.92')
        rows['/2/0/0'][9]='78.93'
        with self.assertRaises(Rejected):
            edit.verify_project_edit(req,post)

    def test_wrong_tree_or_truncated_summary(self):
        for kind in ('name','sibling','incomplete','selection'):
            obj=frame()
            tree=obj['navigation_inventory']['trees'][0]
            if kind=='name': tree['rows'][2]['path'][-1]='wrong'
            if kind=='sibling': tree['rows'].append(dict(path=['project','group','extra'],current=False))
            if kind=='selection': tree['rows'][2]['current']=True
            if kind=='incomplete': tree['complete']=False
            with self.subTest(kind), self.assertRaises(Rejected):
                edit._reserve_tree(obj,['project'],edit.project_view(obj,'reserve')[1])
        for i,j,v in [(0,9,'6000'),(7,1,'C1_2'),(7,3,'A'),(14,9,'0'),(3,7,'1')]:
            obj=frame()
            obj['tables'][0]['rows'][i]['values'][j]=v
            with self.assertRaises(Rejected):
                edit.project_view(obj,'reserve')
        with self.assertRaises(Rejected):
            edit.project_view(frame(),'equipment')
        obj=frame()
        obj['tables'][0]['rows'].pop()
        with self.assertRaises(Rejected):
            edit.project_view(obj,'reserve')
