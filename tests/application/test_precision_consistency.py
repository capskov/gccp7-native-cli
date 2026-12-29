"""Offline regression tests for P0 NC-003 precision and calculation consistency."""
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_estimate_report import rate_checks
from gccp_foundation.application.native_estimate_review import BASES, FEES, FORMULA, NAMES, TOTALS, reconcile
from gccp_foundation.application.native_fee_edit import FORMULAS, calculated
from gccp_foundation.application.native_handoff_preflight import preflight
from gccp_foundation.application.native_material_edit import (
    edit_material,
    exact_decimal_display,
    main_material_quantity,
    native_content_plan,
    normalize_trial_resource_content,
    verify_batch_amounts,
)
from gccp_foundation.application.native_price import SUMMARY_HEADERS
from gccp_foundation.application.native_quantity_variables import verify_formula
from gccp_foundation.application.native_resource_scan import usage_status
from gccp_foundation.application.native_runtime import displayed_quantity, normalize_quantity
from gccp_foundation.application.quantity_expressions import review_expression


def _flat_table(headers, rows):
    return {
        'complete': True,
        'headers': headers,
        'root_rows': len(rows),
        'rows': [
            {'depth': 0, 'row_path_session_only': f'/{i}', 'values': r}
            for i, r in enumerate(rows)
        ],
    }


def _fee_rows_for_basis(a_val, a3_val, f_rate, f_amount):
    """Build a minimal complete GCCP7 fee table (10 columns) where F = A - A3 + B + C + D + E."""
    zero = Decimal('0.00')
    a = Decimal(a_val)
    a3 = Decimal(a3_val)
    f = Decimal(f_amount)
    total = a + f
    amounts = {
        'A': a, 'A1': a - a3, 'A2': zero, 'A3': a3,
        'B': zero, 'C': zero, 'D': zero, 'E': zero,
        'F': f, 'G': zero, 'H': zero, 'I': zero,
        '': total,
    }
    rates = {k: '0' for k in FORMULAS}
    rates['F'] = f_rate
    rows = []
    for idx, (code, name) in enumerate(NAMES.items(), start=1):
        formula = FORMULA if code == '' else ('ZJF+ZCF+SBF' if code == 'A' else FORMULAS.get(code, ''))
        rate_text = rates.get(code, '')
        rows.append([str(idx), code, name, formula, '', rate_text, f'{amounts[code]:.2f}', '', '', 'true'])
    return rows


class QuantityExpressionConsistencyTests(TestCase):
    def test_exact_rational_avoids_binary_float_drift_and_rejects_repeating(self):
        reviewed = review_expression('0.1+0.2', '0.3')
        self.assertEqual(reviewed['evaluated_quantity'], '0.3')
        self.assertEqual(review_expression('(1/3)*3', '1')['evaluated_quantity'], '1')
        self.assertEqual(review_expression('-(1-3)', '2')['evaluated_quantity'], '2')
        for expr, expected in (('1/3', '0.3333'), ('2/3', '0.6667'), ('1-1', '0'), ('1-2', '-1')):
            with self.subTest(expr=expr), self.assertRaises(Rejected):
                review_expression(expr, expected)

    def test_scaled_unit_write_strictness_vs_variable_readback(self):
        # Direct write strictly rejects >4 displayed decimals on 100m2.
        self.assertEqual(displayed_quantity('100m2', '122.13'), '1.2213')
        with self.assertRaises(Rejected) as ctx:
            displayed_quantity('100m2', '122.136')
        self.assertEqual(ctx.exception.code, 'QUANTITY_NOT_REVIEWED')

        # Read-only variable formula verification allows 100m2 rounded to 4 decimals (observed GCCP7).
        budget = {
            'headers': ['编码', '类别', '名称', '单位', '工程量表达式', '含量', '工程量', '单价', '合价', '人工费', '材料费', '机械费', '附注'],
            'rows': [{'row_path_session_only': '/0/0/0', 'values': ['1-1', '定', '地面', '100m2', 'A', '', '1.2214', '100', '122.14', '', '', '', '']}],
        }
        variables = [{'name': 'A', 'description': '面积', 'unit': '', 'formula': '122.136', 'value': '122.136'}]
        verified = verify_formula(budget, variables, '/0/0/0', 'A', '122.136')
        self.assertEqual(verified['displayed_quantity'], '1.2214')


