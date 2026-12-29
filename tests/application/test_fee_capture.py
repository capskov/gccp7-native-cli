from types import SimpleNamespace as NS
from unittest import TestCase

from gccp_foundation.application.native_fee_capture import collect, measure_context
from gccp_foundation.application.native_transfer_evidence import compare_columns,profile_observation
from gccp_foundation.application.native_measure_edit import HEADERS, TRIAL_HEADERS
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_handoff_preflight import fee_transfer
from test_investment_review import fixture

UNIT=['工程','甲','单位1']


def frame(tab, count=3):
    return dict(status='observed',callback_on_app_thread=True,business_dispatches=0,active_menu_actions=[],
                pid=12,created_filetime='200',tables=[],navigation_inventory=dict(
                    trees=[dict(complete=True,rows=[dict(path=UNIT[:k],current=k==count) for k in (1,2,3)])],
                    tabs=[dict(enabled=True,text=tab,current=True)],actions=[]))


def measures(wide=False):
    m=frame('措施项目')
    head=TRIAL_HEADERS if wide else HEADERS
    rows=[]
    for path,name in [('/0','措施项目'),('/0/0','安全生产标准化措施费'),('/0/1','其他总价措施')]:
        v=['']*len(head)
        v[2],v[8]=name,'100'
        if wide:
            v[11]='100'
            if path!='/0':v[14]='市政工程'
        rows.append(dict(row_path_session_only=path,depth=path.count('/')-1,values=v))
    m['tables']=[dict(complete=True,headers=head,rows=rows,root_rows=1,
                      current=dict(verified=True,row_path_session_only='/0/1',values=rows[-1]['values']))]
    m['navigation_inventory']['actions']=[
        dict(name='Measure_InsertMeasureItem',text='插入措施项',enabled=True,owner_class='GBEMeasureGridFrame')]
    return m


def setup():
    b=frame('预算书')
    p=frame('概算汇总',1)
    p['navigation_inventory']['tabs'].append(dict(enabled=True,text='建设其他费',current=False))
    other=frame('建设其他费',1)
    other['tables']=[dict(complete=True,rows=[{}])]
    f,fmt=fixture()
    rows=f['tables'][0]['rows']
    del rows[2]
    rows[1]['values'][5]=rows[1]['values'][9]='100'
    rows[2]['row_path_session_only']='/0/1'
    root=frame('概算汇总',1)
    root['tables']=f['tables']
    result=dict(observations=[dict(path=UNIT,budget=b)],review=dict(project_amount='100'),
                amount_scopes=dict(parent_rows_match=True))
    sequence=[measures(),p,other,root,b]
    calls=[]
    def call(op,expected_target):
        calls.append((op,expected_target))
        return dict(frame(''),selected_tab=expected_target['tab'],selected_path=expected_target['unit_path'],
                    application_selection_changed=True)
    def observe(path):
        return dict(capture=sequence.pop(0))
    args=(NS(call=call,records=calls),observe,lambda:None,NS(pid=12,created_filetime='200'),fmt,result)
    return args,sequence,calls


