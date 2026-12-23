from unittest import TestCase
from copy import deepcopy
from gccp_foundation.application.native_supplement import verify_component_resources

class ComponentPersistence(TestCase):
    def setUp(self):
        self.request=dict(code='SUP1',quantity='2',fee_components=dict(labor='12.34',material='56.78',machine='9.01'))
        self.capture=dict(tables=[
          dict(headers=['a','b','c','d','工程量表达式'],complete=True,
               current=dict(verified=True,values=['SUP1']),rows=[]),
          dict(headers=['编码','类别','名称','规格及型号','单位','损耗率','含量','数量','市场价','合价','锁定数量','是否计价','原始含量'],
               complete=True,rows=[
                  dict(values=['X','人','labor','','元','','1','2','12.34','24.68','false','true','0']),
                  dict(values=['Y','材','material','','个','','1','2','56.78','113.56','false','true','0']),
                  dict(values=['Z','机','machine','','元','','1','2','9.01','18.02','false','true','0']),
               ])
         ])
    def test_actual_three_categories(self):
        self.assertEqual(verify_component_resources(self.capture,self.request),
                         dict(labor='24.68',material='113.56',machine='18.02'))
    def test_equal_total_wrong_allocation_and_missing_owner_rejected(self):
        for col,value in ((1,'材'),(7,'1'),(8,'12.35'),(9,'24.67'),(10,'true'),(11,'false')):
            x=deepcopy(self.capture);x['tables'][1]['rows'][0]['values'][col]=value
            with self.assertRaises(ValueError):verify_component_resources(x,self.request)
        x=deepcopy(self.capture);x['tables'][0]['current']['values'][0]='OTHER'
        with self.assertRaises(ValueError):verify_component_resources(x,self.request)
        x=deepcopy(self.capture);x['tables'][1]['rows']=[]
        with self.assertRaises(ValueError):verify_component_resources(x,self.request)
