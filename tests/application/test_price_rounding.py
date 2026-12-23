import unittest

from gccp_foundation.application.native_price import verify_price_batch


class ResourceSummaryRoundingTests(unittest.TestCase):
    def test_historical_trial_is_explicit_and_bound_to_original(self):
        import json, tempfile
        from pathlib import Path
        from gccp_foundation.application.native_price import check_history_trial, Rejected
        offer=dict(category=1,code='abc',material='人工',specification='',unit='工日',
                   ex_tax='200',incl_tax=None,source='历史工程 · 样本.GPB7',reference='1'*64,quote_month='')
        item=dict(quote=offer,price='200',target=['abc','人','人工','','工日'],reviewed_quantity='2',
                  source=offer['source']+'（暂用原单价，税口径待核）',tax_basis='historical_trial')
        with tempfile.TemporaryDirectory() as folder:
            f=Path(folder)/'history.json'
            f.write_text(json.dumps([offer]),encoding='utf8')
            check_history_trial(item,f)
            for wrong in (dict(price='201'),dict(expected_current={}),dict(tax_basis='ex_tax'),
                          dict(quote=dict(offer,reference='2'*64)),dict(reviewed_quantity='')):
                with self.assertRaises(Rejected):check_history_trial({**item,**wrong},f)

    def test_first_material_price_creates_derived_fee(self):
        a = ['x','材','材料','','t','10','0','0','','false','true']+['']*7
        b = a.copy()
        b[6:9] = ['100','1000','自行询价']
        k = tuple(a[:6])
        fee = ['34000011','材','其他材料费','占材料费','元','15','1','15','','false','true']+['']*7
        def check(f):
            verify_price_batch({k:a},{k:b,tuple(f[:6]):f},{k:('100','自行询价')})
        check(fee)
        for i,v in [(0,'unknown'),(5,'16'),(7,'14.99'),(9,'true')]:
            altered=fee.copy()
            altered[i]=v
            with self.assertRaises(ValueError):check(altered)

    def test_committed_summary_allows_only_one_cent_aggregate_rounding(self):
        before = ['03010555-1', '材', '螺栓', '', '套', '962.3095', '3.5',
                  '3368.08', '自行询价', 'false', 'true', '', '', '', '', '', '', '']
        identity = tuple(before[:6])
        applied = before.copy()
        applied[6:9] = ['7.2', '6928.62', '京标价协']
        changes = {identity: ('7.2', '京标价协')}
        self.assertEqual(verify_price_batch({identity: before}, {identity: applied}, changes)[identity], applied)
        with self.assertRaisesRegex(ValueError, 'readback'):
            verify_price_batch({identity: before}, {identity: applied}, changes, staged=True)
        applied[7] = '6928.61'
        with self.assertRaisesRegex(ValueError, 'readback'):
            verify_price_batch({identity: before}, {identity: applied}, changes)
