from unittest import TestCase

from gccp_foundation.application.price_state import PriceStateChanged, missing_market_prices, require_unchanged


def resource(qty, price, lock='false'):
    return ['001', '主', '试验管', 'DN500', 'm', qty, price, '', '', lock, 'true'] + [''] * 7


class PriceStateTests(TestCase):
    def test_default_price_restoration_is_an_explicit_blocker(self):
        with self.assertRaises(PriceStateChanged) as caught:
            require_unchanged(['price', 'amount'], ['0', '0'], ['962.60', '111164.32'])
        self.assertEqual(caught.exception.detail['before']['price'], '0')
        self.assertEqual(caught.exception.detail['after']['price'], '962.60')

    def test_existing_approved_prices_are_preserved(self):
        self.assertIsNone(require_unchanged(['price'], ['100'], ['100']))
        with self.assertRaises(PriceStateChanged):
            require_unchanged(['price'], ['100'], ['0'])

    def test_positive_usage_only_and_report_invalid_prices(self):
        zero, blank, locked = resource('27.0838', '0'), resource('1,100.00', ''), resource('2', '0.0', 'true')
        invalid = [resource('5', 'NaN'), resource('6', '待确认'), resource('7', '-1')]
        rows = [zero, blank, locked, resource('0', '0'), resource('-1', ''), resource('1', '962.60'), *invalid]
        self.assertEqual(missing_market_prices(rows), ([zero, blank, locked], invalid))
