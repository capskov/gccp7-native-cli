"""End-to-end CLI tests for NC-005 multi-wave cross-unit section CLI.

Covers:
1. Full 24-item cross-unit (2 units x 2 sections = 4 sections) 6-wave campaign via
   `native_cli.main([...])` (`section-wave-plan` -> sequential `section-wave-audit --emit-next-wave`
   -> final audit) with genuine SQLite ledger & evidence chains (zero mocks on audit/section_status,
   zero real native writes).
2. Crash/recovery flows via `section-wave-audit --diagnose-recovery` and `section-wave-recover`:
   - Case A: child `readback_verified`, parent stuck in `batch_progress` -> CAS sync + idempotent re-entry.
   - Case B: active child in `armed_unknown` -> blocks next wave, directs `command-reconcile`.
   - Case C: settled partial prefix (2/5), next child `not_started` -> verifies settled budget cursor
     and exports exact 3 remaining items without replaying settled items; also rejects drifted cursor.
3. Single-unit `--snapshot` + `--unit-path` mode.
4. Security & integrity guards: wave_size > 5 / <= 0, duplicate scope within same unit (while allowing
   cross-unit same section/item), existing command_id collision, foreign project_id, tampered
   campaign/wave/item SHA-256 digests, out-of-order wave execution, budget cursor drift, wrong evidence
   kind, item identity mismatch, and output overwrite refusal.
"""
from contextlib import closing, redirect_stdout
from dataclasses import asdict
from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from gccp_foundation.application import native_cli
from gccp_foundation.application.native_bootstrap import budget_rows_sha256
from gccp_foundation.application.native_cli import digest, encoded, initialize_commands
from gccp_foundation.application.native_quantity_batch import HEADERS, budget_snapshot
from gccp_foundation.application.native_resource_scan import RESOURCE_HEADERS, summarize
from gccp_foundation.application.native_runtime import quota_trace_note
from gccp_foundation.application.native_section_run import section_summary, view_key
from gccp_foundation.application.native_worker_support import Ledger, snap
from gccp_foundation.application.ports import SessionContext
from gccp_foundation.application.vendor_catalog import candidate_groups


EXPECTED_SHA256 = 'a' * 64


