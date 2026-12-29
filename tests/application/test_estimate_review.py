from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_estimate_review import (
    BASES, FEES, FORMULA, NAMES, TOTALS, changes, check_view, money, previous_review, reconcile, scope, resource_change,
)
from gccp_foundation.application.native_estimate_report import FORMULAS, assess, cost_changes, report_snapshot
from gccp_foundation.application.native_price import SUMMARY_HEADERS
from gccp_foundation.application.native_quantity_batch import HEADERS


def model(headers, rows):
    return dict(headers=headers, complete=True, root_rows=len(rows), model_id_session_only='1',
                widget_id_session_only='2', rows=[dict(row_path_session_only=f'/{n}', depth=0, values=r)
                                                 for n,r in enumerate(rows)])


def frame(path, tab, *tables):
    inventory = dict(tabs=[dict(text=tab, current=True, enabled=True)],
                     trees=[dict(complete=True, rows=[dict(path=path[:i],current=i==len(path)) for i in (1,2,3) if i<=len(path)])])
    if tab == '人材机汇总':
        inventory['trees'].append(dict(complete=True,rows=[dict(path=['所有人材机'],current=True)]))
    return dict(status='observed', pid=2, created_filetime='3', callback_on_app_thread=True,
                business_dispatches=0, navigation_inventory=inventory, tables=list(tables))


