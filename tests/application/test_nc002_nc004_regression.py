"""Offline regression suite for NC-002 (main material identity, supplements/categories) and NC-004 (fees & measure policy floor)."""
from copy import deepcopy
from decimal import Decimal
from unittest import TestCase

from gccp_foundation.application.information_prices import plan_prices
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_estimate_prices import estimate_prices, price_scope
from gccp_foundation.application.native_estimate_review import FEES, NAMES
from gccp_foundation.application.native_fee_edit import FORMULAS as FEE_FORMULAS, verify_fee_change
from gccp_foundation.application.native_fee_policy import HEADERS as POLICY_HEADERS, edit_policy, verify_policy
from gccp_foundation.application.native_fee_review import compare_fee_review
from gccp_foundation.application.native_price import SUMMARY_HEADERS
from gccp_foundation.application.native_quantity_batch import HEADERS as BUDGET_HEADERS
from gccp_foundation.application.native_supplement import (
    supplement_quota,
    verify_component_resources,
    verify_supplement,
)


def _row(path, values):
    return dict(row_path_session_only=path, depth=path.count('/') - 1, values=values)


def _summary_row(code='M01', kind='主材', name='镀锌钢管', spec='', unit='m', qty='3', output='true'):
    return [code, kind, name, spec, unit, qty, '0', '0', '', 'false', output] + [''] * 7


def _unit_obs(name, summary_rows, budget_rows):
    budget = dict(
        headers=BUDGET_HEADERS,
        complete=True,
        model_id_session_only='1',
        widget_id_session_only='2',
        rows=[_row('/0', ['', '', '整个项目'] + [''] * 10), *budget_rows],
    )
    return dict(
        path=['工程', '单项', name],
        budget=dict(status='observed', callback_on_app_thread=True, business_dispatches=0, tables=[budget]),
        prices=dict(
            tables=[
                dict(
                    headers=SUMMARY_HEADERS,
                    complete=True,
                    root_rows=len(summary_rows),
                    rows=[_row(f'/{i}', r) for i, r in enumerate(summary_rows)],
                )
            ]
        ),
    )


def _quote(material='镀锌钢管', spec='DN100', unit='m', ex_tax='15', incl_tax='16.95'):
    return dict(
        material=material,
        specification=spec,
        unit=unit,
        source='北京信息价（房建）',
        quote_month='2026-10',
        ex_tax=ex_tax,
        incl_tax=incl_tax,
    )


