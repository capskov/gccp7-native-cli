from copy import deepcopy
from unittest import TestCase

from gccp_foundation.application.native_estimate_review import FEES
from gccp_foundation.application.native_price import SUMMARY_HEADERS
from gccp_foundation.application.native_quantity_batch import HEADERS
from gccp_foundation.application.native_template_review import compare_template, inventory, template_inventory, template_lines


def table(headers, values):
    return dict(complete=True, headers=headers, root_rows=len(values),
                rows=[dict(row_path_session_only=f'/{i}', depth=0, values=v) for i,v in enumerate(values)])


def unit():
    budget = table(HEADERS, [['', '', '整个项目'] + ['']*10])
    budget.update(model_id_session_only='m', widget_id_session_only='w')
    for i in range(2):
        p = '/0/'+str(i)
        for suffix, values in [('', ['', '部', '管件安装']), ('/0', ['3-1', '定', '安装']),
                               ('/0/0', [str(i), '主', '管件', '个', '', '', '1', '50'])]:
            budget['rows'].append(dict(row_path_session_only=p+suffix, depth=(p+suffix).count('/')-1,
                                       values=values+['']*(13-len(values))))
    prices = [[str(i), '主', '管件', 'DN100', '个', '1', '50', '50', '旧价', 'false', 'true']+['']*7
              for i in range(2)]
    return dict(path=['项目','单项','甲'], budget=dict(status='observed', callback_on_app_thread=True,
                business_dispatches=0, tables=[budget]), prices=dict(tables=[table(SUMMARY_HEADERS,prices)]),
                fees=dict(tables=[table(FEES, [['1','F','现场管理费','A','','3','10','','','true']])]))


class TemplateReviewTests(TestCase):
    def setUp(self):
        self.prior = unit()
        self.current = deepcopy(self.prior)
        self.prices = self.current['prices']['tables'][0]['rows']
        self.fee = self.current['fees']['tables'][0]['rows'][0]['values']

    def test_main_consumption_preserves_unlinked_and_unknown_values(self):
        rows = self.current['budget']['tables'][0]['rows']
        rows[3]['values'][5:9] = ['0','1','50','50']
        rows[6]['values'][5:9] = ['1','1','50','49.99']
        self.prices[1]['values'][6] = '49.99'
        def check():
            return template_inventory(dict(observations=[self.current]),None)['units'][0]['main_consumption']
        r = check()
        self.assertEqual((r['total_rows'],r['linked_rows'],r['displayed_amount_sum']), (2,1,'99.99'))
        self.assertEqual(r['issues'],dict(nonpositive_usage=1,untraced=1,check_displayed_amount=1))
        self.assertFalse(r['original_usage_observed'])
        rows[6]['values'][8]=''
        self.assertIsNone(check()['displayed_amount_sum'])
        self.prices[1]['values'][0]='9'
        self.assertEqual(check()['issues']['absent_from_summary'],1)

    def test_identically_named_sections_and_summary_reordering(self):
        self.prices[0]['values'], self.prices[1]['values'] = self.prices[1]['values'], self.prices[0]['values']
        self.fee[6] = '15'
        report = template_inventory(dict(observations=[self.current]), dict(observations=[self.prior],sha256='a'*64))
        item = report['units'][0]
        self.assertEqual(item['references'], dict(single_quota=2))
        self.assertEqual([x['path'] for x in item['exclusive_to_section']], ['/0/1','/0/0'])
        self.assertEqual(item['comparison']['changed_fee_codes'], [])
        self.assertEqual(item['comparison']['resource_counts'], dict(same_price_and_attributes=2))
        self.assertIn('显示取费设置未变', '\n'.join(template_lines(report, str)))

    def test_shared_across_sections_never_marked_exclusive(self):
        self.current['budget']['tables'][0]['rows'][-1]['values'][0] = '0'
        self.prices[0]['values'][5] = '2'
        item = inventory(self.current)
        self.assertEqual(item['references'], dict(shared=1, unverified=1))
        self.assertEqual(item['exclusive_to_section'], [])

    def test_split_spec_or_changed_detail_blocks_attribution(self):
        self.prices[1]['values'][0] = '0'
        self.prices[1]['values'][3] = 'DN150'
        self.assertEqual(inventory(self.current)['references'], dict(ambiguous=2))
        self.prices[1]['values'][0] = '1'
        self.prices[0]['values'][6] = '51'
        self.prices[1]['values'][5] = '2'
        self.assertEqual(inventory(self.current)['references'], dict(unverified=2))

    def test_rate_and_formula_changes_are_independent_of_amount(self):
        for col in (3,5,9):
            self.fee[col] = 'modified'
            self.assertEqual(compare_template(self.prior,self.current)['changed_fee_codes'], ['F'])
            self.fee[col] = self.prior['fees']['tables'][0]['rows'][0]['values'][col]

    def test_price_source_lock_and_quantity(self):
        for col, value, kind in [(5,'3','same_price_and_attributes'), (6,'50.00','same_price_and_attributes'),
                                 (6,'51','price_changed'), (6,'0','no_positive_price'), (6,'','no_positive_price'),
                                 (8,'','attributes_changed'), (9,'true','attributes_changed')]:
            current = deepcopy(self.prior)
            current['prices']['tables'][0]['rows'][0]['values'][col] = value
            self.assertEqual(compare_template(self.prior,current)['resource_counts'][kind],
                             2 if kind=='same_price_and_attributes' else 1)

    def test_new_zero_price_and_missing_old_key_are_separate(self):
        self.prices[1]['values'][3] = ''
        self.prices[1]['values'][6] = '0'
        comp = compare_template(self.prior,self.current)
        self.assertEqual(comp['resource_counts'], dict(absent=1, added_unpriced=1, same_price_and_attributes=1))
        self.assertEqual(inventory(self.current)['missing_spec'],1)

    def test_duplicate_identities_and_missing_source_not_assumed_valid(self):
        self.prices[1]['values'][0] = '0'
        self.prices[1]['values'][8] = ''
        self.assertEqual(compare_template(self.prior,self.current)['resource_counts'], dict(ambiguous=1, absent=1))
        self.assertEqual(inventory(self.current)['missing_source'],1)
