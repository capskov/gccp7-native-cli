from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_estimate_review import FEES
from gccp_foundation.application.native_price import SUMMARY_HEADERS
from gccp_foundation.application.native_quantity_batch import HEADERS
from gccp_foundation.application.native_quantity_plan import reviewed_plan
from gccp_foundation.application.quota_reuse import screen_reuse, reuse_paths
from gccp_foundation.application.native_resource_scan import RESOURCE_HEADERS, scan_identity, scan_digest
from gccp_foundation.application.native_bootstrap import budget_rows_sha256
from gccp_foundation.application.native_template_plan import advance, compile_template, draft, next_quantity, next_section


def table(headers, values):
    return dict(complete=True, headers=headers, root_rows=len(values),
                rows=[dict(row_path_session_only=f'/{i}', depth=0, values=v) for i,v in enumerate(values)])


def estimate(n=2):
    def row(path, values):
        return dict(depth=path.count('/')-1, row_path_session_only=path, values=values)
    data = [row(p, ['',kind,name,'','','','0','',str(n*2),'','','',''])
            for p,kind,name in [('/0','','整个项目'),('/0/0','部','安装')]]
    prices = []
    for i in range(n):
        p = f'/0/0/{i}'
        data.append(row(p, ['3-1','定','管件','个','1','0','1','2','2','','','','段'+str(i)]))
        data.append(row(p+'/0', [str(i),'主','弯头','个','','1','1','5','5','','','','']))
        prices.append([str(i),'主','弯头','DN100','个','1','5','5','原价','false','true']+['']*7)
    budget = dict(rows=data, headers=HEADERS, complete=True, widget_id_session_only='w', model_id_session_only='m')
    unit = dict(path=['工程','单项','管网'], budget=dict(tables=[budget], pid=5, created_filetime='6',
                status='observed', business_dispatches=0, callback_on_app_thread=True),
                prices=dict(tables=[table(SUMMARY_HEADERS, prices)]),
                fees=dict(tables=[table(FEES, [['1','F','管理费','A','','3','10','','','true']])]))
    return dict(document='test.GPB7', sha256='1'*64, observations=[unit])


def item(i, value='2'):
    return dict(section=['安装'], quota_code='3-1', unit='个', name='管件', note='段'+str(i),
                expected='1', value=value)


def add(label='支管'):
    return dict(section=['安装'], vendor_id=6623, expect_unit='个', quantity='2', item_label=label)


def request(*targets):
    return dict(units=[dict(unit=['工程','单项','管网'], items=list(targets))])