class RawHighPrecisionPreservationTests(TestCase):
    def test_handoff_preflight_flags_true_high_precision_without_mutating_and_ignores_trailing_zeros(self):
        index_entries = [{'vendor_id': 1, 'specialty': 'X', 'code': '1-1', 'name': '示例定额'}]
        doc = {
            'sha256': '0' * 64,
            'units': [{
                'name': '建筑工程',
                'lines': [{
                    'id': '1',
                    'path': ['建筑'],
                    'qty': '10',
                    'quotas': [{
                        'identity': ['X', '1-1', '示例定额', 'm3'],
                        'vendor_id': 1,
                        'unit': 'm3',
                        'qty': '10',
                        'parts': [
                            {'code': 'R1', 'usage': '0.11115', 'price': '2'},
                            {'code': 'R2', 'usage': '0.11110', 'price': '3'},
                        ],
                    }],
                }],
            }],
        }
        result = preflight(doc, index_entries=index_entries, source_matches=True)
        precision_issues = [i for i in result['issues'] if i['code'] == 'RESOURCE_CONTENT_PRECISION_REVIEW']
        self.assertEqual(len(precision_issues), 1)
        self.assertEqual(precision_issues[0]['value'], '0.11115')
        # Raw input document is untouched.
        self.assertEqual(doc['units'][0]['lines'][0]['quotas'][0]['parts'][0]['usage'], '0.11115')

    def test_resource_scan_usage_status_preserves_high_precision(self):
        self.assertEqual(usage_status('0.1111200000', '0.11112'), 'unchanged')
        self.assertEqual(usage_status('0.1111', '0.11112'), 'different')
        self.assertEqual(usage_status('1.6800000000000002', '1.68'), 'different')

    def test_trial_content_and_exact_display_reject_silent_rounding(self):
        self.assertEqual(normalize_trial_resource_content('0.11115000'), '0.11115')
        with self.assertRaises(Rejected):
            normalize_quantity('0.11115')
        self.assertTrue(exact_decimal_display('1,000.111150', '1000.11115'))
        self.assertFalse(exact_decimal_display('0.1112', '0.11115'))


