from copy import deepcopy
from unittest import TestCase
from gccp_foundation.application.native_price import verify_price_batch, _archive_projection


class BoundPriceTest(TestCase):
    def setUp(self):
        self.row = ['labor','人','综合用工','','工日','21.9','0','0','','false','true']+['']*7
        self.key = tuple(self.row[:6])
        self.target = self.row.copy()
        self.target[6:9] = ['192','4204.8','自行询价']
        self.fee = ['99460004','机','其他机具费','占人工费','元','63.072','1','63.07','','false','true']+['']*7
        self.proof = dict(derived=[self.fee[:8]])

    def check(self, fee, proof):
        return verify_price_batch({self.key:self.row}, {self.key:self.target, tuple(fee[:6]):fee},
                                  {self.key:('192','自行询价')}, projection=proof)

    def test_requires_projection_and_exact_decimal_match(self):
        with self.assertRaises(ValueError):
            self.check(self.fee,None)
        self.assertEqual(self.check(self.fee,self.proof)[self.key],self.target)
        for i, value in [(0,'wrong'),(3,'占材料费'),(5,'63.0721'),(7,'63.08'),(8,'override'),(9,'true')]:
            fee = self.fee.copy()
            fee[i] = value
            with self.subTest(column=i), self.assertRaises(ValueError):
                self.check(fee,self.proof)

    def test_cannot_fall_back_to_previous_ratio_or_omit_fee(self):
        old = self.fee.copy()
        old[5],old[7] = '84.096','84.10'
        self.check(old,None)
        with self.assertRaises(ValueError):
            self.check(old,self.proof)
        with self.assertRaises(ValueError):
            verify_price_batch({self.key:self.row},{self.key:self.target},
                               {self.key:('192','自行询价')},projection=self.proof)

    def test_changed_existing_fee_and_source_are_still_rejected(self):
        for col, value in [(5,'70'),(9,'true')]:
            alt = deepcopy(self.fee)
            alt[col] = value
            with self.assertRaises(ValueError):
                verify_price_batch({self.key:self.row,tuple(self.fee[:6]):self.fee},
                                   {self.key:self.target,tuple(alt[:6]):alt},
                                   {self.key:('192','自行询价')},projection=self.proof)
        self.target[8]='other'
        with self.assertRaises(ValueError):
            self.check(self.fee,self.proof)

    def test_bad_pin_cannot_select_another_model(self):
        from pathlib import Path
        with self.assertRaisesRegex(ValueError,'fingerprint'):
            _archive_projection(Path(__file__), '0'*64, {}, self.key, '192')
