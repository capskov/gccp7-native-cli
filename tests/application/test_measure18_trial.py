"""Opt-in disposal lane only. No vendor runtime or engineering data."""
from copy import deepcopy
from decimal import Decimal
from unittest import TestCase

from gccp_foundation.application.native_measure_edit import (
    DISPOSAL, HEADERS, TRIAL_HEADERS, Rejected, measure_rows, reviewed_rows,
    target_row, verify_delta,
)


def frame(changed=False):
    def row(path, values):
        return dict(row_path_session_only=path, depth=path.count('/')-1, values=values)
    amount = '18' if changed else '13'
    parent = [''] * 18
    parent[8] = parent[11] = amount
    leaf = ['', '', DISPOSAL, '项', 'RGF+JXF', '1.8' if changed else '1.3',
            '1', amount, amount, '0', amount, amount, '', '', '', '', DISPOSAL, '']
    rows = [row('/0', parent), row('/0/0', leaf), row('/0/1', ['']*18)]
    return dict(status='observed', callback_on_app_thread=True, business_dispatches=0,
                pid=1, created_filetime=12,
                tables=[dict(headers=TRIAL_HEADERS.copy(), complete=True, rows=rows)])


class DisposalTrial(TestCase):
    request = dict(name=DISPOSAL, path='/0/0', formula='RGF+JXF',
                   expected='1.3', value='1.8', trial18_sha256='a'*64)

    def test_opt_in_only(self):
        f = frame()
        with self.assertRaises(Rejected):
            measure_rows(f)
        t = f['tables'][0]
        t['headers'] = HEADERS
        for r in t['rows']:
            del r['values'][10:12]
        self.assertEqual(len(measure_rows(f)), 3)
        with self.assertRaises(Rejected):
            target_row(f, self.request)

    def test_reject_drift_before_dispatch(self):
        for case in ('duplicate', 'column', 'ancestor', 'minimum', 'second', 'subtotal', 'category'):
            with self.subTest(case=case):
                f = frame()
                t = f['tables'][0]
                rows = t['rows']
                if case == 'duplicate':
                    f['tables'].append(deepcopy(t))
                elif case == 'column':
                    t['headers'][10] = '综合合价'
                elif case == 'ancestor':
                    rows[2].update(row_path_session_only='/0/9/1', depth=2)
                elif case == 'minimum':
                    rows[1]['values'][9] = '1'
                elif case == 'second':
                    rows[2]['values'][2] = DISPOSAL
                elif case == 'subtotal':
                    rows[0]['values'][11] = '10'
                else:
                    rows[1]['values'][16] = '其他'
                with self.assertRaises(Rejected):
                    target_row(f, self.request)

    def test_postconditions(self):
        def verify(after):
            return verify_delta(frame(), after, self.request, Decimal('1000'))
        self.assertEqual(verify(frame(True))['delta'], '5')
        for r, c in [(0, 8), (0, 11), (1, 9), (1, 10), (1, 11), (2, 8)]:
            f = frame(True)
            f['tables'][0]['rows'][r]['values'][c] = '99'
            with self.assertRaises(Rejected):
                verify(f)
        f = frame(True)
        f['tables'][0]['rows'][1:] = reversed(f['tables'][0]['rows'][1:])
        with self.assertRaises(Rejected):
            verify(f)

    def test_same_session_and_file(self):
        a = dict(status='ok', data=dict(document='copy', file_id='1', sha256='a'*64, capture=frame()))
        for field in ('document', 'file_id', 'sha256', 'pid', 'created_filetime'):
            b = deepcopy(a)
            obj = b['data'] if field in b['data'] else b['data']['capture']
            obj[field] = 'different'
            with self.assertRaises(Rejected):
                reviewed_rows(a, b, self.request)
