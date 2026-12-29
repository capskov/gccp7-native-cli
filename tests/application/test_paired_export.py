"""CAP-REPLAN-A5-080. Offline pairing only, with no product or runtime."""
from copy import deepcopy
from unittest import TestCase

from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_handoff_preflight import _unique, _verify_paired_export


class PairedExportTests(TestCase):
    def setUp(self):
        self.current = dict(
            source='renamed.lcwork', sha256='a'*64, units=[dict(price='1.00', enabled=False)],
            handoff_preflight=dict(confirmed=False),
            portability=dict(schema='LiteCost/handoff-portability/1',
                             source_work_filename='renamed.lcwork',
                             source_work_sha256='a'*64, native_writes=0))
        self.sent = deepcopy(self.current)
        self.sent['source'] = self.sent['portability']['source_work_filename'] = '给排水 @2.lcwork'

    def test_only_filename_may_change_and_neither_input_mutates(self):
        before = deepcopy((self.sent,self.current))
        _verify_paired_export(self.sent,self.current)
        self.assertEqual(before,(self.sent,self.current))

    def test_legacy_pair_only_or_reexport(self):
        old = dict(self.sent)
        del old['portability'],old['handoff_preflight']
        _verify_paired_export(old,dict(old,source='copy.lcwork'))
        with self.assertRaisesRegex(Rejected,'re-export'):
            _verify_paired_export(old,self.current)
        with self.assertRaises(Rejected):
            _verify_paired_export(self.sent,old)

    def test_reject_altered_or_ambiguous_fields(self):
        for path, bad in [
            (('source',),'else.lcwork'),
            (('sha256',),'b'*64),
            (('portability','source_work_filename'),'copy.lcwork'),
            (('portability','source_work_sha256'),'b'*64),
            (('portability','schema'),'future'),
            (('portability','native_writes'),False),
            (('handoff_preflight','confirmed'),0),
            (('units',0,'price'),'1.01'),
            (('units',0,'enabled'),0),
            (('extra',),None),
        ]:
            changed = deepcopy(self.sent)
            dst = changed
            for k in path[:-1]:
                dst = dst[k]
            dst[path[-1]]=bad
            with self.subTest(path=path), self.assertRaises(Rejected):
                _verify_paired_export(changed,self.current)

    def test_reject_paths_even_when_names_agree(self):
        for name in ('../foo.lcwork','C:foo.lcwork','sub\\foo.lcwork',' .lcwork','.lcwork','a.lcwork:x.lcwork'):
            self.sent['source']=self.sent['portability']['source_work_filename']=name
            with self.subTest(name=name), self.assertRaises(Rejected):
                _verify_paired_export(self.sent,self.current)

    def test_no_duplicate_keys(self):
        with self.assertRaises(Rejected):
            _unique([('price','0'),('price','1')])