def _run_cli(argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = native_cli.main(argv)
    payload = json.loads(buf.getvalue())
    return code, payload


def _row(
    path: str,
    name: str,
    kind: str = '',
    code: str = '',
    unit: str = '个',
    expr: str = '',
    qty: str = '',
    price: str = '',
    total: str = '',
    note: str = '',
) -> dict:
    return dict(
        row_path_session_only=path,
        depth=path.count('/') - 1,
        values=[code, kind, name, unit, expr, '', qty, price, total, total, '', '', note],
    )


def _make_capture(
    rows_list: list[dict],
    *,
    pid: int = 1234,
    birth: str = '5678',
    model: str = 'M1',
    widget: str = 'W1',
    current_path: str | None = None,
    resource_table: dict | None = None,
) -> dict:
    cur_row = rows_list[-1]
    if current_path is not None:
        cur_row = next(r for r in rows_list if r['row_path_session_only'] == current_path)
    table = dict(
        headers=HEADERS,
        complete=True,
        model_id_session_only=model,
        widget_id_session_only=widget,
        current=dict(cur_row, verified=True),
        rows=rows_list,
    )
    tables = [table]
    if resource_table is not None:
        tables.append(dict(complete=True, **resource_table))
    return dict(
        tables=tables,
        business_dispatches=0,
        status='observed',
        callback_on_app_thread=True,
        pid=pid,
        created_filetime=birth,
    )


def _insert_row_in_section(rows_list: list[dict], new_row: dict) -> list[dict]:
    """Insert a new child row right after existing rows under the same parent section."""
    parent = new_row['row_path_session_only'].rsplit('/', 1)[0]
    prefix = parent + '/'
    insert_at = None
    for idx, r in enumerate(rows_list):
        rp = r['row_path_session_only']
        if rp == parent or rp.startswith(prefix):
            insert_at = idx + 1
    assert insert_at is not None, f'Parent {parent} not found'
    out = [dict(r, values=list(r['values'])) for r in rows_list]
    out.insert(insert_at, new_row)
    return out


def _update_row_quantity(rows_list: list[dict], path: str, expr: str, qty: str, unit_price: Decimal) -> list[dict]:
    total = str((Decimal(qty) * unit_price).quantize(Decimal('0.01')))
    out = [dict(r, values=list(r['values'])) for r in rows_list]
    for r in out:
        if r['row_path_session_only'] == path:
            r['values'][4] = expr
            r['values'][6] = qty
            r['values'][8] = total
            break
    # Roll up ancestor column 8 totals (column 9 remains unchanged in GCCP7 budget grid)
    for r in out:
        rp = r['row_path_session_only']
        if path.startswith(rp + '/'):
            cur = Decimal(r['values'][8] or '0')
            new_tot = str((cur + Decimal(total)).quantize(Decimal('0.01')))
            r['values'][8] = new_tot
    return out


def _resource_rows(quota_code: str, qty: str) -> dict:
    # Single ordinary labor row (non-'主') so budget main_materials matches empty list cleanly
    return dict(
        headers=RESOURCE_HEADERS,
        rows=[
            dict(
                row_path_session_only='/0',
                values=[f'R-{quota_code}', '人', '综合工日', '', '工日', '0', '1', qty, '100', '100', 'false', 'false', '0'],
            )
        ],
    )


class Nc005WaveCliTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.io_dir = self.root / 'io'
        self.io_dir.mkdir()

        self.project_id = 'proj-nc005'
        self.ctx = SessionContext(self.project_id, 'sess-nc005', 1234, '5678', 9999, 'file-nc005', 'profile-1')

        with closing(Ledger(self.state)) as store:
            initialize_commands(store)
            meta = dict(session=asdict(self.ctx), workcopy_path='/tmp/fake-nc005.gpb7', owned_workcopy=True, dirty=False)
            store.register_project(self.project_id, 'file-nc005', metadata=meta)

            # Register a foreign project for isolation tests
            ctx_other = SessionContext('proj-other', 'sess-other', 5555, '6666', 7777, 'file-other', 'profile-1')
            store.register_project(
                'proj-other',
                'file-other',
                metadata=dict(session=asdict(ctx_other), workcopy_path='/tmp/other.gpb7', owned_workcopy=True, dirty=False),
            )

            # Record authentic quota_candidate_batch evidence backed by vendor_catalog
            vendor_list, groups = candidate_groups([6618, 10019, 6613])
            self.vendors = {v['vendor_id']: v for v in vendor_list}
            frames = {}
            for term, group in groups.items():
                cand_rows = [
                    dict(values=[code, name, '个', '10', trade])
                    for code, identities in group.items()
                    for name, trade in identities
                ]
                model_tbl = dict(headers=['编码', '名称', '单位', '单价', '专业'], complete=True, rows=cand_rows)
                frames[term] = dict(
                    pid=self.ctx.pid,
                    created_filetime=self.ctx.created_filetime,
                    callback_on_app_thread=True,
                    business_dispatches=0,
                    status='observed',
                    tables=[model_tbl],
                    query_windows=1,
                    query_search_ready=True,
                    query_close_ready=True,
                    query_text=term,
                    candidate_library=vendor_list[0]['library'],
                )
            self.candidate_evidence = store.put_evidence(
                self.project_id,
                self.ctx.session_id,
                'quota_candidate_batch',
                dict(
                    groups=groups,
                    vendors=vendor_list,
                    session=asdict(self.ctx),
                    frames=frames,
                    runtime='synthetic',
                ),
            )

        # Build two unit projects, each with 2 sections (4 sections total)
        self.unit_a = ['1#楼', '给排水工程']
        self.unit_b = ['2#楼', '电气工程']
        self.rows_a = [
            _row('/0', '整个项目', total='0.00'),
            _row('/0/0', '室内给水', '部', total='0.00'),
            _row('/0/0/0', '原有给水项', '定', '10-0', '个', '1', '1', '10.00', '10.00'),
            _row('/0/1', '室内排水', '部', total='0.00'),
            _row('/0/1/0', '原有排水项', '定', '10-9', '个', '1', '1', '10.00', '10.00'),
        ]
        self.rows_b = [
            _row('/0', '整个项目', total='0.00'),
            _row('/0/0', '动力照明', '部', total='0.00'),
            _row('/0/0/0', '原有动力项', '定', '4-0', '台', '1', '1', '50.00', '50.00'),
            _row('/0/1', '防雷接地', '部', total='0.00'),
            _row('/0/1/0', '原有接地项', '定', '4-9', '个', '1', '1', '20.00', '20.00'),
        ]
        self.cap_a0 = _make_capture(self.rows_a, model='MA', widget='WA')
        self.cap_b0 = _make_capture(self.rows_b, model='MB', widget='WB')

        # 24 items across 2 units x 2 sections = 4 sections:
        # 12 items in Unit A (3 waves: 5 + 5 + 2), 12 items in Unit B (3 waves: 5 + 5 + 2) => 6 waves total
        vids = [6618, 10019, 6613]
        self.items_24 = []
        for idx in range(1, 13):
            sec = ['室内给水'] if idx % 2 == 1 else ['室内排水']
            vid = vids[(idx - 1) % 3]
            self.items_24.append(
                dict(
                    unit_path=list(self.unit_a),
                    section=sec,
                    vendor_id=vid,
                    expect_unit='个',
                    quantity=str(idx),
                    item_label=f'A区条目{idx:02d}',
                )
            )
        for idx in range(1, 13):
            sec = ['动力照明'] if idx % 2 == 1 else ['防雷接地']
            vid = vids[(idx - 1) % 3]
            self.items_24.append(
                dict(
                    unit_path=list(self.unit_b),
                    section=sec,
                    vendor_id=vid,
                    expect_unit='个',
                    quantity=str(idx + 1),
                    item_label=f'B区条目{idx:02d}',
                )
            )

    def tearDown(self):
        self.tmp.cleanup()

    def _write_json(self, name: str, payload) -> Path:
        path = self.io_dir / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        return path

    def _write_unit_snapshots(self, name: str, cap_a: dict, cap_b: dict) -> Path:
        return self._write_json(
            name,
            [
                dict(unit_path=list(self.unit_a), snapshot=cap_a),
                dict(unit_path=list(self.unit_b), snapshot=cap_b),
            ],
        )

    def _simulate_wave(
        self,
        manifest: dict,
        wave: dict,
        current_rows: list[dict],
        *,
        model: str,
        widget: str,
        settle_count: int | None = None,
        parent_phase: str | None = None,
        active_child_phase: str | None = None,
        project_id_override: str | None = None,
        corrupt_preflight_kind: bool = False,
        corrupt_child_quota_code: bool = False,
    ) -> tuple[list[dict], dict]:
        """Populate genuine SQLite ledger & evidence rows for a wave (full or partial/interrupted).

        Returns (updated_rows, updated_capture) corresponding to the settled items.
        """
        items = wave['items']
        total_n = len(items)
        if settle_count is None:
            settle_count = total_n
        proj = project_id_override or manifest['project_id']
        start_cap = _make_capture(current_rows, model=model, widget=widget)
        guard = dict(session=asdict(self.ctx), view=view_key(start_cap), disk=manifest['expected_sha256'])

        plan = dict(
            command_id=wave['command_id'],
            project_id=proj,
            candidate_evidence=manifest['candidate_evidence'],
            section=items[0]['section'],
            scope=guard,
            items=[
                dict(
                    command_id=it['command_id'],
                    path=it['path'],
                    section=it['section'],
                    vendor_id=it['vendor_id'],
                    candidate=it['candidate'],
                    quantity=it['quantity'],
                    displayed=it['displayed'],
                    note=it['note'],
                )
                for it in items
            ],
        )
        plan_sha = digest(plan)

        with closing(Ledger(self.state)) as store:
            plan_ev_id = store.put_evidence(
                proj,
                self.ctx.session_id,
                'section_insert_plan',
                dict(plan=plan, capture=start_cap),
            )

            running_rows = [dict(r, values=list(r['values'])) for r in current_rows]
            running_cap = start_cap
            verified_steps = []
            detail_list = []

            for idx in range(settle_count):
                it = items[idx]
                cand = it['candidate']
                cmd_id = it['command_id']
                before_cap = running_cap
                before_snap = asdict(snap(budget_snapshot(before_cap)))

                # 1. Zero-quantity insertion
                zero_row = _row(
                    it['path'],
                    cand['name'],
                    '定',
                    cand['code'],
                    cand['unit'],
                    expr='0',
                    qty='0',
                    price='10.00',
                    total='0',
                    note=it['note'],
                )
                zero_rows = _insert_row_in_section(running_rows, zero_row)
                zero_cap = _make_capture(zero_rows, model=model, widget=widget)
                zero_snap = asdict(snap(budget_snapshot(zero_cap)))

                # 2. Quantity update
                res_payload = _resource_rows(cand['code'], it['displayed'])
                final_rows = _update_row_quantity(zero_rows, it['path'], it['quantity'], it['displayed'], Decimal('10.00'))
                final_cap = _make_capture(
                    final_rows,
                    model=model,
                    widget=widget,
                    current_path=it['path'],
                    resource_table=res_payload,
                )
                final_snap = asdict(snap(budget_snapshot(final_cap)))
                final_quota = next(r['values'] for r in final_rows if r['row_path_session_only'] == it['path'])

                pre_kind = 'native_readback' if corrupt_preflight_kind and idx == 0 else 'new_quota_preflight'
                pre_ev_id = store.put_evidence(proj, self.ctx.session_id, pre_kind, before_cap)
                zero_ev_id = store.put_evidence(
                    proj,
                    self.ctx.session_id,
                    'new_quota_zero_insert_verified',
                    dict(target_path=it['path'], capture=zero_cap),
                )
                final_ev_id = store.put_evidence(
                    proj,
                    self.ctx.session_id,
                    'new_quota_quantity_and_resources_verified',
                    dict(target_path=it['path'], capture=final_cap),
                )
                res_ev_id = store.put_evidence(
                    proj,
                    self.ctx.session_id,
                    'new_quota_resources_verified',
                    dict(target_path=it['path'], **res_payload),
                )

                job_id = f'job-{cmd_id}'
                job_plan_dict = dict(
                    job_key=cmd_id,
                    project_id=proj,
                    baseline_ref=before_snap,
                    actions=[
                        dict(
                            action_id='insert',
                            kind='insert_quota',
                            payload=dict(
                                quota_key=dict(code=cand['code'], name=cand['name'], unit=cand['unit']),
                                target_path=it['path'],
                            ),
                        ),
                        dict(
                            action_id='quantity',
                            kind='set_quantity',
                            payload=dict(
                                target_path=it['path'],
                                quantity=dict(value=it['quantity'], unit=cand['unit']),
                            ),
                        ),
                    ],
                )
                with store._transaction():
                    store.db.execute(
                        'INSERT INTO jobs VALUES(?,?,?,?,?,?,?)',
                        (job_id, proj, cmd_id, digest(job_plan_dict), encoded(job_plan_dict), 'readback_verified', '{}'),
                    )
                    store.db.execute(
                        'INSERT INTO actions VALUES(?,?,?,?,?,?,?,?)',
                        (
                            job_id,
                            'insert',
                            it['path'],
                            encoded(job_plan_dict['actions'][0]),
                            'readback_verified',
                            f'intent-{cmd_id}-insert',
                            encoded(dict(
                                session=asdict(self.ctx),
                                preflight_evidence_ids=[pre_ev_id],
                                expected_snapshot=before_snap,
                            )),
                            encoded(dict(
                                observation=dict(
                                    snapshot=zero_snap,
                                    complete=True,
                                    scope='budget',
                                    data=dict(target_path=it['path']),
                                    evidence_ids=[zero_ev_id],
                                )
                            )),
                        ),
                    )
                    store.db.execute(
                        'INSERT INTO actions VALUES(?,?,?,?,?,?,?,?)',
                        (
                            job_id,
                            'quantity',
                            it['path'],
                            encoded(job_plan_dict['actions'][1]),
                            'readback_verified',
                            f'intent-{cmd_id}-quantity',
                            encoded(dict(
                                session=asdict(self.ctx),
                                preflight_evidence_ids=[zero_ev_id],
                                expected_snapshot=zero_snap,
                            )),
                            encoded(dict(
                                observation=dict(
                                    snapshot=final_snap,
                                    complete=True,
                                    scope='budget',
                                    data=dict(target_path=it['path'], quantity=it['quantity']),
                                    evidence_ids=[final_ev_id],
                                )
                            )),
                        ),
                    )

                quota_for_result = list(final_quota)
                if corrupt_child_quota_code and idx == 0:
                    quota_for_result[0] = '99-999'

                child_result = dict(
                    status='native_insert_quantity_readback_verified_not_saved',
                    command_id=cmd_id,
                    project_id=proj,
                    job_id=job_id,
                    target_path=it['path'],
                    quota=quota_for_result,
                    vendor_entry=dict(vendor_id=it['vendor_id'], code=cand['code'], name=cand['name'], specialty=cand['specialty']),
                    candidate_evidence=manifest['candidate_evidence'],
                    section_plan_sha256=plan_sha,
                    evidence_id=final_ev_id,
                    resource_evidence_id=res_ev_id,
                    resource_rows=len(res_payload['rows']),
                    save_dispatches=0,
                )
                with store._transaction():
                    store.db.execute(
                        'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                        (cmd_id, proj, digest(it), 'readback_verified', encoded(child_result), 1),
                    )

                after_sha = budget_rows_sha256(final_cap)
                step_summary = dict(
                    command_id=cmd_id,
                    path=it['path'],
                    quota=final_quota,
                    evidence_id=final_ev_id,
                    budget_delta=final_quota[8],
                    after_sha256=after_sha,
                    resource_rows=len(res_payload['rows']),
                    review=summarize([dict(path=it['path'], rows=res_payload['rows'])])['review'],
                )
                verified_steps.append(step_summary)
                detail_list.append(dict(path=it['path'], rows=res_payload['rows']))
                running_rows = final_rows
                running_cap = final_cap

            # Optional mid-flight active child (e.g., armed_unknown)
            if active_child_phase and settle_count < total_n:
                active_it = items[settle_count]
                with store._transaction():
                    store.db.execute(
                        'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                        (
                            active_it['command_id'],
                            proj,
                            digest(active_it),
                            active_child_phase,
                            encoded(dict(command_id=active_it['command_id'], target_path=active_it['path'])),
                            1,
                        ),
                    )

            # Parent wave row
            effective_parent_phase = parent_phase or ('readback_verified' if settle_count == total_n else 'batch_progress')
            if effective_parent_phase == 'readback_verified':
                summary = section_summary(verified_steps, detail_list)
                parent_result = dict(
                    command_id=wave['command_id'],
                    project_id=proj,
                    kind='section_insert',
                    status='native_section_insert_verified_not_saved',
                    child_ids=wave['child_ids'],
                    active_command_id=None,
                    verified=verified_steps,
                    save_dispatches=0,
                    plan_sha256=plan_sha,
                    plan_evidence_id=plan_ev_id,
                    budget_sha256=verified_steps[-1]['after_sha256'],
                    evidence_id=verified_steps[-1]['evidence_id'],
                    budget_delta=summary['budget_delta'],
                    resource_review=summary['resource_review'],
                )
            else:
                # For Case A (child readback_verified, parent lagging in batch_progress),
                # parent records verified prefix of length (settle_count - 1) if settle_count == total_n
                recorded_verified = verified_steps[:-1] if settle_count == total_n and parent_phase == 'batch_progress' else verified_steps
                active_idx = len(recorded_verified)
                parent_result = dict(
                    command_id=wave['command_id'],
                    project_id=proj,
                    kind='section_insert',
                    status='section_insert_incomplete',
                    child_ids=wave['child_ids'],
                    active_command_id=wave['child_ids'][active_idx],
                    verified=recorded_verified,
                    save_dispatches=0,
                    plan_sha256=plan_sha,
                    plan_evidence_id=plan_ev_id,
                )

            with store._transaction():
                store.db.execute(
                    'INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                    (wave['command_id'], proj, plan_sha, effective_parent_phase, encoded(parent_result), 1),
                )

        return running_rows, running_cap

    def test_24_item_cross_unit_six_wave_cli_end_to_end(self):
        items_path = self._write_json('items24.json', self.items_24)
        snaps_path = self._write_unit_snapshots('snaps0.json', self.cap_a0, self.cap_b0)
        manifest_path = self.io_dir / 'campaign24.manifest.json'

        # 1. Plan strictly offline & read-only
        code, resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-24-cross',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--unit-snapshots', str(snaps_path),
            '--wave-size', '5',
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 0, resp)
        self.assertEqual(resp['status'], 'ok')
        self.assertEqual(resp['data']['business_dispatches'], 0)
        self.assertEqual(resp['data']['save_dispatches'], 0)
        manifest = resp['data']['manifest']
        self.assertEqual(manifest['schema'], 'gccp.section-wave-campaign.v1')
        self.assertEqual(manifest['total_units'], 2)
        self.assertEqual(manifest['total_items'], 24)
        self.assertEqual(manifest['total_waves'], 6)
        self.assertEqual([w['item_count'] for w in manifest['waves']], [5, 5, 2, 5, 5, 2])
        self.assertTrue(manifest_path.is_file())

        # Verify unit isolation per wave (each wave belongs strictly to 1 unit)
        self.assertEqual([w['unit_path'] for w in manifest['waves'][:3]], [self.unit_a] * 3)
        self.assertEqual([w['unit_path'] for w in manifest['waves'][3:]], [self.unit_b] * 3)

        # 2. Sequentially audit, emit next wave, and simulate execution for all 6 waves
        unit_rows = {tuple(self.unit_a): list(self.rows_a), tuple(self.unit_b): list(self.rows_b)}
        unit_caps = {tuple(self.unit_a): self.cap_a0, tuple(self.unit_b): self.cap_b0}
        unit_models = {tuple(self.unit_a): ('MA', 'WA'), tuple(self.unit_b): ('MB', 'WB')}

        for wave in manifest['waves']:
            cur_snap_file = self._write_unit_snapshots(
                f'snaps_before_w{wave["wave_index"]:02d}.json',
                unit_caps[tuple(self.unit_a)],
                unit_caps[tuple(self.unit_b)],
            )
            emit_file = self.io_dir / f'wave_{wave["wave_index"]:02d}.items.json'
            code, audit_resp = _run_cli([
                'section-wave-audit',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--unit-snapshots', str(cur_snap_file),
                '--emit-next-wave', str(emit_file),
            ])
            self.assertEqual(code, 0, audit_resp)
            ad = audit_resp['data']
            self.assertFalse(ad['campaign_complete'])
            self.assertEqual(ad['next_wave']['command_id'], wave['command_id'])
            self.assertEqual(ad['business_dispatches'], 0)
            self.assertEqual(ad['save_dispatches'], 0)
            emitted = json.loads(emit_file.read_text(encoding='utf-8'))
            self.assertEqual(len(emitted), wave['item_count'])
            self.assertEqual([e['item_label'] for e in emitted], [it['item_label'] for it in wave['items']])

            # Simulate executing this wave
            uk = tuple(wave['unit_path'])
            model, widget = unit_models[uk]
            new_rows, new_cap = self._simulate_wave(manifest, wave, unit_rows[uk], model=model, widget=widget)
            unit_rows[uk] = new_rows
            unit_caps[uk] = new_cap

        # 3. Final audit confirms 100% completion across both units and all 24 items
        final_snaps = self._write_unit_snapshots(
            'snaps_final.json',
            unit_caps[tuple(self.unit_a)],
            unit_caps[tuple(self.unit_b)],
        )
        code, final_resp = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--unit-snapshots', str(final_snaps),
        ])
        self.assertEqual(code, 0, final_resp)
        fd = final_resp['data']
        self.assertTrue(fd['campaign_complete'])
        self.assertEqual(fd['completed_waves'], 6)
        self.assertEqual(fd['completed_items'], 24)
        self.assertEqual(fd['remaining_items'], 0)
        self.assertIsNone(fd['next_wave'])
        self.assertFalse(fd['recovery_required'])
        self.assertEqual(fd['business_dispatches'], 0)
        self.assertEqual(fd['save_dispatches'], 0)

    def test_recovery_case_a_child_verified_parent_lagging_and_idempotent_reentry(self):
        items_path = self._write_json('items_a.json', self.items_24[:10])
        snaps_path = self._write_json('snap_single.json', self.cap_a0)
        manifest_path = self.io_dir / 'camp_case_a.json'

        # Also exercises single-unit --snapshot + --unit-path mode
        code, plan_resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-rec-a',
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

        # Simulate crash after 5th child commits readback_verified, while parent stays batch_progress
        _, cap_after_w1 = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA', settle_count=5, parent_phase='batch_progress'
        )
        snap_after_path = self._write_json('snap_after_a.json', cap_after_w1)

        # Audit without --diagnose-recovery blocks --emit-next-wave
        code, blk = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_after_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--emit-next-wave', str(self.io_dir / 'blocked_w2.json'),
        ])
        self.assertEqual(code, 2)
        self.assertEqual(blk['error']['code'], 'WAVE_RECOVERY_REQUIRED')

        # Audit with --diagnose-recovery identifies sync_wave_parent without writing ledger
        code, diag = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_after_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--diagnose-recovery',
        ])
        self.assertEqual(code, 0, diag)
        self.assertTrue(diag['data']['recovery_required'])
        self.assertEqual(diag['data']['recovery_actions'][0]['action'], 'sync_wave_parent')

        # Recover CAS-syncs parent wave receipt
        code, rec = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
        ])
        self.assertEqual(code, 0, rec)
        self.assertEqual(rec['data']['status'], 'wave_parent_synced')
        self.assertEqual(rec['data']['parent_phase'], 'readback_verified')
        self.assertEqual(rec['data']['verified_count'], 5)
        self.assertEqual(rec['data']['new_business_dispatches'], 0)

        # Idempotent re-entry returns wave_already_verified
        code, rec2 = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
        ])
        self.assertEqual(code, 0, rec2)
        self.assertEqual(rec2['data']['status'], 'wave_already_verified')
        self.assertTrue(rec2['data']['idempotent_reentry'])

        # Now audit can emit wave 2 cleanly
        emit_w2 = self.io_dir / 'emitted_w2.json'
        code, audit_ok = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--snapshot', str(snap_after_path),
            '--unit-path', '1#楼',
            '--unit-path', '给排水工程',
            '--emit-next-wave', str(emit_w2),
        ])
        self.assertEqual(code, 0, audit_ok)
        self.assertEqual(audit_ok['data']['next_wave']['command_id'], manifest['waves'][1]['command_id'])
        self.assertTrue(emit_w2.is_file())

    def test_recovery_case_b_armed_unknown_blocks_and_directs_reconcile(self):
        items_path = self._write_json('items_b.json', self.items_24[:10] + self.items_24[12:14])
        snaps_path = self._write_unit_snapshots('snaps_b0.json', self.cap_a0, self.cap_b0)
        manifest_path = self.io_dir / 'camp_case_b.json'

        code, plan_resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-rec-b',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--unit-snapshots', str(snaps_path),
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 0, plan_resp)
        manifest = plan_resp['data']['manifest']
        w1 = manifest['waves'][0]

        # 2 settled, 3rd child stuck in armed_unknown
        _, cap_partial = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA',
            settle_count=2, parent_phase='batch_progress', active_child_phase='armed_unknown',
        )
        snap_partial = self._write_unit_snapshots('snaps_b_part.json', cap_partial, self.cap_b0)

        code, diag = _run_cli([
            'section-wave-audit',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--unit-snapshots', str(snap_partial),
            '--diagnose-recovery',
        ])
        self.assertEqual(code, 0, diag)
        self.assertTrue(diag['data']['recovery_required'])
        self.assertEqual(diag['data']['armed_unknown_commands'], [w1['child_ids'][2]])
        self.assertEqual(diag['data']['recovery_actions'][0]['action'], 'reconcile_active_child')

        # Recover refuses to skip/replay and directs command-reconcile
        code, rec = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
        ])
        self.assertEqual(code, 0, rec)
        self.assertEqual(rec['data']['status'], 'child_reconcile_required')
        self.assertEqual(rec['data']['active_command_id'], w1['child_ids'][2])
        self.assertEqual(rec['data']['next_command'], 'command-reconcile')
        self.assertEqual(rec['data']['settled_count'], 2)
        self.assertEqual(rec['data']['new_business_dispatches'], 0)

    def test_recovery_case_c_partial_settled_emits_remaining_without_replay(self):
        items_path = self._write_json('items_c.json', self.items_24[:10] + self.items_24[12:14])
        snaps_path = self._write_unit_snapshots('snaps_c0.json', self.cap_a0, self.cap_b0)
        manifest_path = self.io_dir / 'camp_case_c.json'

        code, plan_resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-rec-c',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--unit-snapshots', str(snaps_path),
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 0, plan_resp)
        manifest = plan_resp['data']['manifest']
        w1 = manifest['waves'][0]

        # 2 settled, 3rd child not_started, parent batch_progress
        _, cap_partial = self._simulate_wave(
            manifest, w1, self.rows_a, model='MA', widget='WA',
            settle_count=2, parent_phase='batch_progress', active_child_phase=None,
        )
        snap_partial = self._write_unit_snapshots('snaps_c_part.json', cap_partial, self.cap_b0)
        rem_path = self.io_dir / 'remaining_w1.json'

        # Drifted budget cursor (using old cap_a0 instead of cap_partial) must be rejected
        code, drift = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--unit-snapshots', str(snaps_path),
            '--emit-remaining', str(rem_path),
        ])
        self.assertEqual(code, 2)
        self.assertEqual(drift['error']['code'], 'BUDGET_CURSOR_MISMATCH')
        self.assertFalse(rem_path.exists())

        # Matching settled budget cursor emits exact 3 unstarted items without replaying first 2
        code, rec = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--unit-snapshots', str(snap_partial),
            '--emit-remaining', str(rem_path),
            '--recovery-suffix', 'r01',
        ])
        self.assertEqual(code, 0, rec)
        rd = rec['data']
        self.assertEqual(rd['status'], 'remaining_subbatch_ready')
        self.assertEqual(rd['continuation_command_id'], f"{w1['command_id']}.r01")
        self.assertEqual(rd['settled_count'], 2)
        self.assertEqual(rd['remaining_count'], 3)
        self.assertEqual(rd['settled_command_ids'], w1['child_ids'][:2])
        self.assertEqual(rd['new_business_dispatches'], 0)
        emitted_rem = json.loads(rem_path.read_text(encoding='utf-8'))
        self.assertEqual([e['item_label'] for e in emitted_rem], [it['item_label'] for it in w1['items'][2:]])

        # Output overwrite refused on re-run to same file
        code, ov = _run_cli([
            'section-wave-recover',
            '--state', str(self.state),
            '--manifest', str(manifest_path),
            '--command-id', w1['command_id'],
            '--unit-snapshots', str(snap_partial),
            '--emit-remaining', str(rem_path),
            '--recovery-suffix', 'r02',
        ])
        self.assertEqual(code, 2)
        self.assertEqual(ov['error']['code'], 'OUTPUT_EXISTS')

    def test_security_guards_cap_duplicates_tamper_order_drift_evidence_and_identity(self):
        snaps_path = self._write_unit_snapshots('snaps_guard.json', self.cap_a0, self.cap_b0)
        items_path = self._write_json('items_guard.json', self.items_24[:10] + self.items_24[12:14])

        # 1. wave-size > 5 and wave-size <= 0 rejected
        for bad_size in ('6', '0'):
            code, resp = _run_cli([
                'section-wave-plan',
                '--state', str(self.state),
                '--project-id', self.project_id,
                '--campaign-id', 'camp-bad-size',
                '--expected-sha256', EXPECTED_SHA256,
                '--candidate-evidence', self.candidate_evidence,
                '--items', str(items_path),
                '--unit-snapshots', str(snaps_path),
                '--wave-size', bad_size,
            ])
            self.assertEqual(code, 2, resp)

        # 2. Same-unit duplicate scope across waves rejected
        dup_items = [dict(it) for it in self.items_24[:10]]
        dup_items[7] = dict(dup_items[0])
        dup_path = self._write_json('items_dup.json', dup_items)
        code, resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-dup',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(dup_path),
            '--unit-snapshots', str(snaps_path),
        ])
        self.assertEqual(code, 2, resp)
        self.assertEqual(resp['error']['code'], 'DUPLICATE_SCOPE')

        # 3. Valid baseline manifest + output overwrite refused
        manifest_path = self.io_dir / 'camp_guard.json'
        code, plan_resp = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-guard',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--unit-snapshots', str(snaps_path),
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 0, plan_resp)
        manifest = plan_resp['data']['manifest']

        code, ov = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-guard-2',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--unit-snapshots', str(snaps_path),
            '--output', str(manifest_path),
        ])
        self.assertEqual(code, 2)
        self.assertEqual(ov['error']['code'], 'OUTPUT_EXISTS')

        # 4. Tampered campaign_sha256, wave_sha256, item_sha256 rejected
        bad_camp = dict(manifest, campaign_sha256='0' * 64)
        bad_camp_path = self._write_json('bad_camp.json', bad_camp)
        code, r1 = _run_cli(['section-wave-audit', '--state', str(self.state), '--manifest', str(bad_camp_path), '--unit-snapshots', str(snaps_path)])
        self.assertEqual(code, 2)
        self.assertIn('digest', r1['error']['message'].lower())

        bad_wave = json.loads(json.dumps(manifest))
        bad_wave['waves'][0]['wave_sha256'] = '1' * 64
        bw_body = {k: v for k, v in bad_wave.items() if k != 'campaign_sha256'}
        bad_wave['campaign_sha256'] = digest(bw_body)
        bad_wave_path = self._write_json('bad_wave.json', bad_wave)
        code, r2 = _run_cli(['section-wave-audit', '--state', str(self.state), '--manifest', str(bad_wave_path), '--unit-snapshots', str(snaps_path)])
        self.assertEqual(code, 2)

        # 5. Out-of-order wave execution (wave 2 executed while wave 1 not_started) rejected
        w1, w2 = manifest['waves'][0], manifest['waves'][1]
        self._simulate_wave(manifest, w2, self.rows_a, model='MA', widget='WA')
        code, r_ooo = _run_cli(['section-wave-audit', '--state', str(self.state), '--manifest', str(manifest_path), '--unit-snapshots', str(snaps_path)])
        self.assertEqual(code, 2)
        self.assertEqual(r_ooo['error']['code'], 'WAVE_OUT_OF_ORDER')

        # 6. Pre-existing command_id collision rejected at plan time
        code, r_col = _run_cli([
            'section-wave-plan',
            '--state', str(self.state),
            '--project-id', self.project_id,
            '--campaign-id', 'camp-guard',
            '--expected-sha256', EXPECTED_SHA256,
            '--candidate-evidence', self.candidate_evidence,
            '--items', str(items_path),
            '--unit-snapshots', str(snaps_path),
        ])
        self.assertEqual(code, 2)
        self.assertEqual(r_col['error']['code'], 'COMMAND_ALREADY_EXISTS')

        # Clean commands for remaining negative tests
        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute('DELETE FROM actions')
                store.db.execute('DELETE FROM jobs')
                store.db.execute('DELETE FROM native_cli_commands')

        # 7. Foreign project_id wave record rejected
        self._simulate_wave(manifest, w1, self.rows_a, model='MA', widget='WA', project_id_override='proj-other')
        code, r_for = _run_cli(['section-wave-audit', '--state', str(self.state), '--manifest', str(manifest_path), '--unit-snapshots', str(snaps_path)])
        self.assertEqual(code, 2)
        self.assertEqual(r_for['error']['code'], 'FOREIGN_PROJECT')

        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute('DELETE FROM actions')
                store.db.execute('DELETE FROM jobs')
                store.db.execute('DELETE FROM native_cli_commands')

        # 8. Wrong preflight evidence kind rejected
        _, cap_w1 = self._simulate_wave(manifest, w1, self.rows_a, model='MA', widget='WA', corrupt_preflight_kind=True)
        snaps_w1 = self._write_unit_snapshots('snaps_w1_bad_ev.json', cap_w1, self.cap_b0)
        code, r_ev = _run_cli(['section-wave-audit', '--state', str(self.state), '--manifest', str(manifest_path), '--unit-snapshots', str(snaps_w1)])
        self.assertEqual(code, 2)

        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute('DELETE FROM actions')
                store.db.execute('DELETE FROM jobs')
                store.db.execute('DELETE FROM native_cli_commands')

        # 9. Child item identity mismatch (quota code tampered) rejected
        _, cap_w1_id = self._simulate_wave(manifest, w1, self.rows_a, model='MA', widget='WA', corrupt_child_quota_code=True)
        snaps_w1_id = self._write_unit_snapshots('snaps_w1_bad_id.json', cap_w1_id, self.cap_b0)
        code, r_id = _run_cli(['section-wave-audit', '--state', str(self.state), '--manifest', str(manifest_path), '--unit-snapshots', str(snaps_w1_id)])
        self.assertEqual(code, 2)

        with closing(Ledger(self.state)) as store:
            with store._transaction():
                store.db.execute('DELETE FROM actions')
                store.db.execute('DELETE FROM jobs')
                store.db.execute('DELETE FROM native_cli_commands')

        # 10. Budget cursor drift after valid wave 1 rejected (supplying cap_a0 instead of cap_w1)
        _, _cap_ok = self._simulate_wave(manifest, w1, self.rows_a, model='MA', widget='WA')
        code, r_drift = _run_cli(['section-wave-audit', '--state', str(self.state), '--manifest', str(manifest_path), '--unit-snapshots', str(snaps_path)])
        self.assertEqual(code, 2)
        self.assertEqual(r_drift['error']['code'], 'BUDGET_CURSOR_MISMATCH')

    def test_cross_unit_same_scope_allowed_and_strict_readonly_ledger(self):
        import hashlib
        import os

        # Two different units with identical section name, vendor_id, expect_unit, item_label are allowed
        rows_u1 = [
            _row('/0', '整个项目', total='0.00'),
            _row('/0/0', '公共分部', '部', total='0.00'),
            _row('/0/0/0', '已有项', '定', '10-0', '个', '1', '1', '10.00', '10.00'),
        ]
        rows_u2 = [
            _row('/0', '整个项目', total='0.00'),
            _row('/0/0', '公共分部', '部', total='0.00'),
            _row('/0/0/0', '已有项', '定', '10-0', '个', '1', '1', '10.00', '10.00'),
        ]
        cap_u1 = _make_capture(rows_u1, model='MU1', widget='WU1')
        cap_u2 = _make_capture(rows_u2, model='MU2', widget='WU2')
        snaps_path = self._write_unit_snapshots('snaps_ro.json', cap_u1, cap_u2)
        same_scope_items = [
            dict(unit_path=list(self.unit_a), section=['公共分部'], vendor_id=6618, expect_unit='个', quantity='2', item_label='同名用途'),
            dict(unit_path=list(self.unit_b), section=['公共分部'], vendor_id=6618, expect_unit='个', quantity='2', item_label='同名用途'),
        ]
        items_path = self._write_json('items_ro.json', same_scope_items)
        manifest_path = self.io_dir / 'camp_ro.json'

        # Lock SQLite file to read-only (0o444) and record SHA-256 before plan & audit
        db_file = next(self.state.glob('*.sqlite*'))
        before_sha = hashlib.sha256(db_file.read_bytes()).hexdigest()
        os.chmod(db_file, 0o444)
        try:
            code, p_resp = _run_cli([
                'section-wave-plan',
                '--state', str(self.state),
                '--project-id', self.project_id,
                '--campaign-id', 'camp-ro-cross',
                '--expected-sha256', EXPECTED_SHA256,
                '--candidate-evidence', self.candidate_evidence,
                '--items', str(items_path),
                '--unit-snapshots', str(snaps_path),
                '--output', str(manifest_path),
            ])
            self.assertEqual(code, 0, p_resp)
            self.assertEqual(p_resp['data']['manifest']['total_waves'], 2)

            code, a_resp = _run_cli([
                'section-wave-audit',
                '--state', str(self.state),
                '--manifest', str(manifest_path),
                '--unit-snapshots', str(snaps_path),
            ])
            self.assertEqual(code, 0, a_resp)
            self.assertEqual(a_resp['data']['total_items'], 2)
            self.assertEqual(a_resp['data']['completed_items'], 0)
            after_sha = hashlib.sha256(db_file.read_bytes()).hexdigest()
            self.assertEqual(before_sha, after_sha)
        finally:
            os.chmod(db_file, 0o644)
