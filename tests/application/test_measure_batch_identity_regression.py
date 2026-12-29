"""Offline regression suite for 16/18-column measures, cross-unit/batch quotas, and resource identity readback."""
from copy import deepcopy
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_estimate_review import scope as estimate_scope
from gccp_foundation.application.native_measure_edit import (
    HEADERS as MEASURE_HEADERS_16,
    edit_measure,
    measure_rows,
    verify_delta,
)
from gccp_foundation.application.native_price import (
    SUMMARY_HEADERS,
    SUMMARY_HEADER_VARIANTS,
    indexed_summary,
    matches_current_price,
    summary,
    verify_price_batch,
)
from gccp_foundation.application.native_quantity_batch import HEADERS as BUDGET_HEADERS
from gccp_foundation.application.native_readonly import validate_unit_paths, validate_view_schema
from gccp_foundation.application.native_resource_scan import (
    RESOURCE_HEADERS,
    main_usage_review,
    summarize,
    validate_detail,
)
from gccp_foundation.application.native_section_run import review_rows
from gccp_foundation.application.ports import SessionContext


def _observed_frame(tables, *, pid=7, birth='9'):
    return dict(
        status='observed',
        callback_on_app_thread=True,
        business_dispatches=0,
        pid=pid,
        created_filetime=birth,
        tables=tables,
    )


def _measure_frame(headers, root_total, leaf_rate, leaf_amount, *, leaf_qty='1', min_limit='1,180.00'):
    pad = [''] * (len(headers) - 16)
    root = ['', '', '措施项目合计', '', '', '', '0', '', root_total, '', '', '0', '', '', '', ''] + pad
    leaf = [
        '1', '', '安全生产费', '项', 'RGF+JXF', leaf_rate, leaf_qty,
        leaf_amount, leaf_amount, min_limit, '', '0', '', '', '安全文明', '',
    ] + pad
    table = dict(
        headers=list(headers),
        complete=True,
        root_rows=2,
        rows=[
            dict(depth=0, row_path_session_only='/0', values=root),
            dict(depth=1, row_path_session_only='/0/0', values=leaf),
        ],
    )
    return _observed_frame([table])


def _price_row(code='001', qty='1,200.5', price='0', total='0', source='', spec='DN80'):
    return [code, '材', '试验管件', spec, '个', qty, price, total, source, 'false', 'true'] + [''] * 7


class Measure16And18ColumnRegressionTests(TestCase):
    def test_18_column_measures_allowed_readonly_but_fail_closed_for_write(self):
        headers_18 = list(MEASURE_HEADERS_16) + ['扩展列1', '扩展列2']
        capture = _measure_frame(headers_18, '1,180.00', '5.9', '1,180.00')
        # Read-only observation accepts 18-column measures table via required subset.
        validate_view_schema('措施项目', capture)
        # Write path MUST remain fail-closed with explicit column-width diagnostics.
        with self.assertRaisesRegex(Rejected, r'18 columns.*16-column') as ctx:
            measure_rows(capture)
        self.assertEqual(ctx.exception.code, 'MEASURE_RATE_SCOPE')

    def test_16_column_comma_formatted_amounts_and_ancestor_subtotal_guard(self):
        req = dict(path='/0/0', name='安全生产费', formula='RGF+JXF', expected='5.9', value='6')
        before = _measure_frame(MEASURE_HEADERS_16, '1,180.00', '5.9', '1,180.00', min_limit='1,180.00')
        after = _measure_frame(MEASURE_HEADERS_16, '1,200.00', '6', '1,200.00', min_limit='1,180.00')

        result = verify_delta(before, after, req, Decimal('20000'))
        self.assertEqual(result['delta'], '20.00')
        self.assertEqual(result['amount_after'], '1,200.00')

        # Ancestor subtotal drift must fail closed.
        drifted_ancestor = deepcopy(after)
        drifted_ancestor['tables'][0]['rows'][0]['values'][8] = '1,205.00'
        with self.assertRaisesRegex(Rejected, 'Ancestor measure subtotal delta mismatch'):
            verify_delta(before, drifted_ancestor, req, Decimal('20000'))

        # Malformed cell must raise Rejected instead of raw InvalidOperation.
        malformed = deepcopy(after)
        malformed['tables'][0]['rows'][1]['values'][8] = 'N/A'
        with self.assertRaises(Rejected) as ctx:
            verify_delta(before, malformed, req, Decimal('20000'))
        self.assertEqual(ctx.exception.code, 'MEASURE_RATE_SCOPE')

    def test_edit_measure_requires_trial_sha256_even_when_check_only_false(self):
        req = dict(
            command_id='cmd-measure-1',
            project_id='proj-1',
            unit=['工程', '土建'],
            path='/0/0',
            name='安全生产费',
            formula='RGF+JXF',
            expected='5.9',
            value='6',
        )
        with self.assertRaises(Rejected) as ctx:
            edit_measure(None, None, req, {}, check_only=False)
        self.assertEqual(ctx.exception.code, 'MEASURE_RATE_SCOPE')


