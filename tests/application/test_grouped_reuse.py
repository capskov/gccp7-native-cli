from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from gccp_foundation.application.native_bootstrap import budget_rows_sha256
from gccp_foundation.application.native_cli import Rejected, digest
from gccp_foundation.application.native_quantity_batch import HEADERS
from gccp_foundation.application.native_quantity_plan import reviewed_plan
from gccp_foundation.application.native_resource_scan import (RESOURCE_HEADERS, scan_batches, scan_digest,
                                                             scan_identity, scan_resources)
from gccp_foundation.application.quota_reuse import collect_scans, grouped_reuse, plan_reuse, reuse_paths


def row(path, values):
    return dict(row_path_session_only=path, depth=path.count('/')-1, values=values)


def variant(code, quantity='2', name=None):
    return dict(parent_sections=['分部', '安装'], material_code=code, material_name=name or '管件'+code,
                material_unit='个', material_spec='DN100', quantity=quantity)


class GroupedReuseTests(TestCase):
    def setUp(self):
        self.project, self.disk = 'project', 'a'*64
        self.paths = [f'/0/0/0/{i}' for i in range(3)]
        self.budget = dict(headers=HEADERS, complete=True, model_id_session_only='m', widget_id_session_only='w',
                           rows=[row(p, ['', kind, name, '', '', '', '0', '', '12', '', '', '', ''])
                                 for p, kind, name in [('/0', '', '整个项目'), ('/0/0', '部', '分部'),
                                                       ('/0/0/0', '部', '安装')]])
        self.capture = dict(pid=1, created_filetime='2', business_dispatches=0, status='observed',
                            callback_on_app_thread=True, tables=[self.budget])
        self.snapshot = dict(status='ok', data=self.capture)
        self.items = []
        for path, number, code in zip(self.paths, ['3-1', '3-1', '3-2'], 'ABC', strict=True):
            q = [number, '定', '管件安装', '个', '2', '0', '2', '2', '4', '', '', '', '']
            self.budget['rows'].append(row(path, q))
            self.budget['rows'].append(row(path+'/0', [code, '主', '管件'+code, '个', '', '1', '2',
                                                       '0', '0', '', '', '', '']))
            m = [code, '主', '管件'+code, 'DN100', '个', '0', '1', '2', '0', '0', 'false', 'true', '1']
            self.items.append(dict(path=path, quota=q, rows=[row('/0', m)]))
        self.scan = dict(status='quota_resources_observed', items=self.items, quotas=3, resource_rows=3,
                         scope='all_ordinary', resource_headers=RESOURCE_HEADERS, business_dispatches=0,
                         save_dispatches=0, identity=scan_identity(self.capture, self.budget, self.project, self.disk))
        self.request = dict(groups=[dict(quota=dict(code='3-1', name='管件安装', unit='个'),
                                         variants=[variant('B', '3'), variant('A')]),
                                    dict(quota=dict(code='3-2', name='管件安装', unit='个'), variants=[variant('C','4')])])
        self.seal()

    def seal(self):
        self.scan.update(budget_sha256=budget_rows_sha256(self.capture))
        self.scan.update(scan_sha256=scan_digest(self.scan))

    def part(self, *indices):
        scan = deepcopy(self.scan)
        scan.update(scope='reuse',items=[scan['items'][i] for i in indices],
                    quotas=len(indices),resource_rows=len(indices))
        scan['scan_sha256']=scan_digest(scan)
        return dict(status='ok',data=scan)

    def merge(self, *parts):
        return collect_scans(self.capture,self.budget,parts,self.project,self.disk)

    def test_merge_deduplicates_matching_rows_and_keeps_both_proofs(self):
        a,b = self.part(0,1),self.part(1,2)
        detail,sources,hashes = self.merge(a,b)
        self.assertEqual(len(detail),3)
        self.assertEqual(sources[self.paths[1]], hashes)
        self.assertEqual(len(hashes),2)
        with self.assertRaisesRegex(Rejected,'Repeated'):
            self.merge(a,a)

    def test_merge_rejects_conflicting_detail_missing_binding_or_stale_view(self):
        a,b = self.part(0,1),self.part(1,2)
        data=b['data']
        data['items'][0]['rows'][0]['values'][12]='3'
        data['scan_sha256']=scan_digest(data)
        with self.assertRaisesRegex(Rejected,'differ'):
            self.merge(a,b)
        data['identity']['widget']='replaced'
        data['scan_sha256']=scan_digest(data)
        with self.assertRaisesRegex(Rejected,'identity'):
            self.merge(a,b)
        del data['identity'],data['scan_sha256']
        with self.assertRaises(Rejected):
            self.merge(b)

    def review(self, **kwargs):
        return grouped_reuse(self.snapshot, self.request, dict(status='ok', data=self.scan),
                             self.project, self.disk, **kwargs)

    def blocked(self, reason):
        report = self.review()
        self.assertIn(reason, report['decisions'])
        self.assertFalse(report['plan_available'])
        with self.assertRaises(Rejected):
            self.review(emit=True)

    def test_ordered_subset_and_standard_recomputed_plan(self):
        self.assertEqual(reuse_paths(self.snapshot, self.request), self.paths)
        self.assertEqual(reuse_paths(self.snapshot, self.request['groups'][0]), self.paths[:2])
        report = self.review()
        self.assertEqual(report['decisions'], dict(keep=1, change=2))
        plan = self.review(emit=True)
        self.assertEqual(report['plan_sha256'], digest(plan))
        self.assertEqual([s['path'] for s in plan['steps']], self.paths[1:])
        self.assertEqual(plan['quota_delta'], '6')
        self.assertEqual(reviewed_plan(self.snapshot, dict(status='ok', data=plan), self.project, self.disk), plan)
        plan['request']['items'][0]['value'] = '7'
        with self.assertRaises(Rejected):
            reviewed_plan(self.snapshot, dict(status='ok', data=plan), self.project, self.disk)

    def test_no_project_disk_process_model_widget_or_detail_substitution(self):
        for key in self.scan['identity']:
            with self.subTest(key=key):
                old = self.scan['identity'][key]
                self.scan['identity'][key] = 'different'
                self.seal()
                with self.assertRaises(Rejected):
                    self.review()
                self.scan['identity'][key] = old
        self.seal()
        self.items[1]['rows'][0]['values'][3] = 'DN200'
        with self.assertRaises(Rejected):
            self.review()
        self.seal()
        self.blocked('material_conflict')

    def test_legacy_scan_allows_review_only(self):
        del self.scan['identity'], self.scan['scan_sha256']
        self.assertEqual(self.review()['blocker'], 'REUSE_SCAN_UNBOUND')
        with self.assertRaises(Rejected):
            self.review(emit=True)
        with self.assertRaises(Rejected):
            self.review(draft=True)

    def test_missing_sibling_blocks_even_when_target_present(self):
        del self.items[0]
        self.scan.update(quotas=2, resource_rows=2)
        self.seal()
        with self.assertRaises(Rejected):
            self.review()
        self.scan.update(scope='paths')
        self.seal()
        self.blocked('scan_incomplete')
        self.assertEqual(self.review(draft=True)['suggested'], 1)

    def test_reject_wrong_owner_duplicate_path_or_quantities_even_when_rehashed(self):
        original = deepcopy(self.items)
        for change in ('owner', 'duplicate', 'quantity', 'quota', 'row'):
            with self.subTest(change=change):
                self.items[:] = deepcopy(original)
                item = self.items[0]
                if change == 'duplicate':
                    self.items[1] = item
                elif change == 'quota':
                    item['quota'][12] = 'other'
                elif change == 'row':
                    item['rows'][0]['depth'] = 2
                else:
                    item['rows'][0]['values'][0 if change == 'owner' else 7] = 'B'
                self.seal()
                with self.assertRaises(Rejected):
                    self.review()

    def test_ambiguous_material_never_resolved_by_old_quantity(self):
        self.budget['rows'][4]['values'][:3] = ['B', '主', '管件B']
        self.items[0]['rows'][0]['values'][:3] = ['B', '主', '管件B']
        self.items[0]['quota'][4] = '3'
        self.seal()
        self.blocked('material_not_unique')
        self.items[0]['rows'][0]['values'][3] = 'another'
        self.seal()
        self.blocked('material_conflict')

    def test_draft_skips_shared_secondary_materials_and_ambiguous_rows(self):
        for i, item in enumerate(self.items):
            item['rows'].append(row('/1', ['D', '主', '共用', '', '个', '', '1', '2', '0', '0', 'false', 'true', '1']))
            self.budget['rows'].append(row(self.paths[i]+'/1', ['D', '主', '共用', '个', '', '1', '2', '0', '0', '', '', '', '']))
        self.scan['resource_rows'] = 6
        self.seal()
        draft = self.review(draft=True)
        self.assertEqual(draft['skipped'], [dict(path=self.paths[2], reason='no_unique_key')])
        self.request = draft['request']
        self.assertEqual(self.review()['decisions'], dict(keep=2))
        self.assertEqual(self.review()['blocker'], 'REUSE_NO_CHANGES')
        self.request['groups'][0]['variants'].append(dict(variant('D'), material_name='共用', material_spec=''))
        self.blocked('material_not_unique')

    def test_two_materials_of_one_quota_cannot_produce_two_edits(self):
        self.items[1]['rows'].append(row('/1', ['D', '主', '管件D', 'DN100', '个', '', '1', '2',
                                                   '0', '0', 'false', 'true', '1']))
        self.budget['rows'].append(row(self.paths[1]+'/1', ['D', '主', '管件D', '个', '', '1', '2', '0', '0', '', '', '', '']))
        self.scan['resource_rows'] += 1
        self.seal()
        self.request['groups'][0]['variants'].append(variant('D'))
        self.blocked('shared_quota')

    def test_clone_requires_explicit_unassigned_code_and_compatible_unpriced_source(self):
        g = self.request['groups'][0]
        g['source_material_code'] = 'A'
        g['variants'] = [variant('X')]
        self.blocked('material_missing')
        g['variants'] = [variant(None, name='新增'+str(i)) for i in range(6)]
        self.blocked('clone_candidate')
        self.assertEqual([len(c['variants']) for c in self.review()['clone_groups']], [5, 1])
        g['variants'][0]['material_spec'] = 'DN150'
        self.blocked('clone_source_incompatible')
        g['variants'][0]['material_name'] = '管件B'
        self.blocked('material_name_exists')
        self.items[0]['rows'][0]['values'][8] = '3'
        self.seal()
        self.assertEqual(self.review()['clone_groups'], [])

    def test_incompatible_identity_lock_and_formula_are_review_only(self):
        self.items[1]['quota'][1] = '换'
        self.seal()
        self.blocked('quota_mismatch')
        self.items[1]['quota'][1] = '定'
        self.items[1]['rows'][0]['values'][10] = 'true'
        self.seal()
        self.blocked('material_locked_or_excluded')
        self.items[1]['rows'][0]['values'][10] = 'false'
        self.items[1]['quota'][4] = '1+1'
        self.seal()
        self.blocked('quantity_expression')

    def test_natural_quantity_not_displayed_for_both_interfaces(self):
        q = self.items[2]['quota']
        q[3:5] = ['10m', '20']
        g = self.request['groups'][1]
        g['quota']['unit'] = '10m'
        g['variants'][0]['quantity'] = '2'
        self.seal()
        plan = self.review(emit=True)
        self.assertEqual(plan['request']['items'][1]['expected'], '20')
        self.assertEqual(self.review()['variants'][-1]['projected_display'], '0.2')
        self.capture['tables'].append(dict(complete=True, headers=RESOURCE_HEADERS, rows=self.items[2]['rows']))
        self.budget['current'] = dict(verified=True, row_path_session_only=self.paths[2], values=q)
        g['source_material_code'] = 'C'
        self.assertEqual(plan_reuse(self.capture, g)['variants'][0]['decision'], 'review_source_quantity')
        g['variants'][0]['quantity'] = '20'
        self.assertEqual(plan_reuse(self.capture, g)['variants'][0]['decision'], 'keep_source')

    def test_invalid_and_duplicate_variants_rejected_before_navigation(self):
        g = self.request['groups'][0]
        for update in (dict(quantity=3), dict(quantity='1e2'), dict(quantity='0'), dict(material_spec=None),
                       dict(material_code=None), dict(extra=1), dict(parent_sections=['安装'])):
            with self.subTest(update=update), self.assertRaises(Rejected):
                reuse_paths(self.snapshot, dict(g, variants=[dict(variant('A'), **update)]))
        with self.assertRaises(Rejected):
            reuse_paths(self.snapshot, dict(groups=[g, g]))

    def test_large_derived_scope_keeps_manual_and_write_limits(self):
        from gccp_foundation.application.native_worker_support import rows
        for i in range(3, 23):
            p = f'/0/0/0/{i}'
            q = self.items[0]['quota'][:]
            self.budget['rows'].append(row(p, q))
            self.budget['rows'].append(row(p+'/0', [str(i), '主', '管件'+str(i), '个', '', '1', '2',
                                                     '0', '0', '', '', '', '']))
            m = [str(i), '主', '管件'+str(i), 'DN100', '个', '0', '1', '2', '0', '0', 'false', 'true', '1']
            self.items.append(dict(path=p, quota=q, rows=[row('/0', m)]))
        group = self.request['groups'][0]
        self.request['groups'] = [group]
        paths = reuse_paths(self.snapshot, self.request)
        self.assertEqual(len(paths), 22)
        self.assertNotIn(self.paths[2], paths)
        with patch('gccp_foundation.application.native_resource_scan.scan_batches', side_effect=StopIteration) as batched:
            with self.assertRaises(Rejected):
                scan_resources(None, None, self.project, self.disk, self.snapshot, paths)
            batched.assert_not_called()
            with self.assertRaises(StopIteration):
                scan_resources(None, None, self.project, self.disk, self.snapshot, None,
                               double_read=True, reuse_request=self.request)
            batched.assert_called_once_with(paths, rows(self.budget), 1, True)
        self.assertEqual([len(b) for b in scan_batches(paths, rows(self.budget), 1, True)], [20, 2])
        del self.items[2]
        self.scan.update(scope='reuse', quotas=22, resource_rows=22)
        self.seal()
        self.assertTrue(self.review()['plan_available'])
        group['variants'].extend(variant(str(i), '3') for i in range(3, 23))
        self.assertEqual(self.review()['blocker'], 'REUSE_BATCH_LIMIT')
        with self.assertRaises(Rejected):
            self.review(emit=True)

    def test_unsupported_arithmetic_and_stale_table_block_export(self):
        self.items[1]['quota'][8] = '3'
        self.seal()
        self.assertEqual(self.review()['blocker'], 'QUANTITY_AMOUNT_MISMATCH')
        with self.assertRaises(Rejected):
            self.review(emit=True)
        self.budget['rows'][0]['values'][8] = '100'
        with self.assertRaises(Rejected):
            self.review()

    def test_duplicate_clone_names_and_conflicting_specification(self):
        g = self.request['groups'][0]
        g['variants'] = [variant(None, name='另一个'), dict(variant(None, name='另一个'), material_spec='DN150')]
        g['source_material_code'] = 'A'
        self.blocked('duplicate_clone_name')
        self.assertEqual(self.review()['clone_groups'], [])

    def test_explicit_note_only_after_material_checks(self):
        self.budget['rows'][4]['values'][:3] = ['B', '主', '管件B']
        self.items[0]['rows'][0]['values'][:3] = ['B', '主', '管件B']
        self.items[0]['quota'][12] = '保护套管 DN100'
        self.items[1]['quota'][12] = '保护套管 DN150'
        self.seal()
        g = self.request['groups'][0]
        g['variants'] = [variant('B', '3')]
        self.blocked('material_not_unique')
        self.assertEqual([m['note'] for m in self.review()['variants'][0]['matching_rows']],
                         ['保护套管 DN100', '保护套管 DN150'])
        g['variants'][0]['quota_note'] = 'DN100'
        self.blocked('quota_note_mismatch')
        g['variants'][0]['quota_note'] = '保护套管 DN100'
        g['variants'].append(dict(variant('B', '5'), quota_note='保护套管 DN150'))
        self.assertEqual([s['path'] for s in self.review(emit=True)['steps']], self.paths)
        self.items[1]['rows'][0]['values'][3] = 'other'
        self.seal()
        self.blocked('material_conflict')

    def test_nested_material_cannot_stand_in_for_a_direct_child(self):
        m = self.budget['rows'][4]
        self.budget['rows'].insert(4, row(self.paths[0]+'/0', ['', '部', '嵌套'] + ['']*10))
        m.update(row_path_session_only=self.paths[0]+'/0/0', depth=5)
        self.seal()
        with self.assertRaisesRegex(Rejected, 'direct quota child'):
            self.review()