class FourDecimalAndMidpointRoundingTests(TestCase):
    def test_native_content_plan_midpoint_detection_and_round_half_up(self):
        # Odd midpoint: 0.11115 -> 0.1112, midpoint=True
        odd_mid = native_content_plan('0.11115', '100', '200')
        self.assertTrue(odd_mid['midpoint'])
        self.assertEqual(odd_mid['effective_content'], '0.1112')
        self.assertEqual(odd_mid['content_delta'], '0.00005')
        self.assertEqual(odd_mid['original_amount'], '2223.00')
        self.assertEqual(odd_mid['effective_amount'], '2224.00')
        self.assertEqual(odd_mid['amount_delta'], '1.00')

        # Even midpoint: 0.11125 -> 0.1113 (ROUND_HALF_UP, not ROUND_HALF_EVEN), midpoint=True
        even_mid = native_content_plan('0.11125', '100')
        self.assertTrue(even_mid['midpoint'])
        self.assertEqual(even_mid['effective_content'], '0.1113')

        # Trailing zeros at midpoint still detected as midpoint.
        self.assertTrue(native_content_plan('0.11115000', '100')['midpoint'])
        # Non-midpoint values return midpoint=False.
        self.assertFalse(native_content_plan('0.11115001', '100')['midpoint'])
        self.assertFalse(native_content_plan('0.11112', '180', '213')['midpoint'])
        # Exact 4-decimal input has zero delta and midpoint=False.
        exact = native_content_plan('0.1111', '180', '213')
        self.assertFalse(exact['midpoint'])
        self.assertEqual(exact['content_delta'], '0.0000')
        self.assertEqual(exact['amount_delta'], '0.00')

    def test_native_content_plan_handles_commas_and_rejects_invalid_inputs_cleanly(self):
        planned = native_content_plan('0.11112', '1,800', '1,213.50')
        self.assertEqual(planned['effective_content'], '0.1111')
        self.assertEqual(planned['reviewed_market_price'], '1213.50')
        self.assertEqual(planned['original_resource_quantity'], '200.01600')
        self.assertEqual(planned['effective_resource_quantity'], '199.9800')

        for bad_qty in ('bad', '-1', 'NaN', 'Infinity', ''):
            with self.subTest(bad_qty=bad_qty), self.assertRaises(Rejected) as ctx:
                native_content_plan('0.11112', bad_qty)
            self.assertEqual(ctx.exception.code, 'RESOURCE_PRECISION_INVALID')

        for bad_price in ('bad', '-0.01', 'NaN', 'Infinity', ''):
            with self.subTest(bad_price=bad_price), self.assertRaises(Rejected) as ctx:
                native_content_plan('0.11112', '100', bad_price)
            self.assertEqual(ctx.exception.code, 'RESOURCE_PRECISION_INVALID')

    def test_displayed_quantity_and_main_material_boundaries(self):
        # m / m3: 2-decimal display, ROUND_HALF_UP at both odd/even midpoints
        self.assertEqual(displayed_quantity('m', '0.005'), '0.01')
        self.assertEqual(displayed_quantity('m3', '0.015'), '0.02')
        self.assertEqual(displayed_quantity('m3', '0.025'), '0.03')
        with self.assertRaises(Rejected):
            displayed_quantity('m3', '0.0049')
        with self.assertRaises(Rejected):
            displayed_quantity('m3', '-0.005')

        # t: 3-decimal display, ROUND_HALF_UP at odd/even midpoints
        self.assertEqual(displayed_quantity('t', '0.0005'), '0.001')
        self.assertEqual(displayed_quantity('t', '0.0015'), '0.002')
        self.assertEqual(displayed_quantity('t', '0.0025'), '0.003')
        with self.assertRaises(Rejected):
            displayed_quantity('t', '0.0004')

        # main_material_quantity: 4-decimal ROUND_HALF_UP
        self.assertEqual(main_material_quantity('1', '0.00015'), Decimal('0.0002'))
        self.assertEqual(main_material_quantity('1', '0.00025'), Decimal('0.0003'))

    def test_positive_and_negative_fee_midpoints_symmetric_half_away_from_zero(self):
        # Positive midpoint: basis = A - A3 = 0.05, rate = 10% -> +0.005 -> +0.01
        pos_rows = _fee_rows_for_basis('1.05', '1.00', '10', '0.01')
        self.assertEqual(calculated(pos_rows)['F'], Decimal('0.01'))

        # Negative midpoint: basis = A - A3 = -0.05, rate = 10% -> -0.005 -> -0.01
        neg_rows = _fee_rows_for_basis('1.00', '1.05', '10', '-0.01')
        self.assertEqual(calculated(neg_rows)['F'], Decimal('-0.01'))

        # Rejects round-toward-zero (0.00) on negative midpoint.
        wrong_neg_rows = _fee_rows_for_basis('1.00', '1.05', '10', '0.00')
        with self.assertRaises(Rejected):
            calculated(wrong_neg_rows)

        # rate_checks matches the same symmetric ROUND_HALF_UP on negative basis.
        unit = {
            'path': ['工程', '单位1'],
            'fees': {
                'tables': [
                    _flat_table(FEES, neg_rows),
                    _flat_table(BASES, [
                        ['ZJF', '直接费', '1.00'],
                        ['ZCF', '主材费', '0.00'],
                        ['SBF', '设备费', '1.05'],
                    ]),
                ],
            },
        }
        checks = {r['code']: r for r in rate_checks(unit)}
        self.assertEqual(checks['F']['basis'], '-0.05')
        self.assertEqual(checks['F']['expected'], '-0.01')
        self.assertEqual(checks['F']['status'], 'matched')


