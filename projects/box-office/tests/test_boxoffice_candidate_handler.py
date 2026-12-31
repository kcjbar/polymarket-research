from copy import deepcopy
from decimal import Decimal as D
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from boxoffice_candidate_handler import BoxOfficeCandidateHandler, evaluate, fingerprint

NOW=2000000

def candidate(price='.99',p='1'):
    c=dict(condition_id='condition',token='token',quantity='5',asks=[[price,'20']],margin='0',
        source_observation=dict(film='Fixture Film',source='BoxOfficeMojo',start='2026-11-20',end='2026-11-22',is_estimate=True),
        times=dict(signal_ms=NOW-1000,request_ms=NOW-500,received_ms=NOW-100,server_ms=NOW-100),evidence={})
    common=dict(condition_id='condition',token='token',asof_ms=NOW-2000,expires_ms=NOW+1000)
    bodies=dict(rules=dict(film='Fixture Film',period=dict(start='2026-11-20',end='2026-11-22'),primary_source='TheNumbers',full_text='Synthetic YES pays 1, including the lower boundary; final primary result, fallback stated.',
        source_semantics='Synthetic final primary result, named fallback, complete boundary convention',binary_yes_payout='1',outcome='YES'),
        venue=dict(tick='.001',min_shares='5'),
        fees=dict(rate='0',unit='collateral',formula='q*r*p*(1-p)',rounding='per_consumed_level_half_up_0.00001'),
        probability=dict(p_yes=p,method='calibrated_model',basis='SYNTHETIC:declared scenario, not a real calibration',signal_ms=NOW-1000),
        costs=dict(cap='0',scope='all_applicable_entry_hold_exit_redemption_costs'))
    for k,v in bodies.items():
        body=dict(common,**v)
        if k=='probability':body['rules_sha256']=c['evidence']['rules']['sha256']
        c['evidence'][k]=dict(body=body,sha256=fingerprint(body),observed_ms=NOW-1500,
            source_ref='SYNTHETIC:'+k,review_ref='SYNTHETIC:review:'+k)
    return c

def repin(c,kind):
    c['evidence'][kind]['sha256']=fingerprint(c['evidence'][kind]['body'])

def proof(j):
    s=j.state();a=j.account();orders={}
    for oid,o in s['orders'].items():
        q,debit,_=j.totals(s,o)
        orders[oid]=dict(exchange_id=o['exchange_id'],trade_ids=list(o['trades']),quantity=str(q),debit=str(debit),
            status='cancelled' if not q else 'filled' if q==D(o['quantity']) else 'cancelled_with_fill')
    return dict(source='synthetic',complete=True,revision=s['revision'],orders=orders,cash=a['cash'],positions=a['positions'])

class GateTests(unittest.TestCase):
    def test_high_price_and_zero_margin_allowed_to_assessment(self):
        r=evaluate(candidate('.999'),NOW)
        self.assertEqual(r['state'],'READY_PAPER');self.assertEqual(D(r['expected_net']),D('.005'))
        self.assertFalse(r['live_admitted']);self.assertEqual(r['actual_orders'],0)

    def test_any_plus_zero_and_negative_are_distinct(self):
        for p,state in [('.990000001','READY_PAPER'),('.99','REJECT_NONPOSITIVE_NET'),('.98','REJECT_NONPOSITIVE_NET')]:
            with self.subTest(p=p):self.assertEqual(evaluate(candidate(p=p),NOW)['state'],state)

    def test_each_missing_proof_is_wait_not_free_or_certain(self):
        for k in candidate()['evidence']:
            c=candidate();del c['evidence'][k]
            r=evaluate(c,NOW);self.assertEqual(r['state'],'WAIT_EVIDENCE');self.assertIsNone(r['expected_net'])

    def test_missing_cost_or_probability_is_not_zero(self):
        for kind,field in [('probability','p_yes'),('costs','cap'),('fees','rate')]:
            c=candidate();c['evidence'][kind]['body'][field]=None;repin(c,kind)
            r=evaluate(c,NOW);self.assertEqual(r['state'],'WAIT_EVIDENCE');self.assertIsNone(r['expected_net'])

    def test_hash_identity_and_unreviewed_proof_rejected(self):
        for patch in ['hash','identity','review']:
            c=candidate()
            if patch=='hash':c['evidence']['venue']['body']['tick']='.01'
            elif patch=='identity':c['evidence']['venue']['body']['token']='other';repin(c,'venue')
            else:c['evidence']['venue']['review_ref']=''
            self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')

    def test_request_missing_before_signal_or_expired_rejected(self):
        for key,value in [('request_ms',None),('request_ms',NOW-2000),('request_ms',NOW+1),('received_ms',NOW+1)]:
            c=candidate();c['times'][key]=value
            self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')
        c=candidate();c['times'].update(signal_ms=NOW-20000,request_ms=NOW-15000)
        self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')

    def test_later_probability_and_changed_rules_rejected(self):
        c=candidate();c['evidence']['probability']['observed_ms']=NOW+1
        self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')
        c=candidate();c['evidence']['rules']['body']['full_text']='different';repin(c,'rules')
        self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')

    def test_unknown_fee_units_and_rounding_rejected(self):
        for field,value in [('unit','shares'),('rounding','unknown'),('formula','unknown')]:
            c=candidate();c['evidence']['fees']['body'][field]=value;repin(c,'fees')
            self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')

    def test_depth_and_actual_venue_minimum_matter(self):
        c=candidate();c['asks']=[['.99','2']]
        self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')
        c=candidate();c['evidence']['venue']['body']['min_shares']='6';repin(c,'venue')
        self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')

class DurableTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'paper.db'
        self.j=BoxOfficeCandidateHandler(self.path,capital='10')

    def tearDown(self):self.j.close();self.tmp.cleanup()

    def submit(self,c=None,event='candidate',cid='case'):
        return self.j.submit_candidate(event,cid,c or candidate(),decision_ms=NOW)

    def test_pending_survives_restart_without_cash_or_order_change(self):
        c=candidate();c['times']['request_ms']=None;before=self.j.account()
        self.assertTrue(self.submit(c)['ok']);self.j.close();self.j=BoxOfficeCandidateHandler(self.path)
        self.assertEqual(before,self.j.account());self.assertEqual(self.j.state()['orders'],{})
        self.assertEqual(self.j.state()['candidate_records']['case']['assessment']['state'],'WAIT_EVIDENCE')

    def test_duplicate_after_restart_and_no_direct_entry(self):
        self.assertTrue(self.submit()['ok']);before=self.j.account()
        self.j.close();self.j=BoxOfficeCandidateHandler(self.path)
        self.assertTrue(self.submit(event='another-delivery')['ok'])
        self.assertEqual(len(self.j.state()['orders']),1);self.assertEqual(before,self.j.account())
        with self.assertRaisesRegex(ValueError,'no_direct_entry'):self.j.prepare_entry()

    def test_candidate_cannot_silently_replace_depth_or_proof(self):
        self.submit();c=candidate();c['asks']=[['.1','20']]
        self.assertFalse(self.submit(c,event='changed')['ok']);self.assertEqual(len(self.j.state()['orders']),1)
        self.assertEqual(self.j.state()['faults'],[])

    def test_pending_evidence_never_creates_order_after_restart_retry(self):
        c=candidate();del c['evidence']['probability']
        self.assertTrue(self.submit(c)['ok']);self.j.close();self.j=BoxOfficeCandidateHandler(self.path)
        self.assertTrue(self.submit(c,event='retry')['ok']);self.assertEqual(self.j.state()['orders'],{})
        self.assertEqual(self.j.state()['faults'],[])

    def test_pause_records_candidate_without_preventing_existing_exit(self):
        self.j.pause_entries('pause','owner pause');self.assertTrue(self.submit()['ok'])
        self.assertEqual(self.j.state()['orders'],{})
        self.assertEqual(self.j.state()['candidate_records']['case']['assessment']['state'],'WAIT_ACCOUNT')
        self.assertEqual(self.j.state()['faults'],[])

    def test_partial_late_fill_and_redemption_after_restart(self):
        self.submit();oid='I024:case';self.j.response('ack',oid,'matched','exchange')
        for event,trade,qty in [('partial','trade','2'),('late','late-trade','1')]:
            self.assertTrue(self.j.observe_fill(event,oid,trade,'CONFIRMED',quantity=qty,gross=str(D(qty)*D('.99')),
                fee='0',fee_unit='collateral',exchange_id='exchange')['ok'])
            if event=='partial':self.j.response('cancel-request',oid,'cancel_requested','exchange')
        self.j.response('cancel-ack',oid,'cancelled','exchange')
        self.assertTrue(self.j.reconcile('reconcile',proof(self.j))['ok'])
        self.j.close();self.j=BoxOfficeCandidateHandler(self.path)
        self.assertEqual(D(self.j.account()['cash']),D('7.03'));self.assertEqual(D(self.j.account()['positions']['token']),3)
        self.j.pause_entries('pause','test pause')
        market=[dict(conditionId='condition',closed=True,umaResolutionStatus='resolved',outcomes=['Yes','No'],outcomePrices=['1','0'])]
        self.assertTrue(self.j.redemption_request('request','op',oid,market,cost='0',source_ref='SYNTHETIC:resolution')['ok'])
        self.assertTrue(self.j.redemption_confirm('receipt','op','SYNTHETIC:receipt',received='3',cost='0')['ok'])
        self.assertEqual(D(self.j.account()['cash']),D('10.03'))
        self.assertEqual(D(self.j.account()['positions']['token']),0)
        self.assertTrue(self.j.account()['blocked'])

    def test_crash_before_commit_leaves_neither_intent_nor_candidate(self):
        self.j.close()
        code="""import os,sys,json
sys.path.insert(0,sys.argv[1])
from boxoffice_candidate_handler import BoxOfficeCandidateHandler
j=BoxOfficeCandidateHandler(sys.argv[2])
def crash(sql):
 if sql.startswith('UPDATE fok_state'):os._exit(75)
j.db.set_trace_callback(crash)
j.submit_candidate('crash','case',json.loads(sys.argv[3]),decision_ms=2000000)
"""
        p=subprocess.run([sys.executable,'-c',code,str(ROOT/'tools'),str(self.path),json.dumps(candidate())],capture_output=True,timeout=10)
        self.j=BoxOfficeCandidateHandler(self.path)
        self.assertEqual(p.returncode,75,p.stderr)
        self.assertEqual(self.j.state()['orders'],{});self.assertNotIn('case',self.j.state().get('candidate_records',{}))
        self.assertTrue(self.submit()['ok']);self.assertEqual(len(self.j.state()['orders']),1)

if __name__=='__main__':unittest.main()
