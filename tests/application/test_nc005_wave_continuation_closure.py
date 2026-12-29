"""End-to-end synthetic SQLite tests for NC-005 Case C continuation audit closure,
duplicate-export/execution prevention, chained multi-hop recovery, and security guards.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
from unittest import TestCase

from gccp_foundation.application.native_cli import digest
from gccp_foundation.application.native_runtime import quota_trace_note
from gccp_foundation.application.native_wave_cli import CONTINUATION_TABLE
from gccp_foundation.application.native_worker_support import Ledger

try:
    from test_nc005_wave_cli import EXPECTED_SHA256, _run_cli
except ImportError:
    from tests.application.test_nc005_wave_cli import EXPECTED_SHA256, _run_cli


class Nc005WaveContinuationClosureTests(TestCase):
    """Genuine SQLite end-to-end tests for Case C continuation closure."""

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

    def tearDown(self):
        self._base.tearDown()

    def _write_json(self, name: str, payload) -> Path:
        return self._base._write_json(name, payload)

    def _write_unit_snapshots(self, name: str, cap_a: dict, cap_b: dict) -> Path:
        return self._base._write_unit_snapshots(name, cap_a, cap_b)

    def _simulate_wave(self, *args, **kwargs):
        return self._base._simulate_wave(*args, **kwargs)

    def _simulate_continuation(
        self,
        manifest: dict,
        wave: dict,
        continuation_cmd: str,
        settled_offset: int,
        current_rows: list[dict],
        *,
        model: str,
        widget: str,
        settle_count: int | None = None,
        parent_phase: str | None = None,
        active_child_phase: str | None = None,
        corrupt_item_quantity: bool = False,
        corrupt_baseline_rows: list[dict] | None = None,
    ) -> tuple[list[dict], dict]:
        """Populate genuine SQLite ledger & evidence rows for a Case C continuation sub-batch."""
        orig_remaining = wave['items'][settled_offset:]
        cont_items = []
        for slot_idx, orig_it in enumerate(orig_remaining, 1):
            child_cmd = f'{continuation_cmd}.i{slot_idx:02}'
            qty = '999' if (corrupt_item_quantity and slot_idx == 1) else orig_it['quantity']
            disp = '999' if (corrupt_item_quantity and slot_idx == 1) else orig_it['displayed']
            cont_items.append(
                dict(
                    command_id=child_cmd,
                    vendor_id=orig_it['vendor_id'],
                    candidate=orig_it['candidate'],
                    quantity=qty,
                    displayed=disp,
                    item_label=orig_it['item_label'],
                    note=quota_trace_note(child_cmd, orig_it['item_label']),
                    path=orig_it['path'],
                    section=list(orig_it['section']),
                    unit_path=list(orig_it['unit_path']),
                )
            )
        synthetic_wave = dict(
            wave_index=wave['wave_index'],
            command_id=continuation_cmd,
            unit_path=list(wave['unit_path']),
            child_ids=[it['command_id'] for it in cont_items],
            item_count=len(cont_items),
            items=cont_items,
        )
        base_rows = corrupt_baseline_rows if corrupt_baseline_rows is not None else current_rows
        return self._simulate_wave(
            manifest,
            synthetic_wave,
            base_rows,
            model=model,
            widget=widget,
            settle_count=settle_count,
            parent_phase=parent_phase,
            active_child_phase=active_child_phase,
        )

    def test_24_item_cross_unit_multi_wave_with_case_c_and_chained_continuation_full_closure(self):
        items_path = self._write_json('items24_closure.json', self.items_24)
        snaps_path = self._write_unit_snapshots('snaps_closure_0.json', self.cap_a0, self.cap_b0)
        manifest_path = self.io_dir / 'camp24_closure.manifest.json'

        # 1. Plan 24-item cross-unit 6-wave campaign strictly read-only
        code, resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-24-closure',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--unit-snapshots', str(snaps_path),
            '--wave-size', '5',
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 0, resp)
        manifest = resp['data']['manifest']
        self.assertEqual(manifest['total_units'], 2)
        self.assertEqual(manifest['total_waves'], 6)
        self.assertEqual(manifest['total_items'], 24)

        unit_rows = {tuple(self.unit_a): list(self.rows_a), tuple(self.unit_b): list(self.rows_b)}
        unit_caps = {tuple(self.unit_a): self.cap_a0, tuple(self.unit_b): self.cap_b0}
        uk_a, uk_b = tuple(self.unit_a), tuple(self.unit_b)
        w1, w2, w3, w4, w5, w6 = manifest['waves']

        # Wave 1 (Unit A, 5 items): normal completion
        unit_rows[uk_a], unit_caps[uk_a] = self._simulate_wave(manifest, w1, unit_rows[uk_a], model='MA', widget='WA')

        # Wave 2 (Unit A, 5 items): partial interruption after 2/5 settled
        unit_rows[uk_a], unit_caps[uk_a] = self._simulate_wave(
            manifest, w2, unit_rows[uk_a], model='MA', widget='WA', settle_count=2, parent_phase='batch_progress'
        )
        snaps_w2_part = self._write_unit_snapshots('snaps_w2_part.json', unit_caps[uk_a], unit_caps[uk_b])

        # Audit diagnoses continue_remaining_subbatch and blocks emitting wave 3
        code, diag_w2 = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--unit-snapshots', str(snaps_w2_part),
            '--diagnose-recovery',
        ])
        self.assertEqual(code, 0, diag_w2)
        self.assertTrue(diag_w2['data']['recovery_required'])
        self.assertEqual(diag_w2['data']['recovery_actions'][0]['action'], 'continue_remaining_subbatch')

        # Case C recovery exports exact 3 remaining items and registers w02.r01
        rem_w2_r01 = self.io_dir / 'rem_w2_r01.json'
        code, rec_w2 = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w2['command_id'],
            '--unit-snapshots', str(snaps_w2_part),
            '--emit-remaining', str(rem_w2_r01),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec_w2)
        rd = rec_w2['data']
        self.assertEqual(rd['status'], 'remaining_subbatch_ready')
        self.assertTrue(rd['continuation_registered'])
        self.assertEqual(rd['continuation_command_id'], f"{w2['command_id']}.r01")
        self.assertEqual(rd['settled_count'], 2)
        self.assertEqual(rd['remaining_count'], 3)
        self.assertEqual(rd['campaign_sha256'], manifest['campaign_sha256'])
        self.assertEqual(rd['wave_sha256'], w2['wave_sha256'])
        self.assertEqual(len(rd['remaining_item_digests']), 3)

        # Anti-duplicate-export: attempting to export again to a new file with r02 or r01 is BLOCKED
        rem_w2_dup = self.io_dir / 'rem_w2_dup.json'
        for dup_suffix in ('r02', 'r01'):
            code, dup_resp = _run_cli([
                'section-wave-recover',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--command-id', w2['command_id'],
                '--unit-snapshots', str(snaps_w2_part),
                '--emit-remaining', str(rem_w2_dup),
                '--recovery-suffix', dup_suffix,
            ])
            self.assertEqual(code, 2, dup_resp)
            self.assertEqual(dup_resp['error']['code'], 'CONTINUATION_ALREADY_ISSUED')
            self.assertFalse(rem_w2_dup.exists())

        # Idempotent read-only inspection (no --emit-remaining, same suffix) returns continuation_already_issued
        code, idem_resp = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w2['command_id'],
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, idem_resp)
        self.assertEqual(idem_resp['data']['status'], 'continuation_already_issued')
        self.assertTrue(idem_resp['data']['idempotent_reentry'])

        # Audit now instructs executing the issued continuation rather than re-exporting
        code, diag_issued = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--unit-snapshots', str(snaps_w2_part),
            '--diagnose-recovery',
        ])
        self.assertEqual(code, 0, diag_issued)
        self.assertEqual(diag_issued['data']['recovery_actions'][0]['action'], 'execute_issued_continuation')
        self.assertEqual(diag_issued['data']['recovery_actions'][0]['continuation_command_id'], f"{w2['command_id']}.r01")

        # Execute w02.r01 to completion
        unit_rows[uk_a], unit_caps[uk_a] = self._simulate_continuation(
            manifest, w2, f"{w2['command_id']}.r01", 2, unit_rows[uk_a], model='MA', widget='WA'
        )
        snaps_after_w2 = self._write_unit_snapshots('snaps_after_w2.json', unit_caps[uk_a], unit_caps[uk_b])

        # Recover on completed w02 (or w02.r01) returns wave_already_verified and never re-exports
        rem_after_done = self.io_dir / 'rem_after_done.json'
        for cid in (w2['command_id'], f"{w2['command_id']}.r01"):
            code, done_rec = _run_cli([
                'section-wave-recover',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--command-id', cid,
                '--emit-remaining', str(rem_after_done),
                '--recovery-suffix', 'r09',
            ])
            self.assertEqual(code, 0, done_rec)
            self.assertEqual(done_rec['data']['status'], 'wave_already_verified')
            self.assertEqual(done_rec['data']['resolved_by_command_id'], f"{w2['command_id']}.r01")
            self.assertFalse(rem_after_done.exists())

        # Audit closes w02 via continuation and emits Wave 3!
        emit_w3 = self.io_dir / 'emit_w3.json'
        code, audit_w2_closed = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--unit-snapshots', str(snaps_after_w2),
            '--emit-next-wave', str(emit_w3),
        ])
        self.assertEqual(code, 0, audit_w2_closed)
        ad2 = audit_w2_closed['data']
        self.assertEqual(ad2['completed_waves'], 2)
        self.assertEqual(ad2['completed_items'], 10)
        self.assertFalse(ad2['recovery_required'])
        self.assertEqual(ad2['next_wave']['command_id'], w3['command_id'])
        self.assertTrue(ad2['wave_reports'][1]['completed_via_continuation'])
        self.assertEqual(len(ad2['wave_reports'][1]['continuation_chain']), 2)
        self.assertEqual(ad2['continuation_phases'][f"{w2['command_id']}.r01"], 'readback_verified')

        # Wave 3 (Unit A, 2 items): normal completion
        unit_rows[uk_a], unit_caps[uk_a] = self._simulate_wave(manifest, w3, unit_rows[uk_a], model='MA', widget='WA')

        # Wave 4 (Unit B, 5 items): chained 3-hop interruption: w04 (2/5) -> w04.r01 (1/3) -> w04.r02 (2/2)
        unit_rows[uk_b], unit_caps[uk_b] = self._simulate_wave(
            manifest, w4, unit_rows[uk_b], model='MB', widget='WB', settle_count=2, parent_phase='batch_progress'
        )
        snaps_w4_p1 = self._write_unit_snapshots('snaps_w4_p1.json', unit_caps[uk_a], unit_caps[uk_b])
        code, rec_w4_1 = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w4['command_id'],
            '--unit-snapshots', str(snaps_w4_p1),
            '--emit-remaining', str(self.io_dir / 'rem_w4_r01.json'),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec_w4_1)

        # w04.r01 settles 1 of 3 items then stops
        unit_rows[uk_b], unit_caps[uk_b] = self._simulate_continuation(
            manifest, w4, f"{w4['command_id']}.r01", 2, unit_rows[uk_b],
            model='MB', widget='WB', settle_count=1, parent_phase='batch_progress',
        )
        snaps_w4_p2 = self._write_unit_snapshots('snaps_w4_p2.json', unit_caps[uk_a], unit_caps[uk_b])

        # Reusing r01 suffix for chained recovery is blocked
        code, reuse_blk = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', f"{w4['command_id']}.r01",
            '--unit-snapshots', str(snaps_w4_p2),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 2)
        self.assertEqual(reuse_blk['error']['code'], 'COMMAND_ALREADY_EXISTS')

        # Chained recovery with fresh suffix r02 exports exact 2 remaining items
        rem_w4_r02 = self.io_dir / 'rem_w4_r02.json'
        code, rec_w4_2 = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', f"{w4['command_id']}.r01",
            '--unit-snapshots', str(snaps_w4_p2),
            '--emit-remaining', str(rem_w4_r02),
            '--recovery-suffix', 'r02',
        ])
        self.assertEqual(code, 0, rec_w4_2)
        self.assertEqual(rec_w4_2['data']['continuation_command_id'], f"{w4['command_id']}.r02")
        self.assertEqual(rec_w4_2['data']['parent_command_id'], f"{w4['command_id']}.r01")
        self.assertEqual(rec_w4_2['data']['settled_count'], 3)
        self.assertEqual(rec_w4_2['data']['remaining_count'], 2)
        self.assertEqual(
            [e['item_label'] for e in json.loads(rem_w4_r02.read_text(encoding='utf-8'))],
            [it['item_label'] for it in w4['items'][3:]],
        )

        # Complete w04.r02
        unit_rows[uk_b], unit_caps[uk_b] = self._simulate_continuation(
            manifest, w4, f"{w4['command_id']}.r02", 3, unit_rows[uk_b], model='MB', widget='WB'
        )

        # Wave 5 (Unit B, 5 items): 0-settled interruption (first child no_dispatch_verified) -> w05.r01 completes all 5
        unit_rows[uk_b], unit_caps[uk_b] = self._simulate_wave(
            manifest, w5, unit_rows[uk_b], model='MB', widget='WB',
            settle_count=0, parent_phase='batch_progress', active_child_phase='no_dispatch_verified',
        )
        snaps_w5_zero = self._write_unit_snapshots('snaps_w5_zero.json', unit_caps[uk_a], unit_caps[uk_b])
        code, rec_w5 = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w5['command_id'],
            '--unit-snapshots', str(snaps_w5_zero),
            '--emit-remaining', str(self.io_dir / 'rem_w5_r01.json'),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec_w5)
        self.assertEqual(rec_w5['data']['settled_count'], 0)
        self.assertEqual(rec_w5['data']['remaining_count'], 5)
        unit_rows[uk_b], unit_caps[uk_b] = self._simulate_continuation(
            manifest, w5, f"{w5['command_id']}.r01", 0, unit_rows[uk_b], model='MB', widget='WB'
        )

        # Wave 6 (Unit B, 2 items): normal completion
        unit_rows[uk_b], unit_caps[uk_b] = self._simulate_wave(manifest, w6, unit_rows[uk_b], model='MB', widget='WB')

        # Final audit on read-only (0o444) SQLite DB proves 100% completion and zero ledger writes
        snaps_final = self._write_unit_snapshots('snaps_closure_final.json', unit_caps[uk_a], unit_caps[uk_b])
        db_file = next(self.state.glob('*.sqlite*'))
        before_sha = hashlib.sha256(db_file.read_bytes()).hexdigest()
        os.chmod(db_file, 0o444)
        try:
            code, final_resp = _run_cli([
                'section-wave-audit',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--unit-snapshots', str(snaps_final),
            ])
            self.assertEqual(code, 0, final_resp)
            fd = final_resp['data']
            self.assertTrue(fd['campaign_complete'])
            self.assertFalse(fd['recovery_required'])
            self.assertEqual(fd['completed_waves'], 6)
            self.assertEqual(fd['completed_items'], 24)
            self.assertEqual(fd['remaining_items'], 0)
            self.assertIsNone(fd['next_wave'])
            self.assertEqual(fd['business_dispatches'], 0)
            self.assertEqual(fd['save_dispatches'], 0)
            self.assertEqual(len(fd['wave_reports'][3]['continuation_chain']), 3)
            self.assertEqual(
                set(fd['continuation_phases']),
                {f"{w2['command_id']}.r01", f"{w4['command_id']}.r01", f"{w4['command_id']}.r02", f"{w5['command_id']}.r01"},
            )
            after_sha = hashlib.sha256(db_file.read_bytes()).hexdigest()
            self.assertEqual(before_sha, after_sha)
        finally:
            os.chmod(db_file, 0o644)

    def test_continuation_case_a_sync_and_case_b_armed_unknown_never_replayed(self):
        items_path = self._write_json('items_cont_ab.json', self.items_24[:10])
        snaps_path = self._write_json('snap_cont_ab_0.json', self.cap_a0)
        manifest_path = self.io_dir / 'camp_cont_ab.json'

        code, plan_resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-cont-ab',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--snapshot', str(snaps_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 0, plan_resp)
        manifest = plan_resp['data']['manifest']
        w1 = manifest['waves'][0]

        # w1 settles 2/5 -> issue w1.r01
        rows_2, cap_2 = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA', settle_count=2, parent_phase='batch_progress'
        )
        snap_2_path = self._write_json('snap_cont_ab_2.json', cap_2)
        code, rec1 = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--snapshot', str(snap_2_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec1)
        cont_cmd = f"{w1['command_id']}.r01"

        # Case B inside continuation: w1.r01 settles 1/3, 2nd child (w1.r01.i02) stuck in armed_unknown
        rows_3, cap_3 = self._simulate_continuation(
            manifest, w1, cont_cmd, 2, rows_2,
            model='MA', widget='WA', settle_count=1, parent_phase='batch_progress', active_child_phase='armed_unknown',
        )
        snap_3_path = self._write_json('snap_cont_ab_3.json', cap_3)

        # Audit diagnoses reconcile_active_child (NOT foreign command!)
        code, diag_b = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_3_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--diagnose-recovery',
        ])
        self.assertEqual(code, 0, diag_b)
        self.assertEqual(diag_b['data']['armed_unknown_commands'], [f'{cont_cmd}.i02'])
        self.assertEqual(diag_b['data']['recovery_actions'][0]['action'], 'reconcile_active_child')
        self.assertEqual(diag_b['data']['recovery_actions'][0]['target_command_id'], cont_cmd)

        # Recover refuses to skip or export r02 and directs command-reconcile
        code, rec_b = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', cont_cmd,
            '--snapshot', str(snap_3_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--recovery-suffix', 'r02',
        ])
        self.assertEqual(code, 0, rec_b)
        self.assertEqual(rec_b['data']['status'], 'child_reconcile_required')
        self.assertEqual(rec_b['data']['active_command_id'], f'{cont_cmd}.i02')
        self.assertEqual(rec_b['data']['next_command'], 'command-reconcile')
        self.assertEqual(
            rec_b['data']['expected_note'],
            quota_trace_note(f'{cont_cmd}.i02', w1['items'][3]['item_label']),
        )

        # Reset continuation to simulate Case A: all 3 children verified, continuation parent lagging
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute("DELETE FROM actions WHERE job_id LIKE ?", (f'job-{cont_cmd}%',))
                store.db.execute("DELETE FROM jobs WHERE job_key LIKE ?", (f'{cont_cmd}%',))
                store.db.execute("DELETE FROM native_cli_commands WHERE command_id LIKE ?", (f'{cont_cmd}%',))

        rows_5, cap_5 = self._simulate_continuation(
            manifest, w1, cont_cmd, 2, rows_2,
            model='MA', widget='WA', settle_count=3, parent_phase='batch_progress',
        )
        snap_5_path = self._write_json('snap_cont_ab_5.json', cap_5)

        code, rec_a = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', cont_cmd,
        ])
        self.assertEqual(code, 0, rec_a)
        self.assertEqual(rec_a['data']['status'], 'wave_parent_synced')
        self.assertEqual(rec_a['data']['synced_command_id'], cont_cmd)
        self.assertEqual(rec_a['data']['parent_phase'], 'readback_verified')
        self.assertEqual(rec_a['data']['wave_verified_count'], 5)
        self.assertEqual(rec_a['data']['wave_total_items'], 5)

        # Audit now sees wave 1 complete and advances to wave 2
        code, audit_ok = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_5_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
        ])
        self.assertEqual(code, 0, audit_ok)
        self.assertEqual(audit_ok['data']['completed_waves'], 1)
        self.assertEqual(audit_ok['data']['completed_items'], 5)
        self.assertEqual(audit_ok['data']['next_wave']['command_id'], manifest['waves'][1]['command_id'])

    def test_continuation_security_guards_split_brain_tamper_drift_and_identity(self):
        items_path = self._write_json('items_sec.json', self.items_24[:10])
        snaps_path = self._write_json('snap_sec_0.json', self.cap_a0)
        manifest_path = self.io_dir / 'camp_sec.json'

        code, plan_resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-cont-sec',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--snapshot', str(snaps_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 0, plan_resp)
        manifest = plan_resp['data']['manifest']
        w1 = manifest['waves'][0]

        rows_2, cap_2 = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA', settle_count=2, parent_phase='batch_progress'
        )
        snap_2_path = self._write_json('snap_sec_2.json', cap_2)
        code, rec = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--snapshot', str(snap_2_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec)
        cont_cmd = f"{w1['command_id']}.r01"

        # 1. Split-brain guard: if original parent's next child is armed after continuation issued -> DUPLICATE_EXECUTION_DETECTED
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                    (w1['child_ids'][2], self.project_id, digest(w1['items'][2]), 'armed_unknown', '{}', 1),
                )
        code, sb = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_2_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--diagnose-recovery',
        ])
        self.assertEqual(code, 2, sb)
        self.assertEqual(sb['error']['code'], 'DUPLICATE_EXECUTION_DETECTED')

        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute('DELETE FROM native_cli_commands WHERE command_id=?', (w1['child_ids'][2],))

        # 2. Tampered continuation items_digest in SQLite -> WAVE_CONTINUATION_MISMATCH
        with closing(Ledger(self.state)) as store:
            orig_digest = store.db.execute(
                f'SELECT items_digest FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?', (cont_cmd,)
            ).fetchone()['items_digest']
            with store._transaction():
                store.db.execute(
                    f'UPDATE {CONTINUATION_TABLE} SET items_digest=? WHERE continuation_command_id=?',
                    ('f' * 64, cont_cmd),
                )
        code, tam = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_2_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
        ])
        self.assertEqual(code, 2, tam)
        self.assertEqual(tam['error']['code'], 'WAVE_CONTINUATION_MISMATCH')
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f'UPDATE {CONTINUATION_TABLE} SET items_digest=? WHERE continuation_command_id=?',
                    (orig_digest, cont_cmd),
                )

        # 3. Continuation executed from drifted baseline budget -> WAVE_CONTINUATION_MISMATCH
        _, cap_drift = self._simulate_continuation(
            manifest, w1, cont_cmd, 2, rows_2,
            model='MA', widget='WA', corrupt_baseline_rows=self.rows_a,
        )
        snap_drift_path = self._write_json('snap_sec_drift.json', cap_drift)
        code, dr = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_drift_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
        ])
        self.assertEqual(code, 2, dr)
        self.assertEqual(dr['error']['code'], 'WAVE_CONTINUATION_MISMATCH')

        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute("DELETE FROM actions WHERE job_id LIKE ?", (f'job-{cont_cmd}%',))
                store.db.execute("DELETE FROM jobs WHERE job_key LIKE ?", (f'{cont_cmd}%',))
                store.db.execute("DELETE FROM native_cli_commands WHERE command_id LIKE ?", (f'{cont_cmd}%',))

        # 4. Continuation executed with tampered item quantity -> ITEM_IDENTITY_MISMATCH
        _, cap_bad_qty = self._simulate_continuation(
            manifest, w1, cont_cmd, 2, rows_2,
            model='MA', widget='WA', corrupt_item_quantity=True,
        )
        snap_bad_qty = self._write_json('snap_sec_bad_qty.json', cap_bad_qty)
        code, bq = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_bad_qty),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
        ])
        self.assertEqual(code, 2, bq)
        self.assertEqual(bq['error']['code'], 'ITEM_IDENTITY_MISMATCH')

    def test_continuation_collision_out_of_order_and_foreign_project_guards(self):
        items_path = self._write_json('items_guard2.json', self.items_24[:10])
        snaps_path = self._write_json('snap_guard2_0.json', self.cap_a0)
        manifest_path = self.io_dir / 'camp_guard2.json'

        code, plan_resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-guard2',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--snapshot', str(snaps_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 0, plan_resp)
        manifest = plan_resp['data']['manifest']
        w1, w2 = manifest['waves']

        # Partial w1 -> issue continuation w1.r01
        rows_2, cap_2 = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA', settle_count=2, parent_phase='batch_progress'
        )
        snap_2_path = self._write_json('snap_guard2_2.json', cap_2)
        code, rec = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--snapshot', str(snap_2_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec)
        cont_cmd = f"{w1['command_id']}.r01"

        # (a) Planning a new campaign whose wave_cmd collides with a reserved continuation ID is rejected
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f'''INSERT INTO {CONTINUATION_TABLE}(
                        continuation_command_id, project_id, campaign_id, campaign_sha256,
                        wave_command_id, parent_command_id, recovery_suffix,
                        settled_offset, remaining_count, expected_budget_sha256,
                        items_digest, emitted_path, created_ms
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        'camp-collide.w01', self.project_id, 'other-camp', '0' * 64,
                        'other-camp.w01', 'other-camp.w01', 'r01',
                        1, 2, '0' * 64, '0' * 64, None, 1,
                    ),
                )
        code, col_resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-collide',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--snapshot', str(snaps_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
        ])
        self.assertEqual(code, 2, col_resp)
        self.assertEqual(col_resp['error']['code'], 'COMMAND_ALREADY_EXISTS')
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f"DELETE FROM {CONTINUATION_TABLE} WHERE continuation_command_id='camp-collide.w01'"
                )

        # (b) Out-of-order continuation on wave 2 while wave 1 is incomplete -> WAVE_OUT_OF_ORDER
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f'''INSERT INTO {CONTINUATION_TABLE}(
                        continuation_command_id, project_id, campaign_id, campaign_sha256,
                        wave_command_id, parent_command_id, recovery_suffix,
                        settled_offset, remaining_count, expected_budget_sha256,
                        items_digest, emitted_path, created_ms
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        f"{w2['command_id']}.r01", self.project_id, manifest['campaign_id'],
                        manifest['campaign_sha256'], w2['command_id'], w2['command_id'], 'r01',
                        1, 4, '0' * 64, '0' * 64, None, 2,
                    ),
                )
        code, ooo = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_2_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
        ])
        self.assertEqual(code, 2, ooo)
        self.assertEqual(ooo['error']['code'], 'WAVE_OUT_OF_ORDER')
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f"DELETE FROM {CONTINUATION_TABLE} WHERE continuation_command_id=?",
                    (f"{w2['command_id']}.r01",),
                )

        # (c) Foreign project_id on continuation row -> FOREIGN_PROJECT
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f"UPDATE {CONTINUATION_TABLE} SET project_id='foreign-proj' WHERE continuation_command_id=?",
                    (cont_cmd,),
                )
        code, fp = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_2_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
        ])
        self.assertEqual(code, 2, fp)
        self.assertEqual(fp['error']['code'], 'FOREIGN_PROJECT')
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute(
                    f"UPDATE {CONTINUATION_TABLE} SET project_id=? WHERE continuation_command_id=?",
                    (self.project_id, cont_cmd),
                )

        # (d) Wrong child evidence kind inside continuation -> EVIDENCE_KIND_MISMATCH
        _, cap_done = self._simulate_continuation(
            manifest, w1, cont_cmd, 2, rows_2, model='MA', widget='WA'
        )
        snap_done_path = self._write_json('snap_guard2_done.json', cap_done)
        with closing(Ledger(self.state)) as store:
            row = store.db.execute(
                'SELECT result FROM native_cli_commands WHERE command_id=?', (cont_cmd,)
            ).fetchone()
            res_obj = json.loads(row['result'])
            first_step = res_obj['verified'][0]
            child_cmd = first_step['command_id']
            orig_ev = store.read_evidence(first_step['evidence_id'], self.project_id)
            bad_ev_id = store.put_evidence(
                self.project_id,
                manifest['session']['session_id'],
                'unexpected_foreign_evidence',
                orig_ev['data'],
            )
            res_obj['verified'][0]['evidence_id'] = bad_ev_id
            if len(res_obj['verified']) == 1:
                res_obj['evidence_id'] = bad_ev_id
            child_row = store.db.execute(
                'SELECT result FROM native_cli_commands WHERE command_id=?', (child_cmd,)
            ).fetchone()
            child_res = json.loads(child_row['result'])
            child_res['evidence_id'] = bad_ev_id
            with store._transaction():
                store.db.execute(
                    'UPDATE native_cli_commands SET result=? WHERE command_id=?',
                    (json.dumps(res_obj, ensure_ascii=False), cont_cmd),
                )
                store.db.execute(
                    'UPDATE native_cli_commands SET result=? WHERE command_id=?',
                    (json.dumps(child_res, ensure_ascii=False), child_cmd),
                )
        code, ev_err = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_done_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
        ])
        self.assertEqual(code, 2, ev_err)
        self.assertEqual(ev_err['error']['code'], 'INSERT_AUDIT_MISMATCH')
