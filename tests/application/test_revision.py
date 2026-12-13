import csv
import io
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
import json

from gccp_foundation.application.native_cli import Rejected, digest
from gccp_foundation.application.native_quantity_batch import HEADERS
from gccp_foundation.application.native_quantity_plan import reviewed_plan
from gccp_foundation.application.native_revision import FIELDS, compare_sheets, read_sheet, reconcile, revision_command


def sheet(*rows):
    out = io.StringIO()
    csv.writer(out).writerows([FIELDS, *rows])
    return out.getvalue().encode('utf-8-sig')


def fixture():
    rows = [('', '', '项目', '', '', '', '0', '', '5'),
            ('', '部', '安装', '', '', '', '0', '', '5'),
            ('1', '定', '管件', '个', '1', '', '1', '2', '2'),
            ('2', '定', '配件', '个', '1', '', '1', '3', '3')]
    paths = ['/0','/0/0','/0/0/0','/0/0/1']
    model = dict(headers=HEADERS, complete=True, widget_id_session_only='a', model_id_session_only='b',
                 rows=[dict(row_path_session_only=k, depth=k.count('/')-1, values=list(v)+['']*4)
                       for k,v in zip(paths,rows)])
    return dict(status='ok', data=dict(status='observed', business_dispatches=0, callback_on_app_thread=True,
                                       pid=3, created_filetime='a', tables=[model]))


