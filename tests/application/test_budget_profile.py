"""GBQ7 recognition and readback requirements, without loading a native application."""
import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from gccp_foundation.application.native_bootstrap import budget_rows_sha256, verify_budget_stage
from gccp_foundation.application.native_build import profile_path,BUDGET_PROFILE
from gccp_foundation.application.native_cli import Rejected,main
from gccp_foundation.application.native_material_edit import check_budget_quantity
from gccp_foundation.application.native_readonly import checked_budget, document_format, unique_window
from gccp_foundation.execution.profiles import file_sha256,RuntimeProfile
from gccp_foundation.execution.session import exact_project_window


class BudgetTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Windows runners can expose TEMP through an 8.3 alias.
        self.root=Path(tmp.name).resolve(strict=True)
        self.path=self.root/'Test.GBQ7'
        self.make()
        self.window=dict(pid=5,hwnd=2,owner=0,enabled=True,
            title=f'Test - {self.root.as_posix()} - 预算管理 - 广联达预算计价')
        self.row=['1-52','标','测试装车','通用','m3','32','32','6','192','0','0','市政工程','','false','']
        self.table=dict(headers='编码 类别 名称 专业 单位 工程量表达式 工程量 单价 合价 综合单价 综合合价 取费专业 汇总类别 弃土渣土运输和消纳子目 备注'.split(),
                        complete=True,rows=[dict(row_path_session_only='/0/1/0',values=self.row)])
        self.tree=dict(complete=True,rows=[dict(current=True,path=['测试项目','道路'])])
        self.capture=dict(tables=[self.table],navigation_inventory=dict(trees=[self.tree]),pid=5,created_filetime=7)

    def make(self,kind='2500',edition='BJ2021',encrypt='0',version='7.5000.2.3'):
        with ZipFile(self.path,'w') as z:
            z.writestr('Overview.ini',f'[PrivateData]\nEncrypt={encrypt}\n[General]\nVersion={version}\nGBQFileType={kind}\nRegion=BeiJing\n')
            z.writestr('GSPFiles/Config.ini','ClassificationID='+edition)
            for k in ('Bid','GBQ_4','BidEditorGBQ'):
                z.writestr('GSPFiles/'+k+'.GSP',b'example')

    def test_archive(self):
        self.assertEqual(document_format(self.path)['file_type'],'2500')
        for args in [dict(kind='1000'),dict(edition='BJ2025'),dict(encrypt='1'),dict(version='7.999')]:
            self.make(**args)
            with self.assertRaises(Rejected):
                document_format(self.path)

    def test_scope(self):
        with self.assertRaises(Rejected):
            profile_path(BUDGET_PROFILE)
        p=RuntimeProfile.load(profile_path(BUDGET_PROFILE,allow_budget=True))
        self.assertTrue(p.process_executable.endswith('GYS64.exe'))
        self.assertTrue(exact_project_window(self.window,self.path))
        self.assertFalse(exact_project_window(self.window,self.path.with_suffix('.GPB7')))
        self.assertFalse(exact_project_window(self.window,self.root/'Test2.GBQ7'))
        with self.assertRaises(Rejected):
            unique_window(SimpleNamespace(windows=lambda:[self.window],process=lambda pid:dict(pid=pid,executable='GBE64.exe')),p,self.path)

    def test_unit_and_schema(self):
        self.assertIs(checked_budget(self.capture,'道路'),self.table)
        with self.assertRaises(Rejected):
            checked_budget(self.capture,'其他')
        self.tree['rows'].append(dict(current=False,path=['测试项目','道路','子单位']))
        with self.assertRaises(Rejected):
            checked_budget(self.capture,'道路')
        self.tree['rows'].pop()
        self.table['headers'][4]='另一列'
        with self.assertRaises(Rejected):
            checked_budget(self.capture,'道路')

    def test_read_only_budget_blocked_before_binding(self):
        from gccp_foundation.application.native_bootstrap import bind_open
        original = self.path.stat().st_mode
        self.addCleanup(self.path.chmod, original)
        self.path.chmod(0o444)
        with self.assertRaises(Rejected) as exc:
            bind_open(self.root/'state', self.root/'runtime', self.path, file_sha256(self.path), budget_unit='道路')
        self.assertEqual(exc.exception.code, 'BUDGET_FILE_READ_ONLY')
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_stage(self):
        ctx=SimpleNamespace(pid=5,created_filetime=7)
        meta=dict(budget_unit='道路',budget_source_sha256=file_sha256(self.path),workcopy_path=str(self.path),
                  budget_rows_sha256=budget_rows_sha256(self.capture))
        with patch('gccp_foundation.application.native_readonly.read_open',return_value=dict(capture=self.capture)):
            verify_budget_stage(meta,ctx,self.root,self.capture)
            with self.assertRaises(Rejected):
                verify_budget_stage(meta,ctx,self.root,self.capture,saving=True)
            self.row[6]='33'
            with self.assertRaises(Rejected):
                verify_budget_stage(meta,ctx,self.root,self.capture)
            meta['budget_edited_sha256']=budget_rows_sha256(self.capture)
            verify_budget_stage(meta,ctx,self.root,self.capture,saving=True)
            self.tree['rows'][0]['current']=False
            with self.assertRaises(Rejected):
                verify_budget_stage(meta,ctx,self.root,self.capture,saving=True)

    def test_natural_quantity(self):
        req=dict(value='33',expected='32',quota_code='1-52',quota_name='测试装车',quota_unit='m3',quota_note='')
        check_budget_quantity(self.row,req)
        for i,val in [(1,'换'),(4,'100m2'),(5,'16+16'),(6,'3.2'),(14,'变化'),(0,'1-53'),(2,'新名称')]:
            bad=self.row.copy()
            bad[i]=val
            with self.assertRaises(Rejected):
                check_budget_quantity(bad,req)

    def test_cli_preflight_does_not_bind(self):
        args=['bind','--state',str(self.root/'state'),'--runtime-root',str(self.root/'runtime'),
              '--workcopy',str(self.path),'--expected-sha256',file_sha256(self.path),'--check-only']
        out=StringIO()
        with patch.object(RuntimeProfile,'verify',return_value=[]), \
                patch('gccp_foundation.application.native_readonly.WindowsDesktop') as desktop,redirect_stdout(out):
            desktop.return_value.windows.return_value=[]
            self.assertEqual(main(args),0)
        result=json.loads(out.getvalue())['data']
        self.assertFalse(result['write_ready'])
        self.assertEqual(result['window'],'not_open')
        self.assertEqual(list(self.root.iterdir()),[self.path])
