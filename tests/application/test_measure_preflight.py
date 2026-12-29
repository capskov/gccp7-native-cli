from copy import deepcopy
from unittest import TestCase
from gccp_foundation.application.native_handoff_preflight import _green_measure_issues
from gccp_foundation.application.native_cli import Rejected


def sample():
    rate = [[4, dict(measure=7, expr='RGF+JXF', percent='1.5')]]
    return dict(name='土方', basis=dict(mode='bj2025.green.v1', measure_labels={'7':'夜间施工增加费'},
                                     rates=rate),
                fees=dict(measures=[dict(id=7, name='夜间施工增加费', amount='266.69')],
                          rates=deepcopy(rate)))


class MeasurePreflight(TestCase):
    def test_missing_editor_reported_without_guessing(self):
        issue, = _green_measure_issues(sample())
        self.assertEqual((issue['code'], issue['formula'], issue['amount']),
                         ('MEASURE_RATE_EDIT_UNSUPPORTED', 'RGF+JXF', '266.69'))

    def test_same_expression_and_known_label_required(self):
        unit=sample()
        unit['fees']['measures'][0]['name']=unit['basis']['measure_labels']['7']='冬雨季施工增加费'
        self.assertTrue(_green_measure_issues(unit))
        for key in ['basis','fees']:
            unit[key]['rates'][0][1]['expr']='RGF+JXF+JSCS_RGF+JSCS_JXF'
        self.assertFalse(_green_measure_issues(unit))

    def test_duplicate_or_tampered_handoff(self):
        for field in ['label','missing','rate','duplicate']:
            unit=sample()
            if field=='missing':
                unit['fees']['measures']=[]
            elif field=='rate':
                unit['fees']['rates'][0][1]['percent']='1.6'
            elif field=='duplicate':
                unit['fees']['measures']*=2
            else:
                unit['fees']['measures'][0]['name']='非夜间施工增加费'
            with self.subTest(field=field), self.assertRaises(Rejected):
                _green_measure_issues(unit)

    def test_handoff_cannot_hide_or_replace_source_measure(self):
        from gccp_foundation.application.native_handoff_preflight import _verify_declared_measures
        original=dict(format='LiteCost/work/1',units=[sample()])
        handoff=deepcopy(original)
        _verify_declared_measures(original,handoff)
        handoff['units'][0]['basis']['rates'][0][1]['percent']='0'
        with self.assertRaises(Rejected):
            _verify_declared_measures(original,handoff)
        del handoff['units'][0]['basis']
        with self.assertRaises(Rejected):
            _verify_declared_measures(original,handoff)
