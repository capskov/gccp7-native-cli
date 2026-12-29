from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from gccp_foundation.application.native_cli import Rejected, build_parser
from gccp_foundation.application.native_handoff_preflight import (
    preflight, archive_review, _check_source_export)


class ArchiveReview(TestCase):
    def test_ascii_superscript_only_no_drafts(self):
        quota=dict(identity=['市政','1-2','道路','100m²'],qty='2',unit='100m2',vendor_id=5,
                   parts=[dict(code='A',usage='1',price='100')])
        doc=dict(sha256='a'*64,units=[dict(name='工程',lines=[dict(id='R01',name='道路',path=['一'],
                                                                  qty='2',quotas=[quota])])])
        def review():
            return preflight(doc,index_entries=[dict(vendor_id=5,specialty='市政',code='1-2',name='道路')],
                             emit_draft_batches=True)
        r=review()
        self.assertEqual(r['issue_counts']['UNIT_NOTATION_REVIEW'],1)
        self.assertEqual(r['draft_batches'],[])
        self.assertFalse(r['native_write_authorized'])
        self.assertEqual(quota['identity'][3],'100m²')
        for unit in ('100m','100m3','m2','10m2','100M2'):
            quota['unit']=unit
            with self.subTest(unit=unit),self.assertRaises(Rejected):
                review()

    def test_require_both_archives_and_hashes_before_access(self):
        r=dict(source_hash_verified=True)
        for v in (None,'bad'):
            with self.assertRaises(Rejected):
                archive_review('unused','unused',r,'a','0'*64,'b',v)
        args=build_parser().parse_args(['handoff-preflight','--handoff','h','--compare-archive','target'])
        self.assertEqual(args.compare_archive,Path('target'))

    def test_reject_stale_handoff_before_projection(self):
        with TemporaryDirectory() as td:
            f=Path(td)/'h.json'
            f.write_bytes(b'{}')
            with self.assertRaisesRegex(Rejected,'changed'):
                _check_source_export(f,None,None,None,None,handoff_sha='a'*64)
