import copy
from unittest import TestCase
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_handoff_preflight import preflight


class HandoffTests(TestCase):
    def setUp(self):
        self.index=[dict(vendor_id=1,specialty='X',code='1-1',name='fixture')]
        self.doc=dict(sha256='0'*64,units=[dict(name='unit',lines=[
            dict(id='1',path=['a','b'],qty='1',quotas=[
                dict(identity=['X','1-1','fixture','m'],vendor_id=1,unit='m',qty='1',
                     parts=[dict(code='L',usage='0.11112',price='2')]),
                dict(identity=['补充','b','sample','m'],vendor_id=None,unit='m',qty='1',
                     parts=[dict(code='M',usage='1',price='3')])])])])

    def test_report_is_exact_and_offline(self):
        result=preflight(self.doc,index_entries=self.index,source_matches=True)
        self.assertEqual(result['totals'],dict(lines=1,quotas=2,parts=2,library_quotas=1,supplements=1))
        self.assertFalse(result['native_write_authorized'])
        self.assertEqual(result['business_dispatches'],0)
        self.assertEqual(result['candidate_batches'][0]['vendor_ids'],[1])
        self.assertEqual({i['code'] for i in result['issues']},
          {'NESTED_SECTION_REVIEW','RESOURCE_CONTENT_PRECISION_REVIEW','SUPPLEMENT_COMPONENTS_UNVERIFIED','FEE_BASIS_ABSENT'})
        self.assertEqual(next(i for i in result['issues'] if i['code']=='RESOURCE_CONTENT_PRECISION_REVIEW')['value'],'0.11112')

    def test_section_plan_uses_complete_hierarchy_not_last_label(self):
        item=copy.deepcopy(self.doc['units'][0]['lines'][0])
        item['id']='2'
        self.doc['units'][0]['lines'].append(item)
        item=copy.deepcopy(item);item['id']='3';item['path']=['other','b']
        self.doc['units'][0]['lines'].append(item)
        result=preflight(self.doc,index_entries=self.index)
        self.assertEqual([s['path'] for s in result['section_plan']],[['a','b'],['other','b']])
        self.assertEqual(result['section_plan'][0]['line_ids'],['1','2'])
        self.assertEqual(result['section_plan'][0]['quotas'],4)
        self.assertEqual(result['issue_counts']['NESTED_SECTION_REVIEW'],2)
        self.assertTrue(all(s['native_creation_review_required'] for s in result['section_plan']))

    def test_draft_exact_natural_unit_conversion(self):
        from gccp_foundation.application.native_handoff_preflight import natural_quantity
        from decimal import Decimal
        self.assertEqual(natural_quantity(Decimal('38.1558'),'100m2'),'3815.58')
        self.assertEqual(natural_quantity(Decimal('26.486'),'10m2'),'264.86')
        for amount,unit in [('39.729','m3'),('2.1','1000m'),('0','m')]:
            with self.assertRaises(Rejected):
                natural_quantity(Decimal(amount),unit)
        self.doc['units'][0]['lines'][0]['name']='fixture'
        q=self.doc['units'][0]['lines'][0]['quotas'][0]
        q['identity'][3]='100m2';q['unit']='100m2';q['qty']='38.1558'
        result=preflight(self.doc,index_entries=self.index,emit_draft_batches=True)
        self.assertEqual(result['draft_batches'][0]['items'][0]['quantity'],'3815.58')
        self.assertTrue(result['draft_batches'][0]['review_required'])
        self.assertFalse(result['native_write_authorized'])

    def test_invalid_shape_and_duplicate_id_stop(self):
        for value in ('NaN','Infinity','-1',1.1):
            candidate=copy.deepcopy(self.doc);candidate['units'][0]['lines'][0]['qty']=value
            with self.assertRaises(Rejected):
                preflight(candidate,index_entries=self.index)
        self.doc['units'][0]['lines']*=2
        with self.assertRaises(Rejected):
            preflight(self.doc,index_entries=self.index)
