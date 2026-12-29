import json
from unittest import TestCase
from unittest.mock import Mock, patch

from gccp_foundation.application.native_material_edit import (
    observation_plan, observe_content, Rejected, exact_decimal_display,
)
from gccp_foundation.application.receipt_read import read_result


class Observation(TestCase):
    def test_source_is_unchanged_and_one_hypothesis(self):
        p = observation_plan('0.78125', '0.7813', '50', '27.34')
        self.assertEqual(p['setter_input'], '0.78125')
        self.assertTrue(p['midpoint'])
        self.assertFalse(exact_decimal_display('0.7813', p['setter_input']))
        row = ['']*6+['0.7813','39.065','27.34','1068.04','false','true','0']
        self.assertEqual(observe_content(p, row)['displayed'], '0.7813')
        for col, value in [(6,'0.7812'), (7,'39.0625'), (9,'1067.97'), (10,'true'), (11,'false')]:
            other = row.copy()
            other[col] = value
            with self.assertRaises(ValueError):
                observe_content(p, other)

    def test_no_fixed_tie_assumption(self):
        self.assertEqual(observation_plan('0.78125','0.7812','50','27.34')['expected_quantity'], '39.0600')
        for args in [('0.78125','0.7811','50','27.34'), ('0.78125','0.78125','50','27.34'),
                     ('0.78125','0.7813','1','1'), ('1.2','1.2','4','1')]:
            with self.assertRaises(Rejected):
                observation_plan(*args)


class ReceiptWait(TestCase):
    def test_read_same_path_only(self):
        path = Mock()
        path.read_text.side_effect = [PermissionError(), FileNotFoundError(), '{"n":1}']
        with patch('time.sleep'), patch('time.monotonic', return_value=1):
            self.assertEqual(read_result(path, 3), dict(n=1))
        self.assertEqual(path.read_text.call_count, 3)

    def test_no_redispatch_or_parse_retries(self):
        path = Mock()
        path.read_text.side_effect = PermissionError()
        with self.assertRaises(TimeoutError):
            read_result(path, 0)
        self.assertEqual(path.read_text.call_count, 1)
        path.read_text.side_effect = None
        path.read_text.return_value = 'bad'
        with self.assertRaises(json.JSONDecodeError):
            read_result(path, 0)
        self.assertEqual(path.read_text.call_count, 2)
