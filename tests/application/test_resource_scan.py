from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_resource_scan import (RESOURCE_HEADERS, scan, scan_batches, scan_resources,
                                                             summarize, validate_paths)
from gccp_foundation.application.native_quantity_batch import HEADERS, budget_rows_sha256


PATHS = ['/0/0/1', '/0/0/2']


def fixture(owner, column=0):
    rows = []
    for i, path in enumerate(PATHS):
        values = ['3-1', '定', '管件', '个', '2', '0', '2', '3', '6', '', '', '', str(i)]
        rows.append(dict(row_path_session_only=path, depth=2, values=values))
        material = [str(i), '主', '样品', '个', '', '2', '4', '5', '20', '', '', '', '']
        rows.append(dict(row_path_session_only=path+'/0', depth=3, values=material))
    selected = dict(verified=True, model_session_id='m', row_path_session_only=owner,
                    column_session_only=column, values=rows[PATHS.index(owner)*2]['values'])
    budget = dict(headers=HEADERS, complete=True, model_id_session_only='m', widget_id_session_only='w',
                  rows=rows, current=selected)
    values = [str(PATHS.index(owner)), '主', '样品', '', '个', '', '2', '4', '5', '20', 'false', 'true', '2']
    resources = dict(headers=list(RESOURCE_HEADERS), complete=True, model_id_session_only='r',
                     rows=[dict(row_path_session_only='/0', depth=0, values=values)])
    return dict(pid=1, created_filetime='2', status='observed', callback_on_app_thread=True,
                application_selection_changed=True, business_dispatches=0, tables=[resources, budget])