class CaptureTests(TestCase):
    def test_one_read_only_collection(self):
        args,views,calls=setup()
        output=collect(*args)
        self.assertFalse(views)
        self.assertEqual([c[0] for c in calls],['read.navigate']*4)
        self.assertEqual([c[1]['tab'] for c in calls],['措施项目','','建设其他费','概算汇总'])
        self.assertTrue(output['restored_budget_verified'])
        self.assertTrue(output['construction_numeric_match'])
        self.assertFalse(output['other_detail_verified'])
        self.assertFalse(output['measure_context']['authorizes_insert'])
        self.assertTrue(output['measure_context']['selected_in_other'])

    def test_two_siblings_and_untrusted_variants(self):
        import copy
        for case in ('valid','duplicate','different_parent','stale','wrong_view','dispatch','missing','changed','columns','same_sum','duplicate_leaf'):
            args,views,calls=setup()
            path = UNIT[:2]+['单位2']
            b = args[-1]['observations'][0]['budget']
            for v in (b, views[0]):
                v['navigation_inventory']['trees'][0]['rows'].append(dict(path=path,current=False))
            second,detail=copy.deepcopy((b,views[0]))
            for v in (second,detail):
                for r in v['navigation_inventory']['trees'][0]['rows']:
                    r['current']=r['path']==path
            root=views[3]['tables'][0]['rows']
            leaves = [copy.deepcopy(root[1]) for _ in range(2)]
            for i,leaf in enumerate(leaves):
                leaf.update(depth=2,row_path_session_only=f'/0/0/{i}')
                v=leaf['values']
                v[2],v[5],v[9]=[UNIT,path][i][-1],str(40+20*i),str(40+20*i)
            root[2:2]=leaves
            args[-1]['review']['units']=[dict(path=UNIT,amount='40'),dict(path=path,amount='60')]
            obs=dict(path=path,budget=copy.deepcopy(second))
            args[-1]['observations'].append(obs)
            views[1:1]=[second,detail]
            if case=='duplicate': obs['path']=UNIT
            if case=='different_parent': obs['path']=['工程','乙','单位2']
            if case=='stale': detail['created_filetime']='300'
            if case=='dispatch': detail['business_dispatches']=1
            if case=='wrong_view': detail['navigation_inventory']['tabs'][0]['current']=False
            if case=='missing': second['navigation_inventory']['trees'][0]['rows'].pop(2)
            if case=='changed': second['tables']=detail['tables']
            if case=='columns': leaves[0]['values'][5:7]=['0','40']
            if case=='same_sum':
                for leaf in leaves:
                    leaf['values'][5]=leaf['values'][9]='50'
            if case=='duplicate_leaf': leaves[1]['values'][2]=UNIT[-1]
            with self.subTest(case=case):
                if case != 'valid':
                    with self.assertRaises(Rejected):
                        collect(*args)
                else:
                    output=collect(*args)
                    self.assertFalse(views)
                    self.assertEqual(output['sibling_measures'][0]['path'],path)
                    self.assertEqual(output['sibling_measures'][0]['measures'],detail)
                    self.assertTrue(output['construction_numeric_match'])
                    self.assertFalse(output['source_equivalence_certified'])
                    self.assertEqual(len(calls),5)

    def test_ambiguous_and_stale_captures(self):
        for case in ('identity','actions','tabs','dispatch','table','budget','capacity'):
            args,views,calls=setup()
            if case=='identity': views[0]['pid']=4
            if case=='actions': views[0]['navigation_inventory']['actions']*=2
            if case=='tabs': views[1]['navigation_inventory']['tabs']*=2
            if case=='dispatch': views[2]['business_dispatches']=1
            if case=='table': views[2]['tables']=[]
            if case=='budget': views[-1]=frame('措施项目')
            if case=='capacity': calls.extend([None]*40)
            with self.subTest(case=case),self.assertRaises(Rejected):
                collect(*args)

    def test_no_promotion_of_action_availability(self):
        x=measures()
        x['tables'][0]['current']['verified']=False
        c=measure_context(x)
        self.assertFalse(c['selected_in_other'])
        self.assertFalse(c['authorizes_insert'])

    def test_columns_and_profile_loss(self):
        wide=dict(measures(True),created_filetime='100')
        narrow=measures()
        diff=compare_columns(wide,narrow)
        self.assertEqual(len(diff['blank_profiles']),2)
        self.assertFalse(diff['professional_approval'])
        self.assertFalse(diff['all_common_fields_equal'])
        self.assertFalse(diff['unexplained'])
        narrow['tables'][0]['rows'][1]['values'][8]='101'
        self.assertEqual(compare_columns(wide,narrow)['unexplained'][0]['field'],'合价')
        wide['tables'][0]['rows'][1]['values'][11]='101'
        with self.assertRaises(Rejected): compare_columns(wide,narrow)

    def test_target_hash_before_open(self):
        for params in ((None,None,None,None),('file','bad',None,None),('file','a'*64,'file',None)):
            with self.assertRaises(Rejected):
                fee_transfer('handoff','work.lcwork','f'*64,*params)


    def test_incomplete_measure_paths_do_not_prove_a_profile(self):
        with self.assertRaises(Rejected):
            profile_observation(measures(),dict(family='安装工程'))
