from types import SimpleNamespace
from unittest import TestCase
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_material_edit import verify_unit_selection
from gccp_foundation.application.native_quantity_batch import HEADERS

CTX=SimpleNamespace(pid=2,created_filetime='3')
PATH=['project','single work','unit']
def row(path,name,kind='部'):
    return dict(row_path_session_only=path,depth=path.count('/')-1,values=['',kind,name]+['']*10)
class SelectPathTests(TestCase):
    def setUp(self):
        self.selection=dict(tree_name='unit',application_selection_changed=True,business_dispatches=0,unit_path_after=PATH)
        self.snapshot=dict(pid=2,created_filetime='3',business_dispatches=0,
                           tables=[dict(headers=HEADERS,complete=True,rows=[
                             row('/0','整个项目',''),row('/0/0','A'),row('/0/0/0','duplicate'),
                             row('/0/1','B'),row('/0/1/0','duplicate')])])
    def test_exact_nested_unit_and_section_path(self):
        self.assertEqual(verify_unit_selection(self.selection,self.snapshot,CTX,'unit','duplicate',
                         unit_path=PATH,expected_section_path=['B','duplicate']),['A','B'])
    def test_wrong_hierarchy_no_effect_or_ambiguous(self):
        for change in (dict(unit_path_after=['project','other','unit']),
                       dict(application_selection_changed=False),dict(business_dispatches=1)):
            with self.assertRaises(Rejected):
                verify_unit_selection({**self.selection,**change},self.snapshot,CTX,'unit','duplicate',
                                      unit_path=PATH,expected_section_path=['B','duplicate'])
        with self.assertRaises(Rejected):
            verify_unit_selection(self.selection,self.snapshot,CTX,'unit','duplicate',
                                  unit_path=PATH,expected_section_path=['C','duplicate'])
        with self.assertRaises(Rejected):
            verify_unit_selection(self.selection,self.snapshot,CTX,'unit','duplicate',unit_path=PATH)
