"""Read exact candidate identities through the normal GCCP query action."""
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import time
import uuid

from .native_build import TEMPLATES, compile_bridge, profile_path
from .native_cli import Rejected, initialize_commands
from .native_delete import load_bridge
from .native_runtime import _replace, render_transport
from .native_worker_support import Ledger, RuntimeProfile, SessionManager, WindowsDesktop, execution_lock, project_window_prefix, table
from .ports import SessionContext
from gccp_foundation.storage.native_save_attempts import NativeSaveAttempts


def render_lookup(directory, command, ctx, profile, title, code, *, codes=None):
    files = render_transport(TEMPLATES, directory, command, ctx, profile, title)
    files['bridge.cpp'] = _replace(files['bridge.cpp'], 'req["operation"].toString()=="inspect"',
                                  'QStringList{"inspect","probe"}.contains(req["operation"].toString())')
    source = (TEMPLATES/'lookup.h.in').read_text(encoding='utf-8')
    files['operations.h'] = source.replace('__LOOKUP_CODE__', json.dumps(code, ensure_ascii=False))
    if codes:
        payload = json.dumps(codes, ensure_ascii=False).encode('utf-8').hex()
        files['operations.h'] = (
            '#define GCCP_LOOKUP_BATCH\nstatic QJsonArray reviewedCodes(){return '
            f'QJsonDocument::fromJson(QByteArray::fromHex("{payload}")).array();}}\n'
            + files['operations.h'])
    return files


def lookup_vendor(state, runtime_root, project_id, vendor):
    try:
        return lookup(state, runtime_root, project_id, vendor['code'])
    except Rejected as exc:
        if exc.code != 'CANDIDATE_NOT_OBSERVED':
            raise
    return lookup(state, runtime_root, project_id, vendor['code'], search=vendor['name'])


def wait_for_query(bridge, predicate, code, message, *, attempts=12):
    for _ in range(attempts):
        capture = bridge.call('probe', timeout=15)
        if predicate(capture):
            return capture
        time.sleep(.4)
    raise Rejected(code, message)


def frame_candidates(frame, term, ctx):
    if (frame.get('pid') != ctx.pid or frame.get('created_filetime') != ctx.created_filetime
            or frame.get('callback_on_app_thread') is not True or frame.get('status') != 'observed'
            or frame.get('business_dispatches') != 0 or frame.get('query_windows') != 1
            or frame.get('query_search_ready') is not True or frame.get('query_close_ready') is not True
            or frame.get('query_text') != term or frame.get('active_menu_actions')):
        raise Rejected('QUOTA_QUERY_CONTEXT_CHANGED', 'The active search editor, library or session changed')
    models = [t for t in frame['tables'] if t['headers'] == ['编码','名称','单位','单价','专业']]
    if len(models) > 1:
        raise Rejected('QUOTA_QUERY_NOT_UNIQUE', 'Multiple candidate tables')
    if not models or not models[0]['complete']:
        return []
    rows = models[0]['rows']
    if any(len(row['values']) != 5 for row in rows):
        raise Rejected('CANDIDATE_TABLE_INVALID', 'Incomplete candidate row')
    return [dict(code=c, name=n, unit=u, specialty=s) for c,n,u,_,s in (r['values'] for r in rows)]


def covers_index(candidates, expected):
    return all(sorted([c['name'], c['specialty']] for c in candidates if c['code'] == code) == identities
               for code, identities in expected.items())


def verified_match(vendor, data, ctx):
    from .vendor_catalog import match_live_entry
    terms = [term for term, group in data['groups'].items() if vendor['code'] in group]
    if len(terms) != 1 or not vendor['code'].startswith(terms[0]):
        raise Rejected('CANDIDATE_EVIDENCE_MISMATCH', 'Require one matching search group')
    term = terms[0]
    frame = data['frames'][term]
    candidates = frame_candidates(frame, term, ctx)
    if not covers_index(candidates, data['groups'][term]):
        raise Rejected('CANDIDATE_EVIDENCE_MISMATCH', 'Candidate coverage changed')
    return match_live_entry(vendor, dict(library=frame['candidate_library'], candidates=candidates))


