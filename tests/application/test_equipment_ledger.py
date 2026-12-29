from unittest import TestCase

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application import native_fee_edit as e


def capture(row):
    headers = '序号 设备名称 规格型号 计量单位 数量 出厂价 运杂费率(%) 市场价 市场价合计 产地 备注'.split()
    return dict(pid=5, created_filetime=7, callback_on_app_thread=True, business_dispatches=0,
                status='observed', active_menu_actions=[], tables=[dict(headers=headers,
                complete=True, root_rows=1, rows=[dict(row_path_session_only='/0', values=row)])])


def request(mode):
    return dict(cell=dict(mode=mode, rows={'/0':e.ledger_row(mode)}, pid=5, birth=7),
                unit=['test'], trial_sha256=e.LEDGER_SHA)


class TestLedger(TestCase):
    def test_transitions(self):
        prior = None
        for mode in e.LEDGER_MODES:
            req = request(mode)
            row = e.ledger_row(mode)
            if prior is not None:
                self.assertEqual(prior,row)
            target = e.cell_target(capture(row),req)
            prior = e.ledger_row(mode,True)
            self.assertEqual(prior[target['column']],target['value'])
            e.verify_project_edit(req,capture(prior))
        self.assertEqual(prior[4:9],['2','4000','0','4000','8000'])

    def test_negative_inputs(self):
        mode = 'ledger-price'
        req = request(mode)
        post = e.ledger_row(mode,True)
        for i in range(len(post)):
            changed = post.copy()
            changed[i] += '!'
            with self.assertRaises(Rejected):
                e.verify_project_edit(req,capture(changed))
        with self.assertRaises(Rejected):
            e.verify_project_edit(dict(req,trial_sha256='a'*64),capture(post))
        with self.assertRaises(Rejected):
            e.cell_target(capture(post),req)
        with self.assertRaises(Rejected):
            e.cell_target(dict(capture(e.ledger_row(mode)),pid=4),req)

    def test_a_summary_cannot_replace_a_ledger(self):
        row = e.ledger_row('ledger-price',True)
        for changed in [dict(active_menu_actions=['unknown']),dict(business_dispatches=False)]:
            with self.assertRaises(Rejected):
                e.project_view(dict(capture(row),**changed),'ledger-price')