class EstimateScreenTests(TestCase):
    def setUp(self):
        self.e = estimate()
        self.u = self.e['observations'][0]
        self.rows = self.u['budget']['tables'][0]['rows']
        self.prices = self.u['prices']['tables'][0]['rows']
        self.groups = [dict(quota=dict(code='3-1', name='管件', unit='个'), variants=[
            dict(material_code=str(i), material_name='弯头', material_spec='DN100',
                 material_unit='个', parent_sections=['安装'], quantity='1') for i in range(2)])]

    def screen(self):
        return screen_reuse(self.e,self.u['path'],dict(groups=self.groups))

    def scan(self,i):
        capture = self.u['budget']
        identity = scan_identity(capture,capture['tables'][0],'project',self.e['sha256'])
        m = [str(i),'主','弯头','DN100','个','0','1','1','5','5','false','true','2' if i else '1']
        item = dict(path=f'/0/0/{i}', quota=self.rows[2+2*i]['values'],
                    rows=[dict(row_path_session_only='/0',depth=0,values=m)])
        data = dict(items=[item],quotas=1,resource_rows=1,budget_sha256=budget_rows_sha256(capture),
                    status='quota_resources_observed',resource_headers=RESOURCE_HEADERS,scope='reuse',
                    business_dispatches=0,save_dispatches=0,identity=identity)
        data['scan_sha256'] = scan_digest(data)
        return dict(status='ok',data=data)

    def test_coverage_is_incremental_but_never_enables_export(self):
        self.groups[0]['variants'][0]['quantity']='2'
        def check(*parts):
            return screen_reuse(self.e,self.u['path'],dict(groups=self.groups),scans=parts,project_id='project')
        first,second=self.scan(0),self.scan(1)
        r=check(first)
        self.assertEqual((r['covered_rows'],r['detail_rows']), (1,2))
        self.assertEqual(r['unobserved_candidates'],['/0/0/1'])
        r=check(first,second)
        self.assertEqual(r['observed_decisions'],dict(change=1,keep=1))
        self.assertEqual(r['main_usage_review'][0]['original'],'2')
        self.assertIsNone(r['detail_request'])
        self.assertFalse(r['plan_available'])
        self.assertEqual(r['next_action'],'review_observed_details')
        d=second['data']
        d['items'][0]['rows'][0]['values'][6]='3'
        d['scan_sha256']=scan_digest(d)
        with self.assertRaisesRegex(Rejected,'usage differ'):
            check(first,second)

    def test_zero_main_consumption_keeps_same_code_siblings_for_review(self):
        self.rows[3]['values'][5]='0'
        result=self.screen()
        self.assertEqual(result['detail_rows'],2)
        self.assertIn('nonpositive_usage',result['variants'][0]['flags'])

    def test_unchanged_variants_no_detail_request_or_write_authority(self):
        result = self.screen()
        self.assertEqual(result['decisions'], {'matched_in_estimate':2})
        self.assertEqual(result['skipped_selections'],2)
        self.assertIsNone(result['detail_request'])
        self.assertFalse(result['plan_available'])
        with self.assertRaises(Rejected):
            screen_reuse(self.e,['管网'],self.groups[0])

    def test_changed_variant_keeps_all_overlapping_siblings_and_requests(self):
        self.groups[0]['variants'][1]['quantity']='2'
        result = self.screen()
        self.assertEqual(result['decisions']['change_needs_detail'],1)
        self.assertEqual(result['detail_rows'],2)
        self.assertEqual(result['detail_request']['groups'],self.groups)
        self.assertTrue(all(item['included_in_detail_request'] for item in result['variants']))

    def test_disjoint_scopes_reduce_request_and_reuse_existing_navigation(self):
        self.rows[4]['values'][0]='3-2'
        self.groups.append(dict(quota=dict(self.groups[0]['quota'],code='3-2'),
                                variants=[self.groups[0]['variants'].pop()]))
        self.prices[1]['values'][8]=''
        result = self.screen()
        self.assertEqual(result['detail_request']['groups'],self.groups[1:])
        self.assertEqual(result['skipped_selections'],1)
        snap=dict(status='ok',data=self.u['budget'])
        self.assertEqual(reuse_paths(snap,result['detail_request']),['/0/0/1'])

    def test_price_spec_lock_or_quantity_drift_keeps_details(self):
        for col,value in [(3,''),(5,'100'),(6,'9'),(9,'true'),(10,'false')]:
            row=self.prices[0]['values']
            old=row[col]
            row[col]=value
            self.assertEqual(self.screen()['detail_rows'],2)
            row[col]=old
        self.rows[2]['values'][4]='1*1'
        self.assertEqual(self.screen()['decisions']['quantity_expression'],1)

    def test_matching_rows_cannot_disappear_on_ambiguous_join(self):
        self.rows[5]['values'][0]='0'
        self.assertIn('untraced_material',self.screen()['decisions'])
        self.prices[0]['values'][5]='2'
        self.groups[0]['variants'].pop()
        self.assertEqual(self.screen()['decisions'],{'material_not_unique':1})
        self.groups[0]['variants'][0]['quota_note']='段1'
        self.assertEqual(self.screen()['decisions'],{'matched_in_estimate':1})

    def test_rejects_unowned_material_and_mixed_export_modes(self):
        from gccp_foundation.application.native_cli import build_parser
        from gccp_foundation.application.quota_reuse import reuse_command
        self.rows[3]['row_path_session_only']='/0/0/2'
        self.rows[3]['depth']=2
        with self.assertRaises(Rejected):
            self.screen()
        for flags in [['--draft'], ['--request','unused','--emit-plan'], ['--request','unused','--capture','unused']]:
            with self.assertRaises(Rejected):
                args = build_parser().parse_args(['quota-reuse-plan','--estimate','unused','--unit-path','管网',*flags])
                reuse_command(args)

    def test_clone_and_absent_quota_do_not_count_as_matching(self):
        self.groups[0]['source_material_code']='0'
        self.groups[0]['variants'][0]['material_code']=None
        self.assertEqual(self.screen()['decisions']['clone_needs_detail'],1)
        self.groups[0]['quota']['code']='3-3'
        result=self.screen()
        self.assertEqual(result['next_action'],'review_missing_quota')
        self.assertIsNone(result['detail_request'])


