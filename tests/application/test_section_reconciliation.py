import unittest
from types import SimpleNamespace

from gccp_foundation.application.native_cli import Rejected, digest
from gccp_foundation.application.native_section_insert import verify_reconciled_insertion


class SectionReadbackTests(unittest.TestCase):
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
