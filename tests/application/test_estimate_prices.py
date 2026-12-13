from unittest import TestCase
from unittest.mock import patch

from gccp_foundation.application.information_prices import plan_prices
from gccp_foundation.application.native_estimate_prices import estimate_prices, price_scope
from gccp_foundation.application.native_price import SUMMARY_HEADERS, matches_current_price
from gccp_foundation.application.native_quantity_batch import HEADERS


def material(code='001',quantity='2'):
    return [code,'材','试验管件','DN80','个',quantity,'0','0','','false','true']+['']*7


def row(path, values):
    return dict(row_path_session_only=path,depth=path.count('/')-1,values=values)


def unit(name, resources):
    budget = dict(headers=HEADERS,complete=True,model_id_session_only='1',widget_id_session_only='2',
                  rows=[row('/0',['','','整个项目']+['']*10)])
    return dict(path=['工程','单项',name],budget=dict(status='observed',callback_on_app_thread=True,
                business_dispatches=0,tables=[budget]),prices=dict(tables=[dict(headers=SUMMARY_HEADERS,
                complete=True,root_rows=len(resources),rows=[row(f'/{n}',v) for n,v in enumerate(resources)])]))


def quote():
    return dict(material='试验管件',specification='DN80',unit='个',source='北京信息价（房建）',
                quote_month='2026-10',ex_tax='2',incl_tax='2.26')


class EstimatePriceTests(TestCase):
    def plan(self,units,offers):
        return estimate_prices(dict(document='example',sha256='a'*64,observations=units),
                               price_scope(units),offers,[],tax_basis='ex_tax')

    def test_one_index_separate_batches_quantity_guards_and_locks(self):
        first=[material(str(i)) for i in range(9)]
        second=[material('0','3'),material('1','5')]
        second[1][9]='true'
        with patch('gccp_foundation.application.native_estimate_prices.plan_prices',
                   wraps=plan_prices) as match:
            plan=self.plan([unit('甲',first),unit('乙',second)],[quote()])
            match.assert_called_once()
        self.assertEqual((plan['missing_rows'],plan['distinct_lookups'],plan['proposed']),(11,9,10))
        a,b=plan['units']
        self.assertEqual([len(g['items']) for g in a['batches']],[8,1])
        item=b['batches'][0]['items'][0]
        self.assertTrue(matches_current_price(item,second[0]))
        self.assertFalse(matches_current_price(item,first[0]))
        self.assertEqual(b['unresolved'][0]['flags'],['locked_or_unknown'])

    def test_no_quotes_for_duplicate_blank_excluded_or_incomplete_prices(self):
        rows=[material(),material(),material('2'),material('3'),material('4')]
        rows[2][6]=''
        rows[3][10]='false'
        plan=self.plan([unit('甲',rows)],[dict(quote(),incl_tax='')])
        self.assertEqual(plan['proposed'],0)
        a,b,c,d,e=plan['units'][0]['unresolved']
        self.assertEqual(a['flags'],b['flags'])
        self.assertIn('duplicate_identity',a['flags'])
        self.assertIn('unverified_numeric_cells',c['flags'])
        self.assertIn('excluded_or_unknown',d['flags'])
        self.assertEqual(e['reason'],'incomplete_quote')
        self.assertEqual(self.plan([unit('甲',[material()])],[])['units'][0]['unresolved'][0]['reason'],
                         'no_matching_quote')

    def test_merged_unspecified_main_material_is_traced_and_withheld(self):
        resource=material(quantity='3')
        resource[1]='主'
        resource[3]=''
        u=unit('甲',[resource])
        rows=u['budget']['tables'][0]['rows']
        for i,qty in enumerate(('1','2')):
            p=f'/0/{i}'
            rows.extend([row(p,['','部',f'段{i}']+['']*10),
                         row(p+'/0',[f'3-{i}','定',f'安装{i}']+['']*10),
                         row(p+'/0/0',['001','主','试验管件','个','','1',qty,'0']+['']*5)])
        plan=self.plan([u],[dict(quote(),specification='')])
        self.assertEqual(plan['distinct_lookups'],0)
        t=plan['units'][0]['unresolved'][0]
        self.assertIn('multiple_quota_identities',t['flags'])
        self.assertEqual([(r['section'],r['quantity']) for r in t['uses']],[(['段0'],'1'),(['段1'],'2')])
        resource[3]='DN80'
        self.assertEqual(self.plan([u],[quote()])['proposed'],1)
        resource[5]='9'
        self.assertIn('material_quantity_mismatch',price_scope([u])[0]['flags'])

    def test_unlinked_detail_and_nonzero_total_are_not_price_targets(self):
        a,b=material(),material('2')
        a[1]='主'
        b[7]='1'
        u=unit('甲',[a,b])
        u['budget']['tables'][0]['rows'].extend([
            row('/0/3/0',['1-2','定','安装']+['']*10),
            row('/0/3/0/0',['001','主','试验管件','个','','1','2','0']+['']*5)])
        flags=[t['flags'] for t in price_scope([u])]
        self.assertEqual(flags,[['unverified_material_detail'],['summary_amount_mismatch']])
