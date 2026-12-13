import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from gccp_foundation.application import native_build as build
from gccp_foundation.application.native_cli import Rejected


class NativeBuildTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve() / '命令 1'
        self.root.mkdir()
        for name in ('bridge.cpp', 'operations.h', 'current_selection.h', 'export_current_index.h'):
            (self.root / name).write_text(name, encoding='utf-8')
        self.enterContext(patch.object(build, 'toolchain', return_value=(
            self.root / 'vc', self.root / 'sdk', self.root / 'qt', '10.0.1.0')))
        self.run_compiler = self.enterContext(patch.object(build.subprocess, 'run'))
        self.output = self.root / 'build'

    def compile_fixture(self, command, **kwargs):
        (self.output / 'gccp_business.dll').write_bytes(b'fixture')
        return build.subprocess.CompletedProcess(command, 0)

    def test_fresh_paths_child_environment_and_client_provenance(self):
        self.run_compiler.side_effect = self.compile_fixture
        with patch.dict(os.environ, CL='/Dunexpected', LINK='/unexpected'):
            build.compile_bridge(self.root)
            self.assertEqual(os.environ['CL'], '/Dunexpected')
        args, kwargs = self.run_compiler.call_args
        self.assertEqual(Path(args[0][0]).name, 'cl.exe')
        self.assertIn(str(self.root / 'bridge.cpp'), args[0])
        self.assertNotIn('CL', kwargs['env'])
        self.assertNotIn('LINK', kwargs['env'])
        self.assertIn(str(self.root / 'qt/bin'), kwargs['env']['PATH'])
        provenance = json.loads((self.output / 'build-provenance.json').read_bytes())
        self.assertEqual(provenance['binary_sha256'].lower(), hashlib.sha256(b'fixture').hexdigest())
        header = json.loads((self.output / 'operations-provenance.json').read_bytes())
        self.assertEqual(header['Hash'].lower(), hashlib.sha256(b'operations.h').hexdigest())
        with self.assertRaises(FileExistsError):
            build.compile_bridge(self.root)
        self.run_compiler.assert_called_once()

    def test_changed_header_does_not_get_provenance(self):
        def change(*args, **kwargs):
            (self.root / 'current_selection.h').write_bytes(b'changed')
            return self.compile_fixture(*args, **kwargs)
        self.run_compiler.side_effect = change
        with self.assertRaisesRegex(Rejected, 'sources changed'):
            build.compile_bridge(self.root)
        self.assertFalse((self.output / 'build-provenance.json').exists())

    def test_only_sdk_inputs_are_shared_and_tampering_blocks_next_compile(self):
        prefix=build.sdk_prefix()
        with build.batch_headers() as cache:
            def fake(command,**kw):
                if '/Yc' in command:
                    for name in ('sdk.pch','sdk.obj'):
                        (cache.scratch/name).write_bytes(b'sdk')
                else:
                    self.assertIn('/Yu',command)
                    self.assertIn(str(cache.scratch/'sdk.obj'),command)
                    (kw['cwd']/'build/gccp_business.dll').write_bytes(b'fixture')
                return build.subprocess.CompletedProcess(command,0)
            self.run_compiler.side_effect=fake
            for i in range(3):
                d=self.root/str(i)
                d.mkdir()
                (d/'bridge.cpp').write_text(build.with_sdk_boundary(prefix+'command'+str(i)),encoding='utf-8')
                for f in ('operations.h','export_current_index.h','current_selection.h'):
                    (d/f).write_text(f,encoding='utf-8')
                if i==2:
                    (cache.scratch/'sdk.obj').write_bytes(b'changed')
                    with self.assertRaisesRegex(Rejected,'inputs changed'):
                        build.compile_bridge(d,headers=cache)
                    break
                build.compile_bridge(d,headers=cache)
                self.assertEqual(json.loads((d/'build/build-provenance.json').read_bytes())['batch_sdk_sha256'],cache.pins)
            self.assertEqual(self.run_compiler.call_count,3)
            self.assertNotIn('command',(cache.scratch/'sdk.cpp').read_text(encoding='utf-8'))
        self.assertFalse(cache.scratch.exists())
        with self.assertRaises(Rejected):
            build.with_sdk_boundary('command'+prefix)

    def test_missing_binary_fails_even_on_success_exit(self):
        self.run_compiler.return_value.returncode = 0
        with self.assertRaisesRegex(Rejected, 'build.log'):
            build.compile_bridge(self.root)
        self.assertFalse((self.output / 'build-provenance.json').exists())