class MainMaterialIdentityAndCategoryTests(TestCase):
    def test_zhucai_alias_gets_full_split_and_spec_guards_preventing_cross_pricing(self):
        # Two split 主材 rows sharing (code, name, unit) with different specs -> ambiguous_budget_material.
        r1 = _summary_row(kind='主材', spec='DN100', qty='1')
        r2 = _summary_row(kind='主材', spec='DN150', qty='2')
        budget_rows = [
            _row('/0/0', ['', '部', '给水'] + [''] * 10),
            _row('/0/0/0', ['3-1', '定', '管道安装A'] + [''] * 10),
            _row('/0/0/0/0', ['M01', '主', '镀锌钢管', 'm', '', '1', '1', '0'] + [''] * 5),
            _row('/0/0/1', ['3-2', '定', '管道安装B'] + [''] * 10),
            _row('/0/0/1/0', ['M01', '主', '镀锌钢管', 'm', '', '1', '2', '0'] + [''] * 5),
        ]
        u = _unit_obs('甲', [r1, r2], budget_rows)
        scoped = price_scope([u])
        self.assertEqual(len(scoped), 2)
        for item in scoped:
            self.assertIn('ambiguous_budget_material', item['flags'])
            self.assertIn('material_quantity_mismatch', item['flags'])
        plan = estimate_prices(
            dict(document='d', sha256='a' * 64, observations=[u]),
            scoped,
            [_quote(spec='DN100'), _quote(spec='DN150')],
            [],
            tax_basis='ex_tax',
        )
        self.assertEqual(plan['proposed'], 0)

    def test_equipment_and_unknown_categories_are_withheld_from_material_quoting(self):
        equip = _summary_row(code='EQ1', kind='设备', name='水泵', spec='Q=10', unit='台', qty='1')
        u = _unit_obs('甲', [equip], [])
        scoped = price_scope([u])
        self.assertIn('unsupported_identity', scoped[0]['flags'])
        plan = estimate_prices(
            dict(document='d', sha256='a' * 64, observations=[u]),
            scoped,
            [_quote(material='水泵', spec='Q=10', unit='台', ex_tax='1000', incl_tax='1130')],
            [],
            tax_basis='ex_tax',
        )
        self.assertEqual(plan['proposed'], 0)

    def test_estimate_prices_rejects_foreign_unit_scope(self):
        u = _unit_obs('甲', [_summary_row(code='C1', kind='材', name='管件', spec='DN80', unit='个', qty='2')], [])
        scoped = price_scope([u])
        scoped[0]['unit'] = ['工程', '单项', '不存在']
        with self.assertRaises(Rejected) as ctx:
            estimate_prices(dict(document='d', sha256='a' * 64, observations=[u]), scoped, [], [], tax_basis='ex_tax')
        self.assertEqual(ctx.exception.code, 'ESTIMATE_PRICE_SCOPE_INVALID')

    def test_plan_prices_skips_excluded_and_malformed_rows_and_parses_commas(self):
        excluded = _summary_row(code='C1', kind='材', name='管件', spec='DN80', unit='个', qty='2', output='false')
        malformed = _summary_row(code='C2', kind='材', name='管件', spec='DN80', unit='个', qty='NaN', output='true')
        comma_row = _summary_row(code='C3', kind='材', name='管件', spec='DN80', unit='个', qty='1,200.5', output='true')
        res = plan_prices(
            [excluded, malformed, comma_row],
            [_quote(material='管件', spec='DN80', unit='个', ex_tax='8', incl_tax='9.04')],
            [],
            tax_basis='ex_tax',
        )
        self.assertEqual(res['unchanged'], 2)
        self.assertEqual(len(res['items']), 1)
        self.assertEqual(res['items'][0]['target'][0], 'C3')


class SupplementCategoryAndReadbackTests(TestCase):
    def test_supplement_quota_rejects_blank_or_control_unit_upfront(self):
        base = dict(command_id='sup-1', code='补A1', name='补充子目', quantity='1', project_id='p')
        for bad_unit in ('', '   ', '项\n', 'x' * 21, 123):
            with self.subTest(bad_unit=bad_unit), self.assertRaises(Rejected) as ctx:
                supplement_quota(None, None, None, dict(base, unit=bad_unit))
            self.assertEqual(ctx.exception.code, 'SUPPLEMENT_UNIT_INVALID')

    def test_verify_supplement_accepts_commas_and_rejects_ancestor_subtotal_drift(self):
        parent = ['', '部', '分部甲', '', '', '', '0', '', '1,000.00', '', '0', '', '']
        request = dict(
            code='补A1',
            name='高价补项',
            unit='项',
            quantity='2',
            fee_components=dict(labor='500', material='250', machine='0'),
        )
        item = ['补A1', '补', '高价补项', '项', '2', '0', '2', '750.00', '1,500.00', '', '0', '', '']
        before = dict(rows=[_row('/0', parent)])
        after_parent = parent.copy()
        after_parent[8] = '2,500.00'
        after = dict(rows=[_row('/0', after_parent), _row('/0/0', item)])
        self.assertEqual(verify_supplement(before, after, request, '/0'), item)

        # Ancestor subtotal drift must fail closed.
        drifted = deepcopy(after)
        drifted['rows'][0]['values'][8] = '2,505.00'
        with self.assertRaisesRegex(ValueError, 'Ancestor subtotal delta'):
            verify_supplement(before, drifted, request, '/0')

    def test_verify_component_resources_rejects_non_supplement_owner_and_main_category(self):
        request = dict(code='补A1', quantity='2', fee_components=dict(labor='10', material='20', machine='0'))
        capture = dict(
            tables=[
                dict(headers=['a', 'b', 'c', 'd', '工程量表达式'], complete=True,
                     current=dict(verified=True, values=['补A1', '定']), rows=[]),
                dict(
                    headers=['编码', '类别', '名称', '规格及型号', '单位', '损耗率', '含量', '数量', '市场价', '合价', '锁定数量', '是否计价', '原始含量'],
                    complete=True,
                    rows=[
                        dict(values=['X', '人', '人工', '', '元', '', '1', '2', '10', '20', 'false', 'true', '0']),
                        dict(values=['Y', '材', '材料', '', '元', '', '1', '2', '20', '40', 'false', 'true', '0']),
                    ],
                ),
            ]
        )
        with self.assertRaisesRegex(ValueError, 'Inserted supplement not current'):
            verify_component_resources(capture, request)

        # Correct owner category '补' passes, but '主' in resource rows must be rejected.
        capture['tables'][0]['current']['values'][1] = '补'
        self.assertEqual(verify_component_resources(capture, request), dict(labor='20', material='40', machine='0'))
        capture['tables'][1]['rows'][1]['values'][1] = '主'
        with self.assertRaisesRegex(ValueError, 'Unrecognized supplemental resource category'):
            verify_component_resources(capture, request)


