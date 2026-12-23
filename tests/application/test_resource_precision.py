"""Test the bounded high precision experiment without opening GCCP."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_material_edit import (
    normalize_trial_resource_content, exact_decimal_display, verify_content_trial, native_content_plan,
)
from gccp_foundation.application.native_runtime import normalize_quantity


class PrecisionTests(TestCase):
    def test_existing_contract_is_not_relaxed(self):
        for value in ('0.11112','0.30564'):
            with self.assertRaises(Rejected):
                normalize_quantity(value)
            self.assertEqual(normalize_trial_resource_content(value),value)

    def test_trial_never_rounds_or_accepts_invalid_values(self):
        self.assertEqual(normalize_trial_resource_content('0.30564000'),'0.30564')
        self.assertEqual(normalize_trial_resource_content('0'),'0')
        self.assertEqual(normalize_trial_resource_content('0.12345678'),'0.12345678')
        for value in ('0.123456789','-1','NaN','Infinity','1000001','bad'):
            with self.subTest(value=value), self.assertRaises(Rejected):
                normalize_trial_resource_content(value)
        self.assertTrue(exact_decimal_display('0.1111200','0.11112'))
        self.assertFalse(exact_decimal_display('0.1111','0.11112'))
        self.assertFalse(exact_decimal_display('0.3056','0.30564'))
        self.assertFalse(exact_decimal_display('NaN','NaN'))

    def test_trial_file_name_digest_and_extension_guard(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'样本测试版.GPB7'
            path.write_bytes(b'fixture')
            request={'trial_content_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
            verify_content_trial(request,path)
            for name in ('样本.GPB7','样本测试版.GBQ7'):
                other=Path(tmp)/name
                other.write_bytes(path.read_bytes())
                with self.assertRaises(Rejected):
                    verify_content_trial(request,other)
            path.write_bytes(b'changed')
            with self.assertRaises(Rejected):
                verify_content_trial(request,path)

    def test_explicit_native_precision_plan_keeps_both_values_and_amounts(self):
        result=native_content_plan('0.11112','180','213')
        self.assertEqual(result['requested_content'],'0.11112')
        self.assertEqual(result['effective_content'],'0.1111')
        self.assertEqual(result['original_resource_quantity'],'20.00160')
        self.assertEqual(result['effective_resource_quantity'],'19.9980')
        self.assertEqual(result['amount_delta'],'-0.77')
        self.assertEqual(native_content_plan('0.30564','100')['effective_content'],'0.3056')
        self.assertEqual(native_content_plan('0.11116','180')['effective_content'],'0.1112')
