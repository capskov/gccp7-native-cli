from contextlib import redirect_stdout
import hashlib
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gccp_foundation.application.native_cli import main
from gccp_foundation.application.native_compatibility import compatibility_report, _PROFILES

class CompatibilityTests(unittest.TestCase):
    def test_mixed_supported_and_unknown_builds_report_without_local_paths(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            host = root / "private-install" / "Bin"
            host.mkdir(parents=True)
            (host / "test.exe").write_bytes(b"identified build")
            expected = hashlib.sha256(b"identified build").hexdigest()
            for kind, name in _PROFILES:
                value = expected if kind == "estimate" else hashlib.sha256(b"different build").hexdigest()
                (root / name).write_text(json.dumps({"fingerprints": {
                    r"C:\Program Files\Glodon\GCCP\7.0-X64\Bin\test.exe": value
                }}), encoding="utf-8")
            with patch("gccp_foundation.application.native_compatibility.file_version", return_value="7.1.2.3"):
                report = compatibility_report(host.parent, cli_version="test", profile_dir=root)
            self.assertEqual(report["workflows"], {"estimate": "component_match_only", "budget": "unsupported_or_incomplete"})
            self.assertFalse(report["project_opened"])
            self.assertEqual(report["profiles"][0]["components"][0]["file_version"], "7.1.2.3")
            text = json.dumps(report)
            for private in (str(root), "private-install", expected):
                self.assertNotIn(private, text)

    def test_cli_succeeds_when_no_supported_installation_exists(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["compatibility", "--gccp-root", tmp]), 0)
        report = json.loads(out.getvalue())["data"]
        self.assertEqual(report["workflows"], {"estimate": "components_missing", "budget": "components_missing"})
        self.assertIn("catalog search", report["offline_commands"])
