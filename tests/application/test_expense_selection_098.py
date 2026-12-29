from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application import native_fee_edit as fee


def snapshot():
    rows={}
    def add(path,code,name,amount,detail=False):
        row=['']*14
        row[1:3]=[code,name]
        row[8]=str(amount)
        if detail:
            row[10]='true'
        if code in fee.EXP_NAMES:
            row[3:8]=['元','计算基数 * 费率',fee.EXP_EXPR,'建筑安装工程费+设备购置费','0']
            row[12]=fee.EXP_RULE
        rows[path]=row
    add('/0','','工程建设其他费用',404)
    for i in range(15):
        letter=chr(65+i)
        title={'J':'专项费用','L':'与项目运营有关的费用'}.get(letter,letter)
        add('/0/'+str(i),letter,title,{'J':303,'L':101}.get(letter,0))
    for i,(k,v) in enumerate(fee.EXP_NAMES.items()):
        add('/0/11/0' if k=='L1' else '/0/9/'+str(i),k,v,101,True)
    for i in range(82):
        add('/0/1/'+str(i),'B'+str(i),'same',0,True)
    return rows


def capture(rows):
    return dict(status='observed',callback_on_app_thread=True,business_dispatches=0,
                tables=[dict(headers=fee.EXP_HEADERS,complete=True,root_rows=1,model_class='GLDGridDataSourceModel',
                             rows=[dict(row_path_session_only=k,depth=k.count('/')-1,values=v) for k,v in rows.items()])])


class Expense(TestCase):
    def setUp(self):
        self.req=dict(unit=['root'],formula=fee.EXP_EXPR,code='J1',name=fee.EXP_NAMES['J1'],
                      expected='true',value='false',trial_sha256='1'*64,expense=dict(rows=snapshot(),base='101'))
        self.after=deepcopy(self.req['expense']['rows'])
        self.after['/0/9/0'][10]='false'
        self.after['/0/9'][8]='202'
        self.after['/0'][8]='303'

    def test_exact_selection_and_no_retry(self):
        target,off=fee.expense_target(capture(self.after),self.req,post=True)
        self.assertEqual(off,{'J1'})
        self.assertEqual(target['column'],10)
        with self.assertRaises(Rejected):
            fee.expense_target(capture(self.after),self.req)

    def test_must_preserve_all_other_cells_and_bases(self):
        for path,col,val in [('/0/9/0',8,'0'),('/0/9/0',12,'0'),('/0/9/0',10,''),
                             ('/0/9',8,'303'),('/0',8,'404'),('/0/1/5',10,'false'),('/0/1/6',13,'x')]:
            rows=deepcopy(self.after)
            rows[path][col]=val
            with self.subTest(path=path,col=col),self.assertRaises(Rejected):
                fee.expense_target(capture(rows),self.req,post=True)

    def test_reject_non_trial_wrong_code_or_unit(self):
        for kw in [dict(trial_sha256=''),dict(unit=['root','branch']),dict(value='0'),
                   dict(name='bad'),dict(code='J3'),dict(formula='A')]:
            with self.assertRaises(Rejected):
                fee.expense_target(capture(self.after),dict(self.req,**kw),post=True)

    def test_duplicate_path_rejected(self):
        frame=capture(self.after)
        frame['tables'][0]['rows'][-1]['row_path_session_only']='/0/9/0'
        with self.assertRaises(Rejected):
            fee.expense_target(frame,self.req,post=True)

    def test_transport_preserves_fields_and_rejects_large_request(self):
        import ast
        module=Path(fee.__file__).parents[1]/'resources/native/client.py.in'
        fn=next(n for n in ast.parse(module.read_text(encoding='utf8')).body
                if isinstance(n,ast.FunctionDef) and n.name=='write_new')
        import os
        with TemporaryDirectory() as folder:
            ns=dict(BUILD=Path(folder),os=os,json=json)
            exec(compile(ast.Module(body=[fn],type_ignores=[]),'write_new','exec'),ns)
            p=Path(folder)/'request.json'
            rows=capture(self.after)
            ns['write_new'](p,rows)
            self.assertEqual(json.loads(p.read_bytes()),rows)
            with self.assertRaises(ValueError):
                ns['write_new'](p.with_name('request.next.json'),{'s':'测'*18000})
            self.assertFalse(p.with_name('request.next.json').exists())