class RevisionTests(TestCase):
    def setUp(self):
        self.a = ['甲','管件','DN100','件','1.00','']
        self.b = ['甲','管件','DN100','件','2','已审']
        self.report = compare_sheets(sheet(self.a), sheet(self.b))
        self.target = dict(section=['安装'], quota_code='1', unit='个', unit_pair=['件','个'])
        self.rule = dict(source=self.a[:4], targets=[self.target], basis='按核定规格')
        self.mapping = {key:self.report[key] for key in ('baseline_sha256','revision_sha256')}
        self.mapping['rules'] = [self.rule]
        self.snapshot = fixture()

    def plan(self):
        return reconcile(self.report, self.snapshot, self.mapping, 'test', 'a'*64)

    def draft(self, report):
        self.assertIsNone(reconcile(report, self.snapshot, self.mapping, None, None, draft=True))
        self.assertFalse(report['plan_available'])
        return report['mapping_template']['rules'][0]

    def test_draft_sibling_does_not_inherit_approval(self):
        report = compare_sheets(sheet(self.a), sheet(self.a[:4]+['3','']))
        draft = self.draft(report)
        self.assertEqual(draft, dict(self.rule, basis=''))
        self.assertEqual(report['decisions'], {'suggested': 1})
        with self.assertRaises(Rejected):
            reconcile(report, self.snapshot, report['mapping_template'], 'test', 'a'*64)

    def test_draft_chain_requires_current_baseline_and_snapshot(self):
        self.mapping['baseline_sha256'], self.mapping['revision_sha256'] = ('b'*64, self.report['baseline_sha256'])
        report = compare_sheets(sheet(self.a), sheet(self.a[:4]+['3','']))
        self.assertEqual(self.draft(report)['targets'], [self.target])
        self.snapshot['data']['tables'][0]['rows'][2]['values'][4] = '9'
        report = compare_sheets(sheet(self.a), sheet(self.a[:4]+['3','']))
        self.assertFalse(self.draft(report)['targets'])
        self.assertEqual(report['records'][0]['code'], 'REVISION_BASELINE_CHANGED')
        self.mapping['revision_sha256'] = 'c'*64
        with self.assertRaises(Rejected):
            self.draft(report)

    def test_draft_never_carries_changed_notes_or_deferral(self):
        empty = dict(source=self.a[:4], targets=[], basis='')
        self.assertEqual(self.draft(self.report), empty)
        self.assertEqual(self.report['decisions'], {'manual_review':1})
        self.mapping['rules'] = [dict(source=self.a[:4], defer='另核')]
        self.assertEqual(self.draft(self.report), empty)
        self.assertEqual(self.report['decisions'], {'previously_deferred':1})

    def test_draft_blocks_colliding_targets(self):
        second = ['乙',*self.a[1:]]
        report = compare_sheets(sheet(self.a,second),sheet(self.a[:4]+['3',''],second[:4]+['4','']))
        self.mapping['baseline_sha256'] = report['baseline_sha256']
        self.mapping['rules'].append(dict(self.rule, source=second[:4]))
        with self.assertRaisesRegex(Rejected, 'multiple source'):
            self.draft(report)

    def test_identity_join_ignores_order_handles_merged_sections_and_note_changes(self):
        x = ['','弯头','90°','件','2','原注']
        y = ['甲','弯头','90°','件','2.0','变更']
        other = ['乙','管件','DN100','件','3','']
        report = compare_sheets(sheet(self.a,x,other),sheet(y,self.b,other))
        self.assertEqual(report['counts'],dict(note=1,quantity=1,same=1))
        self.assertEqual(report['records'][0]['revision']['line'],3)

    def test_add_remove_are_never_silent_zero(self):
        changed = list(self.a)
        changed[2] = 'DN200'
        report=compare_sheets(sheet(self.a),sheet(changed))
        self.assertEqual(report['counts'], dict(added=1, removed=1))
        self.assertTrue(all(row['delta'] is None for row in report['records']))

    def test_ambiguous_bad_numbers_headers_and_blank_initial_section(self):
        for raw in (sheet(self.a,self.a), sheet(['',*self.a[1:]]), sheet(self.a[:4]+['=2+3','']),
                    sheet(self.a[:4]+['NaN','']), sheet(self.a[:4]+['-2','']), b'bad', sheet()):
            with self.assertRaises(Rejected):
                read_sheet(raw)

    def test_split_mismatch_is_manual_even_when_quantity_is_unchanged(self):
        bad = ['给水','管','DN200','m','25','含套管内10 m；套管外11 m']
        self.report = compare_sheets(sheet(bad),sheet(bad))
        self.mapping.update({k:self.report[k] for k in ('baseline_sha256','revision_sha256')})
        self.rule['source']=bad[:4]
        self.assertIsNone(self.plan())
        self.assertEqual(self.report['records'][0]['warnings']['revision']['difference'],'4')
        self.assertEqual(self.report['decisions'],{'manual_review':1})

    def test_one_source_multiple_layers_reviewed_without_reusing_path(self):
        self.rule['targets'].append(dict(self.target, quota_code='2'))
        plan=self.plan()
        self.assertEqual(plan['quota_delta'],'5')
        self.assertEqual(self.report['matched_targets'],2)
        self.assertEqual(digest(plan),self.report['plan_sha256'])
        self.assertEqual(plan,reviewed_plan(self.snapshot,dict(status='ok',data=plan),'test','a'*64))
        self.assertEqual(plan['request']['items'][0]['expected'],'1')

    def test_reused_target_stale_amount_and_unknown_unit_block_all(self):
        for failure in ['collision','stale','unit']:
            with self.subTest(failure=failure):
                case=RevisionTests()
                case.setUp()
                if failure=='collision':
                    case.rule['targets'].append(deepcopy(case.target))
                elif failure=='stale':
                    case.snapshot['data']['tables'][0]['rows'][2]['values'][4]='4'
                else:
                    del case.target['unit_pair']
                self.assertIsNone(case.plan())
                self.assertEqual(case.report['decisions'],{'blocked':1})

    def test_wrong_source_digest_or_repeated_rule_rejected(self):
        self.mapping['rules'].append(self.rule)
        with self.assertRaises(Rejected):
            self.plan()
        self.mapping['rules'].pop()
        self.mapping['revision_sha256']='0'*64
        with self.assertRaises(Rejected):
            self.plan()

    def test_deferred_work_never_exported_silently(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)
            args=SimpleNamespace(baseline=path/'a.csv',revision=path/'b.csv',snapshot=path/'snapshot.json',
                mapping=path/'map.json',project_id='test',expected_sha256='a'*64,emit_plan=True,allow_deferred=False,
                draft_from=None)
            extra=['乙','待核','','台','1','']
            args.baseline.write_bytes(sheet(self.a))
            args.revision.write_bytes(sheet(self.b,extra))
            report=compare_sheets(args.baseline.read_bytes(),args.revision.read_bytes())
            self.mapping.update({k:report[k] for k in ('baseline_sha256','revision_sha256')})
            args.snapshot.write_text(json.dumps(self.snapshot))
            args.mapping.write_text(json.dumps(self.mapping))
            with self.assertRaises(Rejected):
                revision_command(args)
            self.mapping['rules'].append(dict(source=extra[:4],defer='新增另核'))
            args.mapping.write_text(json.dumps(self.mapping))
            with self.assertRaises(Rejected):
                revision_command(args)
            args.allow_deferred=True
            self.assertEqual(len(revision_command(args)['steps']),1)
