from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from gccp_foundation.application.association_download import download_association_pdf

URL = "https://www.bcebca.org.cn/HelpUpFile/20261126/issue.pdf"
PDF = b"%PDF-1.7\\nexample\\n%%EOF\\n"


class DownloadTests(TestCase):
    def test_official_pdf_and_no_overwrite(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "issue.pdf"
            result = download_association_pdf(URL, p, open_url=lambda *a, **k: BytesIO(PDF))
            self.assertEqual(p.read_bytes(), PDF)
            self.assertFalse(result['native_package'])
            with self.assertRaises(FileExistsError):
                download_association_pdf(URL, p, open_url=lambda *a, **k: self.fail("opened"))

    def test_reject_foreign_endpoint_and_incomplete_pdf(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "issue.pdf"
            with self.assertRaises(ValueError):
                download_association_pdf(URL.replace("bcebca.org.cn", "example.org"), p,
                                         open_url=lambda *a, **k: self.fail("opened"))
            with self.assertRaises(ValueError):
                download_association_pdf(URL, p, open_url=lambda *a, **k: BytesIO(b"%PDF-1.7"))
            self.assertFalse(p.exists())