def query_batch(bridge, groups, ctx, *, allow_partial=False):
    """One window, one search per group. Poll reads only, reserving space to close."""
    frames = {}
    opened = False
    bridge.call('open', timeout=30)
    try:
        wait_for_query(bridge, lambda s: s['query_windows'] == 1 and s['query_search_ready'] and s['query_close_ready'],
                       'QUOTA_QUERY_NOT_READY', 'The verified query controls did not become ready')
        opened = True
        for term, expected in groups.items():
            if len(bridge.records) >= 43:
                if allow_partial:
                    break
                raise Rejected('QUERY_READ_LIMIT', 'Too few requests left to verify another code')
            receipt = bridge.call('search', expected_target=dict(code=term), timeout=30)
            if receipt.get('query_text') != term or receipt.get('business_dispatches') != 0:
                raise Rejected('QUOTA_QUERY_CONTEXT_CHANGED', 'Search editor did not accept the exact code')
            # The edit control updates before GCCP's asynchronous query model.
            time.sleep(.4)
            stable=None
            for _ in range(8):
                if len(bridge.records) >= 45:
                    break
                frame = bridge.call('inspect', timeout=15)
                candidates=frame_candidates(frame,term,ctx)
                key=(frame.get('candidate_library'),candidates)
                if covers_index(candidates,expected):
                    if key==stable:
                        frames[term]=frame
                        break
                    stable=key
                else:
                    stable=None
                time.sleep(.15)
            if term not in frames and not allow_partial:
                raise Rejected('CANDIDATE_NOT_OBSERVED', f'No complete index match for {list(expected)}')
    finally:
        # A pending request must never be overwritten by a cleanup request.
        # The bridge also verifies the original window and unique close action.
        if opened:
            bridge.call('close', timeout=30)
            after = wait_for_query(bridge, lambda s: s['query_windows'] == 0,
                                   'QUOTA_QUERY_CLOSE_NOT_VERIFIED', 'The query window did not close',
                                   attempts=min(12, max(1, 48-len(bridge.records))))
        elif len(bridge.records) < 47:
            current = bridge.call('probe', timeout=15)
            if current.get('query_close_ready'):
                bridge.call('close', timeout=30)
                wait_for_query(bridge, lambda s: s['query_windows'] == 0,
                               'QUOTA_QUERY_CLOSE_NOT_VERIFIED', 'The query window did not close',
                               attempts=min(12, max(1, 48-len(bridge.records))))
    return frames, after


def query_single(bridge, term, code, ctx):
    """Use the same bounded query panel and require two consecutive complete candidate results."""
    stable=None
    opened=False
    bridge.call('open',timeout=30)
    try:
        wait_for_query(bridge,lambda s: s['query_windows']==1 and s['query_search_ready'] and s['query_close_ready'],
                       'QUOTA_QUERY_NOT_READY','The verified query controls did not become ready')
        opened=True
        receipt=bridge.call('search',expected_target=dict(code=term),timeout=30)
        if receipt.get('query_text')!=term or receipt.get('business_dispatches')!=0:
            raise Rejected('QUOTA_QUERY_CONTEXT_CHANGED','Exact query term was not accepted')
        for _ in range(12):
            frame=bridge.call('inspect',timeout=15)
            candidates=frame_candidates(frame,term,ctx)
            matches=[candidate for candidate in candidates if candidate['code']==code]
            key=(frame.get('candidate_library'),candidates)
            if matches and key==stable:
                library=frame['candidate_library']
                break
            stable=key if matches else None
            time.sleep(.4)
        else:
            raise Rejected('CANDIDATE_NOT_OBSERVED','No stable exact candidate result')
    finally:
        if opened:
            bridge.call('close',timeout=30)
            after=wait_for_query(bridge,lambda s:s['query_windows']==0,
                                 'QUOTA_QUERY_CLOSE_NOT_VERIFIED','The query window did not close',
                                 attempts=min(12, max(1, 48-len(bridge.records))))
        elif len(bridge.records) < 47:
            current = bridge.call('probe', timeout=15)
            if current.get('query_close_ready'):
                bridge.call('close', timeout=30)
                wait_for_query(bridge, lambda s: s['query_windows'] == 0,
                               'QUOTA_QUERY_CLOSE_NOT_VERIFIED', 'The query window did not close',
                               attempts=min(12, max(1, 48-len(bridge.records))))
    return matches,library,after


