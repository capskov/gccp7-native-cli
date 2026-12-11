import contextlib
import io
import json
import unittest
from unittest.mock import patch

from gccp_foundation.application.native_cli import main
from gccp_foundation.application.native_quantity_variables import VARIABLE_HEADERS


class QuantityVariablesCliTests(unittest.TestCase):
    def invoke(self, factor, displayed, *arguments, **options):
        unit = options.get('unit', '管网')
        expression = options.get('expression', '101.78*KTEST')
        capture = dict(navigation_inventory={'trees': [
            dict(complete=True, rows=[dict(path=['试验', unit], current=True)])
        ]}, tables=[
            dict(complete=True, headers=list(VARIABLE_HEADERS), rows=[
                dict(values=['KTEST', '试验系数', '', factor, factor]),
            ]),
            dict(complete=True, headers=['编码', '类别', '名称', '单位', '工程量表达式', '工程量'],
                 rows=[dict(row_path_session_only='/0/0/0',
                            values=['1-11', '定', '道路基层', '100m2', expression, displayed])]),
        ])
        observed = dict(document='test.gpb7', sha256='0' * 64, capture=capture)
        output = io.StringIO()
        with patch('gccp_foundation.application.native_quantity_variables.read_open', return_value=observed), \
                contextlib.redirect_stdout(output):
            status = main(['quantity-variables', '--workcopy', 'test.gpb7', '--expected-sha256', '0' * 64,
                           '--runtime-root', '.', '--unit-path', '试验', '--unit-path', '管网', *arguments])
        return status, json.loads(output.getvalue())

    def test_read_and_verify_recalculated_area(self):
        for factor, natural, display in [('1', '101.78', '1.0178'), ('1.2', '122.136', '1.2214')]:
            with self.subTest(factor=factor):
                status, result = self.invoke(factor, display, '--row-path', '/0/0/0',
                                             '--expression', '101.78*KTEST', '--reviewed-result', natural)
                self.assertEqual(status, 0, result)
                self.assertEqual(result['data']['business_dispatches'], 0)
                self.assertEqual(result['data']['readback']['natural_quantity'], natural)
                self.assertEqual(result['data']['readback']['displayed_quantity'], display)

    def test_other_unit_rejected(self):
        status, result = self.invoke('1', '1.0178', unit='顶管')
        self.assertNotEqual(status, 0)
        self.assertEqual(result['error']['code'], 'READ_UNIT_PATH_NOT_VERIFIED')

    def test_unknown_variable_rejected(self):
        status, result = self.invoke('1', '1.0178', '--row-path', '/0/0/0',
                                     '--expression', '101.78*OTHER', '--reviewed-result', '101.78',
                                     expression='101.78*OTHER')
        self.assertNotEqual(status, 0)
        self.assertEqual(result['error']['code'], 'QUANTITY_VARIABLE_VALUE_UNVERIFIED')


    def test_new_variable_preflight_is_read_only(self):
        status, result = self.invoke('1', '1.0178', '--require-new-name', 'WELL',
                                     '--new-value', '1.20')
        self.assertEqual(status, 0, result)
        plan = result['data']['new_variable_preflight']
        self.assertEqual((plan['name'], plan['formula']), ('WELL', '1.2'))
        self.assertFalse(plan['write_permitted'])
        self.assertEqual(result['data']['business_dispatches'], 0)

    def test_cannot_plan_overwriting_existing_variable(self):
        status, result = self.invoke('1', '1.0178', '--require-new-name', 'KTEST',
                                     '--new-value', '1')
        self.assertNotEqual(status, 0)
        self.assertEqual(result['error']['code'], 'QUANTITY_VARIABLE_ALREADY_EXISTS')

    def test_cannot_create_name_already_used_by_unknown_formula(self):
        status, result = self.invoke('1', '1.0178', '--require-new-name', 'WELL',
                                     '--new-value', '1', expression='101.78*WELL')
        self.assertNotEqual(status, 0)
        self.assertEqual(result['error']['code'], 'QUANTITY_VARIABLE_NAME_ALREADY_REFERENCED')

    def test_reference_candidates_respect_token_boundaries(self):
        status, result = self.invoke('1', '1.0178', '--reference-name', 'KTEST')
        self.assertEqual(status, 0, result)
        self.assertEqual(result['data']['reference_candidates'][0]['code'], '1-11')
        status, result = self.invoke('1', '1.0178', '--reference-name', 'KTEST',
                                     expression='101.78*KTESTB')
        self.assertEqual(status, 0, result)
        self.assertEqual(result['data']['reference_candidates'], [])

    def test_reject_incomplete_or_non_decimal_plan(self):
        for args in (('--require-new-name', 'WELL'),
                     ('--require-new-name', 'WELL', '--new-value', '1e0')):
            status, result = self.invoke('1', '1.0178', *args)
            self.assertNotEqual(status, 0)
            self.assertEqual(result['error']['code'], 'QUANTITY_VARIABLE_PLAN_INVALID')
