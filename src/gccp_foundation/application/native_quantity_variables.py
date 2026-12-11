"""Read variables exposed by the selected GCCP7 quantity detail view."""
from decimal import Decimal, ROUND_HALF_UP
import re

from .native_cli import Rejected
from .native_readonly import BUDGET_HEADERS, read_open, verify_selected_unit
from .native_runtime import displayed_quantity, normalize_quantity
from .quantity_expressions import review_expression


VARIABLE_HEADERS = ('变量名', '变量说明', '单位', '计算公式', '变量值')


def unique_table(capture, headers):
    matches = [table for table in capture['tables'] if set(headers) <= set(table['headers'])]
    if len(matches) != 1 or not matches[0].get('complete'):
        raise Rejected('QUANTITY_VARIABLE_VIEW_UNVERIFIED',
                       'Select the unit budget quota and open 工程量明细; a unique complete table is required')
    table = matches[0]
    if any(table['headers'].count(header) != 1 for header in headers):
        raise Rejected('QUANTITY_VARIABLE_VIEW_UNVERIFIED', 'A required column is ambiguous')
    return table


def read_quantity_variables(workcopy, expected_sha256, runtime_root, unit_path, *,
                            row_path=None, expression=None, reviewed_result=None,
                            require_new_name=None, new_value=None, reference_name=None):
    if workcopy.suffix.lower() != '.gpb7' or not 2 <= len(unit_path) <= 12:
        raise Rejected('QUANTITY_VARIABLE_SCOPE_INVALID', 'Provide a GPB7 and every level of the unit path')
    if len({arg is None for arg in (row_path, expression, reviewed_result)}) != 1:
        raise Rejected('QUANTITY_VARIABLE_REVIEW_INVALID',
                       'Provide --row-path, --expression and --reviewed-result together')
    if (require_new_name is None) != (new_value is None):
        raise Rejected('QUANTITY_VARIABLE_PLAN_INVALID', 'Provide --require-new-name and --new-value together')
    for name in (require_new_name, reference_name):
        if name is not None and not re.fullmatch(r'[A-Z]{1,24}', name):
            raise Rejected('QUANTITY_VARIABLE_NAME_UNVERIFIED', 'Use 1 to 24 uppercase ASCII letters')
    if new_value is not None and not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,4})?', new_value):
        raise Rejected('QUANTITY_VARIABLE_PLAN_INVALID', 'Provide a positive plain-decimal factor')
    value_requested = normalize_quantity(new_value) if new_value is not None else None
    observed = read_open(workcopy, expected_sha256, runtime_root)
    capture = observed['capture']
    verify_selected_unit(capture, unit_path)
    budget = unique_table(capture, BUDGET_HEADERS)
    variable_table = unique_table(capture, VARIABLE_HEADERS)
    columns = [variable_table['headers'].index(label) for label in VARIABLE_HEADERS]
    variables = []
    for row in variable_table['rows']:
        name, description, unit, formula, value = (row['values'][col] for col in columns)
        if name:
            variables.append(dict(name=name, description=description, unit=unit, formula=formula, value=value))
    result = dict(document=observed['document'], sha256=observed['sha256'], unit_path=unit_path,
                  variables=variables, business_dispatches=0)
    if 'timing_ms' in observed:
        result['timing_ms'] = observed['timing_ms']
    if reference_name is not None:
        result['reference_candidates'] = reference_candidates(budget, reference_name)
    if require_new_name is not None:
        if any(item['name'].strip().casefold() == require_new_name.casefold() for item in variables):
            raise Rejected('QUANTITY_VARIABLE_ALREADY_EXISTS', 'Existing variable would be overwritten; use another name')
        if reference_candidates(budget, require_new_name):
            raise Rejected('QUANTITY_VARIABLE_NAME_ALREADY_REFERENCED',
                           'A live budget expression already references this name; use another name')
        result['new_variable_preflight'] = dict(name=require_new_name, formula=value_requested,
                                                unit='', compatible_scope=unit_path,
                                                write_permitted=False)
    if row_path is not None:
        result['readback'] = verify_formula(budget, variables, row_path, expression, reviewed_result)
    return result


def reference_candidates(budget, name):
    # Conservative: include occurrences in unsupported formulas rather than
    # claim that changing a variable could not affect an existing budget row.
    token = re.compile(r'(?<![A-Za-z0-9_])' + re.escape(name) + r'(?![A-Za-z0-9_])', re.IGNORECASE)
    found = []
    for source in budget['rows']:
        row = dict(zip(budget['headers'], source['values'], strict=True))
        if row['类别'] in ('定', '换', '补') and token.search(row['工程量表达式']):
            found.append(dict(row_path=source['row_path_session_only'], code=row['编码'],
                              name=row['名称'], unit=row['单位'], expression=row['工程量表达式'],
                              displayed_quantity=row['工程量']))
    return found


def verify_formula(budget, variables, row_path, expression, reviewed_result):
    rows = [row for row in budget['rows'] if row['row_path_session_only'] == row_path]
    if len(rows) != 1:
        raise Rejected('QUANTITY_VARIABLE_TARGET_MISMATCH', 'Use the current session path of one quota')
    row = dict(zip(budget['headers'], rows[0]['values']))
    if row['类别'] not in ('定', '换', '补') or row['工程量表达式'] != expression:
        raise Rejected('QUANTITY_VARIABLE_TARGET_MISMATCH', 'Quota kind or exact stored expression differs')
    values = literal_variables(expression, variables)
    review = review_expression(expression, reviewed_result, variables=values)
    natural = review['evaluated_quantity']
    unit = row['单位']
    if unit == '100m2':
        # The variable workflow was observed rounding 122.136 m² to 1.2214 in this unit.
        expected = (Decimal(natural) / 100).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)
    else:
        expected = Decimal(displayed_quantity(unit, natural))
    displayed = row['工程量']
    if (not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', displayed)
            or expected <= 0 or Decimal(displayed) != expected):
        raise Rejected('QUANTITY_VARIABLE_READBACK_MISMATCH', 'Live quantity differs from the reviewed scaled result')
    return dict(row_path=row_path, code=row['编码'], name=row['名称'], unit=unit,
                expression=expression, natural_quantity=natural, displayed_quantity=displayed,
                variable_values=values)



def literal_variables(expression, variables):
    names = set(re.findall(r'[A-Z]+', expression))
    if not names:
        raise Rejected('QUANTITY_VARIABLE_REVIEW_INVALID', 'An uppercase variable reference is required')
    values = {}
    for name in names:
        matches = [variable for variable in variables if variable['name'].upper() == name]
        if (len(matches) != 1 or matches[0]['name'] != name or matches[0]['unit']
                or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', matches[0]['formula'])
                or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', matches[0]['value'])
                or Decimal(matches[0]['formula']) != Decimal(matches[0]['value'])):
            raise Rejected('QUANTITY_VARIABLE_VALUE_UNVERIFIED',
                           f'{name} must resolve uniquely to a unitless literal with matching formula and value')
        values[name] = matches[0]['value']
    return values