def evidence_candidate(store, project_id, evidence_id, vendor):
    """Recover the catalog unit only. This evidence never replaces the worker's live selection."""
    row = store.db.execute('SELECT metadata FROM projects WHERE project_id=?', (project_id,)).fetchone()
    if not row:
        raise Rejected('PROJECT_NOT_BOUND', 'Bind the current project first')
    ctx = SessionContext(**json.loads(row['metadata'])['session'])
    artifact = store.read_evidence(evidence_id, project_id)
    data = artifact['data']
    if (artifact['kind'] != 'quota_candidate_batch' or artifact['session_id'] != ctx.session_id
            or data['session'] != asdict(ctx) or data['vendors'].count(vendor) != 1):
        raise Rejected('CANDIDATE_EVIDENCE_MISMATCH', 'Require this vendor entry, index and current session')
    return verified_match(vendor, data, ctx)['unit'], data['runtime']


def budget_matches(budget, matches):
    """Locate existing variants for review. A budget row cannot identify a trade."""
    from .native_quantity_plan import section_path
    from .native_runtime import quota_name_and_scope
    from .native_worker_support import rows
    data = rows(budget)
    existing = {}
    materials = {}
    for path, row in data.items():
        if row['values'][1] == '主':
            materials.setdefault(path.rsplit('/',1)[0], []).append(row['values'])
    for path, row in data.items():
        v = row['values']
        if v[1] not in ('定','换','借'):
            continue
        name, _ = quota_name_and_scope(v[2], v[12])
        key = v[0], name, v[3]
        existing.setdefault(key, []).append(dict(
            path=path, section=section_path(data, path), kind=v[1], name=v[2],
            expression=v[4], quantity=v[6], total=v[8], note=v[12],
            materials=materials.get(path, [])))
    return [existing.get((m['code'],m['name'],m['unit']), []) for m in matches]


