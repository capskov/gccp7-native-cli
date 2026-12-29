"""Genuine synthetic SQLite end-to-end tests for NC-005 pre-write preflight guards,
execute() transaction guards, legacy 395790a schema backward compatibility,
and strictly read-only --reemit-remaining recovery.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from gccp_foundation.application.native_cli import (
    DEFAULT_SAVE_TIMEOUT,
    Rejected,
    digest,
    execute,
    initialize_commands,
    run_section,
)
from gccp_foundation.application.native_runtime import candidate_identity, quota_trace_note
from gccp_foundation.application.native_section_run import prepare_section
from gccp_foundation.application.native_wave_cli import (
    CONTINUATION_EXTRA_COLUMNS,
    CONTINUATION_TABLE,
    execution_items_digest,
)
from gccp_foundation.application.native_worker_support import Ledger
from gccp_foundation.storage.ledger import encoded

try:
    from test_nc005_wave_cli import EXPECTED_SHA256, _run_cli
except ImportError:
    from tests.application.test_nc005_wave_cli import EXPECTED_SHA256, _run_cli


class Nc005WavePreflightGuardsTests(TestCase):
    """End-to-end tests moving NC-005 continuation guards into pre-write & tx paths."""

    def setUp(self):
        try:
            from test_nc005_wave_cli import Nc005WaveCliTests
        except ImportError:
            from tests.application.test_nc005_wave_cli import Nc005WaveCliTests
        self._base = Nc005WaveCliTests()
        self._base.setUp()
        self.state = self._base.state
        self.io_dir = self._base.io_dir
        self.project_id = self._base.project_id
        self.candidate_evidence = self._base.candidate_evidence
        self.unit_a = self._base.unit_a
        self.unit_b = self._base.unit_b
        self.rows_a = self._base.rows_a
        self.rows_b = self._base.rows_b
        self.cap_a0 = self._base.cap_a0
        self.cap_b0 = self._base.cap_b0
        self.items_24 = self._base.items_24
        self.inspector_path = self.io_dir / 'fake_inspector.json'
        self.inspector_path.write_text('{}', encoding='utf-8')
        self.runtime_root = self.io_dir / 'runtime_root'
        self.runtime_root.mkdir(exist_ok=True)

    def tearDown(self):
        self._base.tearDown()

    def _write_json(self, name: str, payload) -> Path:
        return self._base._write_json(name, payload)

    def _write_unit_snapshots(self, name: str, cap_a: dict, cap_b: dict) -> Path:
        return self._base._write_unit_snapshots(name, cap_a, cap_b)

    def _simulate_wave(self, *args, **kwargs):
        return self._base._simulate_wave(*args, **kwargs)

    def _make_section_args(
        self,
        command_id: str,
        section_items_path: Path,
        *,
        command: str = 'runtime-prepare',
        review_sha256: str | None = None,
        expected_sha256: str = EXPECTED_SHA256,
        project_id: str | None = None,
        candidate_evidence: str | None = None,
    ):
        return SimpleNamespace(
            command=command,
            state=self.state,
            inspector=self.inspector_path,
            runtime_root=self.runtime_root,
            project_id=project_id or self.project_id,
            command_id=command_id,
            section_items=section_items_path,
            parent_section=None,
            item_sections=True,
            selected_anchor=True,
            navigate_anchor=True,
            save_timeout=DEFAULT_SAVE_TIMEOUT,
            candidate_evidence=candidate_evidence or self.candidate_evidence,
            expected_sha256=expected_sha256,
            review_sha256=review_sha256,
            entry_id=None,
            vendor_id=None,
            db=None,
            library_root=None,
            item_label=None,
            expect_unit=None,
            candidate_code=None,
            candidate_unit=None,
            candidate_name=None,
            candidate_specialty=None,
        )

    def _plan_two_unit_campaign(self, campaign_id: str = 'camp-preflight'):
        items_path = self._write_json(f'{campaign_id}_items.json', self.items_24)
        snaps_path = self._write_unit_snapshots(f'{campaign_id}_snaps0.json', self.cap_a0, self.cap_b0)
        manifest_path = self.io_dir / f'{campaign_id}.manifest.json'
        code, resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', campaign_id,
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--unit-snapshots', str(snaps_path),
            '--wave-size', '5',
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 0, resp)
        return resp['data']['manifest'], manifest_path

    def _run_prepare_with_capture(self, args, capture: dict):
        """Invoke genuine prepare_section against real SQLite with mocked inspector & WindowsDesktop."""
        fake_mgr = Mock()
        fake_mgr.validate_session.return_value = None
        fake_mgr.inspect_saved_open_identity.return_value = dict(file_id='file-nc005')
        fake_proc = SimpleNamespace(stdout=json.dumps(capture, ensure_ascii=False))
        with (
            patch('gccp_foundation.application.native_section_run.SessionManager', return_value=fake_mgr),
            patch('gccp_foundation.application.native_section_run.WindowsDesktop', return_value=Mock()),
            patch('gccp_foundation.application.native_section_run.RuntimeProfile.load', return_value=Mock()),
            patch('gccp_foundation.application.native_section_run.profile_path', return_value=Path('fake.profile')),
            patch(
                'gccp_foundation.application.native_section_run.runtime_config',
                return_value=(dict(runtime_kind='inspector'), Path('fake_worker.py')),
            ),
            patch('gccp_foundation.application.native_section_run.subprocess.run', return_value=fake_proc),
            closing(Ledger(self.state)) as store,
        ):
            initialize_commands(store)
            return prepare_section(store, args)

    def test_prepare_section_and_run_section_happy_path_single_and_chained_continuation(self):
        manifest, manifest_path = self._plan_two_unit_campaign('camp-pf-happy')
        w1 = manifest['waves'][0]

        # Non-continuation command passes cleanly before CONTINUATION_TABLE even exists
        w1_items_path = self._write_json('w1_items.json', w1['section_items_payload'])
        plan_w1, _, _, _ = self._run_prepare_with_capture(
            self._make_section_args(w1['command_id'], w1_items_path),
            self.cap_a0,
        )
        self.assertEqual(plan_w1['command_id'], w1['command_id'])
        self.assertEqual(len(plan_w1['items']), 5)

        # Simulate w1 settling 2/5 then interrupting in batch_progress
        rows_2, cap_2 = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA', settle_count=2, parent_phase='batch_progress'
        )
        snaps_2 = self._write_unit_snapshots('pf_happy_snaps2.json', cap_2, self.cap_b0)
        rem_r01_path = self.io_dir / 'pf_happy_w1_r01.json'
        code, rec = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--unit-snapshots', str(snaps_2),
            '--emit-remaining', str(rem_r01_path),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec)
        cont_cmd = rec['data']['continuation_command_id']
        self.assertEqual(cont_cmd, f"{w1['command_id']}.r01")

        # Verify all 20 columns (including 7 new preflight metadata columns) are populated in SQLite
        with closing(Ledger(self.state, read_only=True)) as store:
            row = dict(store.db.execute(
                f'SELECT * FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
                (cont_cmd,),
            ).fetchone())
        self.assertEqual(row['expected_disk_sha256'], EXPECTED_SHA256)
        self.assertEqual(row['expected_candidate_evidence'], self.candidate_evidence)
        self.assertEqual(row['expected_session_id'], manifest['session']['session_id'])
        self.assertEqual(row['expected_model'], 'MA')
        self.assertEqual(row['expected_widget'], 'WA')
        self.assertEqual(json.loads(row['unit_path_json']), self.unit_a)
        self.assertEqual(row['execution_digest'], execution_items_digest(w1['items'][2:]))

        # 1. runtime-prepare via run_section passes preflight with zero ledger writes
        fake_mgr = Mock()
        fake_mgr.validate_session.return_value = None
        fake_mgr.inspect_saved_open_identity.return_value = dict(file_id='file-nc005')
        fake_proc = SimpleNamespace(stdout=json.dumps(cap_2, ensure_ascii=False))
        with (
            patch('gccp_foundation.application.native_section_run.SessionManager', return_value=fake_mgr),
            patch('gccp_foundation.application.native_section_run.WindowsDesktop', return_value=Mock()),
            patch('gccp_foundation.application.native_section_run.RuntimeProfile.load', return_value=Mock()),
            patch('gccp_foundation.application.native_section_run.profile_path', return_value=Path('fake.profile')),
            patch(
                'gccp_foundation.application.native_section_run.runtime_config',
                return_value=(dict(runtime_kind='inspector'), Path('fake_worker.py')),
            ),
            patch('gccp_foundation.application.native_section_run.subprocess.run', return_value=fake_proc),
        ):
            prep_res = run_section(self._make_section_args(cont_cmd, rem_r01_path, command='runtime-prepare'))
        self.assertEqual(prep_res['business_dispatches'], 0)
        self.assertEqual(prep_res['save_dispatches'], 0)
        self.assertEqual(len(prep_res['plan']['items']), 3)
        with closing(Ledger(self.state, read_only=True)) as store:
            self.assertIsNone(
                store.db.execute('SELECT 1 FROM native_cli_commands WHERE command_id=?', (cont_cmd,)).fetchone()
            )

        # 2. Chained 2-hop continuation (w01 -> w01.r01 (1/3) -> w01.r02 (2/2)) also passes prepare_section!
        try:
            from test_nc005_wave_continuation_closure import Nc005WaveContinuationClosureTests
        except ImportError:
            from tests.application.test_nc005_wave_continuation_closure import Nc005WaveContinuationClosureTests
        helper = Nc005WaveContinuationClosureTests()
        helper._base = self._base
        rows_3, cap_3 = helper._simulate_continuation(
            manifest, w1, cont_cmd, 2, rows_2, model='MA', widget='WA', settle_count=1, parent_phase='batch_progress'
        )
        snaps_3 = self._write_unit_snapshots('pf_happy_snaps3.json', cap_3, self.cap_b0)
        rem_r02_path = self.io_dir / 'pf_happy_w1_r02.json'
        code, rec2 = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', cont_cmd,
            '--unit-snapshots', str(snaps_3),
            '--emit-remaining', str(rem_r02_path),
            '--recovery-suffix', 'r02',
        ])
        self.assertEqual(code, 0, rec2)
        cont2_cmd = rec2['data']['continuation_command_id']
        self.assertEqual(cont2_cmd, f"{w1['command_id']}.r02")

        plan_r02, _, _, _ = self._run_prepare_with_capture(
            self._make_section_args(cont2_cmd, rem_r02_path),
            cap_3,
        )
        self.assertEqual(plan_r02['command_id'], cont2_cmd)
        self.assertEqual(len(plan_r02['items']), 2)

    def test_prepare_section_and_run_section_prewrite_negative_guards(self):
        manifest, manifest_path = self._plan_two_unit_campaign('camp-pf-neg')
        w1 = manifest['waves'][0]

        rows_2, cap_2 = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA', settle_count=2, parent_phase='batch_progress'
        )
        snaps_2 = self._write_unit_snapshots('pf_neg_snaps2.json', cap_2, self.cap_b0)
        rem_r01_path = self.io_dir / 'pf_neg_w1_r01.json'
        code, rec = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--unit-snapshots', str(snaps_2),
            '--emit-remaining', str(rem_r01_path),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec)
        cont_cmd = rec['data']['continuation_command_id']
        valid_payload = json.loads(rem_r01_path.read_text(encoding='utf-8'))

        # (a) Wrong unit view (model/widget changed to Unit B's view, same budget rows or Unit B rows -> VIEW_MISMATCH or BUDGET_CURSOR_MISMATCH)
        cap_wrong_view = json.loads(json.dumps(cap_2))
        cap_wrong_view['tables'][0]['model_id_session_only'] = 'MB'
        cap_wrong_view['tables'][0]['widget_id_session_only'] = 'WB'
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, rem_r01_path), cap_wrong_view)
        self.assertEqual(ctx.exception.code, 'VIEW_MISMATCH')

        # (b) Drifted live budget cursor (still at cap_a0 instead of cap_2) -> BUDGET_CURSOR_MISMATCH
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, rem_r01_path), self.cap_a0)
        self.assertEqual(ctx.exception.code, 'BUDGET_CURSOR_MISMATCH')

        # (c) Tampered item quantity in --section-items JSON -> ITEM_IDENTITY_MISMATCH
        bad_qty = json.loads(json.dumps(valid_payload))
        bad_qty[0]['quantity'] = '999'
        bad_qty_path = self._write_json('pf_neg_bad_qty.json', bad_qty)
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, bad_qty_path), cap_2)
        self.assertEqual(ctx.exception.code, 'ITEM_IDENTITY_MISMATCH')

        # (d) Tampered item_label in --section-items JSON -> ITEM_IDENTITY_MISMATCH
        bad_label = json.loads(json.dumps(valid_payload))
        bad_label[0]['item_label'] = '篡改工作内容'
        bad_label_path = self._write_json('pf_neg_bad_label.json', bad_label)
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, bad_label_path), cap_2)
        self.assertEqual(ctx.exception.code, 'ITEM_IDENTITY_MISMATCH')

        # (e) Wrong remaining item count (2 instead of 3) -> WAVE_CONTINUATION_MISMATCH
        short_path = self._write_json('pf_neg_short.json', valid_payload[:2])
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, short_path), cap_2)
        self.assertEqual(ctx.exception.code, 'WAVE_CONTINUATION_MISMATCH')

        # (f) Tampered execution_digest in SQLite -> WAVE_CONTINUATION_MISMATCH
        with closing(Ledger(self.state)) as store:
            orig_exec = store.db.execute(
                f'SELECT execution_digest FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
                (cont_cmd,),
            ).fetchone()['execution_digest']
            with store._transaction():
                store.db.execute(
                    f'UPDATE {CONTINUATION_TABLE} SET execution_digest=? WHERE continuation_command_id=?',
                    ('e' * 64, cont_cmd),
                )
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, rem_r01_path), cap_2)
        self.assertEqual(ctx.exception.code, 'WAVE_CONTINUATION_MISMATCH')
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f'UPDATE {CONTINUATION_TABLE} SET execution_digest=? WHERE continuation_command_id=?',
                    (orig_exec, cont_cmd),
                )

        # (g) Foreign project_id on continuation row -> FOREIGN_PROJECT
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f"UPDATE {CONTINUATION_TABLE} SET project_id='other-proj' WHERE continuation_command_id=?",
                    (cont_cmd,),
                )
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, rem_r01_path), cap_2)
        self.assertEqual(ctx.exception.code, 'FOREIGN_PROJECT')
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f'UPDATE {CONTINUATION_TABLE} SET project_id=? WHERE continuation_command_id=?',
                    (self.project_id, cont_cmd),
                )

        # (h) Non-continuation command colliding with reserved continuation child slot -> COMMAND_ALREADY_EXISTS
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(
                self._make_section_args(f'{cont_cmd}.i01', short_path),
                cap_2,
            )
        self.assertEqual(ctx.exception.code, 'COMMAND_ALREADY_EXISTS')

        # (i) Split-brain: parent active child advanced to readback_verified -> DUPLICATE_EXECUTION_DETECTED
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                    (w1['child_ids'][2], self.project_id, digest(w1['items'][2]), 'readback_verified', '{}', 1),
                )
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, rem_r01_path), cap_2)
        self.assertEqual(ctx.exception.code, 'DUPLICATE_EXECUTION_DETECTED')
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute('DELETE FROM native_cli_commands WHERE command_id=?', (w1['child_ids'][2],))

        # (j) Atomic TOCTOU guard inside run_section: parent advances between prepare_section and INSERT batch_progress
        plan_ok, _, _, _ = self._run_prepare_with_capture(
            self._make_section_args(cont_cmd, rem_r01_path),
            cap_2,
        )
        sig = digest(plan_ok)
        fake_mgr = Mock()
        fake_mgr.validate_session.return_value = None
        fake_mgr.inspect_saved_open_identity.return_value = dict(file_id='file-nc005')

        def _prepare_then_split_brain(store, args):
            # Simulate concurrent split-brain right after prepare_section returns
            with store._transaction():
                store.db.execute(
                    'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                    (w1['child_ids'][2], self.project_id, digest(w1['items'][2]), 'armed_unknown', '{}', 2),
                )
            with closing(Ledger(self.state, read_only=True)) as ro:
                meta = json.loads(ro.db.execute('SELECT metadata FROM projects WHERE project_id=?', (self.project_id,)).fetchone()['metadata'])
            from gccp_foundation.application.ports import SessionContext
            return plan_ok, cap_2, fake_mgr, SessionContext(**meta['session'])

        with (
            patch('gccp_foundation.application.native_section_run.prepare_section', side_effect=_prepare_then_split_brain),
            patch('gccp_foundation.application.native_runtime.prepare_entry') as mock_prep_entry,
            patch('gccp_foundation.application.native_cli.execute') as mock_exec,
        ):
            with self.assertRaises(Rejected) as ctx:
                run_section(
                    self._make_section_args(
                        cont_cmd, rem_r01_path, command='quota-run', review_sha256=sig
                    )
                )
            self.assertEqual(ctx.exception.code, 'SECTION_RUN_STOPPED')
            self.assertIn('advanced active child', str(ctx.exception))
            mock_prep_entry.assert_not_called()
            mock_exec.assert_not_called()

        # Confirm zero batch_progress row was written for cont_cmd
        with closing(Ledger(self.state, read_only=True)) as store:
            self.assertIsNone(
                store.db.execute('SELECT 1 FROM native_cli_commands WHERE command_id=?', (cont_cmd,)).fetchone()
            )

    def test_legacy_395790a_13_column_schema_backward_compatibility_and_auto_migration(self):
        manifest, manifest_path = self._plan_two_unit_campaign('camp-legacy13')
        w1, w2 = manifest['waves'][0], manifest['waves'][1]

        rows_2, cap_2 = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA', settle_count=2, parent_phase='batch_progress'
        )
        cont_cmd = f"{w1['command_id']}.r01"
        rem_items = w1['items'][2:]
        rem_payload = [
            dict(
                vendor_id=it['vendor_id'],
                expect_unit=it['candidate']['unit'],
                quantity=it['quantity'],
                item_label=it['item_label'],
                section=list(it['section']),
            )
            for it in rem_items
        ]
        rem_path = self._write_json('legacy13_rem.json', rem_payload)
        items_digest = digest([it['item_sha256'] for it in rem_items])

        # Explicitly create legacy 395790a 13-column table (no extra 7 columns)
        with closing(Ledger(self.state)) as store:
            from gccp_foundation.application.native_bootstrap import budget_rows_sha256
            settled_sha = budget_rows_sha256(cap_2)
            with store._transaction():
                store.db.execute(f'DROP TABLE IF EXISTS {CONTINUATION_TABLE}')
                store.db.execute(f'''CREATE TABLE {CONTINUATION_TABLE}(
                    continuation_command_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    campaign_id TEXT NOT NULL,
                    campaign_sha256 TEXT NOT NULL,
                    wave_command_id TEXT NOT NULL,
                    parent_command_id TEXT NOT NULL,
                    recovery_suffix TEXT NOT NULL,
                    settled_offset INTEGER NOT NULL,
                    remaining_count INTEGER NOT NULL,
                    expected_budget_sha256 TEXT NOT NULL,
                    items_digest TEXT NOT NULL,
                    emitted_path TEXT,
                    created_ms INTEGER NOT NULL,
                    UNIQUE(project_id, campaign_sha256, parent_command_id)
                )''')
                store.db.execute(
                    f'''INSERT INTO {CONTINUATION_TABLE} VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        cont_cmd, self.project_id, manifest['campaign_id'], manifest['campaign_sha256'],
                        w1['command_id'], w1['command_id'], 'r01', 2, 3,
                        settled_sha, items_digest, str(rem_path), 1000,
                    ),
                )

        # 1. prepare_section passes on valid remaining items with legacy 13-col schema
        plan_legacy, _, _, _ = self._run_prepare_with_capture(
            self._make_section_args(cont_cmd, rem_path),
            cap_2,
        )
        self.assertEqual(plan_legacy['command_id'], cont_cmd)

        # 2. prepare_section STILL enforces VIEW_MISMATCH, BUDGET_CURSOR_MISMATCH, ITEM_IDENTITY_MISMATCH on 13-col schema
        cap_bad_view = json.loads(json.dumps(cap_2))
        cap_bad_view['tables'][0]['model_id_session_only'] = 'MB'
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, rem_path), cap_bad_view)
        self.assertEqual(ctx.exception.code, 'VIEW_MISMATCH')

        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, rem_path), self.cap_a0)
        self.assertEqual(ctx.exception.code, 'BUDGET_CURSOR_MISMATCH')

        bad_payload = json.loads(json.dumps(rem_payload))
        bad_payload[0]['quantity'] = '888'
        bad_path = self._write_json('legacy13_bad.json', bad_payload)
        with self.assertRaises(Rejected) as ctx:
            self._run_prepare_with_capture(self._make_section_args(cont_cmd, bad_path), cap_2)
        self.assertEqual(ctx.exception.code, 'ITEM_IDENTITY_MISMATCH')

        # 3. Read-only audit & --reemit-remaining work on chmod 0o444 legacy 13-column DB
        snaps_2 = self._write_unit_snapshots('legacy13_snaps2.json', cap_2, self.cap_b0)
        db_file = self.state / 'ledger.sqlite3'
        before_sha = hashlib.sha256(db_file.read_bytes()).hexdigest()
        os.chmod(db_file, 0o444)
        try:
            code, audit_ro = _run_cli([
                'section-wave-audit',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--unit-snapshots', str(snaps_2),
                '--diagnose-recovery',
            ])
            self.assertEqual(code, 0, audit_ro)
            self.assertEqual(audit_ro['data']['recovery_actions'][0]['action'], 'execute_issued_continuation')

            reemit_path = self.io_dir / 'legacy13_reemitted.json'
            code, reemit_ro = _run_cli([
                'section-wave-recover',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--command-id', w1['command_id'],
                '--unit-snapshots', str(snaps_2),
                '--reemit-remaining', str(reemit_path),
                '--recovery-suffix', 'r01',
            ])
            self.assertEqual(code, 0, reemit_ro)
            self.assertEqual(reemit_ro['data']['status'], 'continuation_reemitted_readonly')
            self.assertFalse(reemit_ro['data']['ledger_modified'])
            self.assertEqual(json.loads(reemit_path.read_text(encoding='utf-8')), rem_payload)
            self.assertEqual(hashlib.sha256(db_file.read_bytes()).hexdigest(), before_sha)
        finally:
            for p in self.state.glob('ledger.sqlite3*'):
                os.chmod(p, 0o644)

        # 4. Complete w1.r01, interrupt w2, and run Case C recover -> auto-migrates table to 20 columns cleanly
        try:
            from test_nc005_wave_continuation_closure import Nc005WaveContinuationClosureTests
        except ImportError:
            from tests.application.test_nc005_wave_continuation_closure import Nc005WaveContinuationClosureTests
        helper = Nc005WaveContinuationClosureTests()
        helper._base = self._base
        rows_5, cap_5 = helper._simulate_continuation(
            manifest, w1, cont_cmd, 2, rows_2, model='MA', widget='WA'
        )
        rows_w2_part, cap_w2_part = self._simulate_wave(
            manifest, w2, rows_5, model='MA', widget='WA', settle_count=1, parent_phase='batch_progress'
        )
        snaps_w2 = self._write_unit_snapshots('legacy13_snaps_w2.json', cap_w2_part, self.cap_b0)
        code, rec_w2 = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w2['command_id'],
            '--unit-snapshots', str(snaps_w2),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec_w2)
        with closing(Ledger(self.state, read_only=True)) as store:
            cols = {r['name'] for r in store.db.execute(f'PRAGMA table_info({CONTINUATION_TABLE})').fetchall()}
            for col_name, _ in CONTINUATION_EXTRA_COLUMNS:
                self.assertIn(col_name, cols)
            legacy_still_present = store.db.execute(
                f'SELECT continuation_command_id FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?',
                (cont_cmd,),
            ).fetchone()
            self.assertIsNotNone(legacy_still_present)

    def test_execute_tx_continuation_guards_zero_armed_unknown_on_rejection(self):
        manifest, manifest_path = self._plan_two_unit_campaign('camp-tx-guard')
        w1 = manifest['waves'][0]

        rows_2, cap_2 = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA', settle_count=2, parent_phase='batch_progress'
        )
        snaps_2 = self._write_unit_snapshots('tx_guard_snaps2.json', cap_2, self.cap_b0)
        code, rec = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--unit-snapshots', str(snaps_2),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec)
        cont_cmd = rec['data']['continuation_command_id']

        with closing(Ledger(self.state, read_only=True)) as store:
            w1_row = store.db.execute(
                'SELECT request_digest FROM native_cli_commands WHERE command_id=?',
                (w1['command_id'],),
            ).fetchone()
            w1_plan_sha = w1_row['request_digest']

        item3 = w1['items'][2]
        cand = item3['candidate']
        identity, norm_qty = candidate_identity(cand, item3['quantity'], name=cand['name'], specialty=cand['specialty'])

        def _make_exec_contract(cmd_id: str, *, section_guard=None):
            req = dict(
                project_id=self.project_id,
                command_id=cmd_id,
                candidate_code=cand['code'],
                candidate_unit=cand['unit'],
                candidate_name=cand['name'],
                candidate_specialty=cand['specialty'],
                quantity=norm_qty,
                parent_sections=list(item3['section']),
                selected_anchor=True,
                save=False,
            )
            if section_guard is not None:
                req['section_guard'] = section_guard
            cfg = dict(
                approved_request=req,
                selected_anchor_contract=1,
                catalog_match='live_exact_candidate',
                catalog_identity_digest=None,
                expected_live_identity=identity,
                channel='native_qt_business',
                live_candidate_check_required=True,
            )
            return cfg, req

        # (a) Split-brain child dispatch on parent w1 after continuation w1.r01 was issued -> DUPLICATE_EXECUTION_DETECTED
        cfg_sb, req_sb = _make_exec_contract(
            w1['child_ids'][2],
            section_guard=dict(parent=w1['command_id'], plan_sha256=w1_plan_sha),
        )
        with (
            patch('gccp_foundation.application.native_cli.runtime_config', return_value=(cfg_sb, Path('fake_w.py'))),
            patch('gccp_foundation.application.native_cli.subprocess.run') as mock_sub,
        ):
            with self.assertRaises(Rejected) as ctx:
                execute(self.state, None, Path('fake.json'), req_sb, section_plan=w1_plan_sha)
            self.assertEqual(ctx.exception.code, 'DUPLICATE_EXECUTION_DETECTED')
            mock_sub.assert_not_called()

        # (b) Standalone execute() attempting to steal registered continuation_command_id -> CONTINUATION_REQUIRES_SECTION_RUN
        for stolen_id in (cont_cmd, f'{cont_cmd}.i01'):
            cfg_st, req_st = _make_exec_contract(stolen_id, section_guard=None)
            with (
                patch('gccp_foundation.application.native_cli.runtime_config', return_value=(cfg_st, Path('fake_w.py'))),
                patch('gccp_foundation.application.native_cli.subprocess.run') as mock_sub,
            ):
                with self.assertRaises(Rejected) as ctx:
                    execute(self.state, None, Path('fake.json'), req_st)
                self.assertEqual(ctx.exception.code, 'CONTINUATION_REQUIRES_SECTION_RUN')
                mock_sub.assert_not_called()

        # Verify ZERO armed_unknown rows exist in SQLite after all rejections
        with closing(Ledger(self.state, read_only=True)) as store:
            armed = store.db.execute(
                "SELECT command_id FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                (self.project_id,),
            ).fetchall()
            self.assertEqual(armed, [])

    def test_reemit_remaining_readonly_recovery_and_negative_guards(self):
        manifest, manifest_path = self._plan_two_unit_campaign('camp-reemit')
        w1 = manifest['waves'][0]

        rows_2, cap_2 = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA', settle_count=2, parent_phase='batch_progress'
        )
        snaps_2 = self._write_unit_snapshots('reemit_snaps2.json', cap_2, self.cap_b0)
        snaps_0 = self._write_unit_snapshots('reemit_snaps0.json', self.cap_a0, self.cap_b0)

        # (a) Before Case C continuation is issued, --reemit-remaining -> CONTINUATION_REEMIT_UNAVAILABLE
        reemit_early = self.io_dir / 'reemit_early.json'
        code, early_resp = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--unit-snapshots', str(snaps_2),
            '--reemit-remaining', str(reemit_early),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 2, early_resp)
        self.assertEqual(early_resp['error']['code'], 'CONTINUATION_REEMIT_UNAVAILABLE')
        self.assertFalse(reemit_early.exists())

        # (b) Issue Case C continuation and delete the exported file to simulate accidental loss
        orig_emit = self.io_dir / 'reemit_orig.json'
        code, rec = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--unit-snapshots', str(snaps_2),
            '--emit-remaining', str(orig_emit),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec)
        orig_payload = json.loads(orig_emit.read_text(encoding='utf-8'))
        orig_emit.unlink()
        self.assertFalse(orig_emit.exists())

        # (c) Lock SQLite DB read-only (0o444) and test happy + negative --reemit-remaining paths
        db_file = self.state / 'ledger.sqlite3'
        before_sha = hashlib.sha256(db_file.read_bytes()).hexdigest()
        os.chmod(db_file, 0o444)
        try:
            # Happy path: strictly read-only re-emit restores identical JSON payload with zero DB writes
            reemit_ok = self.io_dir / 'reemit_restored.json'
            code, ok_resp = _run_cli([
                'section-wave-recover',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--command-id', w1['command_id'],
                '--unit-snapshots', str(snaps_2),
                '--reemit-remaining', str(reemit_ok),
                '--recovery-suffix', 'r01',
            ])
            self.assertEqual(code, 0, ok_resp)
            rd = ok_resp['data']
            self.assertEqual(rd['status'], 'continuation_reemitted_readonly')
            self.assertFalse(rd['ledger_modified'])
            self.assertEqual(rd['new_business_dispatches'], 0)
            self.assertEqual(rd['save_dispatches'], 0)
            self.assertEqual(json.loads(reemit_ok.read_text(encoding='utf-8')), orig_payload)

            # Negative 1: wrong suffix -> CONTINUATION_REEMIT_MISMATCH
            reemit_bad_sfx = self.io_dir / 'reemit_bad_sfx.json'
            code, bad_sfx = _run_cli([
                'section-wave-recover',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--command-id', w1['command_id'],
                '--unit-snapshots', str(snaps_2),
                '--reemit-remaining', str(reemit_bad_sfx),
                '--recovery-suffix', 'r02',
            ])
            self.assertEqual(code, 2, bad_sfx)
            self.assertEqual(bad_sfx['error']['code'], 'CONTINUATION_REEMIT_MISMATCH')
            self.assertFalse(reemit_bad_sfx.exists())

            # Negative 2: drifted live snapshot -> BUDGET_CURSOR_MISMATCH
            reemit_drift = self.io_dir / 'reemit_drift.json'
            code, drift_resp = _run_cli([
                'section-wave-recover',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--command-id', w1['command_id'],
                '--unit-snapshots', str(snaps_0),
                '--reemit-remaining', str(reemit_drift),
                '--recovery-suffix', 'r01',
            ])
            self.assertEqual(code, 2, drift_resp)
            self.assertEqual(drift_resp['error']['code'], 'BUDGET_CURSOR_MISMATCH')
            self.assertFalse(reemit_drift.exists())

            # Negative 3: existing target file -> OUTPUT_EXISTS
            code, exists_resp = _run_cli([
                'section-wave-recover',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--command-id', w1['command_id'],
                '--unit-snapshots', str(snaps_2),
                '--reemit-remaining', str(reemit_ok),
                '--recovery-suffix', 'r01',
            ])
            self.assertEqual(code, 2, exists_resp)
            self.assertEqual(exists_resp['error']['code'], 'OUTPUT_EXISTS')

            # Negative 4: combining --emit-remaining and --reemit-remaining -> ARGUMENT_INVALID
            code, mutex_resp = _run_cli([
                'section-wave-recover',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--command-id', w1['command_id'],
                '--unit-snapshots', str(snaps_2),
                '--emit-remaining', str(self.io_dir / 'm1.json'),
                '--reemit-remaining', str(self.io_dir / 'm2.json'),
                '--recovery-suffix', 'r01',
            ])
            self.assertEqual(code, 2, mutex_resp)
            self.assertEqual(mutex_resp['error']['code'], 'ARGUMENT_INVALID')

            # Verify SQLite DB remained byte-for-byte unchanged
            self.assertEqual(hashlib.sha256(db_file.read_bytes()).hexdigest(), before_sha)
        finally:
            for p in self.state.glob('ledger.sqlite3*'):
                os.chmod(p, 0o644)
