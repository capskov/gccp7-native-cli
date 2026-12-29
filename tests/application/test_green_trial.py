"""No licensed samples. The 18-column gate must not authorize generic rate writes."""
from unittest import TestCase
from decimal import Decimal as D

from gccp_foundation.application.native_measure_edit import (
    Rejected, STANDARD, GREEN, TRIAL_HEADERS, target_row, verify_delta,
)


def synthetic(profile='安装工程', index=0, changed=False):
    rows = []
    def add(path, name, total):
        v = ['']*18
        v[2], v[8], v[11] = name, total, total
        rows.append(dict(row_path_session_only=path, depth=path.count('/')-1, values=v))
        return v
    rates = GREEN[profile]
    total = rates[index] if changed else '0'
    add('/0', '措施项目', total)
    add('/0/0', '安全生产标准化措施费', total)[14] = profile
    add('/0/0/0', '管理目标等级（绿色）对应的《图集》标准内项目措施费', total)[14] = profile
    for i, name in enumerate(STANDARD[:4]):
        value = total if i == index else '0'
        v = add(f'/0/0/0/{i}', name, value)
        v[3:8] = ['项', 'RGF+JXF', value, '1', value]
        v[9], v[10], v[16] = rates[i], value, name[:-1]
    return dict(status='observed', callback_on_app_thread=True, business_dispatches=0,
                pid=5, created_filetime=12, tables=[dict(headers=TRIAL_HEADERS, complete=True, rows=rows)])


def request(profile='安装工程', index=0):
    return dict(name=STANDARD[index], formula='RGF+JXF', expected='0', value=GREEN[profile][index],
                path=f'/0/0/0/{index}', trial18_sha256='a'*64, green_profile=profile)


class GreenTrial(TestCase):
    def test_all_eight_leaves(self):
        for profile in GREEN:
            for i in range(4):
                delta = verify_delta(synthetic(profile, i), synthetic(profile, i, True),
                                     request(profile, i), D(100))
                self.assertEqual(D(delta['amount_after']), D(GREEN[profile][i]))

    def test_no_implicit_opt_in(self):
        req = request()
        del req['green_profile']
        with self.assertRaises(Rejected):
            target_row(synthetic(), req)
        for change in (dict(value='5.46'), dict(green_profile='市政工程'), dict(name='工程水电费')):
            with self.assertRaises(Rejected):
                target_row(synthetic(), dict(request(), **change))

    def test_before_and_after_drift(self):
        for i, col, v in [(1, 14, ''), (2, 2, '达标'), (4, 9, '0'), (4, 10, '0.10'),
                          (5, 2, STANDARD[0]), (6, 16, '安全生产')]:
            f = synthetic()
            f['tables'][0]['rows'][i]['values'][col] = v
            with self.assertRaises(Rejected):
                target_row(f, request())
        for i, col in [(2, 11), (3, 9), (4, 5), (5, 8)]:
            f = synthetic(changed=True)
            f['tables'][0]['rows'][i]['values'][col] = '100'
            with self.assertRaises(Rejected):
                verify_delta(synthetic(), f, request(), D(100))
