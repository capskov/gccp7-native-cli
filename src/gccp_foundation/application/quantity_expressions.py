"""Review bounded arithmetic as data. Never evaluate code or infer measurement units."""
import ast
from decimal import Decimal
from fractions import Fraction
import re

from .native_cli import Rejected
from .native_runtime import normalize_quantity


def review_expression(expression, reviewed_result, *, variables=None):
    grammar = r'[0-9A-Z.+*/() -]+' if variables else r'[0-9.+*/() -]+'
    result = normalize_quantity(reviewed_result)
    if (not isinstance(expression, str) or expression != expression.strip()
            or not 1 <= len(expression) <= 160 or not re.fullmatch(grammar, expression)):
        raise Rejected('QUANTITY_EXPRESSION_INVALID', 'Use bounded ASCII numbers, + - * / and parentheses only')
    try:
        tree = ast.parse(expression, mode='eval')
    except (SyntaxError, ValueError) as exc:
        raise Rejected('QUANTITY_EXPRESSION_INVALID', 'Invalid arithmetic expression') from exc
    if len(list(ast.walk(tree))) > 80:
        raise Rejected('QUANTITY_EXPRESSION_INVALID', 'Expression is too complex')

    def visit(node, depth=0):
        if depth > 16:
            raise ValueError('Expression nesting limit')
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            text = ast.get_source_segment(expression, node)
            if not text or len(text) > 16 or not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', text):
                raise ValueError('Plain decimal constants required')
            value = Fraction(Decimal(text))
        elif isinstance(node, ast.Name) and variables and node.id in variables:
            value = Fraction(Decimal(normalize_quantity(variables[node.id])))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = visit(node.operand, depth + 1)
            if isinstance(node.op, ast.USub):
                value = -value
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            left, right = visit(node.left, depth + 1), visit(node.right, depth + 1)
            if isinstance(node.op, ast.Add): value = left + right
            elif isinstance(node.op, ast.Sub): value = left - right
            elif isinstance(node.op, ast.Mult): value = left * right
            else: value = left / right
        else:
            raise ValueError('Only four arithmetic operators are allowed')
        if abs(value) > 10**12 or max(value.numerator.bit_length(), value.denominator.bit_length()) > 1024:
            raise ValueError('Arithmetic intermediate limit')
        return value

    try:
        value = visit(tree.body)
    except (ArithmeticError, ValueError, TypeError) as exc:
        raise Rejected('QUANTITY_EXPRESSION_INVALID', str(exc)) from exc
    if value != Fraction(Decimal(result)):
        raise Rejected('QUANTITY_EXPRESSION_RESULT_MISMATCH', 'Expression must equal the independently reviewed natural quantity')
    return dict(expression=expression, evaluated_quantity=result, grammar='variables-v1' if variables else 'arithmetic-v1')
