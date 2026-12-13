import unittest

from gccp_foundation.application.native_price import verify_price_batch


class ResourceSummaryRoundingTests(unittest.TestCase):
    def test_committed_summary_allows_only_one_cent_aggregate_rounding(self):
        before = ['03010555-1', '材', '螺栓', '', '套', '962.3095', '3.5',
                  '3368.08', '自行询价', 'false', 'true', '', '', '', '', '', '', '']
        identity = tuple(before[:6])
        applied = before.copy()
        applied[6:9] = ['7.2', '6928.62', '京标价协']
        changes = {identity: ('7.2', '京标价协')}
        self.assertEqual(verify_price_batch({identity: before}, {identity: applied}, changes)[identity], applied)
        with self.assertRaisesRegex(ValueError, 'readback'):
            verify_price_batch({identity: before}, {identity: applied}, changes, staged=True)
        applied[7] = '6928.61'
        with self.assertRaisesRegex(ValueError, 'readback'):
            verify_price_batch({identity: before}, {identity: applied}, changes)
