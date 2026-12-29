from copy import deepcopy
from unittest import TestCase
from gccp_foundation.application.native_migration_preview import price_candidate


class QuoteTests(TestCase):
    def setUp(self):
        self.v = ['A@1','主','甲','','m','2','4','8','自行询价','false']
        self.change = dict(resource=1,holds=[],target=self.v[:5],price='5.12',
                           current=dict(quantity='2',price='4',source='自行询价'),
                           proposal=dict(review='trial',target=self.v[:5],tax_basis='ex_tax',
                                         source='trial(2026年12月)',reference='test',
                                         quote=dict(unit='m',source='trial',quote_month='2026-12',
                                                    ex_tax='5.12',incl_tax='5.58')))

    def test_native_direct_single(self):
        draft = price_candidate(self.change,[self.v])
        self.assertEqual(draft['review'],'trial')
        self.assertTrue(draft['requires_new_preflight'])
        self.assertEqual(len(draft['request']['items']),1)
        self.assertEqual(draft['request']['items'][0]['target'][0],'A@1')

    def test_no_price_or_order_disambiguation(self):
        other = self.v.copy()
        other[6]='1'
        with self.assertRaises(ValueError):
            price_candidate(self.change,[other,self.v])

    def test_drift(self):
        for i, value in ((0,'A'),(1,'材'),(3,'extra'),(4,'cm'),(5,'3'),(6,'3'),(8,'other'),(9,'true')):
            row=self.v.copy()
            row[i]=value
            with self.subTest(column=i),self.assertRaises(ValueError):
                price_candidate(self.change,[row])

    def test_source_and_unit(self):
        for k,v in (('unit','cm'),('incl_tax','0'),('ex_tax','5.13'),('source','other')):
            change=deepcopy(self.change)
            change['proposal']['quote'][k]=v
            with self.subTest(key=k),self.assertRaises(ValueError):
                price_candidate(change,[self.v])
