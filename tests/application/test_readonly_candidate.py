import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from unittest.mock import Mock, patch
from gccp_foundation.application.native_readonly import document_format, unique_window, read_open, validate_view_schema
from gccp_foundation.application.readonly_cli import main
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.execution.session import SessionManager

class ReadOnlyCandidateTests(unittest.TestCase):
    def archive(self, root, name, version='7.5000.2.4', kind='1000'):
        p=Path(root)/name
        with ZipFile(p,'w') as z:
            z.writestr('Overview.ini',f'[General]\nVersion={version}\nGBQFileType={kind}\nRegion=BeiJing\nDescription=测试概算\n'.encode('gb18030'))
            z.writestr('GSPFiles/Config.ini','')
            z.writestr('GSPFiles/Bid.GSP','fixture only; never used for live injection')
        return p
    def test_gpb6_and_gpb7_archive_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            for suffix,version in [('GPB6','6.4100.2.133'),('GPB7','7.5000.2.4')]:
                f=document_format(self.archive(d,'sample.'+suffix,version))
                self.assertEqual(f['archive_version'],version)
                self.assertEqual(f['description'],'测试概算')
    def test_unknown_extension_denied(self):
        with self.assertRaisesRegex(Rejected,'GPB6'):
            document_format(Path('unknown.gbx7'))
    def test_estimate_renamed_to_budget_denied(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(Rejected):
                document_format(self.archive(d,'renamed.gbq7'))
    def test_archive_version_mismatch_denied(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(Rejected,'version/type'):
                document_format(self.archive(d,'sample.GPB6'))
    def test_unknown_archive_type_denied(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(Rejected,'version/type'):
                document_format(self.archive(d,'sample.GPB7',kind='unknown'))
    def test_malformed_archive_denied(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'sample.GPB7';p.write_text('not zip')
            with self.assertRaisesRegex(Rejected,'verified project archive'):document_format(p)
    def test_ambiguous_same_name_full_path_denied(self):
        desk=Mock();desk.windows.return_value=[dict(enabled=True),dict(enabled=True)]
        with patch('gccp_foundation.application.native_readonly.exact_project_window',return_value=True):
            with self.assertRaisesRegex(Rejected,'Exactly one'):unique_window(desk,Mock(),Path('sample.GPB7'))
    def test_unrecognized_host_denied(self):
        desk=Mock();desk.windows.return_value=[dict(enabled=True,pid=1,hwnd=2)]
        desk.process.return_value=dict(executable='unrecognized.exe',pid=1)
        profile=Mock(process_executable='verified.exe')
        with patch('gccp_foundation.application.native_readonly.exact_project_window',return_value=True):
            with self.assertRaisesRegex(Rejected,'fingerprint-verified'):unique_window(desk,profile,Path('sample.GPB7'))
    def test_write_commands_not_exposed(self):
        for command in ['bind','quota-run','quota-quantity','price-apply','project-save']:
            self.assertEqual(main([command]),2)
    def test_legacy_gpb6_write_binding_still_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p=self.archive(d,'sample.GPB6','6.4100.2.133')
            manager=SessionManager(Mock(),Mock(),Mock())
            with self.assertRaisesRegex(Exception,'digest mismatch'):manager.adopt_open_workcopy(p,'0'*64)
    def test_bad_digest_never_builds(self):
        with patch('gccp_foundation.application.native_readonly.compile_bridge') as build:
            with self.assertRaisesRegex(Rejected,'64 hex'):read_open(Path('sample.GPB7'),'bad',Path('unused'))
            build.assert_not_called()
    def test_two_navigation_targets_denied(self):
        with self.assertRaisesRegex(Rejected,'one navigation'):read_open(Path('sample.GPB7'),'0'*64,Path('unused'),tab='预算书',ribbon='编制')
    def test_unknown_budget_columns_not_silently_accepted(self):
        with self.assertRaisesRegex(Rejected,'verified table schema'):
            validate_view_schema('预算书',dict(tables=[dict(headers=['unverified'])]))
    def test_ordinary_budget_not_claimed_by_suffix(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(Rejected,'version/type'):
                document_format(self.archive(d,'renamed.GPB7',kind='2000'))
