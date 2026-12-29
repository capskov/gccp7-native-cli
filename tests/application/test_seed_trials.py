from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from gccp_foundation.application import native_fee_edit as fee, native_main_append as main


class SeedTrials(TestCase):
    def test_blank_opt_in_requires_verified_transition(self):
        fields=dict(name='new')
        ok=dict(status='observed',callback_on_app_thread=True,business_dispatches=0,
                main_dialog=True,other_modal=False,fields=fields,category='主材',button='m_pBtnInsert',
                initial_type='普通材料',blank_verified=True,initial_code='补充材料001',
                generated_code='补充主材001',main_confirmed=True)
        main.form_ok(ok,fields,0,blank=True)
        with self.assertRaises(main.Rejected):
            main.form_ok(ok,fields,0)
        for change in (dict(main_confirmed=False),dict(blank_verified=False),dict(initial_code='old'),
                       dict(generated_code='补充材料001'),dict(button='replace'),dict(business_dispatches=True)):
            with self.assertRaises(main.Rejected):
                main.form_ok(dict(ok,**change),fields,0,blank=True)

    def test_seed_plan_is_bound_to_the_full_receipt(self):
        with TemporaryDirectory() as folder:
            review=Path(folder)/'review'
            plan=Path(folder)/'plan'
            req=dict(trial_sha256='b'*64,unit=['root'],code='J1',name=fee.EXP_NAMES['J1'],
                     formula=fee.EXP_EXPR,expected='true',value='false')
            path=['root','group','unit']
            amounts={'B':'4'}
            d=dict(sha256=req['trial_sha256'],observations=[dict(path=path)],unit_count=1,
                   fee_capture=dict(investment_review=dict(units={'unit':[]},amounts=amounts),
                                    construction_numeric_match=True),
                   capabilities=dict(write=False),parent=dict(created_filetime=123),
                   business_dispatches=0,save_dispatches=0)
            fingerprint=sha256(json.dumps(d,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            p=dict(schema='LiteCost/seed/1',archive=d['sha256'],inputs=dict(review=fingerprint),
                   matched=False,native_writes=0,items=[1],path=path,observed=amounts,delta='4',
                   formal=False,authorized=False)
            review.write_text(json.dumps(dict(status='ok',data=d)),encoding='utf8')
            for change in (dict(schema='LiteCost/migration-plan/1'),dict(archive='a'*64),dict(matched=True),
                           dict(inputs={'review':'other'}),dict(authorized=True),dict(delta='0'),
                           dict(path=['root','group','second']),dict(observed={'B':'0'}),dict(items=[])):
                plan.write_text(json.dumps(dict(p,**change)),encoding='utf8')
                with self.assertRaises(fee.Rejected):
                    fee.expense_trial(review,plan,req)
