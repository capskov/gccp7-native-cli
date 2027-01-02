"""Read-only evidence contracts for a session interrupted by an automatic save."""
from unittest import TestCase
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from gccp_foundation.application import native_cli as c


def put(p,v):
    p.write_text(json.dumps(v),encoding='utf8')


class SeedReplay(TestCase):
    def test_dependency_preflight(self):
        with patch.dict('sys.modules',{'jsonschema':None}), self.assertRaises(c.Rejected):
            c.require_quota_schema()

    def test_dependency_stop_is_exact(self):
        stop=dict(status='stopped_no_replay',error_type='ModuleNotFoundError',
                  error="No module named 'jsonschema'",mouse_keyboard_inputs=0,save_dispatches=0,ipc_records=['only'])
        self.assertTrue(c.inspect_dependency_stop(stop))
        for changes in (dict(error='other'),dict(job_id='owned'),dict(ipc_records=['a','b']),
                        dict(mouse_keyboard_inputs=1),dict(save_dispatches=1),dict(status='other')):
            self.assertFalse(c.inspect_dependency_stop(dict(stop,**changes)))

    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # Production runtime_config resolves the verified worker path before
        # comparing evidence paths. Match that contract on Windows short TEMP paths.
        self.root=Path(temp.name).resolve(strict=True)
        build=self.root/'build'
        ipc=self.root/'ipc'
        build.mkdir()
        ipc.mkdir()
        self.session=dict(pid=1,created_filetime=42)
        self.result=dict(status='stopped_no_replay',command_id='one',error_type='FoundationError',job_id='job',
                         error='The workcopy file was replaced. Check the original command status before refreshing the binding.',
                         mouse_keyboard_inputs=0,save_dispatches=0,ipc_records=[])
        for i,op in enumerate(('inspect','prepare','open','search','inspect','select','inspect')):
            nonce=f'{i:032x}'
            req=dict(self.session,operation=op,command_id='one',nonce=nonce)
            out=dict(self.session,status='observed',error='',nonce=nonce,business_dispatches=0,callback_on_app_thread=True)
            result=ipc/(nonce+'.result.json')
            put(result,dict(request=req,operation=op,receipt=out,replay_allowed=False))
            put(ipc/(nonce+'.intent.json'),dict(request=req))
            put(build/(nonce+'.json'),out)
            self.result['ipc_records'].append(str(result))
        put(build/'request.json',req)
        put(self.root/'command-result.json',self.result)

    def verify(self):
        return c.verify_guard_records(self.root,self.result,self.session,'id',replaced_before_call=True)

    def test_no_insert_call(self):
        self.assertTrue(self.verify()[1]['stopped_before_insert'])
        with self.assertRaises(c.Rejected):
            c.verify_guard_records(self.root,self.result,self.session,'id')

    def test_orphans_and_stale_requests_block(self):
        for name in ('build/a.native.intent','build/other.json','ipc/extra.intent.json','ipc/extra.result.json'):
            p=self.root/name
            put(p,{})
            with self.subTest(name=name), self.assertRaises(c.Rejected):
                self.verify()
            p.unlink()
        put(self.root/'build/request.json',{})
        with self.assertRaises(c.Rejected):
            self.verify()

    def test_nonzero_receipt_blocks(self):
        file=Path(self.result['ipc_records'][2])
        body=json.loads(file.read_text())
        body['receipt']['business_dispatches']=1
        put(file,body)
        put(self.root/'build'/(body['receipt']['nonce']+'.json'),body['receipt'])
        with self.assertRaises(c.Rejected):
            self.verify()
