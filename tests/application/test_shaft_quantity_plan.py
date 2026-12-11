from copy import deepcopy
from unittest import TestCase

from gccp_foundation.application.shaft_quantity_plan import plan_shaft_quantities
from gccp_foundation.application.native_price import approved_quote_value


def d(l,w,h,n): return dict(length_m=l,width_m=w,depth_m=h,count=n)


class QuantityPlanTests(TestCase):
    def setUp(self):
        i=dict(name='grid',unit='t',driver='wall_area',reference_quantity='17.176')
        self.input=dict(reference_source='reviewed',shafts=[
            dict(name='work',reference=d(8,6,10.7,1),target=d(7.5,3.5,7,4),items=[i]),
            dict(name='receive',reference=d(5,6,7.5,1),target=d(4,3.5,7,4),items=[])])
    def test_depth_updates_only_selected_shaft_and_driver(self):
        a=plan_shaft_quantities(self.input)['shafts']
        r=deepcopy(self.input)
        r['shafts'][0]['target']['depth_m']=8
        b=plan_shaft_quantities(r)['shafts']
        self.assertEqual([x['wall_area_m2'] for x in a],['616','420'])
        self.assertEqual([x['wall_area_m2'] for x in b],['704','420'])
        self.assertEqual(a[0]['drivers']['plan_area'],b[0]['drivers']['plan_area'])
        self.assertEqual(a[1],b[1])
        self.assertEqual(a[0]['items'][0]['natural_quantity'],'35.315')
    def test_bad_geometry_and_quote_conversion_scope(self):
        self.input['shafts'][0]['target']['count']=1.5
        with self.assertRaises(ValueError):
            plan_shaft_quantities(self.input)
        i=dict(target=['','','','','m'],unit_conversion=dict(kg_per_m='36.7',basis='checked'))
        o=dict(unit='t',ex_tax='7212.39')
        self.assertEqual(str(approved_quote_value(i,o,'ex_tax',native_direct=True)),'264.69')
        with self.assertRaises(ValueError):
            approved_quote_value(i,o,'ex_tax')

