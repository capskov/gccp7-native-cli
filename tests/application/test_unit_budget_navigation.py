from unittest import TestCase
from unittest.mock import Mock

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_readonly import BUDGET_HEADERS, navigate_unit_budget

PATH = ['工程', '单项工程', '管网']
TREE = dict(selected_path=PATH, application_selection_changed=True, business_dispatches=0, callback_on_app_thread=True)
TAB = dict(selected_tab='预算书', application_selection_changed=True, business_dispatches=0, callback_on_app_thread=True)


def captured(*, table=False, tabs=1, current=True, duplicate=False):
    tree = dict(complete=True, rows=[dict(path=PATH, current=current)])
    return dict(
        tables=[dict(headers=list(BUDGET_HEADERS), complete=True)] if table else
               [dict(headers=['费用代码', '费用名称', '费用金额'], complete=True)],
        navigation_inventory=dict(trees=[tree] * (2 if duplicate else 1),
                                  tabs=[dict(text='预算书', enabled=True)] * tabs))


class UnitBudgetNavigationTests(TestCase):
    def test_fee_view_navigates_tree_before_tab(self):
        bridge = Mock()
        bridge.call.side_effect = [TREE, captured(), TAB, captured(table=True)]
        receipt, _ = navigate_unit_budget(bridge, PATH)
        self.assertEqual(receipt['selected_path'], PATH)
        self.assertEqual(bridge.call.call_args_list[0].kwargs['expected_target']['unit_path'], PATH)
        self.assertEqual(bridge.call.call_args_list[2].kwargs['expected_target']['tab'], '预算书')

    def test_already_visible_budget_does_not_click_another_tab(self):
        bridge = Mock()
        bridge.call.side_effect = [TREE, captured(table=True, tabs=2)]
        navigate_unit_budget(bridge, PATH)
        self.assertEqual(bridge.call.call_count, 2)

    def test_duplicate_tab_and_tree_are_never_selected_arbitrarily(self):
        for snapshot in [captured(tabs=2), captured(duplicate=True), captured(current=False)]:
            bridge = Mock()
            bridge.call.side_effect = [TREE, snapshot]
            with self.assertRaises(Rejected):
                navigate_unit_budget(bridge, PATH)
            self.assertEqual(bridge.call.call_count, 2)

    def test_selection_must_survive_tab_switch(self):
        bridge = Mock()
        bridge.call.side_effect = [TREE, captured(), TAB, captured(table=True, current=False)]
        with self.assertRaises(Rejected):
            navigate_unit_budget(bridge, PATH)
