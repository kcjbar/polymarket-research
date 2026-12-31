from decimal import Decimal as D
import hashlib,json,subprocess,sys,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tools'))
from no_paper_journal import NoPaperJournal
from boxoffice_paper_journal import BoxOfficePaperJournal
from test_no_economic_guard import fixtures,NOW,repin
from test_boxoffice_paper_journal import proof

def market(no_wins=True,reversed=False):
    return [dict(conditionId='cond',closed=True,umaResolutionStatus='resolved',
        outcomes=['No','Yes'] if reversed else ['Yes','No'],
        clobTokenIds=['no','yes'] if reversed else ['yes','no'],
        outcomePrices=['1','0'] if no_wins==reversed else ['0','1'])]

class NoMoneyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'no.db'
        self.j=NoPaperJournal(self.path,capital='10',collateral='pUSD')
    def tearDown(self):self.j.close();self.tmp.cleanup()
    def submit(self,event='candidate',cid='case',intent=None,book=None):
        i,b,_=fixtures();return self.j.submit(event,cid,intent or i,book or b,now_ms=NOW)
    def fill(self,event='fill',trade='trade',qty='5',**patch):
        kw=dict(quantity=qty,gross=str(D(qty)*D('.99')),fee='0',fee_unit='pUSD',exchange_id='exchange');kw.update(patch)
        return self.j.observe_fill(event,'NO:case',trade,'CONFIRMED',**kw)
    def filled(self):
        self.assertTrue(self.submit()['ok']);self.j.response('ack','NO:case','matched','exchange')
        self.assertTrue(self.fill()['ok']);self.assertTrue(self.j.reconcile('reconcile',proof(self.j))['ok'])
    def request(self,value=None):
        return self.j.redemption_request('request','operation','NO:case',value or market(),cost='0',source_ref='SYNTHETIC:resolution')
    def test_intent_only_reserves_no_fill_or_debit(self):
        self.submit();a=self.j.account();self.assertEqual(D(a['cash']),10);self.assertEqual(D(a['positions']['no']),0)
        self.assertEqual(D(a['reserved']),D('4.95'));self.assertFalse(a['live_admitted'])
    def test_unknown_probability_persisted_without_order(self):
        i,b,_=fixtures();del i['evidence']['probability'];before=self.j.account()
        self.assertTrue(self.submit(intent=i)['ok']);self.assertEqual(self.j.account(),before)
        self.j.close();self.j=NoPaperJournal(self.path);self.assertEqual(self.j.state()['orders'],{})
        self.assertEqual(self.j.state()['no_candidates']['case']['result']['state'],'WAIT_EVIDENCE')
    def test_duplicate_candidate_delivery_after_restart(self):
        self.submit();before=self.j.account();self.j.close();self.j=NoPaperJournal(self.path)
        self.assertTrue(self.submit('duplicate')['ok']);self.assertEqual(self.j.account(),before);self.assertEqual(len(self.j.state()['orders']),1)
    def test_immutable_candidate_and_no_direct_bypass(self):
        self.submit();i,b,_=fixtures();i['quantity']='6'
        self.assertFalse(self.submit('changed',intent=i)['ok']);self.assertEqual(self.j.state()['faults'],[])
        with self.assertRaises(ValueError):self.j.prepare_entry()
        with self.assertRaises(ValueError):self.j.prepare()
    def test_partial_late_cancel_restart_and_payout(self):
        self.submit();self.j.response('ack','NO:case','matched','exchange');self.fill(qty='2')
        self.j.response('cancel-request','NO:case','cancel_requested','exchange');self.fill('late','late','1')
        self.j.response('cancel-ack','NO:case','cancelled','exchange');self.assertTrue(self.j.reconcile('check',proof(self.j))['ok'])
        self.j.close();self.j=NoPaperJournal(self.path);self.assertEqual(D(self.j.account()['cash']),D('7.03'))
        self.assertTrue(self.request()['ok']);self.assertTrue(self.j.redemption_confirm('receipt','operation','SYNTHETIC:receipt',received='3',cost='0')['ok'])
        self.assertEqual(D(self.j.account()['cash']),D('10.03'));self.assertEqual(D(self.j.account()['positions']['no']),0)
    def test_NO_wins_with_reversed_labels(self):
        self.filled();self.assertTrue(self.request(market(reversed=True))['ok'])
        self.assertTrue(self.j.redemption_confirm('receipt','operation','SYNTHETIC:receipt',received='5',cost='0')['ok'])
        self.assertEqual(D(self.j.account()['cash']),D('10.05'))
    def test_NO_loses_when_YES_wins(self):
        self.filled();self.assertTrue(self.request(market(no_wins=False))['ok'])
        self.assertTrue(self.j.redemption_confirm('receipt','operation','SYNTHETIC:receipt',received='0',cost='0')['ok'])
        self.assertEqual(D(self.j.account()['cash']),D('5.05'));self.assertEqual(D(self.j.account()['positions']['no']),0)
    def test_duplicate_receipt_and_restart_credit_once(self):
        self.filled();self.request();self.j.redemption_confirm('first','operation','SYNTHETIC:r',received='5',cost='0')
        before=self.j.account();self.j.close();self.j=NoPaperJournal(self.path)
        self.assertTrue(self.j.redemption_confirm('repeat','operation','SYNTHETIC:r',received='5',cost='0')['ok'])
        self.assertEqual(self.j.account(),before)
        self.assertFalse(self.j.redemption_request('second','op2','NO:case',market(),cost='0',source_ref='SYNTHETIC:new')['ok'])
        self.assertEqual(D(self.j.account()['cash']),D(before['cash']))
    def test_unknown_fee_unit_keeps_funds_uncredited_and_quarantines(self):
        self.submit();self.j.response('ack','NO:case','matched','exchange');before=self.j.account()['cash']
        self.assertFalse(self.fill(fee_unit='shares')['ok']);self.assertEqual(self.j.account()['cash'],before);self.assertTrue(self.j.account()['blocked'])
    def test_pause_new_entry_does_not_disable_exit(self):
        self.filled();self.j.pause_entries('pause','owner')
        self.submit('other','another');self.assertTrue(self.j.account()['blocked']);self.assertTrue(self.request()['ok'])
        self.assertTrue(self.j.redemption_confirm('receipt','operation','SYNTHETIC:r',received='5',cost='0')['ok'])
    def test_disputed_and_wrong_token_resolution_do_not_pay(self):
        self.filled();value=market();value[0]['umaResolutionStatus']='disputed'
        before=self.j.account()['cash'];self.assertFalse(self.request(value)['ok']);self.assertEqual(self.j.account()['cash'],before)
    def test_wrong_token_resolution_does_not_pay(self):
        self.filled();value=market();value[0]['clobTokenIds']=['no','yes']
        before=self.j.account()['cash'];answer=self.request(value)
        self.assertFalse(answer['ok']);self.assertEqual(answer['error'],'redemption_token_outcome_mismatch')
        self.assertEqual(self.j.account()['cash'],before)
    def test_late_fill_after_reconciled_cancel_reopens_reconciliation(self):
        self.submit();self.j.response('ack','NO:case','matched','exchange');self.fill(qty='2')
        self.j.response('cancel-ack','NO:case','cancelled','exchange');self.assertTrue(self.j.reconcile('first-proof',proof(self.j))['ok'])
        self.assertTrue(self.fill('late','late','1')['ok']);self.assertTrue(self.j.account()['blocked'])
        self.assertEqual(D(self.j.account()['cash']),D('7.03'))
        self.assertTrue(self.j.reconcile('new-proof',proof(self.j))['ok']);self.assertEqual(D(self.j.account()['positions']['no']),3)
    def test_foreign_I024_database_rejected_without_changes(self):
        path=Path(self.tmp.name)/'i024.db';j=BoxOfficePaperJournal(path,capital='10');j.close();before=hashlib.sha256(path.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):NoPaperJournal(path)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),before)
    def test_currency_mismatch_rejected(self):
        self.j.close();other=Path(self.tmp.name)/'other.db';self.j=NoPaperJournal(other,capital='10',collateral='OTHER')
        self.assertTrue(self.submit()['ok']);self.assertEqual(self.j.state()['orders'],{})
        self.assertEqual(self.j.state()['no_candidates']['case']['result']['reason'],'account_collateral_mismatch')
    def test_crash_before_commit_does_not_split_candidate_and_intent(self):
        self.j.close();i,b,_=fixtures()
        code="""import os,sys,json
sys.path.insert(0,sys.argv[1])
from no_paper_journal import NoPaperJournal
j=NoPaperJournal(sys.argv[2])
def crash(sql):
 if sql.startswith('UPDATE fok_state'):os._exit(75)
j.db.set_trace_callback(crash)
j.submit('crash','case',json.loads(sys.argv[3]),json.loads(sys.argv[4]),now_ms=2000000)
"""
        p=subprocess.run([sys.executable,'-c',code,str(ROOT/'tools'),str(self.path),json.dumps(i),json.dumps(b)],capture_output=True,timeout=10)
        self.j=NoPaperJournal(self.path);self.assertEqual(p.returncode,75,p.stderr)
        self.assertEqual(self.j.state()['orders'],{});self.assertEqual(self.j.state().get('no_candidates',{}),{})
        self.assertTrue(self.submit('crash')['ok']);self.assertEqual(len(self.j.state()['orders']),1)

if __name__=='__main__':unittest.main()
