"""Offline contract for the isolated existing-parent main trial."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_main_append import (
    RESOURCE_HEADERS, form_ok, plan, verify, validate_material,
)


class TestMainAppend(TestCase):
    def setUp(self):
        self.m = dict(code='LC33-AAA', name='新件', spec='规格', unit='套', price='2.50', usage='0.5')
        self.ctx = SimpleNamespace(pid=12, created_filetime='100')
        self.form = dict(status='observed', callback_on_app_thread=True, business_dispatches=0,
                         main_dialog=True, other_modal=False, fields=self.m, category='主材',
                         initial_type='主材', generated_code='补充主材1', button='m_pBtnInsert')
        parent = ['A','定','安装','m','18','0','18','12','216','','0','','P']
        original = ['M@1','主','管材','m','','1','18','7','126','','','','']
        appended = ['LC33-AAA','主','新件','套','','0.5','9','2.5','22.5','','','','']
        def detail(v,spec):
            return v[:3]+[spec,v[3],'0']+v[5:9]+['false','true',v[5]]
        def tab(headers, rows, model):
            path, value = rows[0]
            return dict(headers=headers, complete=True, model_id_session_only=model,
                        current=dict(verified=True,model_session_id=model,row_path_session_only=path,values=value),
                        rows=[dict(row_path_session_only=p,values=v) for p,v in rows])
        p = '/0/0'
        tables = [tab(['']*4+['工程量表达式']+['']*8,
                      [(p,parent),(p+'/0',original),('/0/1',parent[:-1]+['D']),('/0/1/0',original[:])],'1'),
                  tab(RESOURCE_HEADERS,[('/0',detail(original,''))],'2')]
        self.before = dict(pid=12,created_filetime='100',status='observed',business_dispatches=0,
                           callback_on_app_thread=True,tables=tables)
        self.after = deepcopy(self.before)
        self.book,self.parts = [t['rows'] for t in self.after['tables']]
        self.book.insert(2,dict(row_path_session_only=p+'/1',values=appended))
        self.parts.append(dict(row_path_session_only='/1',values=detail(appended,'规格')))

    def check(self):
        return verify(self.before,self.after,self.ctx,self.m)

    def test_positive_with_shared_original(self):
        self.assertEqual(self.check()['target_path'],'/0/0')
        form_ok(self.form,self.m,0)
        form_ok(dict(self.form,business_dispatches=1),self.m,1)

    def test_never_change_category_or_replace(self):
        for delta in [dict(initial_type='材料'),dict(category='材料'),dict(generated_code='补充材料1'),
                      dict(button='m_pBtnReplace'),dict(other_modal=True),dict(business_dispatches=True)]:
            with self.subTest(delta=delta), self.assertRaises(Rejected):
                form_ok(dict(self.form,**delta),self.m,0)

    def test_actual_regular_material_after_apparent_main(self):
        self.parts[-1]['values'][1] = self.book[2]['values'][1] = '材'
        with self.assertRaises(Rejected):
            self.check()

    def test_parent_conversion_blocked(self):
        self.book[0]['values'][1]='换'
        with self.assertRaises(Rejected):
            self.check()

    def test_other_parent_price_change_blocked(self):
        self.book[-1]['values'][7]='8'
        with self.assertRaises(Rejected):
            self.check()

    def test_price_and_quantity_must_match(self):
        for column in range(6,10):
            with self.subTest(column=column), self.assertRaises(Rejected):
                self.parts[-1]['values'][column]='8'
                self.book[2]['values'][column-1]='8'
                self.check()

    def test_stale_selection_collision_or_hidden_popup(self):
        for changes in [dict(pid=13),dict(other_modal=True),dict(active_menu_actions=['X']),
                        dict(business_dispatches=False),dict(error='unavailable')]:
            with self.subTest(changes=changes), self.assertRaises(Rejected):
                plan(dict(self.before,**changes),self.ctx,self.m)
        self.before['tables'][0]['rows'][-1]['values'][0] = self.m['code'].lower()+'@2'
        with self.assertRaises(Rejected):
            plan(self.before,self.ctx,self.m)

    def test_request_must_not_guess_suffix_or_round(self):
        for changes in [dict(code='LC33-AAA@1'),dict(usage='0.00001'),dict(price='0.001'),dict(price='0')]:
            with self.subTest(changes=changes), self.assertRaises(Rejected):
                validate_material(dict(self.m,**changes))
