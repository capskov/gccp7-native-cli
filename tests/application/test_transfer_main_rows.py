from copy import deepcopy
from decimal import Decimal as D
from types import SimpleNamespace as NS
from unittest import TestCase
from gccp_foundation.application.native_cli import Rejected
from gccp_foundation.application.native_transfer_evidence import check_budget, BUDGET


def fixture():
    group=dict(name='整个项目',path='0')
    item=dict(group=0,code='Q',source_code='Q',name='安装',unit='个',qty=D(2))
    main=dict(category=5,name='阀门',unit='个',code='M',price=D(50))
    link=dict(item=1,resource=1,usage=D(1),fixed=False,factor_expr=None)
    calc=dict(groups={0:{200:D(20),205:D(100)}},items={1:dict(base=D(20),rate=D(10),total=D(120))},
              links={1:dict(amount=D(100))})
    unit=NS(data=dict(groups={0:group},items={1:item},resources={1:main}),
            model=dict(links={1:link}),baseline=NS(calc=calc,quantities={1:D(2)}))
    def row(depth,*fields):
        return dict(depth=depth,row_path_session_only='/0'*(depth+1),values=list(fields)+['']*4)
    rows=[row(0,'','','整个项目','','','','0','','20'),
          row(1,'Q','定','安装','个','2','0','2','10','20'),
          row(2,'M','主','阀门','个','','1','2','50','100')]
    return dict(tables=[dict(complete=True,root_rows=1,headers=BUDGET,rows=rows)]),unit


class MainRows(TestCase):
    def test_base_and_main_are_separate(self):
        frame,unit=fixture()
        self.assertEqual(check_budget(frame,unit),3)
        for i,j,replacement in [(0,8,'120'),(1,8,'120'),(1,1,'补'),(1,12,'other'),
                                (2,1,'材'),(2,0,'M@2'),(2,5,'0.5'),(2,6,'1'),(2,7,'100'),(2,8,'0')]:
            bad=deepcopy(frame)
            bad['tables'][0]['rows'][i]['values'][j]=replacement
            with self.assertRaises(Rejected):
                check_budget(bad,unit)
        unit.baseline.calc['links'][1]['amount']=D('100.004')
        with self.assertRaises(Rejected):
            check_budget(frame,unit)
        unit.baseline.calc['links'][1]['amount']=D('100')
        frame['tables'][0]['rows'].pop()
        with self.assertRaises(Rejected):
            check_budget(frame,unit)