class FeeAndMeasurePolicyFloorTests(TestCase):
    def _policy_frame(self, values):
        return dict(
            status='observed',
            callback_on_app_thread=True,
            business_dispatches=0,
            pid=4,
            created_filetime='5',
            tables=[
                dict(
                    headers=POLICY_HEADERS,
                    complete=True,
                    root_rows=1,
                    rows=[dict(depth=0, row_path_session_only='/0', values=values)],
                )
            ],
        )

    def test_fee_policy_rejects_downward_floor_reduction_and_missing_trial_sha(self):
        base = ['市政工程', '五环路以外', '市政道路、桥梁、管道工程', '2', '6.3', '7.3', '6.5', '5.9', '4.37', '6.22', '10.49', '1.7']
        lowered = base.copy()
        lowered[7] = '5.0'
        req_down = dict(field=POLICY_HEADERS[7], policy_identity=base[:3], expected='5.9', value='5.0')
        with self.assertRaisesRegex(Rejected, 'Only upward changes'):
            verify_policy(self._policy_frame(base), self._policy_frame(lowered), req_down)

        # Invalid field (non-measure policy column) must raise Rejected, not ValueError.
        req_bad_field = dict(field=POLICY_HEADERS[3], policy_identity=base[:3], expected='2', value='3')
        with self.assertRaises(Rejected) as ctx:
            verify_policy(self._policy_frame(base), self._policy_frame(base), req_bad_field)
        self.assertEqual(ctx.exception.code, 'FEE_POLICY_SCOPE')

        # edit_policy must reject missing trial_sha256 upfront.
        with self.assertRaises(Rejected) as ctx:
            edit_policy(
                None,
                None,
                dict(
                    command_id='pol-1',
                    project_id='p',
                    unit=['工程', '土建'],
                    field=POLICY_HEADERS[7],
                    policy_identity=base[:3],
                    expected='5.9',
                    value='6.0',
                ),
            )
        self.assertEqual(ctx.exception.code, 'FEE_POLICY_SCOPE')

    def test_verify_fee_change_rejects_unchanged_rate_and_non_efgh_codes(self):
        from test_native_fee_edit import mock as fee_mock

        frame = fee_mock('2')
        same_req = dict(code='E', name=NAMES['E'], formula=FEE_FORMULAS['E'], expected='2', value='2.00')
        with self.assertRaisesRegex(Rejected, 'must differ'):
            verify_fee_change(frame, frame, same_req)

        tax_req = dict(code='I', name=NAMES['I'], formula=FEE_FORMULAS['I'], expected='9', value='10')
        with self.assertRaisesRegex(Rejected, 'E/F/G/H'):
            verify_fee_change(frame, frame, tax_req)

    def test_compare_fee_review_rejects_malformed_inputs_with_rejected(self):
        snap = dict(status='ok', data=dict(observations=[dict(path=['工程', '甲'])]))
        exp = dict(units=[dict(path=['工程', '甲'], rows='not-a-list')])
        with self.assertRaises(Rejected) as ctx:
            compare_fee_review(snap, exp)
        self.assertEqual(ctx.exception.code, 'FEE_REVIEW_INVALID')