def lookup(state, runtime_root, project_id, code, *, search=None, query_action=None, vendor_ids=None, allow_partial=False):
    codes = None
    if allow_partial and vendor_ids is None:
        raise Rejected('VENDOR_LIST_INVALID', 'Partial lookup requires a vendor ID batch')
    if vendor_ids is not None:
        from .vendor_catalog import candidate_groups
        vendors, groups = candidate_groups(vendor_ids)
        codes = list(groups)
        if code or search or query_action:
            raise Rejected('VENDOR_LIST_INVALID', 'Choose one lookup mode')
    if not query_action and any(not c or len(c) > 80 or c != c.strip() or any(ord(x) < 32 for x in c)
                                for c in codes or [code]):
        raise Rejected('INVALID_QUOTA_CODE', 'Provide one exact quota code')
    with closing(Ledger(state)) as store:
        initialize_commands(store)
        row = store.db.execute('SELECT * FROM projects WHERE project_id=?', (project_id,)).fetchone()
        if row is None:
            raise Rejected('PROJECT_NOT_BOUND', 'Bind the open project first')
        with execution_lock(store.root, row['file_id']):
            meta = json.loads(row['metadata'])
            if (not meta.get('session') or meta.get('dirty') or store.load_pending(project_id)
                    or NativeSaveAttempts(store).active(project_id)
                    or (not query_action and store.db.execute(
                        "SELECT 1 FROM native_cli_commands WHERE project_id=? AND phase='armed_unknown'", (project_id,)).fetchone())):
                raise Rejected('PROJECT_NEEDS_RECONCILIATION', 'A clean current project is required for candidate lookup')
            ctx = SessionContext(**meta['session'])
            profile = profile_path(ctx.profile_id)
            manager = SessionManager(store, WindowsDesktop(), RuntimeProfile.load(profile))
            manager.validate_session(ctx)
            command = 'lookup-' + uuid.uuid4().hex
            directory = Path(runtime_root).resolve()/'lookups'/command
            directory.mkdir(parents=True, exist_ok=False)
            for name, content in render_lookup(directory, command, asdict(ctx), profile,
                                               project_window_prefix(meta['workcopy_path']), search or code or '',
                                               codes=codes or ([search or code] if not query_action else None)).items():
                (directory/name).write_text(content, encoding='utf-8', newline=chr(10))
            compile_bridge(directory)
            bridge = load_bridge(directory)
            before = bridge.call('probe', timeout=15)
            if query_action == 'status':
                return {key: before[key] for key in ('query_windows', 'query_frames', 'query_close_ready',
                                                     'query_search_ready', 'query_controls', 'business_dispatches')}
            if query_action == 'close':
                if before['query_windows'] == 0:
                    return dict(status='native_quota_query_already_closed', business_dispatches=0)
                if before['query_windows'] != 1 or not before['query_close_ready']:
                    raise Rejected('QUOTA_QUERY_NOT_UNIQUE', 'Cannot identify one query window and its close control')
                original = table(before, '工程量表达式')
                bridge.call('close', timeout=30)
                after = wait_for_query(bridge, lambda s: s['query_windows'] == 0,
                                       'QUOTA_QUERY_CLOSE_NOT_VERIFIED', 'The query window did not close')
                if original['rows'] != table(after, '工程量表达式')['rows']:
                    raise Rejected('QUOTA_QUERY_CLOSE_NOT_VERIFIED', 'The budget differs from the pre-close snapshot')
                return dict(status='native_quota_query_closed_verified', business_dispatches=0)
            if before['query_windows']:
                raise Rejected('QUOTA_QUERY_ALREADY_OPEN', 'Use quota-candidates --close-query to clear the existing query window')
            if codes:
                original = table(before, '工程量表达式')
                frames, after = query_batch(bridge, groups, ctx, allow_partial=allow_partial)
                manager.validate_session(ctx)
                final = table(after, '工程量表达式')
                if any(original[k] != final[k] for k in ('headers','rows','model_id_session_only','widget_id_session_only')):
                    raise Rejected('QUOTA_QUERY_BUDGET_CHANGED', 'Budget changed during lookup')
                # Keep proven groups even if a different query group was incomplete.
                # Evidence contains ONLY verified groups and their matching vendors.
                covered = {code for term, group in groups.items() if term in frames for code in group}
                verified_vendors = [v for v in vendors if v['code'] in covered]
                deferred_vendors = [v for v in vendors if v['code'] not in covered]
                result = dict(runtime=str(directory), session=asdict(ctx), vendors=verified_vendors,
                              frames=frames, groups={term: group for term, group in groups.items() if term in frames},
                              before=before, after=after, ipc_records=bridge.records)
                matches = [verified_match(v, result, ctx) for v in verified_vendors]
                existing = budget_matches(final, matches)
                evidence = store.put_evidence(project_id, ctx.session_id, 'quota_candidate_batch', result) if verified_vendors else None
                response = dict(project_id=project_id, candidate_evidence=evidence, search_count=len(codes),
                                searches={term: list(group) for term, group in groups.items()},
                                entries=[dict(vendor_entry=v, matched_candidate=m, review_existing_rows=found)
                                         for v,m,found in zip(verified_vendors, matches, existing, strict=True)],
                                runtime=str(directory), ipc_records=bridge.records, budget_unchanged=True,
                                business_dispatches=0, save_dispatches=0, insert_dispatches=0)
                if allow_partial:
                    response.update(all_candidates_verified=not deferred_vendors,
                                    verified_searches=list(frames),
                                    deferred_entries=[dict(vendor_entry=v, reason='complete_index_not_observed',
                                                           next_read='quota-candidates --vendor-id '+str(v['vendor_id']))
                                                      for v in deferred_vendors])
                return response
            original = table(before,'工程量表达式')
            candidates,library,after=query_single(bridge,search or code,code,ctx)
            manager.validate_session(ctx)
            final=table(after,'工程量表达式')
            if any(original[k]!=final[k] for k in ('headers','rows','model_id_session_only','widget_id_session_only')):
                raise Rejected('QUOTA_QUERY_BUDGET_CHANGED','Budget changed during exact candidate lookup')
            return dict(library=library,candidates=candidates,insert_dispatches=0,
                        business_dispatches=0,budget_unchanged=True,runtime=str(directory))