class CrossUnitAndBatchQuotaRegressionTests(TestCase):
    def test_validate_unit_paths_rejects_boundary_violations(self):
        validate_unit_paths([['工程', f'单位{i}'] for i in range(12)])
        bad_cases = [
            [],
            [['工程', f'单位{i}'] for i in range(13)],
            [['工程', '单位1'], ['工程', '单位1']],
            [['单层']],
            [['工程', '非法\n换行']],
        ]
        for paths in bad_cases:
            with self.subTest(paths=paths), self.assertRaises(Rejected):
                validate_unit_paths(paths)

    def test_estimate_scope_rejects_multi_ancestor_branch_and_over_seven_units(self):
        def tree_frame(rows):
            return dict(navigation_inventory=dict(trees=[dict(complete=True, rows=rows)]))

        # Multi-branch tree with a second单项 branch must fail closed.
        multi_branch = [
            dict(path=['总工程'], current=False),
            dict(path=['总工程', '单项A'], current=False),
            dict(path=['总工程', '单项A', '土建'], current=True),
            dict(path=['总工程', '单项B'], current=False),
            dict(path=['总工程', '单项B', '安装'], current=False),
        ]
        with self.assertRaisesRegex(Rejected, '1-7 sibling units'):
            estimate_scope(tree_frame(multi_branch))

        # 8 sibling units exceed the verified 1-7 bound.
        eight_units = [dict(path=['总工程'], current=False)] + [
            dict(path=['总工程', f'单位{i}'], current=(i == 0)) for i in range(8)
        ]
        with self.assertRaisesRegex(Rejected, '1-7 sibling units'):
            estimate_scope(tree_frame(eight_units))

        # 7 sibling units under one ancestor chain succeed.
        seven_units = [dict(path=['总工程'], current=False)] + [
            dict(path=['总工程', f'单位{i}'], current=(i == 2)) for i in range(7)
        ]
        ordered = estimate_scope(tree_frame(seven_units))
        self.assertEqual(len(ordered), 7)
        self.assertEqual(ordered[0], ['总工程', '单位2'])

    @patch('gccp_foundation.application.native_section_run.verified_match')
    def test_section_batch_enforces_size_limit_and_fail_closed_duplicates(self, match):
        match.return_value = dict(code='3-1', name='管件', specialty='管网', unit='个')
        ctx = SessionContext('proj', 'sess', 2, '3', 4, 'file', 'profile')
        rows = [
            dict(row_path_session_only='/0', depth=0, values=['', '', '整个项目', ''] + [''] * 9),
            dict(row_path_session_only='/0/0', depth=1, values=['', '部', '分部甲', ''] + [''] * 9),
            dict(row_path_session_only='/0/0/0', depth=2, values=['1-1', '定', '原定额', '个'] + [''] * 9),
        ]
        cap = _observed_frame(
            [dict(headers=BUDGET_HEADERS, complete=True, model_id_session_only='M',
                  widget_id_session_only='W', current=dict(rows[-1], verified=True), rows=rows)],
            pid=2,
            birth='3',
        )
        base_item = lambda i: dict(
            section=['分部甲'], vendor_id=1, expect_unit='个', quantity='2', item_label=f'项{i}'
        )
        # 5 items accepted; 0 or 6 items rejected.
        ok = review_rows([base_item(i) for i in range(5)], None, 'cmd', {1: 'e'}, dict(vendors=['e']), ctx, cap)
        self.assertEqual(len(ok), 5)
        for count in (0, 6):
            with self.assertRaises(Rejected):
                review_rows([base_item(i) for i in range(count)], None, 'cmd', {1: 'e'}, dict(vendors=['e']), ctx, cap)


