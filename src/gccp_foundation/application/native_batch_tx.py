"""Small unified batch transaction primitives: strict grid decimal parsing,
same-phase optimistic CAS updates, and terminal-state reentry identity guards.
"""
from decimal import Decimal, InvalidOperation
import json
import re

from .native_cli import Rejected
from gccp_foundation.storage.ledger import encoded


_PLAIN_DECIMAL_RE = re.compile(r'^-?[0-9]+(?:\.[0-9]+)?$')
_GROUPED_DECIMAL_RE = re.compile(r'^-?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?$')


def parse_grid_decimal(value):
    """Parse a finite Decimal from plain or strictly grouped thousands strings.

    Accepts:
      - int (excluding bool) or finite Decimal
      - plain decimal strings like '1234', '-0.50', '1000000.25'
      - strictly grouped thousands strings like '1,234', '12,345.67', '-1,000,000'
    Rejects malformed comma groupings ('1,2,3', '1,23', ',100', '100,', '1,,000'),
    surrounding whitespace, booleans, and non-finite values with InvalidOperation.
    """
    if isinstance(value, bool) or value is None:
        raise InvalidOperation('Boolean or None is not a valid decimal')
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise InvalidOperation('Non-finite Decimal')
        return value
    if isinstance(value, int):
        return Decimal(value)
    if not isinstance(value, str):
        raise InvalidOperation('Expected decimal string')
    if _PLAIN_DECIMAL_RE.fullmatch(value):
        parsed = Decimal(value)
    elif _GROUPED_DECIMAL_RE.fullmatch(value):
        parsed = Decimal(value.replace(',', ''))
    else:
        raise InvalidOperation(f'Invalid decimal format: {value!r}')
    if not parsed.is_finite():
        raise InvalidOperation('Non-finite Decimal')
    return parsed


def cas_update_command(
    store,
    command_id,
    *,
    expected_phase,
    new_phase,
    new_result,
    expected_result=None,
    request_digest=None,
    project_id=None,
    error_code='COMMAND_CHANGED',
    message='Command state changed concurrently',
):
    """Atomically update a native_cli_commands row using optimistic CAS.

    When expected_result is provided (raw JSON text from the pre-read SQLite row),
    this guards against same-phase concurrent mutations (e.g. two writers both
    seeing phase='batch_progress' or phase='armed_unknown').
    """
    clauses = ['command_id=?', 'phase=?']
    params = [new_phase, encoded(new_result), command_id, expected_phase]
    if project_id is not None:
        clauses.append('project_id=?')
        params.append(project_id)
    if request_digest is not None:
        clauses.append('request_digest=?')
        params.append(request_digest)
    if expected_result is not None:
        clauses.append('result=?')
        params.append(expected_result)
    sql = f"UPDATE native_cli_commands SET phase=?,result=? WHERE {' AND '.join(clauses)}"

    def _run():
        changed = store.db.execute(sql, params)
        if changed.rowcount != 1:
            raise Rejected(error_code, message)

    if store.db.in_transaction:
        _run()
    else:
        with store._transaction():
            _run()


def verify_terminal_reentry(
    store,
    record,
    *,
    allowed_statuses,
    allowed_kinds=None,
    allowed_preflight_kinds=None,
    error_code='COMMAND_CHANGED',
    message='Terminal command does not belong to this recovery workflow',
    require_evidence=True,
):
    """Validate command family, project binding, and evidence integrity before
    returning an idempotent terminal receipt.
    """
    if not record or record['phase'] not in ('readback_verified', 'no_dispatch_verified') or not record['result']:
        raise Rejected(error_code, message)
    try:
        result = json.loads(record['result'])
    except ValueError as exc:
        raise Rejected(error_code, message) from exc
    if not isinstance(result, dict):
        raise Rejected(error_code, message)
    if result.get('command_id') not in (None, record['command_id']):
        raise Rejected(error_code, message)
    if result.get('status') not in allowed_statuses:
        raise Rejected(error_code, message)
    if allowed_kinds is not None and result.get('kind') not in allowed_kinds:
        raise Rejected(error_code, message)
    project_id = record['project_id']
    if not store.db.execute('SELECT 1 FROM projects WHERE project_id=?', (project_id,)).fetchone():
        raise Rejected(error_code, 'Project binding for terminal receipt is missing')
    if require_evidence:
        evidence_id = result.get('evidence_id')
        if not evidence_id:
            raise Rejected(error_code, 'Terminal receipt lacks verified evidence')
        try:
            store.read_evidence(evidence_id, project_id)
        except Exception as exc:
            raise Rejected(error_code, 'Terminal receipt evidence could not be verified for this project') from exc
        if allowed_preflight_kinds is not None and result.get('preflight_evidence_id'):
            try:
                pre = store.read_evidence(result['preflight_evidence_id'], project_id)
            except Exception as exc:
                raise Rejected(error_code, 'Terminal receipt preflight evidence could not be verified') from exc
            if pre.get('kind') not in allowed_preflight_kinds:
                raise Rejected(error_code, message)
    return {
        **result,
        'idempotent_reentry': True,
        'receipt_only': True,
        'new_business_dispatches': 0,
    }
