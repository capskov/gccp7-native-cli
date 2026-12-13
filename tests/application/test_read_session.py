from io import BytesIO, StringIO
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from gccp_foundation.application import native_read_session as stream
from gccp_foundation.application.native_cli import Rejected


def frame(value='1', unit='甲'):
    rows = [dict(row_path_session_only=path, depth=path.count('/')-1, values=[code, '定', '名称', '个', '1', value])
            for path, code in [('/0', '1'), ('/0/1', 'A'), ('/0/1/0', 'B'), ('/0/10', 'A')]]
    model = dict(headers=['编码', '类别', '名称', '单位', '工程量表达式', '工程量'], rows=rows,
                 model_id_session_only='m', widget_id_session_only='w', complete=True)
    tree = dict(complete=True, rows=[dict(current=True, path=['工程', unit])])
    return dict(status='observed', tables=[model], navigation_inventory=dict(trees=[tree]))


class SessionTests(TestCase):
    inspect = dict(id='a', op='inspect')
    delta = dict(id='b', op='changes', base='a')

    def setUp(self):
        self.records = []
        self.verify = Mock()
        self.frames = [frame(), frame('2')]
        self.source = Mock()
        self.estimate = Mock()

        def observe(target):
            self.records.append('ipc')
            self.source(target)
            return dict(capture=self.frames.pop(0))

        def open_session(*args, session):
            return session(self.verify, observe, self.records, dict(write=False), self.estimate)

        self.open = self.enterContext(patch.object(stream, 'read_open', side_effect=open_session))

    def run_frames(self, *requests, rc=0):
        source = BytesIO(b''.join(json.dumps(r).encode()+b'\n' for r in requests))
        out = StringIO()
        self.assertEqual(stream.run_session(None, None, None, source, out), rc)
        return [stream.loads(s) for s in out.getvalue().splitlines()]

    def test_one_observer_live_delta_and_exact_snapshot_queries(self):
        frames = self.run_frames(self.inspect, dict(op='query', id='q', base='a', path='/0/1'),
                                 self.delta, dict(op='query', id='p', base='b', code='A'))
        self.open.assert_called_once()
        self.assertEqual(self.verify.call_count, 2)
        self.assertEqual(self.source.call_count, 2)
        a, q, b, p = [r['data'] for r in frames]
        self.assertEqual([a['source'], q['source'], b['source'], p['source']], ['live','snapshot']*2)
        self.assertEqual([r['row_path_session_only'] for r in q['rows']], ['/0/1','/0/1/0'])
        self.assertEqual(p['matches'], 2)
        self.assertEqual(p['ipc_records'], [])
        self.assertEqual(b['changed_cells'], 4)
        self.assertEqual(b['before_sha256'], q['budget_sha256'])
        self.assertEqual(b['budget_sha256'], p['budget_sha256'])
        self.assertEqual(b['calls_remaining'], 46)

    def test_unit_path_is_fully_specified(self):
        self.run_frames(dict(id='a', op='unit-budget', unit_path=['工程','甲']))
        self.source.assert_called_once_with(['工程','甲'])

    def test_changed_unit_stops_without_subsequent_read(self):
        self.frames[1] = frame(unit='乙')
        replies = self.run_frames(self.inspect, self.delta, dict(op='inspect', id='c'), rc=2)
        self.assertEqual(replies[-1]['error']['code'], 'READ_SESSION_VIEW')
        self.assertEqual(len(replies), 2)

    def test_view_or_path_drift_rejected(self):
        for key in ('widget_id_session_only','model_id_session_only'):
            other = frame()
            other['tables'][0][key] = 'changed'
            with self.assertRaises(Rejected):
                stream.changes(frame(), other)
        other = frame()
        other['tables'][0]['rows'].reverse()
        with self.assertRaises(Rejected):
            stream.changes(frame(), other)

    def test_pre_call_host_change_blocks_second_read(self):
        self.verify.side_effect = [None, Rejected('CHANGED','changed')]
        self.assertEqual(self.run_frames(self.inspect, self.delta, rc=2)[-1]['error']['code'], 'CHANGED')
        self.source.assert_called_once()

    def test_estimate_retains_first_latest_and_query_never_navigates(self):
        path=['工程','单项','甲']
        def estimate(base):
            self.records.extend(['ipc']*11)
            return dict(observations=[dict(path=path,budget=frame())])
        self.estimate.side_effect=estimate
        q=dict(op='query',unit_path=path,code='A')
        a,b,c,d,e=self.run_frames(dict(id='a',op='estimate'),dict(id='b',op='estimate',base='a'),
                                  dict(id='c',op='estimate',base='a'),dict(q,id='d',base='a'),
                                  dict(q,id='e',base='b'),rc=2)
        self.assertEqual(self.estimate.call_args_list[1].args[0]['retained_estimates'],['a'])
        self.assertEqual(c['data']['retained_estimates'],['a','c'])
        self.assertEqual(d['data']['matches'],2)
        self.assertEqual(d['data']['ipc_records'],[])
        self.assertEqual(e['error']['code'],'READ_SESSION_BASE')
        self.assertEqual(self.verify.call_count,3)
        self.source.assert_not_called()

    def test_estimate_invalidates_single_view_reference(self):
        self.estimate.return_value=dict(observations=[])
        result=self.run_frames(self.inspect,dict(id='x',op='estimate'),self.delta,rc=2)
        self.assertEqual(result[-1]['error']['code'],'READ_SESSION_BASE')
        self.source.assert_called_once()

    def test_estimate_limit_and_untrusted_options_rejected_before_navigation(self):
        self.records.extend(['ipc']*38)
        for options in ({},{'base':'unknown'},{'state':'external'},{'save':True}):
            self.run_frames(dict(id='a',op='estimate',**options),rc=2)
        self.verify.assert_not_called()
        self.estimate.assert_not_called()

    def test_stale_snapshot_reference_never_silently_refreshes(self):
        frames = self.run_frames(self.inspect, self.delta, dict(id='q', op='query', base='a', code='A'), rc=2)
        self.assertEqual(frames[-1]['error']['code'], 'READ_SESSION_BASE')
        self.assertEqual(self.source.call_count, 2)

    def test_strict_protocol_denies_writes_duplicates_and_extra_fields(self):
        for raw in (b'{"id":"a","op":"save"}', b'{"id":"a","id":"b","op":"inspect"}',
                    b'{"id":"a","op":"inspect","worker":"test"}', b'x'*16385, b'\xff'):
            with self.assertRaises(Rejected):
                stream.request_line(raw, set())
        self.run_frames(self.inspect, self.inspect, rc=2)
        self.source.assert_called_once()

    def test_maximum_calls_and_session_expiry(self):
        self.records.extend(['x']*45)
        self.run_frames(dict(id='a', op='unit-budget', unit_path=['工程','甲']), rc=2)
        with patch.object(stream.time, 'monotonic', side_effect=[0,601]):
            self.run_frames(self.inspect, rc=2)
        self.source.assert_not_called()
