from dataclasses import asdict
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch,Mock
from gccp_foundation.application.native_bootstrap import recover_autosave, record_initial_budget_baseline
from gccp_foundation.application.native_cli import Rejected, initialize_commands
from gccp_foundation.application.ports import SessionContext
from gccp_foundation.application.native_quantity_batch import HEADERS
from gccp_foundation.storage import Ledger
from gccp_foundation.execution.session import SessionManager,file_identity

class RecoveryTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.state=self.root/'state'
        self.path=self.root/'test.GPB7';self.path.write_bytes(b'new')
        self.ctx=SessionContext('proj','session',2,'3',4,'old','profile')
        self.meta=dict(workcopy_path=str(self.path),session=asdict(self.ctx),owned_workcopy=True,
                       keep_open=True,provenance='explicit_user_selected_open_workcopy')
        with __import__("contextlib").closing(Ledger(self.state)) as store:
            initialize_commands(store)
            store.register_project('proj','old',self.meta)

    @patch('gccp_foundation.application.native_bootstrap.bind_open')
    def test_same_original_project_with_verified_current_hash_only(self,bind):
        bind.return_value=dict(project_id='proj',inspector='new',business_dispatches=0)
        result=recover_autosave(self.state,self.root,'proj',self.root/'inspector.json')
        self.assertTrue(result['recovered_binding_only'])
        self.assertEqual(result['replayed_commands'],0)
        self.assertEqual(result['save_dispatches'],0)
        bind.assert_called_once_with(self.state,self.root,self.path.resolve(strict=True),hashlib.sha256(b'new').hexdigest(),
                                     refresh_from_inspector=self.root/'inspector.json',expected_project_id='proj')

    @patch('gccp_foundation.application.native_bootstrap.bind_open')
    def test_unchanged_and_dirty_and_unresolved_never_rebind(self,bind):
        with patch('gccp_foundation.execution.session.file_identity',return_value='old'):
            with self.assertRaises(Rejected):
                recover_autosave(self.state,self.root,'proj',self.root/'inspector.json')
        with __import__("contextlib").closing(Ledger(self.state)) as store:
            store.db.execute("INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)",
                ('unresolved','proj','digest','armed_unknown','{}',10));store.db.commit()
        with self.assertRaises(Rejected):
            recover_autosave(self.state,self.root,'proj',self.root/'inspector.json')
        bind.assert_not_called()

    def test_initial_readonly_baseline_pinned_once(self):
        cap=dict(status='observed',business_dispatches=0,callback_on_app_thread=True,
                 pid=2,created_filetime='3',tables=[dict(headers=HEADERS,complete=True,rows=[])])
        with __import__("contextlib").closing(Ledger(self.state)) as store:
            manager=SessionManager(store,Mock(),Mock())
            self.assertFalse(record_initial_budget_baseline(store,manager,self.ctx,self.meta,
                             dict(cap,business_dispatches=1),'a'*64))
            self.assertTrue(record_initial_budget_baseline(store,manager,self.ctx,self.meta,cap,'a'*64))
            self.assertFalse(record_initial_budget_baseline(store,manager,self.ctx,self.meta,cap,'b'*64))
            project=store.db.execute("SELECT * FROM projects WHERE project_id='proj'").fetchone()
            self.assertEqual(manager.reviewed_baseline_reference(project),
                       (self.meta['initial_bound_budget']['artifact_id'],'native_initial_bound_budget'))
