"""Anonymous-fixture tests for NC-G3-ENTRY versioned read-only entry identity contract."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from gccp_foundation.application import native_readonly as readonly
from gccp_foundation.application.native_build import BUDGET_PROFILE, profile_path
from gccp_foundation.application.native_cli import Rejected, initialize_commands, main
from gccp_foundation.application.ports import SessionContext
from gccp_foundation.execution.profiles import RuntimeProfile, file_sha256
from gccp_foundation.execution.session import file_identity
from gccp_foundation.storage import Ledger
from gccp_foundation.storage.ledger import encoded
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


def _make_gpb7(path, *, version='7.5000.2.4', kind='1000', desc='匿名概算样例'):
    with ZipFile(path, 'w') as z:
        z.writestr(
            'Overview.ini',
            f'[General]\nVersion={version}\nGBQFileType={kind}\nRegion=BeiJing\nDescription={desc}\n'.encode('gb18030'),
        )
        z.writestr('GSPFiles/Config.ini', 'ClassificationID=BJ2025\n')
        z.writestr('GSPFiles/Bid.GSP', b'anonymous-gpb7-fixture')


def _make_gbq7(path, *, version='7.5000.2.3', kind='2500', desc='匿名预算样例'):
    with ZipFile(path, 'w') as z:
        z.writestr(
            'Overview.ini',
            f'[PrivateData]\nEncrypt=0\n[General]\nVersion={version}\nGBQFileType={kind}\nRegion=BeiJing\nDescription={desc}\n',
        )
        z.writestr('GSPFiles/Config.ini', 'ClassificationID=BJ2021\n')
        for name in ('Bid', 'GBQ_4', 'BidEditorGBQ'):
            z.writestr(f'GSPFiles/{name}.GSP', b'anonymous-gbq7-fixture')


class EntryIdentityContractTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve(strict=True)
        self.gpb7 = self.root / 'AnonEstimate.GPB7'
        self.gbq7 = self.root / 'AnonBudget.GBQ7'
        _make_gpb7(self.gpb7)
        _make_gbq7(self.gbq7)
        self.gpb7_sha = file_sha256(self.gpb7)
        self.gbq7_sha = file_sha256(self.gbq7)
        self.est_profile = RuntimeProfile.load(profile_path())
        self.bud_profile = RuntimeProfile.load(profile_path(BUDGET_PROFILE, allow_budget=True))

    def _window_for(self, path, *, pid=101, hwnd=5001, enabled=True, owner=0):
        suffix = ' - 预算管理 - 广联达预算计价' if path.suffix.lower() == '.gbq7' else ' - 概算管理 - 广联达概算计价'
        return dict(
            pid=pid,
            hwnd=hwnd,
            owner=owner,
            enabled=enabled,
            title=f'{path.stem} - {path.parent.as_posix()}{suffix}',
        )

    def _proc_for(self, profile, *, pid=101, created_filetime='133900000000000000'):
        return dict(pid=pid, executable=profile.process_executable, created_filetime=created_filetime)

    def _run_cli(self, workcopy, sha, *, state=None, runtime_root=None, windows=(), processes=None, extra_args=()):
        state_dir = state or (self.root / 'state_unused')
        runtime_dir = runtime_root or (self.root / 'runtime_unused')
        argv = [
            'bind',
            '--state', str(state_dir),
            '--runtime-root', str(runtime_dir),
            '--workcopy', str(workcopy),
            '--expected-sha256', sha,
            '--check-only',
            *extra_args,
        ]
        proc_map = processes or {}
        out = StringIO()
        with patch.object(RuntimeProfile, 'verify', return_value=['compA', 'compB']), \
                patch('gccp_foundation.application.native_readonly.WindowsDesktop') as desktop_cls, \
                redirect_stdout(out):
            desktop = desktop_cls.return_value
            desktop.windows.return_value = list(windows)
            desktop.process.side_effect = lambda pid: proc_map[pid]
            rc = main(argv)
        return rc, json.loads(out.getvalue()), desktop

    def _register_bound_ledger(self, state_dir, path, profile, *, pid=101, hwnd=5001,
                               created_filetime='133900000000000000', project_id='project.anon01',
                               session_id='session.anon01', dirty=False, budget_unit=None,
                               file_id_override=None, include_session=True):
        fid = file_id_override or file_identity(path)
        meta = dict(
            owned_workcopy=True,
            workcopy_path=str(path),
            source_path=None,
            initial_sha256=file_sha256(path),
            provenance='explicit_user_selected_open_workcopy',
            keep_open=True,
            profile_id=profile.profile_id,
            business_ready=False,
            dirty=dirty,
            session=(
                dict(
                    project_id=project_id,
                    session_id=session_id,
                    pid=pid,
                    created_filetime=created_filetime,
                    hwnd=hwnd,
                    project_file_id=fid,
                    profile_id=profile.profile_id,
                )
                if include_session else None
            ),
        )
        if budget_unit is not None:
            meta['budget_unit'] = budget_unit
        store = Ledger(state_dir)
        try:
            store.register_project(project_id, fid, meta)
        finally:
            store.close()
        return project_id, session_id

    def test_happy_path_estimate_unbound_zero_state_created(self):
        state_dir = self.root / 'fresh_state'
        runtime_dir = self.root / 'fresh_runtime'
        win = self._window_for(self.gpb7, pid=201, hwnd=7001)
        proc = self._proc_for(self.est_profile, pid=201, created_filetime='133911111111111111')
        rc, payload, desktop = self._run_cli(
            self.gpb7, self.gpb7_sha, state=state_dir, runtime_root=runtime_dir,
            windows=[win], processes={201: proc},
        )
        self.assertEqual(rc, 0)
        self.assertEqual(payload['status'], 'ok')
        data = payload['data']
        # Legacy backward-compatible fields
        self.assertEqual(data['status'], 'checked')
        self.assertEqual(data['archive_version'], '7.5000.2.4')
        self.assertEqual(data['file_type'], '1000')
        self.assertEqual(data['sha256'], self.gpb7_sha)
        self.assertEqual(data['profile'], self.est_profile.profile_id)
        self.assertEqual(data['host'], Path(self.est_profile.process_executable).name)
        self.assertEqual(data['matched_components'], 2)
        self.assertEqual(data['window'], 'matched')
        self.assertEqual(data['license'], 'not_checked')
        self.assertEqual(data['business_dispatches'], 0)
        self.assertFalse(data['write_ready'])
        # Versioned NC-G3-ENTRY fields
        self.assertEqual(data['entry_contract_version'], readonly.ENTRY_CONTRACT_VERSION)
        self.assertTrue(data['check_only'])
        self.assertTrue(data['read_only'])
        self.assertEqual(data['save_dispatches'], 0)
        self.assertFalse(data['authorizes_actions'])
        self.assertEqual(data['entry_state'], 'ready_unbound')
        self.assertTrue(data['identity_verified'])
        self.assertTrue(data['readonly_entry_ready'])
        self.assertFalse(data['bound_session_verified'])
        self.assertEqual(data['blocking_reasons'], [])
        # Cross-verifiable target_identity completeness
        tid = data['target_identity']
        self.assertEqual(tid['application']['profile_id'], self.est_profile.profile_id)
        self.assertEqual(tid['application']['document_kind'], 'estimate')
        self.assertEqual(tid['window']['title'], win['title'])
        self.assertEqual(tid['window']['hwnd'], 7001)
        self.assertEqual(tid['window']['pid'], 201)
        self.assertTrue(tid['window']['enabled'])
        self.assertEqual(tid['process']['pid'], 201)
        self.assertEqual(tid['process']['created_filetime'], '133911111111111111')
        self.assertEqual(tid['document']['workcopy_path'], str(self.gpb7))
        self.assertEqual(tid['document']['file_id'], file_identity(self.gpb7))
        self.assertEqual(tid['document']['sha256'], self.gpb7_sha)
        self.assertEqual(tid['document']['document_kind'], 'estimate')
        self.assertEqual(tid['session']['state_status'], 'not_initialized')
        self.assertIsNone(tid['session']['project_id'])
        self.assertIsNone(tid['session']['session_id'])
        self.assertFalse(tid['session']['bound'])
        self.assertEqual(len(tid['document_fingerprint']), 64)
        self.assertEqual(len(tid['project_fingerprint']), 64)
        # Zero state or runtime dirs created
        self.assertFalse(state_dir.exists())
        self.assertFalse(runtime_dir.exists())
        desktop.process.assert_called_with(201)

    def test_happy_path_budget_bound_readonly_ledger_untouched(self):
        state_dir = self.root / 'bound_state'
        win = self._window_for(self.gbq7, pid=305, hwnd=8005)
        proc = self._proc_for(self.bud_profile, pid=305, created_filetime='133922222222222222')
        project_id, session_id = self._register_bound_ledger(
            state_dir, self.gbq7, self.bud_profile, pid=305, hwnd=8005,
            created_filetime='133922222222222222', budget_unit='道路',
        )
        db_file = state_dir / 'ledger.sqlite3'
        before_bytes = db_file.read_bytes()
        orig_mode = db_file.stat().st_mode
        self.addCleanup(db_file.chmod, orig_mode)
        db_file.chmod(0o444)

        rc, payload, _ = self._run_cli(
            self.gbq7, self.gbq7_sha, state=state_dir, windows=[win], processes={305: proc},
        )
        self.assertEqual(rc, 0)
        data = payload['data']
        self.assertEqual(data['entry_state'], 'ready_bound')
        self.assertTrue(data['identity_verified'])
        self.assertTrue(data['readonly_entry_ready'])
        self.assertTrue(data['bound_session_verified'])
        self.assertFalse(data['write_ready'])
        self.assertFalse(data['authorizes_actions'])
        self.assertEqual(data['business_dispatches'], 0)
        self.assertEqual(data['save_dispatches'], 0)
        tid = data['target_identity']
        self.assertEqual(tid['document']['document_kind'], 'budget')
        self.assertEqual(tid['application']['document_kind'], 'budget')
        self.assertEqual(tid['application']['host_executable'], 'GYS64.exe')
        self.assertEqual(tid['application']['executable_path'], str(self.bud_profile.process_executable))
        self.assertEqual(tid['session']['state_status'], 'session_matched')
        self.assertEqual(tid['session']['project_id'], project_id)
        self.assertEqual(tid['session']['session_id'], session_id)
        self.assertTrue(tid['session']['bound'])
        self.assertTrue(tid['session']['consistent'])
        self.assertEqual(tid['session']['budget_unit'], '道路')
        self.assertEqual(len(tid['project_fingerprint']), 64)
        self.assertEqual(db_file.read_bytes(), before_bytes)

    def test_estimate_and_budget_comparison_pair_have_distinct_identities(self):
        est_win = self._window_for(self.gpb7, pid=401, hwnd=9001)
        bud_win = self._window_for(self.gbq7, pid=402, hwnd=9002)
        unrelated = dict(pid=999, hwnd=9999, owner=0, enabled=True, title='Notepad - notes.txt')
        procs = {
            401: self._proc_for(self.est_profile, pid=401, created_filetime='ft-est'),
            402: self._proc_for(self.bud_profile, pid=402, created_filetime='ft-bud'),
        }
        rc1, est, desk1 = self._run_cli(self.gpb7, self.gpb7_sha, windows=[unrelated, est_win, bud_win], processes=procs)
        rc2, bud, desk2 = self._run_cli(self.gbq7, self.gbq7_sha, windows=[unrelated, est_win, bud_win], processes=procs)
        self.assertEqual((rc1, rc2), (0, 0))
        # Unrelated PID 999 and sibling project PID were never probed
        self.assertEqual({c.args[0] for c in desk1.process.call_args_list}, {401})
        self.assertEqual({c.args[0] for c in desk2.process.call_args_list}, {402})
        t_est = est['data']['target_identity']
        t_bud = bud['data']['target_identity']
        self.assertEqual(t_est['document']['document_kind'], 'estimate')
        self.assertEqual(t_bud['document']['document_kind'], 'budget')
        self.assertNotEqual(t_est['document_fingerprint'], t_bud['document_fingerprint'])
        self.assertNotEqual(t_est['project_fingerprint'], t_bud['project_fingerprint'])
        self.assertNotEqual(t_est['application']['profile_id'], t_bud['application']['profile_id'])

    def test_window_not_open_never_fabricates_ready_or_reads_unrelated_windows(self):
        unrelated_windows = [
            dict(pid=888, hwnd=8801, owner=0, enabled=True, title='OtherProject - C:/other - 广联达概算计价'),
            dict(pid=889, hwnd=8802, owner=0, enabled=True, title='Browser - Docs'),
        ]
        rc, payload, desktop = self._run_cli(self.gpb7, self.gpb7_sha, windows=unrelated_windows, processes={})
        self.assertEqual(rc, 0)
        data = payload['data']
        self.assertEqual(data['window'], 'not_open')
        self.assertEqual(data['entry_state'], 'window_not_open')
        self.assertFalse(data['identity_verified'])
        self.assertFalse(data['readonly_entry_ready'])
        self.assertFalse(data['bound_session_verified'])
        self.assertFalse(data['write_ready'])
        self.assertFalse(data['authorizes_actions'])
        self.assertEqual(data['blocking_reasons'], ['WINDOW_NOT_OPEN'])
        tid = data['target_identity']
        self.assertIsNone(tid['window'])
        self.assertIsNone(tid['process'])
        self.assertIsNone(tid['project_fingerprint'])
        self.assertEqual(len(tid['document_fingerprint']), 64)
        desktop.process.assert_not_called()

    def test_window_closed_with_existing_bound_session_marks_stale_not_ready(self):
        state_dir = self.root / 'stale_state'
        project_id, session_id = self._register_bound_ledger(
            state_dir, self.gpb7, self.est_profile, pid=201, hwnd=7001,
        )
        rc, payload, desktop = self._run_cli(self.gpb7, self.gpb7_sha, state=state_dir, windows=[], processes={})
        self.assertEqual(rc, 0)
        data = payload['data']
        self.assertEqual(data['window'], 'not_open')
        self.assertEqual(data['entry_state'], 'window_not_open')
        self.assertFalse(data['identity_verified'])
        self.assertFalse(data['readonly_entry_ready'])
        self.assertFalse(data['bound_session_verified'])
        self.assertEqual(data['blocking_reasons'], ['WINDOW_NOT_OPEN', 'SESSION_WINDOW_NOT_OPEN'])
        session = data['target_identity']['session']
        self.assertEqual(session['state_status'], 'session_stale_window_closed')
        self.assertEqual(session['project_id'], project_id)
        self.assertEqual(session['session_id'], session_id)
        self.assertFalse(session['consistent'])
        self.assertIsNone(data['target_identity']['project_fingerprint'])
        desktop.process.assert_not_called()

    def test_negative_window_host_and_identity_cases_fail_closed(self):
        win = self._window_for(self.gpb7, pid=501, hwnd=6001)
        proc = self._proc_for(self.est_profile, pid=501)
        cases = [
            ('ambiguous_windows', [win, {**win, 'hwnd': 6002}], {501: proc}, 'READ_WINDOW_NOT_UNIQUE'),
            ('disabled_window', [{**win, 'enabled': False}], {501: proc}, 'READ_WINDOW_NOT_UNIQUE'),
            ('wrong_host_executable', [win], {501: {**proc, 'executable': 'C:/Fake/Other.exe'}}, 'READ_HOST_UNSUPPORTED'),
            ('shared_host_second_project',
             [win, dict(pid=501, hwnd=6099, owner=0, enabled=True, title='Sibling - C:/x - 广联达概算计价')],
             {501: proc}, 'READ_SHARED_HOST'),
            ('missing_created_filetime', [win], {501: {**proc, 'created_filetime': ''}}, 'READ_IDENTITY_INCOMPLETE'),
            ('zero_hwnd', [{**win, 'hwnd': 0}], {501: proc}, 'READ_IDENTITY_INCOMPLETE'),
        ]
        for label, windows, procs, expected_code in cases:
            with self.subTest(case=label):
                rc, payload, _ = self._run_cli(self.gpb7, self.gpb7_sha, windows=windows, processes=procs)
                self.assertEqual(rc, 2)
                self.assertEqual(payload['status'], 'blocked')
                self.assertIsNone(payload['data'])
                self.assertEqual(payload['error']['code'], expected_code)

    def test_negative_ledger_session_mismatch_and_replaced_file_fail_closed(self):
        win = self._window_for(self.gpb7, pid=601, hwnd=7101)
        proc = self._proc_for(self.est_profile, pid=601, created_filetime='ft-live')
        mismatch_cases = [
            ('pid_drift', dict(pid=999, hwnd=7101, created_filetime='ft-live'), 'ENTRY_SESSION_MISMATCH'),
            ('created_filetime_drift', dict(pid=601, hwnd=7101, created_filetime='ft-old'), 'ENTRY_SESSION_MISMATCH'),
            ('hwnd_drift', dict(pid=601, hwnd=7999, created_filetime='ft-live'), 'ENTRY_SESSION_MISMATCH'),
            ('file_replaced', dict(pid=601, hwnd=7101, created_filetime='ft-live', file_id_override='999:999'),
             'WORKCOPY_FILE_REPLACED'),
            ('dirty_ledger', dict(pid=601, hwnd=7101, created_filetime='ft-live', dirty=True),
             'PROJECT_NEEDS_RECONCILIATION'),
        ]
        for label, kwargs, expected_code in mismatch_cases:
            with self.subTest(case=label):
                state_dir = self.root / f'state_{label}'
                self._register_bound_ledger(state_dir, self.gpb7, self.est_profile, **kwargs)
                rc, payload, _ = self._run_cli(
                    self.gpb7, self.gpb7_sha, state=state_dir, windows=[win], processes={601: proc},
                )
                self.assertEqual(rc, 2)
                self.assertEqual(payload['status'], 'blocked')
                self.assertEqual(payload['error']['code'], expected_code)

    def test_unresolved_save_or_armed_unknown_command_fails_closed(self):
        win = self._window_for(self.gpb7, pid=611, hwnd=7111)
        proc = self._proc_for(self.est_profile, pid=611, created_filetime='ft-611')

        # Case 1: active native_save_attempts row
        state_save = self.root / 'state_pending_save'
        pid, sid = self._register_bound_ledger(
            state_save, self.gpb7, self.est_profile, pid=611, hwnd=7111, created_filetime='ft-611',
        )
        store = Ledger(state_save)
        try:
            NativeSaveAttempts(store).begin(
                SessionContext(pid, sid, 611, 'ft-611', 7111, file_identity(self.gpb7), self.est_profile.profile_id),
                self.root,
            )
        finally:
            store.close()
        rc, payload, _ = self._run_cli(self.gpb7, self.gpb7_sha, state=state_save, windows=[win], processes={611: proc})
        self.assertEqual(rc, 2)
        self.assertEqual(payload['error']['code'], 'PROJECT_NEEDS_RECONCILIATION')

        # Case 2: armed_unknown CLI command
        state_cmd = self.root / 'state_armed_cmd'
        pid2, _ = self._register_bound_ledger(
            state_cmd, self.gpb7, self.est_profile, pid=611, hwnd=7111, created_filetime='ft-611',
        )
        store = Ledger(state_cmd)
        try:
            initialize_commands(store)
            with store._transaction():
                store.db.execute(
                    'INSERT INTO native_cli_commands VALUES(?,?,?,?,NULL,?)',
                    ('cmd.armed', pid2, '0' * 64, 'armed_unknown', int(time.time() * 1000)),
                )
        finally:
            store.close()
        rc2, payload2, _ = self._run_cli(self.gpb7, self.gpb7_sha, state=state_cmd, windows=[win], processes={611: proc})
        self.assertEqual(rc2, 2)
        self.assertEqual(payload2['error']['code'], 'PROJECT_NEEDS_RECONCILIATION')

    def test_corrupt_ledger_and_sha_mismatch_and_live_options_blocked(self):
        win = self._window_for(self.gpb7, pid=701, hwnd=7201)
        proc = self._proc_for(self.est_profile, pid=701)

        # Corrupt ledger
        bad_state = self.root / 'bad_state'
        bad_state.mkdir()
        (bad_state / 'ledger.sqlite3').write_bytes(b'not a sqlite db')
        rc, payload, _ = self._run_cli(self.gpb7, self.gpb7_sha, state=bad_state, windows=[win], processes={701: proc})
        self.assertEqual(rc, 2)
        self.assertEqual(payload['error']['code'], 'LEDGER_UNREADABLE')

        # SHA256 mismatch
        rc_sha, payload_sha, _ = self._run_cli(self.gpb7, '0' * 64, windows=[win], processes={701: proc})
        self.assertEqual(rc_sha, 2)
        self.assertEqual(payload_sha['error']['code'], 'READ_FILE_CHANGED')

        # Mixing --check-only with live bind flag
        rc_opt, payload_opt, _ = self._run_cli(
            self.gbq7, self.gbq7_sha, windows=[], processes={}, extra_args=['--budget-unit', '道路'],
        )
        self.assertEqual(rc_opt, 2)
        self.assertEqual(payload_opt['error']['code'], 'BIND_INPUT_INVALID')

    def test_toctou_process_drift_during_preflight_rejected(self):
        win = self._window_for(self.gpb7, pid=801, hwnd=7301)
        proc1 = self._proc_for(self.est_profile, pid=801, created_filetime='ft-1')
        proc2 = self._proc_for(self.est_profile, pid=801, created_filetime='ft-2')
        with patch.object(RuntimeProfile, 'verify', return_value=[]), \
                patch('gccp_foundation.application.native_readonly.WindowsDesktop') as desktop_cls:
            desktop = desktop_cls.return_value
            desktop.windows.return_value = [win]
            desktop.process.side_effect = [proc1, proc2]
            with self.assertRaises(Rejected) as caught:
                readonly.check_binding(self.gpb7, self.gpb7_sha)
        self.assertEqual(caught.exception.code, 'READ_IDENTITY_CHANGED')

    def test_readonly_workcopy_and_direct_python_caller_backward_compat(self):
        orig_mode = self.gpb7.stat().st_mode
        self.addCleanup(self.gpb7.chmod, orig_mode)
        self.gpb7.chmod(0o444)
        win = self._window_for(self.gpb7, pid=811, hwnd=7311)
        proc = self._proc_for(self.est_profile, pid=811, created_filetime='ft-811')
        with patch.object(RuntimeProfile, 'verify', return_value=['c1']), \
                patch('gccp_foundation.application.native_readonly.WindowsDesktop') as desktop_cls:
            desktop = desktop_cls.return_value
            desktop.windows.return_value = [win]
            desktop.process.return_value = proc
            result = readonly.check_binding(self.gpb7, self.gpb7_sha)
        self.assertEqual(result['status'], 'checked')
        self.assertEqual(result['window'], 'matched')
        self.assertEqual(result['entry_contract_version'], readonly.ENTRY_CONTRACT_VERSION)
        self.assertEqual(result['target_identity']['session']['state_status'], 'not_checked')
        self.assertTrue(result['identity_verified'])
        self.assertEqual(file_sha256(self.gpb7), self.gpb7_sha)

    def test_read_open_shares_canonical_entry_identity_and_document_fingerprint(self):
        win = self._window_for(self.gpb7, pid=901, hwnd=7401)
        proc = self._proc_for(self.est_profile, pid=901, created_filetime='ft-901')
        with patch.object(RuntimeProfile, 'verify', return_value=['c1']), \
                patch('gccp_foundation.application.native_readonly.WindowsDesktop') as desktop_cls:
            desktop = desktop_cls.return_value
            desktop.windows.return_value = [win]
            desktop.process.return_value = proc
            checked = readonly.check_binding(self.gpb7, self.gpb7_sha)

        bridge = Mock(records=['rec0'])
        bridge.call.return_value = dict(
            status='observed', pid=901, created_filetime='ft-901',
            callback_on_app_thread=True, business_dispatches=0,
            tables=[dict(complete=True, headers=list(readonly.BUDGET_HEADERS), rows=[])],
            navigation_inventory=dict(labels=['BJ2025'], trees=[]),
        )
        module = Mock()
        module.NativeBridge.return_value = bridge
        runtime_root = self.root / 'read_runtime'
        with patch.object(RuntimeProfile, 'verify', return_value=['c1']), \
                patch('gccp_foundation.application.native_readonly.WindowsDesktop') as desktop_cls, \
                patch.object(readonly, 'compile_bridge'), \
                patch.object(readonly.importlib.util, 'spec_from_file_location', return_value=Mock()), \
                patch.object(readonly.importlib.util, 'module_from_spec', return_value=module):
            desktop = desktop_cls.return_value
            desktop.windows.return_value = [win]
            desktop.process.return_value = proc
            observed = readonly.read_open(self.gpb7, self.gpb7_sha, runtime_root)

        self.assertEqual(observed['entry_contract_version'], readonly.ENTRY_CONTRACT_VERSION)
        self.assertEqual(
            observed['target_identity']['document_fingerprint'],
            checked['target_identity']['document_fingerprint'],
        )
        self.assertEqual(observed['target_identity']['window']['hwnd'], 7401)
        self.assertEqual(observed['target_identity']['process']['created_filetime'], 'ft-901')
        self.assertEqual(observed['target_identity']['session']['state_status'], 'ephemeral_readonly')


if __name__ == '__main__':
    unittest.main()
