import unittest
from types import SimpleNamespace

from gccp_foundation.application.native_cli import Rejected, digest
from gccp_foundation.application.native_section_insert import verify_reconciled_insertion


class SectionReadbackTests(unittest.TestCase):
    def test_async_search_must_keep_the_same_selection(self):
        from gccp_foundation.application.native_worker_support import candidate_snapshot
        identity = ('1-10','样本','100m2','道路')
        row = dict(values=['1-10','样本','100m2','0','道路'],row_path_session_only='/0')
        model = dict(headers=['编码','名称','单位','单价','专业'], rows=[row],complete=True,
                     model_id_session_only='4',root_rows=1,current=dict(**row,verified=True,model_session_id='4'))
        capture = dict(tables=[model])
        first = candidate_snapshot(capture,identity)
        self.assertIsNotNone(first)
        self.assertEqual(first,candidate_snapshot(capture,identity,selected=True))
        model['rows'].append(dict(values=['1-100','其他','m','0','管网'],row_path_session_only='/1'))
        self.assertIsNone(candidate_snapshot(capture,identity))
        model['root_rows']=2
        self.assertNotEqual(first,candidate_snapshot(capture,identity))
        model['current']['row_path_session_only']='/1'
        self.assertIsNone(candidate_snapshot(capture,identity,selected=True))
        model['rows'][1]=row
        self.assertIsNone(candidate_snapshot(capture,identity))

    def test_replacement_stop_only_before_job(self):
        from gccp_foundation.application.native_cli import inspect_replacement_stop
        stopped = dict(status='stopped_no_replay', error_type='FoundationError',
            error='The workcopy file was replaced. Check the original command status before refreshing the binding.',
            mouse_keyboard_inputs=0, save_dispatches=0, ipc_records=['only'])
        self.assertTrue(inspect_replacement_stop(stopped))
        for other in (dict(job_id='started'),dict(ipc_records=['a','b']),dict(status='unknown'),
                      dict(save_dispatches=1), dict(error='unrelated'), dict(mouse_keyboard_inputs=1)):
            self.assertFalse(inspect_replacement_stop({**stopped, **other}))

    def test_first_section(self):
        from gccp_foundation.application.native_section_insert import first_anchor, first_result, EMPTY_ROOT, EMPTY_QUOTA
        rows = {'/0':dict(values=EMPTY_ROOT), '/0/0':dict(values=EMPTY_QUOTA)}
        req = dict(first_model='123', first_unit=['项目','管道'], path='/0', expected='整个项目', child=True, quota_anchor=False)
        table = dict(model_id_session_only='123', complete=True, root_rows=1,
                     rows=[dict(row_path_session_only=k, **v) for k,v in rows.items()])
        first_anchor(req, table)
        for wrong in [dict(first_unit=[]),dict(first_model='555'),dict(expected='其他'),dict(wrap_existing=True),dict(path='/0/0')]:
            with self.assertRaises(Rejected):
                first_anchor({**req, **wrong}, table)
        blank = dict(values=['', '部', '', *EMPTY_ROOT[3:]])
        new = {'/0':rows['/0'], '/0/0':blank, '/0/0/0':rows['/0/0']}
        self.assertEqual(first_result(rows,new),'/0/0')
        with self.assertRaises(ValueError):
            first_result(rows,{**new, '/0/1':rows['/0/0']})
        table['rows'][-1]['values']=['1-2']+EMPTY_QUOTA[1:]
        with self.assertRaises(Rejected):
            first_anchor(req,table)

    def test_nested_trial_scope_and_exact_parent_delta(self):
        from gccp_foundation.application.native_section_insert import (
            insertion_parent, insertion_path, validate_insertion_scope,
        )
        req=dict(path='/0/1/0',child=False,quota_anchor=False)
        self.assertEqual(insertion_parent(req),'/0/1')
        self.assertEqual(insertion_parent(dict(req,child=True)),'/0/1/0')
        self.assertTrue(validate_insertion_scope(req,check_only=True))
        self.assertTrue(validate_insertion_scope(req))
        for unverified in (dict(req,child=True), dict(req,quota_anchor=True), dict(req,path='/0/1/0/2')):
            with self.assertRaises(Rejected):
                validate_insertion_scope(unverified)
            self.assertTrue(validate_insertion_scope(dict(unverified,trial_section_sha256='a'*64)))
        self.assertTrue(validate_insertion_scope(dict(req,trial_section_sha256='a'*64)))
        before={
            '/0':dict(values=['','','整个项目','','']),
            '/0/0':dict(values=['','部','other','','']),
            '/0/1':dict(values=['','部','parent','','']),
            '/0/1/0':dict(values=['','部','old','','']),
            '/0/1/0/0':dict(values=['1','定','fixture','','']),
        }
        after={k:v for k,v in before.items() if not k.startswith('/0/1/0')}
        after['/0/1/0']=dict(values=['','部','','',''])
        after['/0/1/1']=before['/0/1/0']
        after['/0/1/1/0']=before['/0/1/0/0']
        self.assertEqual(insertion_path(before,after,insertion_parent(req)),'/0/1/0')
        wrong=dict(before);wrong['/0/2']=dict(values=['','部','','',''])
        with self.assertRaises(ValueError):
            insertion_path(before,wrong,insertion_parent(req))

    def setUp(self):
        self.ctx = SimpleNamespace(pid=41, created_filetime=52, session_id='session-1')
        self.request = dict(command_id='q1', project_id='p1', path='/0/0', child=False,
                            quota_anchor=False, wrap_existing=False)
        self.record = dict(command_id='q1', project_id='p1', request_digest=digest(self.request))
        self.before = self.capture([('/0', ['', '', '整个项目', '', '']),
                                    ('/0/0', ['', '部', '沟槽土方及基础', '', ''])])
        self.proof = dict(kind='native_section_insert_preflight', session_id='session-1',
                          data=dict(request=self.request, intent_id='intent-1', capture=self.before))
        self.ipc = [dict(operation='inspect', receipt=self.before),
                    dict(operation='section.insert', request=dict(outer_intent_id='intent-1'),
                         receipt=dict(status='observed', pid=41, created_filetime=52, business_dispatches=1))]

    def capture(self, entries):
        return dict(status='observed', pid=41, created_filetime=52, business_dispatches=0,
                    tables=[dict(headers=['编码','类别','名称','单位','工程量表达式'], complete=True,
                                 rows=[dict(row_path_session_only=p, values=v) for p, v in entries])])

    def test_whole_view_proves_only_original_insert(self):
        fresh = self.capture([('/0', ['', '', '整个项目', '', '']),
                              ('/0/0', ['', '部', '沟槽土方及基础', '', '']),
                              ('/0/1', ['', '部', '', '', ''])])
        self.assertEqual('/0/1', verify_reconciled_insertion(self.ctx, self.proof, self.record,
                                                           self.ipc, fresh))

    def test_filtered_view_and_unrelated_changes_do_not_reconcile(self):
        for fresh in (self.capture([('/0', ['', '部', '套管保护', '', ''])]),
                      self.capture([('/0', ['', '', '整个项目', '', '']),
                                    ('/0/0', ['', '部', '意外变化', '', '']),
                                    ('/0/1', ['', '部', '', '', ''])])):
            with self.subTest(fresh=fresh), self.assertRaises(Rejected):
                verify_reconciled_insertion(self.ctx, self.proof, self.record, self.ipc, fresh)