class ResourceScanTests(TestCase):
    def test_relative_navigation_root_is_absolute_in_host(self):
        from pathlib import Path
        from gccp_foundation.application.native_build import TEMPLATES
        from gccp_foundation.application.native_runtime import render_transport
        directory = Path('relative') / 'navigation' / 'session'
        session = dict(pid=1, created_filetime='2', hwnd=3)
        rendered = render_transport(TEMPLATES, directory, 'scan-test', session, 'profile', 'title')
        self.assertIn('"' + (directory/'build').resolve().as_posix() + '/"', rendered['bridge.cpp'])

    def test_section_anchor_restored_without_using_summary_as_quota_detail(self):
        from gccp_foundation.application.native_resource_scan import SECTION_HEADERS
        anchor = fixture(PATHS[0], 3)
        resources, budget = anchor['tables']
        section = dict(row_path_session_only='/0/0', depth=1, values=['', '部', '分部'] + ['']*10)
        for frame in (anchor, self.responses[1]):
            frame['tables'][1]['rows'].insert(0, section)
        budget['current'].update(row_path_session_only='/0/0', values=section['values'])
        resources['headers'] = SECTION_HEADERS
        resources['rows'][0]['values'] = ['A', '主', '汇总', '', '个', '2', '1', '2']
        self.initial = anchor
        self.responses = [anchor, self.responses[1], anchor, deepcopy(anchor)]
        result = self.run_scan()
        self.assertEqual(result['restored_selection'], dict(path='/0/0', column=3))
        self.assertEqual([i['path'] for i in result['items']], PATHS[1:])
        self.responses[-1]['tables'][0]['rows'][0]['values'][5] = '3'
        with self.assertRaisesRegex(Rejected, 'final resource'):
            self.run_scan()

    def setUp(self):
        self.initial = fixture(PATHS[0], 4)
        self.responses = [self.initial, fixture(PATHS[1]), fixture(PATHS[0], 4), deepcopy(self.initial)]
        self.verify = Mock()
        self.bridge = Mock(records=[])

    def run_scan(self, double=False):
        self.bridge.call.side_effect = self.responses
        return scan(self.bridge, SimpleNamespace(pid=1, created_filetime='2'), self.initial['tables'][1],
                    budget_rows_sha256(self.initial), [PATHS[1]], self.verify, double)

    def test_selection_is_restored_and_independently_read(self):
        result = self.run_scan()
        self.assertEqual(result['business_dispatches'], 0)
        self.assertEqual(result['resource_rows'], 1)
        self.assertEqual(result['restored_selection'], dict(path=PATHS[0], column=4))
        self.assertEqual(self.bridge.call.call_args_list[2].kwargs['expected_target']['focus_column'], 4)
        self.assertEqual([c.args[0] for c in self.bridge.call.call_args_list],
                         ['inspect','material.focus','material.focus','inspect'])
        self.assertEqual(self.verify.call_count, 3)

    def test_partial_or_stale_resource_table_is_not_reported(self):
        for change in ('stale','changed','incomplete','wrong','dispatch','column'):
            with self.subTest(change=change):
                frame = self.responses[1] = fixture(PATHS[1])
                resource, budget = frame['tables']
                if change == 'stale':
                    resource['rows'][0]['values'][0] = '0'
                elif change == 'changed':
                    budget['rows'][0]['values'][2] = '漂移'
                elif change == 'incomplete':
                    resource['complete'] = False
                elif change == 'wrong':
                    budget['current']['row_path_session_only'] = PATHS[0]
                elif change == 'dispatch':
                    frame['business_dispatches'] = 1
                else:
                    budget['current']['column_session_only'] = 4
                with self.assertRaises(ValueError):
                    self.run_scan()

    def test_double_read_detects_delayed_price_change(self):
        later = fixture(PATHS[1])
        later['tables'][0]['rows'][0]['values'][8] = '6'
        self.responses.insert(2, later)
        with self.assertRaisesRegex(Rejected, 'after selection'):
            self.run_scan(True)

    def test_failure_to_restore_initial_resources_is_not_success(self):
        self.responses[-1]['tables'][0]['rows'][0]['values'][8] = '6'
        with self.assertRaisesRegex(Rejected, 'final resource'):
            self.run_scan()

    def test_reject_bad_duplicate_and_non_quota_paths(self):
        rows = {r['row_path_session_only']:r for r in self.initial['tables'][1]['rows']}
        validate_paths(PATHS, rows)
        for paths in ([], PATHS*2, PATHS*11, ['/0/0/1/0'], ['/0/0/100'], [None], [['x']]):
            with self.assertRaises(Rejected):
                validate_paths(paths, rows)

    def run_group(self, frames):
        group = dict(status='observed', nonce='n', pid=1, created_filetime='2',
                     callback_on_app_thread=True, business_dispatches=0, snapshots=frames)
        self.bridge.call.side_effect = [self.initial, group, fixture(PATHS[0], 4), self.initial]
        return scan(self.bridge, SimpleNamespace(pid=1, created_filetime='2'), self.initial['tables'][1],
                    budget_rows_sha256(self.initial), PATHS, self.verify, False, 5)

    def test_grouped_observations_in_order(self):
        data = self.run_group([dict(fixture(path), nonce='n') for path in PATHS])
        self.assertEqual([s['path'] for s in data['items']], PATHS)
        self.assertEqual([c.args[0] for c in self.bridge.call.call_args_list],
                         ['inspect','resource.observe','material.focus','inspect'])
        self.assertEqual(data['group_size'], 5)

    def test_missing_reordered_or_foreign_group_is_blocked(self):
        one, two = [dict(fixture(path), nonce='n') for path in PATHS]
        for frames in ([one], [two,one], [one,dict(two, nonce='other')], [one,dict(two, pid=3)],
                       [one,dict(two, business_dispatches=1)], [one,dict(two, application_selection_changed=False)]):
            with self.assertRaises(Rejected):
                self.run_group(frames)

    def test_group_bounds_checked_before_observation(self):
        for size, double in [(0,False),(6,False),(2,True),(True,False)]:
            with self.assertRaisesRegex(Rejected, 'group size'):
                scan_resources(None, None, 'a', '0'*64, None, PATHS, group_size=size, double_read=double)

    def test_whole_budget_partitions_reserve_restore_and_never_exceed_48_calls(self):
        paths = [f'/0/1/{i}' for i in range(500)]
        data = {key: dict(values=['3-1','定']) for key in paths}
        for size, double in [(1,True),(1,False),(2,False),(5,False)]:
            batches = scan_batches(paths, data, size, double)
            self.assertEqual([key for group in batches for key in group], paths)
            for group in batches:
                calls = ((len(group)+size-1)//size) * (2 if double else 1)
                self.assertLessEqual(calls+3, 48)
        self.assertEqual(len(scan_batches(paths[:63], data, 5, False)), 1)
        with self.assertRaises(Rejected):
            validate_paths(paths[:21], data)

    def test_rollup_keeps_precise_prices_and_separates_specifications(self):
        items = [dict(path=p, rows=fixture(PATHS[0])['tables'][0]['rows']) for p in PATHS]
        items[0]['rows'][0]['values'][8] = '1.6800000000000002'
        result = summarize(items)
        self.assertEqual(result['price_conflicts'], 1)
        self.assertEqual(result['groups'][0]['quantity'], '8')
        self.assertEqual(result['groups'][0]['market_prices'], ['1.6800000000000002', '5'])
        items[1]['rows'][0]['values'][3] = 'DN300'
        self.assertEqual(summarize(items)['identity_count'], 2)

    def test_percentage_locked_zero_price_and_excluded_are_not_silent(self):
        item = dict(path=PATHS[0], rows=fixture(PATHS[0])['tables'][0]['rows'])
        v = item['rows'][0]['values']
        v[4], v[8], v[10] = '%', '0', 'true'
        s = summarize([item])
        self.assertIsNone(s['groups'][0]['quantity'])
        self.assertEqual(s['review'][0]['flags'], ['zero_price_with_quantity', 'locked_or_unknown'])
        v[4], v[8], v[11] = '个', 'NaN', 'false'
        s = summarize([item])
        self.assertIsNone(s['groups'][0]['quantity'])
        self.assertIn('unknown_market_price', s['review'][0]['flags'])
        self.assertIn('excluded_or_unknown', s['review'][0]['flags'])

    def test_main_usage_compares_only_numeric_values_not_formats(self):
        from gccp_foundation.application.native_resource_scan import main_usage_review
        item = dict(path=PATHS[0], rows=fixture(PATHS[0])['tables'][0]['rows'][:1])
        v = item['rows'][0]['values']
        v[1],v[6],v[12] = '主','1.0','1'
        self.assertEqual(main_usage_review([item]),[])
        self.assertEqual(set(summarize([item])),{'identity_count','category_counts','groups','price_conflicts','review'})
        for original, status in [('2','different'), ('','unknown'), ('NaN','unknown')]:
            v[12]=original
            result, = main_usage_review([item])
            self.assertNotIn('main_usage_review', summarize([item]))
            self.assertEqual((result['status'],result['current'],result['original']), (status,'1.0',original))
