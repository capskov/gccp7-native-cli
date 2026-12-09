from unittest import TestCase
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.quantity_expressions import review_expression


class QuantityExpressionTests(TestCase):
    def test_source_expression_is_preserved_and_exact(self):
        cases = [('21*(4+2*0.5)', '105'), ('2*21*(4+2*0.5)', '210'),
                 ('4*0.2*50', '40'), ('3/10+7/10', '1'), ('50+50-5', '95')]
        for expression, result in cases:
            with self.subTest(expression=expression):
                self.assertEqual(review_expression(expression, result)['expression'], expression)
                self.assertEqual(review_expression(expression, result)['evaluated_quantity'], result)

    def test_no_code_unbounded_arithmetic_or_unsupported_operators(self):
        for expression in ['__import__("os")', 'x+1', '1/0', '2**3', '10//2', '1e3',
                           '1;2', '[1,2]', '1_000', '2%1', '1\n+2', '1,000', '9'*17]:
            with self.subTest(expression=expression), self.assertRaises(Rejected):
                review_expression(expression, '1')

    def test_reviewed_quantity_prevents_silent_unit_predivision(self):
        with self.assertRaises(Rejected) as error:
            review_expression('105/100', '105')
        self.assertEqual(error.exception.code, 'QUANTITY_EXPRESSION_RESULT_MISMATCH')

    def test_decimal_review_does_not_use_binary_float_rounding(self):
        self.assertEqual(review_expression('0.1+0.2', '0.3')['evaluated_quantity'], '0.3')
        with self.assertRaises(Rejected):
            review_expression('1/3', '0.3333')
