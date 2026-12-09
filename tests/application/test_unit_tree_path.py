from unittest import TestCase
from gccp_foundation.application.native_material_edit import validate_unit_path
from gccp_foundation.application.native_cli import Rejected


class UnitTreePathTests(TestCase):
    def test_full_hierarchy_retains_intermediate_parent(self):
        path = ['Project A', 'Single project', 'Existing unit']
        self.assertEqual(validate_unit_path(path, 'Project A', 'Existing unit'), path)

    def test_wrong_root_leaf_or_unbounded_path_is_rejected(self):
        for path in [[], ['Existing unit'], ['Other', 'Existing unit'],
                     ['Project A', 'Other'], ['Project A', '', 'Existing unit'],
                     ['Project A', '\n', 'Existing unit'], ['Project A']*13]:
            with self.subTest(path=path), self.assertRaises(Rejected):
                validate_unit_path(path, 'Project A', 'Existing unit')
