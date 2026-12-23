from unittest import TestCase
from unittest.mock import patch
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_supplement import reviewed_components, verify_supplement, supplement_quota


class SupplementComponentsTests(TestCase):
    def test_only_bounded_explicit_direct_costs(self):
        self.assertEqual(reviewed_components(dict(labor='12.30', material='0', machine='4.56')),
                         dict(labor='12.3', material='0', machine='4.56'))
        for value in [{}, {'labor': '1'}, dict(labor='0', material='0', machine='0'),
                      dict(labor='1', material='0', machine='-1'),
                      dict(labor='1.001', material='0', machine='0'),
                      dict(labor='999999', material='2', machine='0'),
                      dict(labor='NaN', material='0', machine='0')]:
            with self.subTest(value=value), self.assertRaises(Rejected):
                reviewed_components(value)

    @patch('gccp_foundation.application.native_supplement.runtime_config')
    def test_components_never_commit_but_valid_values_reach_form_preflight(self,config):
        request=dict(command_id='fixture',code='补A1',name='fixture',quantity='1',project_id='p',
                     fee_components=dict(labor='12.3',material='0',machine='4.56'))
        with self.assertRaises(Rejected):
            supplement_quota(None,None,None,dict(request))
        config.assert_not_called()
        config.side_effect=Rejected('REACHED_INSPECTOR','fixture')
        with self.assertRaisesRegex(Rejected,'fixture'):
            supplement_quota(None,None,None,dict(request),check_only=True)
        config.assert_called_once()
        config.reset_mock()
        with self.assertRaises(Rejected):
            supplement_quota(None,None,None,dict(request,fee_components=dict(labor='0',material='0',machine='0')),check_only=True)
        config.assert_not_called()

    def test_priced_insertion_only_changes_ancestor_totals(self):
        def row(path, values, depth):
            return dict(row_path_session_only=path, values=values, depth=depth)
        parent = ['', '部', 'Measures', '', '', '', '0', '', '0', '', '0', '', '']
        other = ['D1', '定', 'Other', 'm', '1', '0', '1', '5', '5', '', '0', '', '']
        request = dict(code='补A1', name='Reviewed allowance', unit='项', quantity='2',
                       fee_components=dict(labor='12.3', material='0', machine='4.56'))
        item = ['补A1', '补', request['name'], '项', '2', '0', '2', '16.86', '33.72', '', '0', '', '']
        before = dict(rows=[row('/0', parent, 0), row('/1/0', other, 1)])
        after_parent = parent.copy(); after_parent[8] = '33.72'
        after = dict(rows=[row('/0', after_parent, 0), row('/0/0', item, 1), row('/1/0', other, 1)])
        self.assertEqual(verify_supplement(before, after, request, '/0'), item)
        after['rows'][-1]['values'] = other.copy(); after['rows'][-1]['values'][8] = '6'
        with self.assertRaises(ValueError):
            verify_supplement(before, after, request, '/0')
