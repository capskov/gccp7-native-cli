"""One CLI process, one verified document, no listener or write commands."""
import json
import re
import subprocess
import time

from gccp_foundation.domain.json_values import loads
from .native_bootstrap import budget_rows_sha256
from .native_cli import Rejected
from .native_readonly import read_open, validate_unit_paths, BUDGET_HEADERS
from .native_worker_support import table


def request_line(raw, seen):
    if len(raw) > 16384 or len(seen) >= 96:
        raise Rejected('READ_SESSION_LIMIT', 'Maximum 96 requests, 16384 bytes per line')
    try:
        req = loads(raw.decode('utf-8-sig'))
    except (ValueError, RecursionError) as exc:
        raise Rejected('READ_SESSION_INVALID', 'Expected one strict UTF-8 JSON object') from exc
    if (not isinstance(req, dict) or not all(isinstance(req.get(k), str) for k in ('id', 'op'))
            or not re.fullmatch(r'[a-zA-Z0-9_.-]{1,64}', req['id']) or req['id'] in seen):
        raise Rejected('READ_SESSION_INVALID', 'Every request requires a unique short id and an operation')
    op = req['op']
    fields = set(req) - {'id', 'op'}
    if op == 'unit-budget' and fields == {'unit_path'}:
        validate_unit_paths([req['unit_path']])
    elif op == 'estimate' and fields in (set(), {'base'}):
        if fields and not isinstance(req['base'],str):
            raise Rejected('READ_SESSION_BASE', 'Use a retained estimate id')
    elif op == 'query' and fields - {'unit_path'} in ({'base', 'path'}, {'base', 'code'}):
        if 'unit_path' in fields:
            validate_unit_paths([req['unit_path']])
            if not isinstance(req['base'],str):
                raise Rejected('READ_SESSION_BASE', 'Use a retained estimate id')
        value = req.get('path', req.get('code'))
        if (not isinstance(value, str) or not value.strip() or len(value) > 160
                or ('path' in req and not re.fullmatch(r'(?:/[0-9]+){1,21}', value))):
            raise Rejected('READ_SESSION_INVALID', 'Expected exact code or path')
    elif not ((op == 'inspect' and not fields) or (op == 'changes' and fields == {'base'})):
        raise Rejected('READ_SESSION_INVALID', 'Only inspect, unit-budget, estimate, query and changes are supported')
    seen.add(req['id'])
    return req


def budget(capture):
    model = table(capture, '工程量表达式')
    headers = model['headers']
    paths = set()
    if (not BUDGET_HEADERS <= set(headers) or headers.count('编码') != 1
            or not model.get('model_id_session_only') or not model.get('widget_id_session_only')):
        raise Rejected('READ_SESSION_SCHEMA', 'Expected a unique identified budget')
    for row in model['rows']:
        path = row['row_path_session_only']
        if (not re.fullmatch(r'(?:/[0-9]+){1,21}', path) or path in paths
                or row['depth'] != path.count('/') - 1 or len(row['values']) != len(headers)):
            raise Rejected('READ_SESSION_SCHEMA', 'Invalid or duplicate budget row')
        paths.add(path)
    return model


def query(model, req):
    code = model['headers'].index('编码')
    if 'path' in req:
        path = req['path']
        selected = [r for r in model['rows'] if r['row_path_session_only'] == path
                    or r['row_path_session_only'].startswith(path + '/')]
    else:
        selected = [r for r in model['rows'] if r['values'][code] == req['code']]
    return dict(headers=model['headers'], rows=selected, matches=len(selected))


def selected_paths(capture):
    trees = capture['navigation_inventory']['trees']
    paths = sorted(row['path'] for tree in trees for row in tree['rows'] if row['current'])
    if not paths or not all(t['complete'] for t in trees):
        raise Rejected('READ_SESSION_VIEW', 'Need a complete selected project tree')
    return paths


