"""Dispatch the normal Save action once and verify the open project and disk."""
from contextlib import closing
import json
from pathlib import Path
import re
import time
import uuid

from .native_build import TEMPLATES, compile_bridge, profile_path, BUDGET_PROFILE
from .native_cli import Rejected, digest, encoded, initialize_commands, save_timeout_seconds
from .native_delete import load_bridge, save_result
from .native_runtime import render_transport
from .native_worker_support import (
    Ledger, RuntimeProfile, SessionManager, WindowsDesktop, execution_lock, file_sha256,
    project_window_prefix, table, wait_for_saved_workcopy,
)
from .ports import SessionContext
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


def checked_snapshot(capture, ctx, *, preflight=False):
    if (capture.get('status') != 'observed' or capture.get('pid') != ctx.pid
            or capture.get('created_filetime') != ctx.created_filetime
            or capture.get('business_dispatches') != 0 or capture.get('callback_on_app_thread') is not True
            or capture.get('active_menu_actions') or not capture.get('tables')
            or (preflight and (capture.get('enabled_save_action_count') != 1
                               or capture.get('save_action_name') != 'ToolbarSave'))):
        raise Rejected('SAVE_CAPTURE_INVALID', 'Expected a verified project capture and unique Save action')


def save_project(state, runtime_root, project_id, command_id, timeout, *, check_only=False, price_summary=False,
                 after_batch=None, after_section=None):
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', command_id):
        raise Rejected('IDENTIFIER_INVALID', 'Provide a bounded command ID')
    timeout = save_timeout_seconds(timeout)
    if after_batch is not None and (price_summary or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,92}', after_batch)):
        raise Rejected('SAVE_BATCH_INVALID', 'Provide one verified budget batch id')
    binding = dict(after_batch=after_batch) if after_batch else {}
    if after_section is not None:
        if price_summary or after_batch is not None or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,92}', after_section):
            raise Rejected('SAVE_SECTION_INVALID', 'Require one completed insertion batch and the same budget')
        binding = dict(after_section=after_section)
    signature = digest(dict(operation='project-save', project_id=project_id, command_id=command_id,
                            **binding, **({'price_summary': True} if price_summary else {})))
    if price_summary:
        from .native_price import indexed_summary

    def snapshot(capture):
        return indexed_summary(capture) if price_summary else table(capture, '工程量表达式')['rows']

    count_key = 'summary_rows' if price_summary else 'budget_rows'
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        project = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if project is None:
            raise Rejected('PROJECT_NOT_BOUND', 'Bind the current project first')
        with execution_lock(state, project['file_id']):
            prior = store.db.execute('SELECT * FROM native_cli_commands WHERE command_id=?', (command_id,)).fetchone()
            if prior:
                if prior['request_digest'] == signature and prior['phase'] == 'readback_verified':
                    return {**json.loads(prior['result']), 'receipt_only': True, 'new_save_dispatches': 0}
                raise Rejected('COMMAND_ALREADY_RECORDED', 'Inspect the original Save receipt before continuing')
            ctx = SessionContext(**json.loads(project['metadata'])['session'])
            is_budget = ctx.profile_id == BUDGET_PROFILE
            if is_budget and (price_summary or after_batch is not None or after_section is not None):
                raise Rejected('BUDGET_SAVE_SCOPE','GBQ7 does not support price-summary or batch-based saving')
            profile = profile_path(ctx.profile_id,allow_budget=True) if is_budget else profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
            meta = manager.validate_session(ctx)
            if (meta.get('dirty') or store.load_pending(project_id) or NativeSaveAttempts(store).active(project_id)
                    or store.db.execute("SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'",
                                        (project_id,)).fetchone()):
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'Resolve the pending operation before Save')
            path = Path(meta['workcopy_path'])
            directory = Path(runtime_root).resolve() / 'project-save' / uuid.uuid4().hex
            source = render_transport(TEMPLATES, directory, command_id, meta['session'], profile,
                                      project_window_prefix(path))
            source['operations.h'] = (TEMPLATES / 'project_save.h.in').read_text(encoding='utf-8')
            directory.mkdir(parents=True)
            for filename, content in source.items():
                (directory / filename).write_text(content, encoding='utf-8', newline='\n')
            compile_bridge(directory)
            bridge = load_bridge(directory)
            before = bridge.call('save.check', timeout=25)
            checked_snapshot(before, ctx, preflight=True)
            rows = snapshot(before)
            if after_batch:
                from .native_quantity_batch import audit_quantity_batch
                audit = audit_quantity_batch(state, project_id, after_batch, dict(status='ok', data=before))
                if (audit.get('status') != 'quantity_evidence_verified' or not audit.get('projection_sha256')
                        or file_sha256(path) != audit['disk_sha256']):
                    raise Rejected('SAVE_BATCH_CHANGED', 'Require the projected batch, original disk and verified budget')
                manager.inspect_saved_open_identity(ctx, audit['disk_sha256'])
            if after_section:
                from .native_section_run import check_section_save
                audit = check_section_save(store, manager, ctx, before, after_section)
            if is_budget:
                from .native_bootstrap import verify_budget_stage
                verify_budget_stage(meta,ctx,runtime_root,before,saving=True)
            if check_only:
                return dict(status='checked', save_dispatches=0, **binding, **{count_key: len(rows)})
            manager.validate_session(ctx)
            original_hash = file_sha256(path)
            if (after_batch or after_section) and original_hash != audit['disk_sha256']:
                raise Rejected('SAVE_BATCH_CHANGED', 'Disk changed after batch verification')
            intent = 'intent.' + uuid.uuid4().hex
            proof = store.put_evidence(project_id, ctx.session_id, 'native_project_save_preflight',
                dict(capture=before, sha256=original_hash, intent_id=intent, **binding))
            result = dict(command_id=command_id, status='armed_unknown', runtime=str(directory),
                          preflight_evidence_id=proof, **binding)
            with store._transaction():
                store.db.execute('INSERT INTO native_cli_commands VALUES(?,?,?,?,?,?)',
                                 (command_id, project_id, signature, 'armed_unknown',
                                  encoded(result), int(time.time()*1000)))
            try:
                dispatch = bridge.call('save', intent, timeout=30)
                if dispatch.get('business_dispatches') != 1:
                    raise ValueError('Save dispatch acknowledgement missing')
                result.update(save_dispatches=1, ipc_records=bridge.records)
                save_result(store, result)
                waiting = time.perf_counter()
                saved_hash = wait_for_saved_workcopy(path, original_hash, timeout=timeout, early_detection=True)
                result['disk_wait_ms'] = round((time.perf_counter()-waiting)*1000)
                if is_budget:
                    from .native_readonly import document_format
                    document_format(path)
                after = bridge.call('inspect', timeout=30)
                checked_snapshot(after, ctx)
                if snapshot(after) != rows or file_sha256(path) != saved_hash:
                    raise ValueError('The saved file or open budget changed during verification')
                manager.reconcile_open_native_save(ctx, saved_hash)
                kind = 'native_price_readback' if price_summary else 'native_project_save_readback'
                evidence = store.put_evidence(project_id, ctx.session_id, kind,
                    dict(capture=after, dispatch=dispatch, sha256=saved_hash, preflight_evidence_id=proof))
                status = 'native_price_save_verified' if price_summary else 'native_project_save_verified'
                result.update(status=status, path=str(path), sha256=saved_hash,
                              evidence_id=evidence, ipc_records=bridge.records, **{count_key: len(rows)})
                save_result(store, result, 'readback_verified')
                return result
            except (ValueError, OSError, RuntimeError) as exc:
                result.update(error=str(exc), ipc_records=bridge.records)
                save_result(store, result)
                raise Rejected('NEEDS_RECONCILIATION', 'Inspect the original Save without redispatching') from exc
