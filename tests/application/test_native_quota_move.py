import unittest

from gccp_foundation.application.native_quota_move import verify_cut_only, verify_move


def row(kind, name, amount, code=''):
    return {'values': [code, kind, name, '', '', '', '0', '', str(amount), '', '', '', '']}


class QuotaMoveTests(unittest.TestCase):
    def setUp(self):
        self.original = {
            '/0': row('', 'Entire project', 42),
            '/0/0': row('部', 'Source', 35),
            '/0/0/0': row('定', 'Reviewed quota', 17, '1-1'),
            '/0/0/1': row('定', 'Neighbor', 18, '1-2'),
            '/0/1': row('部', 'Destination', 7),
            '/0/1/0': row('定', 'Existing destination quota', 7, '1-3'),
        }
        self.moved = {
            '/0': self.original['/0'],
            '/0/0': row('部', 'Source', 18),
            '/0/0/0': self.original['/0/0/1'],
            '/0/1': row('部', 'Destination', 24),
            '/0/1/0': self.original['/0/1/0'],
            '/0/1/1': self.original['/0/0/0'],
        }

    def test_moves_exact_quota_and_amount(self):
        self.assertEqual(verify_move(self.original, self.moved, '/0/0/0', '/0/1'), '/0/1/1')

    def test_rejects_unrelated_row_change(self):
        self.moved['/0/0/0'] = row('定', 'Changed neighbor', 18, '1-2')
        with self.assertRaisesRegex(ValueError, 'remaining budget'):
            verify_move(self.original, self.moved, '/0/0/0', '/0/1')

    def test_rejects_wrong_destination_total(self):
        self.moved['/0/1'] = row('部', 'Destination', 25)
        with self.assertRaisesRegex(ValueError, 'exact budget amount'):
            verify_move(self.original, self.moved, '/0/0/0', '/0/1')

    def test_restarted_cut_ignores_generated_placeholder(self):
        reopened = {
            '/0': row('', 'Entire project', 25),
            '/0/0': row('部', 'Source', 18),
            '/0/0/0': row('定', 'Neighbor', 18, '1-2'),
            '/0/1': self.original['/0/1'],
            '/0/1/0': row('定', '', 0),
            '/0/1/1': self.original['/0/1/0'],
        }
        self.assertEqual(verify_cut_only(self.original, reopened, '/0/0/0')[0], '1-1')
        reopened['/0/0']['values'][8] = '20'
        with self.assertRaisesRegex(ValueError, 'more than the cut'):
            verify_cut_only(self.original, reopened, '/0/0/0')