class ResourceIdentityReadbackRegressionTests(TestCase):
    def test_resource_detail_accepts_comma_quantities_and_blocks_drift(self):
        owner = '/0/0/1'
        budget_data = {
            owner: dict(values=['3-1', '定', '管道安装', 'm', '10', '0', '10', '5', '50', '', '', '', '']),
            owner + '/0': dict(values=['M01', '主', '镀锌钢管', 'm', '', '1', '1,200.5', '15', '18,007.50', '', '', '', '']),
        }
        detail_ok = [
            dict(
                row_path_session_only='/0',
                depth=0,
                values=['M01', '主', '镀锌钢管', 'DN100', 'm', '', '1,000.0', '1200.50', '1,500.00', '18007.50', 'false', 'true', '1000'],
            )
        ]
        validate_detail(budget_data, owner, detail_ok)

        # Summarizer & main_usage_review must parse comma-formatted quantities/prices without unknown flags.
        rolled = summarize([dict(path=owner, rows=detail_ok)])
        self.assertEqual(rolled['groups'][0]['quantity'], '1200.50')
        self.assertEqual(rolled['groups'][0]['market_prices'], ['1500.00'])
        self.assertEqual(rolled['review'], [])
        self.assertEqual(main_usage_review([dict(path=owner, rows=detail_ok)]), [])

        # True numeric drift must still fail closed.
        detail_drift = deepcopy(detail_ok)
        detail_drift[0]['values'][7] = '1200.51'
        with self.assertRaisesRegex(Rejected, 'identities or quantities differ'):
            validate_detail(budget_data, owner, detail_drift)

        # Non-direct main material grandchild must fail closed.
        nested = deepcopy(budget_data)
        nested[owner + '/0/0'] = nested.pop(owner + '/0')
        with self.assertRaisesRegex(Rejected, 'direct quota child'):
            validate_detail(nested, owner, detail_ok)

    def test_price_summary_variants_row_width_guard_and_comma_readback(self):
        for headers in SUMMARY_HEADER_VARIANTS:
            row = _price_row(qty='1,200.5', price='0', total='0')
            cap = dict(tables=[dict(headers=headers, complete=True, rows=[dict(values=row)])])
            self.assertEqual(summary(cap), [row])

        # Malformed truncated row must raise Rejected instead of IndexError.
        bad_row = _price_row()[:16]
        bad_cap = dict(tables=[dict(headers=SUMMARY_HEADERS, complete=True, rows=[dict(values=bad_row)])])
        with self.assertRaises(Rejected) as ctx:
            summary(bad_cap)
        self.assertEqual(ctx.exception.code, 'PRICE_SUMMARY_NOT_UNIQUE')

        # Duplicate 6-column identity must fail closed.
        dup_row = _price_row()
        dup_cap = dict(tables=[dict(headers=SUMMARY_HEADERS, complete=True,
                                    rows=[dict(values=dup_row), dict(values=dup_row.copy())])])
        with self.assertRaises(Rejected) as ctx:
            indexed_summary(dup_cap)
        self.assertEqual(ctx.exception.code, 'PRICE_SUMMARY_IDENTITY_DUPLICATE')

        # Comma-formatted current price matching & batch readback verification.
        before_row = _price_row(qty='1,000', price='0', total='0')
        after_row = _price_row(qty='1,000', price='1,234.50', total='1,234,500.00', source='北京信息价(2026年06月)')
        self.assertTrue(matches_current_price(dict(target=before_row[:5]), before_row))
        self.assertTrue(
            matches_current_price(
                dict(target=after_row[:5], expected_current=dict(price='1234.50', source=after_row[8], quantity='1000')),
                after_row,
            )
        )
        key = tuple(before_row[:6])
        observed = verify_price_batch(
            {key: before_row},
            {key: after_row},
            {key: ('1234.50', '北京信息价(2026年06月)')},
        )
        self.assertEqual(observed[key], after_row)

        # Total mismatch beyond 0.01 must still fail closed.
        wrong_total = after_row.copy()
        wrong_total[7] = '1,234,500.05'
        with self.assertRaises(ValueError):
            verify_price_batch({key: before_row}, {key: wrong_total}, {key: ('1234.50', '北京信息价(2026年06月)')})