class TemplatePlanTests(TestCase):
    def setUp(self):
        self.e = estimate()
        self.unit = self.e['observations'][0]
        self.snap = dict(status='ok', data=self.unit['budget'])
        self.rows = self.unit['budget']['tables'][0]['rows']

    def export(self, plan, sha=None):
        return next_quantity(self.e, plan, sha or plan['plan_sha256'], self.snap, 'project', '1'*64)

    def test_mixed_goals_order_by_operation_and_bind_first_phase_only(self):
        plan = compile_template(self.e, request(add(), item(1), item(0,'1')))
        u = plan['units'][0]
        self.assertEqual(u['decisions'], dict(insert=1, change=1, keep=1))
        self.assertEqual([r['row_operations'] for r in u['routes']], [2,5,7,5])
        self.assertEqual([r['operation'] for r in u['phases']], ['quota-quantity-batch','quota-run'])
        self.assertEqual(u['phases'][1]['section_items'], [add()])
        self.assertEqual(u['routes'][1]['priced_main_rows_to_recheck'], [0,1])
        q = self.export(plan)
        self.assertEqual(q['quota_delta'], '2')
        self.assertEqual(q, reviewed_plan(self.snap, dict(status='ok',data=q), 'project', '1'*64))

    def test_draft_no_changes_and_unsupported_items_visible(self):
        self.rows[-2]['values'][1] = '换'
        d = draft(self.e)
        self.assertEqual((d['suggested'], len(d['skipped'])), (1,1))
        p = compile_template(self.e, d['request'])
        self.assertEqual(p['status'], 'targets_already_met')
        self.assertEqual(p['guidance']['action'], 'review_scope_and_cost')
        self.assertEqual(p['guidance']['unclaimed_rows_in_selected_units'], 1)
        self.assertEqual(p['units'][0]['review_only_surplus'], [])
        self.assertIsNone(p['next_step'])

    def test_complete_section_only_identifies_surplus_for_review(self):
        r = request(item(0))
        r['units'][0]['complete_sections'] = [['安装']]
        plan = compile_template(self.e, r)
        u = plan['units'][0]
        self.assertEqual(u['review_only_surplus'], ['/0/0/1'])
        self.assertEqual(u['routes'][0]['priced_main_rows_to_recheck'], [1])
        self.assertEqual(plan['status'], 'review_required')
        self.assertEqual(plan['guidance']['action'], 'resolve_blockers')
        self.assertIn('cleanup_review_required', plan['guidance']['blockers'][0]['reasons'])
        self.assertIsNone(plan['guidance']['strategy'])
        self.assertIsNone(plan['next_step'])
        with self.assertRaises(Rejected):
            self.export(plan)
        r['units'][0]['items'] = []
        self.assertEqual(len(compile_template(self.e,r)['units'][0]['review_only_surplus']), 2)

    def test_duplicate_and_ambiguous_targets_block_every_phase(self):
        vague = item(0)
        del vague['note']
        for req in (request(item(1),vague),request(item(0),item(0,'1')),request(add(),add()),
                    request(item(0),dict(item(1),expected='3')),request(item(0),item(8))):
            plan = compile_template(self.e, req)
            self.assertEqual(plan['status'], 'review_required')
            self.assertIsNone(plan['next_step'])
        vague['material'] = ['1','弯头','DN100','个']
        self.assertEqual(compile_template(self.e,request(vague))['units'][0]['results'][0]['path'], '/0/0/1')
        vague['material'][2] = 'DN200'
        self.assertEqual(compile_template(self.e,request(vague))['status'], 'review_required')

    def test_completed_append_becomes_keep_unit_mismatch_cannot_append(self):
        q = self.rows[-2]['values']
        q[:5] = ['3-204','定','球墨铸铁管管件安装 公称直径(mm以内) 1000','个','2']
        q[6:9] = ['2','2','4']
        q[12] = '[用途:支管] [CLI:1234abcd]'
        plan = compile_template(self.e,request(add()))
        self.assertEqual(plan['status'], 'targets_already_met')
        self.assertEqual(compile_template(self.e,request(dict(add(),expect_unit='m')))['status'], 'review_required')

    def test_price_fee_and_snapshot_drift_invalidate_prior_review(self):
        req = request(item(0))
        old = compile_template(self.e,req)
        for field,col in [('fees',5),('prices',6)]:
            v = self.unit[field]['tables'][0]['rows'][0]['values']
            v[col] = '11'
            with self.assertRaises(Rejected):
                self.export(compile_template(self.e,req), old['plan_sha256'])
        self.rows[-2]['values'][12] = '改动'
        with self.assertRaises(Rejected):
            self.export(old)

    def test_cross_unit_failure_blocks_otherwise_ready_first_unit(self):
        second = deepcopy(self.unit)
        second['path'][-1] = '乙'
        self.e['observations'].append(second)
        req = request(item(0))
        req['units'].append(dict(unit=second['path'], items=[item(8)]))
        self.assertIsNone(compile_template(self.e,req)['next_step'])
        req['units'][1]['items'] = [item(1)]
        with self.assertRaises(Rejected):
            self.export(compile_template(self.e,req))

    def test_omitted_identical_unit_prevents_both_exports_before_live_work(self):
        other = deepcopy(self.unit)
        other['path'][-1] = '乙'
        self.e['observations'].append(other)
        for target in (item(0), add()):
            plan = compile_template(self.e, request(target))
            self.assertIsNone(plan['next_step'])
            self.assertEqual(plan['guidance']['omitted_unit_count'], 1)
            self.assertEqual(plan['guidance']['blockers'][0]['reasons'], ['ambiguous_unit_budget'])
        self.assertEqual(compile_template(self.e, request(item(0,'1')))['status'], 'targets_already_met')

    def test_export_first_insertion_batch_preserves_singletons_and_deduplicates_ids(self):
        for n in (1,6):
            targets = [add('管段'+str(i)) for i in range(n)]
            plan = compile_template(self.e, request(*targets))
            phase = next_section(self.e, plan, plan['plan_sha256'], self.snap, 'project', '1'*64)
            self.assertEqual(phase['section_items'], targets[:5])
            self.assertEqual(phase['vendor_ids'], [6623])
            self.assertEqual(phase['business_dispatches'], 0)
            self.assertEqual(plan['guidance']['action'], 'review_batch')
            self.assertEqual(plan['guidance']['strategy'], 'edit_and_append')
            with self.assertRaises(Rejected):
                self.export(plan)

    def test_section_export_rejects_unreviewed_wrong_phase_disk_and_process(self):
        plan = compile_template(self.e, request(add()))
        mixed = compile_template(self.e, request(add(), item(0)))
        for p, review, disk in [(mixed, mixed['plan_sha256'], '1'*64), (plan, 'bad', '1'*64),
                                (plan, plan['plan_sha256'], '2'*64)]:
            with self.assertRaises(Rejected):
                next_section(self.e, p, review, self.snap, 'project', disk)
        stale = deepcopy(self.snap)
        stale['data']['created_filetime'] = '7'
        with self.assertRaises(Rejected):
            next_section(self.e, plan, plan['plan_sha256'], stale, 'project', '1'*64)

    def test_many_rows_project_in_sequence_without_mutating_source(self):
        e = estimate(22)
        before = deepcopy(e)
        req = request(*(item(i) for i in range(22)), *(add('段落'+str(i)) for i in range(6)))
        plan = compile_template(e,req)
        self.assertEqual(e,before)
        a,b,c,d = plan['units'][0]['phases']
        self.assertEqual([len(a['items']),len(b['items']),len(c['section_items']),len(d['section_items'])],[20,2,5,1])
        self.assertEqual(a['projected_sha256'], b['before_sha256'])
        self.assertEqual([a['quota_delta'], b['quota_delta']], ['40','4'])
        self.assertEqual(c['vendor_ids'], [6623])

    def test_advance_requires_full_proof_and_no_price_or_fee_drift(self):
        req = request(item(0),add())
        plan = compile_template(self.e,req)
        current = deepcopy(self.e)
        model = current['observations'][0]['budget']['tables'][0]
        for ch in self.export(plan)['cells']:
            r = next(r for r in model['rows'] if r['row_path_session_only'] == ch['path'])
            r['values'][ch['column']] = ch['new']
        delta = dict(reconciled=True, amount_delta='4', units=[dict(path=self.unit['path'], changed_fee_settings=[],
                                                                   resource_changes=dict(quantity=1))])
        proof = dict(receipt_verified=True,target_matches=True,other_budget_changes=[],unit=self.unit['path'],verified_steps=1)
        def check():
            return advance(self.e,req,plan,plan['plan_sha256'],current,None,'test-id')
        with patch('gccp_foundation.application.native_template_plan.batch_plan',return_value=proof), \
             patch('gccp_foundation.application.native_template_plan.cost_changes',return_value=delta):
            self.assertEqual(check()['remaining']['next_step']['operation'], 'quota-run')
            self.assertEqual(check()['next_action'], 'review_batch')
            proof['resource_flags'] = ['missing_price']
            self.assertEqual(check()['next_action'], 'review_resources')
            del proof['resource_flags']
            proof['main_usage_review'] = [dict(status='different')]
            self.assertEqual(check()['next_action'], 'review_resources')
            del proof['main_usage_review']
            for key,value in [('changed_fee_settings',['F']),('resource_changes',{'source':1})]:
                old = delta['units'][0][key]
                delta['units'][0][key] = value
                with self.assertRaises(Rejected):
                    check()
                delta['units'][0][key] = old
            proof['target_matches'] = False
            with self.assertRaises(Rejected):
                check()

    def test_request_format_and_unknown_actions_fail_closed(self):
        for bad in [dict(item(1),value='1+1'), dict(add(),vendor_id=True), dict(add(),item_label=''),
                    dict(item(0),delete=True),dict(item(1),material='DN100')]:
            with self.assertRaises(Rejected):
                compile_template(self.e,request(bad))

    def test_shared_material_not_counted_as_exclusive_to_either_section(self):
        self.rows.insert(4, dict(depth=1, row_path_session_only='/0/1',
                                 values=['','部','乙','','','','0','','2','','','','']))
        for r in self.rows[-2:]:
            r['row_path_session_only'] = r['row_path_session_only'].replace('/0/0/1','/0/1/0')
        self.rows[-1]['values'][0] = '0'
        prices = self.unit['prices']['tables'][0]
        prices['rows'].pop()
        prices['root_rows'] = 1
        prices['rows'][0]['values'][5] = '2'
        req = request(item(0), dict(item(1),section=['乙']))
        u = compile_template(self.e,req)['units'][0]
        self.assertEqual(u['routes'][1]['priced_main_rows_to_recheck'], [0])
        self.assertEqual([s['routes'][1]['priced_main_rows_to_recheck'] for s in u['by_section']], [[],[]])
        self.assertEqual(len(u['phases']),1)

    def test_cross_unit_scope_does_not_expand_by_default(self):
        other = deepcopy(self.unit)
        other['path'][-1] = '不同单位'
        self.e['observations'].append(other)
        plan = compile_template(self.e,request(item(0)))
        self.assertEqual(plan['omitted_units'], [other['path']])
        self.assertEqual(len(plan['units']),1)
        self.assertEqual(plan['units'][0]['routes'][0]['cleanup_rows'],0)