def changes(previous, current):
    old, new = budget(previous), budget(current)
    if (selected_paths(previous) != selected_paths(current)
            or any(old[k] != new[k] for k in ('headers', 'model_id_session_only', 'widget_id_session_only'))
            or [r['row_path_session_only'] for r in old['rows']] != [r['row_path_session_only'] for r in new['rows']]):
        raise Rejected('READ_SESSION_VIEW', 'Unit, view or structure changed. Start from a fresh inspection')
    cells = []
    for a, b in zip(old['rows'], new['rows'], strict=True):
        for i, (x, y) in enumerate(zip(a['values'], b['values'], strict=True)):
            if x != y:
                cells.append(dict(path=a['row_path_session_only'], column=i, header=old['headers'][i], old=x, new=y))
    return dict(before_sha256=budget_rows_sha256(previous), budget_sha256=budget_rows_sha256(current),
                cells=cells, changed_cells=len(cells))


def run_session(workcopy, expected, runtime_root, source, output):
    seen = set()
    started = time.monotonic()
    active = None

    def emit(status, data, error=None):
        frame = dict(schema='gccp.read-session.v1', id=active, status=status, data=data, error=error)
        print(json.dumps(frame, ensure_ascii=False, separators=(',', ':')), file=output, flush=True)

    def serve(verify, observe, records, identity, estimate=None):
        nonlocal active
        last_id = last = None
        reviews = {}
        pinned = None
        while True:
            active = None
            raw = source.readline(16385)
            if not raw:
                return 0
            if time.monotonic() - started > 600:
                raise Rejected('READ_SESSION_EXPIRED', 'Start another read session after ten minutes')
            req = request_line(raw, seen)
            active, op = req['id'], req['op']
            first, begin = len(records), time.perf_counter_ns()
            unit_query = op == 'query' and 'unit_path' in req
            if op in ('query', 'changes') and not unit_query and (last is None or req['base'] != last_id):
                raise Rejected('READ_SESSION_BASE', 'Reference the latest live response id in this session')
            if unit_query:
                prior = reviews.get(req['base'])
                units = [u for u in prior['observations'] if u['path']==req['unit_path']] if prior else []
                if len(units)!=1:
                    raise Rejected('READ_SESSION_BASE','Require an exact unit in a retained estimate')
                frame = units[0]['budget']
                data = query(budget(frame),req)
                data.update(source='snapshot',base=req['base'],unit_path=req['unit_path'],
                            budget_sha256=budget_rows_sha256(frame))
            elif op == 'estimate':
                if 'base' in req and req['base'] not in reviews:
                    raise Rejected('READ_SESSION_BASE','Use the first or most recent estimate id')
                if first + 11 > 48:
                    raise Rejected('READ_SESSION_LIMIT','Insufficient calls for a complete estimate')
                verify()
                data = estimate(reviews.get(req.get('base')))
                data.update(source='live',base=req.get('base'))
                # A restored budget can have new Qt controls. Invalidate the
                # single-view reference even if all displayed values agree.
                last_id = last = None
                pinned = pinned or active
                reviews[active] = data
                reviews = {key:reviews[key] for key in (pinned,active)}
                data.update(retained_estimates=list(reviews))
            elif op == 'query':
                data = query(budget(last), req)
                data.update(source='snapshot', base=last_id, budget_sha256=budget_rows_sha256(last))
            else:
                if first + (4 if op == 'unit-budget' else 1) > 48:
                    raise Rejected('READ_SESSION_LIMIT', 'Insufficient calls remaining on this observer')
                verify()
                result = observe(req.get('unit_path'))
                capture = result['capture']
                if capture.get('status') != 'observed' or capture.get('active_menu_actions'):
                    raise Rejected('READ_SESSION_VIEW', 'Require an observed view without an active menu')
                if op == 'changes':
                    data = changes(last, capture)
                    data.update(base=last_id)
                else:
                    data = result
                last_id, last = active, capture
                data.update(source='live')
            elapsed = time.perf_counter_ns()-begin
            data.update(identity=identity, op=op, business_dispatches=0, ipc_records=records[first:],
                        calls_remaining=48-len(records), elapsed_ms=round(elapsed/1_000_000),
                        elapsed_us=round(elapsed/1_000))
            emit('ok', data)

    try:
        return read_open(workcopy, expected, runtime_root, session=serve)
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        code = getattr(exc, 'code', None) or getattr(getattr(exc, 'detail', None), 'code', 'READ_SESSION_FAILED')
        emit('blocked', None, dict(code=code, message=str(exc), retry_allowed=False))
        return 2