class GroupTotalAndIdentityTests(TestCase):
    def test_verify_batch_amounts_enforces_child_quantity_and_qty_price_identity(self):
        budget = {
            '/0/0/0': {'values': ['1-1', '定', '定额', 'm3', '10', '', '10', '12.345', '123.45', '', '', '', '']},
            '/0/0/0/0': {'values': ['M1', '主', '主材', 'kg', '', '0.00015', '0.0015', '100', '0.15', '', '', '', '']},
        }
        verify_batch_amounts(budget, '/0/0/0')

        # 1-cent amount drift rejected.
        bad_amount = {
            '/0/0/0': {'values': ['1-1', '定', '定额', 'm3', '10', '', '10', '12.345', '123.46', '', '', '', '']},
            '/0/0/0/0': budget['/0/0/0/0'],
        }
        with self.assertRaises(Rejected) as ctx:
            verify_batch_amounts(bad_amount, '/0/0/0')
        self.assertEqual(ctx.exception.code, 'QUANTITY_AMOUNT_MISMATCH')

        # Child quantity drift rejected.
        bad_child = {
            '/0/0/0': budget['/0/0/0'],
            '/0/0/0/0': {'values': ['M1', '主', '主材', 'kg', '', '0.00015', '0.0014', '100', '0.14', '', '', '', '']},
        }
        with self.assertRaises(Rejected) as ctx:
            verify_batch_amounts(bad_child, '/0/0/0')
        self.assertEqual(ctx.exception.code, 'QUANTITY_CHILD_MISMATCH')

    def test_reconcile_reports_resource_summary_minus_A_without_failing_totals_match(self):
        fee_rows = _fee_rows_for_basis('100.00', '0.00', '0', '0.00')
        unit_obs = {
            'path': ['示例工程', '建筑工程'],
            'budget': {
                'status': 'observed',
                'callback_on_app_thread': True,
                'business_dispatches': 0,
                'tables': [{
                    'complete': True,
                    'model_id_session_only': 'm1',
                    'widget_id_session_only': 'w1',
                    'headers': ['编码', '类别', '名称', '单位', '工程量表达式', '含量', '工程量', '单价', '合价',
                                '全费合价', '单位指标', '汇总类别', '备注'],
                    'rows': [
                        {'depth': 0, 'row_path_session_only': '/0', 'values': ['', '', '整个项目', '', '', '', '', '', '100.00', '', '', '', '']},
                        {'depth': 1, 'row_path_session_only': '/0/0', 'values': ['', '部', '分部', '', '', '', '', '', '100.00', '', '', '', '']},
                        {'depth': 2, 'row_path_session_only': '/0/0/0', 'values': ['1-1', '定', '定额', 'm3', '10', '', '10', '10', '100.00', '', '', '', '']},
                    ],
                }],
            },
            'fees': {
                'tables': [
                    _flat_table(FEES, fee_rows),
                    _flat_table(BASES, [
                        ['ZJF', '直接费', '100.00'],
                        ['ZCF', '主材费', '0.00'],
                        ['SBF', '设备费', '0.00'],
                        ['CSXMHJ', '措施项目合计', '0.00'],
                        ['RGF', '人工费', '100.00'],
                        ['JXF', '机械费', '0.00'],
                        ['AQSCBZHCSF', '安全生产标准化措施费', '0.00'],
                        ['SGLJCWYSF', '施工垃圾场外运输和消纳费', '0.00'],
                    ]),
                ],
            },
            'prices': {
                'tables': [
                    _flat_table(SUMMARY_HEADERS, [
                        # Resource summary total is 100.03 vs Fee A = 100.00 (legitimate 0.03 rounding gap).
                        ['R1', '材', '材料甲', '', 'kg', '10', '10.003', '100.03', '信息价', 'false', 'true']
                        + [''] * (len(SUMMARY_HEADERS) - 11),
                    ]),
                ],
            },
        }
        parent = {
            'tables': [
                _flat_table(TOTALS, [
                    ['1', '建筑工程', '100.00', '100', '', '', '100.00', '0.00', '0.00', '0.00', '0.00', '0.00', '0.00', '0.00'],
                    ['', '合计', '100.00', '100', '', '', '100.00', '0.00', '0.00', '0.00', '0.00', '0.00', '0.00', '0.00'],
                ]),
            ],
        }
        review = reconcile([unit_obs], parent, Decimal('100.00'))
        self.assertTrue(review['totals_match'])
        self.assertEqual(review['units'][0]['display_sum_minus_A'], '0.03')

        # By contrast, a 1-cent mismatch between budget /0 and ZJF fails totals_match.
        unit_obs_bad = json.loads(json.dumps(unit_obs))
        unit_obs_bad['budget']['tables'][0]['rows'][0]['values'][8] = '100.01'
        bad_review = reconcile([unit_obs_bad], parent, Decimal('100.00'))
        self.assertFalse(bad_review['totals_match'])

    def test_edit_material_resource_text_accepts_comma_formatted_quantity(self):
        """Regression test for Decimal(material[7].replace(',', '')) on resource-name edits."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            runtime = root / 'runtime'
            state.mkdir()
            runtime.mkdir()

            from gccp_foundation.application.native_worker_support import Ledger
            with closing(Ledger(state)) as store:
                store.db.execute(
                    'INSERT INTO projects(project_id, file_id, metadata) VALUES(?,?,?)',
                    ('p1', 'f1', json.dumps({
                        'workcopy_path': str(root / 'demo.gpb7'),
                        'owned_workcopy': True,
                        'session': {
                            'session_id': 's1',
                            'project_id': 'p1',
                            'project_file_id': 'f1',
                            'profile_id': 'prof1',
                            'hwnd': 1,
                            'pid': 100,
                            'created_filetime': '999',
                        },
                    })),
                )
                store.db.commit()

            before_snap = {
                'pid': 100,
                'created_filetime': '999',
                'tables': [
                    {
                        'complete': True,
                        'headers': ['编码', '类别', '名称', '单位', '工程量表达式', '含量', '工程量', '单价', '合价', '人工费', '材料费', '机械费', '附注'],
                        'current': {
                            'verified': True,
                            'row_path_session_only': '/0/0/0',
                            'values': ['1-1', '定', '砌砖', 'm3', '100', '', '100', '50', '5000', '', '', '', ''],
                        },
                        'rows': [
                            {'row_path_session_only': '/0/0/0', 'values': ['1-1', '定', '砌砖', 'm3', '100', '', '100', '50', '5000', '', '', '', '']},
                        ],
                    },
                    {
                        'complete': True,
                        'headers': ['编码', '类别', '名称', '规格', '单位', '原含量', '含量', '数量', '市场价', '合价', '锁定', '备注', '来源'],
                        'rows': [
                            {'row_path_session_only': '/0', 'values': ['R1', '材', '旧砖', '标准', '块', '12.005', '12.005', '1,200.5', '1.00', '1,200.50', 'false', '', '']},
                        ],
                    },
                ],
            }

            class FakeBridge:
                records = []
                def call(self, op, *args, **kwargs):
                    if op == 'inspect':
                        return before_snap
                    if op == 'material.check':
                        return {'editable': True}
                    raise AssertionError(f'Unexpected op: {op}')

            with patch('gccp_foundation.application.native_material_edit.profile_path', return_value=root / 'p.json'), \
                 patch('gccp_foundation.application.native_material_edit.RuntimeProfile.load'), \
                 patch('gccp_foundation.application.native_material_edit.WindowsDesktop'), \
                 patch('gccp_foundation.application.native_material_edit.SessionManager.validate_session', return_value={'workcopy_path': str(root / 'demo.gpb7'), 'dirty': False}), \
                 patch('gccp_foundation.application.native_material_edit.build_material_bridge', return_value=FakeBridge()):
                res = edit_material(
                    state,
                    runtime,
                    {
                        'command_id': 'cmd-comma-qty-check',
                        'project_id': 'p1',
                        'field': 'resource-name',
                        'path': '/0',
                        'quota_code': '1-1',
                        'quota_name': '砌砖',
                        'quota_unit': 'm3',
                        'quota_quantity': '100',
                        'quota_note': '',
                        'material_code': 'R1',
                        'expected': '旧砖',
                        'value': '新砖',
                    },
                    check_only=True,
                )
            self.assertEqual(res['status'], 'checked')
            self.assertEqual(res['material'][7], '1,200.5')
