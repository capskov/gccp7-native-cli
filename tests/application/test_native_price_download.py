import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gccp_foundation.application import native_price_download as m


class NativePriceDownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.appdata = Path(self.temp.name)
        self.cache = self.appdata / 'GrandSoft' / 'CMJGB' / 'jgb-main'
        self.cache.mkdir(parents=True)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, APPDATA=str(self.appdata)).start()

    def test_source_period_and_padding(self):
        for source, suffix in [('association', '京标价协'), ('construction', ''), ('highway', '公路')]:
            padded, unpadded = m.issue_paths(source, '2026-08')
            self.assertEqual(padded, self.cache / f'北京_XXJ_2026_08月{suffix}')
            self.assertEqual(unpadded, self.cache / f'北京_XXJ_2026_8月{suffix}')
        for period in ['2026-8', '2026-13', '../2026-08']:
            with self.assertRaisesRegex(ValueError, 'YYYY-MM'):
                m.issue_paths('highway', period)

    def test_only_requested_source_and_no_ui_when_local(self):
        package = m.issue_paths('highway', '2026-08')[0]
        package.mkdir()
        samples = [{'material': '碎石', 'specification':'', 'source':'北京信息价（公路）', 'quote_month':'2026-08'}]
        with patch.object(m, 'read_native_price_source', return_value=samples) as read, \
             patch.object(m.subprocess, 'run') as dispatch:
            result = m.download_native_price('highway', '2026-08', text='碎石')
            read.assert_called_once_with(package, 'highway')
            dispatch.assert_not_called()
        self.assertEqual(result['result'], 'already_local')
        self.assertEqual(result['verified_rows'], 1)
        self.assertEqual(result['matched_rows'], 1)
        self.assertEqual(result['business_dispatches'], 0)

    def test_duplicate_cache_and_wrong_month_stop(self):
        a, b = m.issue_paths('association', '2026-08')
        for f in (a,b): f.mkdir()
        with self.assertRaisesRegex(ValueError, 'Multiple'):
            m.read_native_issue('association', '2026-08')
        c = m.issue_paths('construction', '2026-08')[0]
        c.mkdir()
        with patch.object(m, 'read_native_price_source', return_value=[{'quote_month':'2026-09'}]):
            with self.assertRaisesRegex(ValueError,'month'):
                m.read_native_issue('construction','2026-08')

    def test_missing_source_is_not_replaced_by_other_source(self):
        m.issue_paths('construction','2026-08')[0].mkdir()
        with self.assertRaises(m.NativePriceDownloadError) as ctx:
            m.download_native_price('association','2026-08')
        self.assertEqual(ctx.exception.code,'PRICE_WINDOW_REQUIRED')
