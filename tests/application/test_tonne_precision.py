import unittest
from gccp_foundation.application.native_runtime import displayed_quantity

class TonnePrecisionTests(unittest.TestCase):
    def test_tonne_three_decimal_display(self):
        self.assertEqual(displayed_quantity('t','5.7348'),'5.735')
        self.assertEqual(displayed_quantity('t','12.8822'),'12.882')
    def test_cubic_metre_precision_unchanged(self):
        self.assertEqual(displayed_quantity('m3','436.07'),'436.07')