class ReviewTests(TestCase):
    def setUp(self):
        self.path = ['工程','单项','甲']
        budget = model(HEADERS, [['','','整个项目','','','','0','','100','','','','']])
        self.amounts = dict(A='100', E='2', **{'':'102'})
        formulas = dict(FORMULAS,A='ZJF+ZCF+SBF', **{'':FORMULA})
        self.fees = [[str(n),k,v,formulas.get(k,''),'','2' if k=='E' else '0',self.amounts.get(k,'0'),'','','']
                     for n,(k,v) in enumerate(NAMES.items())]
        bases = dict(ZJF='直接费', ZCF='主材费', SBF='设备费', CSXMHJ='措施项目合计', RGF='人工费',
                     JXF='机械费', AQSCBZHCSF='安全生产标准化措施费', SGLJCWYSF='施工垃圾场外运输和消纳费')
        self.price = ['1','材','管','甲','m','2','50','100','参考(2026年9月)','false','true']+['']*7
        self.unit = dict(path=self.path, budget=frame(self.path,'预算书',budget),
                         fees=frame(self.path,'费用汇总',model(FEES,self.fees),
                                    model(BASES,[[k,v,'100' if k=='ZJF' else '0'] for k,v in bases.items()])),
                         prices=frame(self.path,'人材机汇总',model(SUMMARY_HEADERS,[self.price])))
        row = ['102','','','','100','0','0','0','2','0','0','0']
        self.parent = frame(self.path[:2],'造价分析',model(TOTALS,[['1','甲']+row,['','合计']+row]))

    def result(self):
        return reconcile([self.unit], self.parent, Decimal('102'))

    def envelope(self):
        return dict(status='ok', data=dict(review=self.result(), observations=[self.unit], parent=self.parent,
                     sha256='a'*64, format=dict(overview='ProjectAmount=102'), timing_ms=dict(total=2.3),
                     document='test.GPB7', unit_count=1, capabilities=dict(read=True,estimate_review=True,write=False),
                     business_dispatches=0, save_dispatches=0))

    def test_report_no_live_calls_with_recognized_fee_schedule(self):
        with TemporaryDirectory() as d:
            path=Path(d)/'review.json'
            ref=self.envelope()
            path.write_text(json.dumps(ref))
            report=report_snapshot(path,'2026-10')
            self.assertFalse(report['live_revalidated'])
            self.assertTrue(report['totals_match'] and report['rates_match'])
            self.assertEqual(report['outside_period'][0]['month'],'2026-09')
            self.assertIn('显示合价 100',report['markdown'])
            ref['data']['review']['project_amount']='103'
            path.write_text(json.dumps(ref))
            with self.assertRaises(Rejected):
                previous_review(path)

    def test_amount_mismatch_not_silent(self):
        self.parent['tables'][0]['rows'][1]['values'][2]='103'
        self.assertEqual(len(self.result()['totals_discrepancies']),2)
        self.assertFalse(self.result()['totals_match'])

    def test_rate_mismatch_unknown_expression_and_half_cent(self):
        e=next(r for r in self.fees if r[1]=='E')
        e[5]='2.005'
        report=assess([self.unit])
        self.assertEqual(report['rate_checks'][0]['expected'],'2.01')
        self.assertFalse(report['rates_match'])
        e[3]='A*1'
        self.assertEqual(assess([self.unit])['rate_checks'][0]['status'],'unverified')

    def test_project_shape_and_ambiguous_filters_fail_closed(self):
        view=self.unit['prices']
        check_view(view,self.path,'人材机汇总')
        view['navigation_inventory']['trees'][1]['rows'].append(dict(path=['主材'],current=True))
        with self.assertRaises(Rejected):
            check_view(view,self.path,'人材机汇总')
        tree=self.unit['budget']['navigation_inventory']['trees'][0]
        tree['rows'].append(dict(path=['工程','乙'],current=False))
        with self.assertRaises(Rejected):
            scope(self.unit['budget'])

    def test_only_known_filtered_resource_tree_can_be_expanded(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from gccp_foundation.application.native_estimate_review import _expand_resource_filter
        from gccp_foundation.application.native_cli import Rejected
        host = dict(pid=17, created_filetime='99')
        ok = dict(**host, status='observed', callback_on_app_thread=True, business_dispatches=0)
        fresh = dict(deepcopy(self.unit['prices']), **ok)
        frame = deepcopy(fresh)
        rows = frame['navigation_inventory']['trees'][1]['rows']
        child = ['所有人材机', '材料表']
        rows[0]['current'] = False
        rows.append(dict(path=child, current=True))
        bridge = Mock(records=[])
        bridge.call.return_value = dict(**ok, selected_path=child[:1], application_selection_changed=True)
        def expand(p, path=None):
            return _expand_resource_filter(p, path or self.path, bridge, SimpleNamespace(**host),
                                           lambda _: dict(capture=fresh), Mock(), 6)
        self.assertEqual(expand(fresh), (fresh, None))
        with self.assertRaises(Rejected):
            expand(frame, ['其他单位'])
        rows.append(dict(path=['所有人材机'], current=False))
        with self.assertRaises(Rejected):
            expand(frame)
        rows.pop()
        bridge.records = [1]*41
        with self.assertRaises(Rejected):
            expand(frame)
        bridge.call.assert_not_called()
        bridge.records = []
        self.assertEqual(expand(frame), (fresh, child))
        bridge.call.assert_called_once_with('read.navigate', expected_target=dict(unit_path=child[:1], tab='', ribbon=''))
        fresh['pid'] += 1
        with self.assertRaises(Rejected):
            expand(frame)
        bridge.call.return_value['business_dispatches'] = 1
        with self.assertRaises(Rejected):
            expand(frame)

    def test_full_ancestor_chain_and_leaf_siblings(self):
        path=['工程','大项','单项','甲']
        tree=dict(complete=True,rows=[dict(path=path[:i],current=i==len(path)) for i in range(1,len(path)+1)])
        tree['rows'].append(dict(path=path[:-1]+['乙'],current=False))
        snapshot=dict(navigation_inventory=dict(trees=[tree]))
        self.assertEqual(scope(snapshot),[path,path[:-1]+['乙']])
        tree['rows'].append(dict(path=['工程','另一个大项'],current=False))
        with self.assertRaises(Rejected):
            scope(snapshot)
        tree['rows'].pop()
        tree['rows'].append(dict(path=path+['非叶'],current=False))
        with self.assertRaises(Rejected):
            scope(snapshot)

    def test_excess_units_and_duplicate_totals(self):
        tree=self.unit['budget']['navigation_inventory']['trees'][0]
        tree['rows'].extend(dict(path=['工程','单项',str(i)],current=False) for i in range(7))
        with self.assertRaises(Rejected):
            scope(self.unit['budget'])
        self.parent['tables'][0]['rows'][1]['values'][1]='甲'
        with self.assertRaises(Rejected):
            self.result()

    def test_blank_locked_price_still_flagged(self):
        self.price[6:10]=['','','','true']
        result=self.result()
        self.assertEqual(result['market_review'][0]['reason'],'missing_market_price')
        self.assertIsNone(result['units'][0]['resource_display_sum'])
        self.assertIsNone(assess([self.unit])['sources'][0]['displayed_amount'])

    def test_budget_supplement_not_in_summary(self):
        t=self.unit['budget']['tables'][0]
        t['rows'].append(dict(row_path_session_only='/0/1',depth=1,
                              values=['补1','补','阀门','个','1','','1','0','0','','','','']))
        self.assertEqual(self.result()['units'][0]['budget_review'][0]['reason'],'missing_unit_price')

    def test_auxiliary_panel_change_is_not_a_budget_edit(self):
        old = deepcopy(self.envelope()['data'])
        self.unit['budget']['tables'].insert(0, model(['附表'], [['随选区变化']]))
        delta = changes(old, [self.unit], self.parent, self.result())
        self.assertEqual(delta['units'], [])
        self.assertEqual(delta['auxiliary_budget_tables_changed'], [self.path])

    def test_reference_delta_reports_source_and_quantity(self):
        before=deepcopy(self.envelope()['data'])
        self.price[5]='4'
        self.price[8]='变动'
        delta=changes(before,[self.unit],self.parent,self.result())
        self.assertEqual(delta['units'][0]['changed_tables'],['prices'])
        self.assertEqual(delta['units'][0]['price_rows'][0]['after'][0][0],'4')

    def test_unrecognized_amount_and_period(self):
        for bad in ['-','1,2.2','0.005','NaN','1e3']:
            with self.assertRaises(Rejected):
                money(bad)
        self.assertEqual(money('1,200.50'),Decimal('1200.5'))
        with self.assertRaises(Rejected):
            assess([self.unit],'2026-13')

    def test_wrong_scope_and_duplicate_json_rejected(self):
        with TemporaryDirectory() as d:
            path=Path(d)/'review.json'
            path.write_text(json.dumps(self.envelope()))
            with self.assertRaises(Rejected):
                previous_review(path,Path('other.GPB7').resolve())
            path.write_text('{"data":{},"data":{}}')
            with self.assertRaises(Rejected):
                previous_review(path)

    def test_resource_change_keeps_price_and_source_changes_visible(self):
        item = self.price[5:]
        for field, value, reason in [(0,'3','quantity'), (1,'50.00','format_only'), (1,'53','price'),
                                     (2,'101','amount_or_unknown'), (3,'new','source'), (4,'true','attributes')]:
            other = item.copy()
            other[field] = value
            self.assertEqual(resource_change((),[item],[other])['kind'], reason)
        self.assertEqual(resource_change((),[item,item],[item])['kind'],'ambiguous')
        self.assertEqual(resource_change((),[item],[])['kind'],'removed')

    def test_component_bridge_does_not_double_count_subtotals(self):
        old=deepcopy(self.envelope()['data'])
        for row in self.fees:
            if row[1] in ('','E'):
                row[6] = str(money(row[6])+1)
            if row[1]=='E':
                row[5]='3'
        for row in self.parent['tables'][0]['rows']:
            row['values'][2]='103'
            row['values'][10]='3'
        result=cost_changes(old,self.envelope()['data'])
        self.assertTrue(result['reconciled'])
        self.assertEqual(result['amount_delta'],'1')
        self.assertEqual(result['units'][0]['changed_fee_settings'],['E'])
        next(r for r in self.fees if r[1]=='E')[6]='4'
        self.assertFalse(cost_changes(old,self.envelope()['data'])['reconciled'])

    def test_session_reserves_fallback_and_restore_before_any_navigation(self):
        from unittest.mock import Mock
        from gccp_foundation.application.native_estimate_review import review
        bridge=Mock(records=['read']*39)
        with self.assertRaises(Rejected) as e:
            review(bridge,lambda _:dict(capture=self.unit['budget']),Mock(),Mock(),'ProjectAmount=102')
        self.assertEqual(e.exception.code,'READ_SESSION_LIMIT')
        bridge.call.assert_not_called()

    def test_insertion_resources_match_only_unique_summary_deltas(self):
        from gccp_foundation.application.native_estimate_report import resource_checks
        group = dict(code='1',kind='材',name='管',specification='甲',unit='m',quantity='3',
                     uses=[dict(path='/0/1/1')],market_prices=['50'],price_conflict=False)
        new = deepcopy(self.unit)
        rows = new['prices']['tables'][0]['rows']
        rows[0]['values'][5]='5'
        def check(g):
            return resource_checks(self.unit,new,[g])[0]['status']
        self.assertEqual(check(group),'matched')
        self.assertEqual(check(dict(group,quantity='4')),'different')
        self.assertEqual(check(dict(group,quantity=None)),'unverified')
        self.assertEqual(check(dict(group,specification='乙')),'unverified')
        new['prices']['tables'][0] = model(SUMMARY_HEADERS,[self.price,self.price])
        self.assertEqual(check(group),'unverified')

    def test_section_receipts_are_distinct_from_current_budget(self):
        from gccp_foundation.application.native_estimate_report import match_section
        from gccp_foundation.application.native_bootstrap import budget_rows_sha256
        base=self.envelope()['data']
        final=deepcopy(base)
        final['observations'][0]['budget']['tables'][0]['rows'][0]['values'][8]='112'
        plan=dict(scope=dict(disk=base['sha256'],view=dict(budget_sha256=budget_rows_sha256(self.unit['budget']))),
                  section=None,command_id='batch',items=[dict(section=[s]) for s in ('甲','乙','甲')])
        proof=dict(complete=True,plan=plan,resource_review=dict(groups=[],review=[]),budget_delta='12',
                   budget_sha256=budget_rows_sha256(final['observations'][0]['budget']),
                   verified=[dict(budget_delta=str(n)) for n in (3,4,5)])
        result=match_section(proof,base,final)
        self.assertTrue(result['target_matches'])
        self.assertEqual(result['sections'],[dict(path=['甲'],amount='8'),dict(path=['乙'],amount='4')])
        self.assertFalse(match_section(proof,base,base)['target_matches'])
        for bad in (dict(proof,complete=False),dict(proof,plan=dict(plan,scope=dict(disk='other')))):
            with self.assertRaises(Rejected):
                match_section(bad,base,final)
        base['observations'].append(dict(self.unit,path=['工程','单项','乙']))
        with self.assertRaises(Rejected):
            match_section(proof,base,final)

    def test_evidence_options_never_fall_back_silently(self):
        for opts in [dict(plan='file'),dict(batch_id='x'),dict(state=Path('missing')),
                     dict(batch_id='x',state=Path('missing')),dict(compare_with='a',plan='b')]:
            with self.assertRaises(Rejected):
                report_snapshot(None,None,**opts)

    def test_comparison_requires_same_document(self):
        with TemporaryDirectory() as d:
            a,b = (Path(d)/name for name in ('a','b'))
            first=self.envelope()
            a.write_text(json.dumps(first))
            first['data']['document']='other.gpb7'
            b.write_text(json.dumps(first))
            with self.assertRaises(Rejected):
                report_snapshot(a,None,b)
