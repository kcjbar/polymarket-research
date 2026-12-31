"""Independent synthetic money facts; never live fills or receipts."""
from copy import deepcopy
from pathlib import Path
import hashlib
import sqlite3
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from boxoffice_paper_journal import BoxOfficePaperJournal
from fok_reconciliation import FokReconciliation,number


def market(condition='condition',yes=True):
    return [dict(conditionId=condition,closed=True,umaResolutionStatus='resolved',outcomes=['Yes','No'],outcomePrices=['1','0'] if yes else ['0','1'])]


def proof(j):
    s=j.state();a=j.account();orders={}
    for oid,o in s['orders'].items():
        q,debit,_=j.totals(s,o)
        status='cancelled' if not q else 'filled' if q==number(o['quantity']) else 'cancelled_with_fill'
        orders[oid]=dict(exchange_id=o['exchange_id'],trade_ids=list(o['trades']),quantity=str(q),debit=str(debit),status=status)
    return dict(source='synthetic',complete=True,revision=s['revision'],orders=orders,cash=a['cash'],positions=a['positions'])


class MoneyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'journal.db'
        self.j=BoxOfficePaperJournal(self.path,capital='10')

    def tearDown(self):self.j.close();self.tmp.cleanup()

    def prepare(self,**patch):
        args=dict(tick='.001',min_shares='5',fee_rate='.05',additional_cost_cap='.1',source_ref='SYNTHETIC:fixture',order_type='FAK')
        args.update(patch)
        return self.j.prepare_entry('prepare','order','condition','token',[['.9','20']],'5',**args)

    def fill(self,event='fill',trade_id='trade',status='CONFIRMED',**patch):
        args=dict(quantity='5',gross='4.5',fee='.0225',fee_unit='collateral',exchange_id='exchange')
        args.update(patch)
        return self.j.observe_fill(event,'order',trade_id,status,**args)

    def open_filled(self):
        self.assertTrue(self.prepare()['ok']);self.j.response('ack','order','matched','exchange')
        self.assertTrue(self.fill()['ok']);self.assertTrue(self.j.reconcile('proof',proof(self.j))['ok'])

    def request(self,**patch):
        args=dict(cost='.05',source_ref='SYNTHETIC:resolved-fixture');args.update(patch)
        return self.j.redemption_request('request','operation','order',market(),**args)

    def test_prepare_reserves_without_debit_or_position(self):
        self.assertTrue(self.prepare()['ok']);a=self.j.account()
        self.assertEqual(number(a['cash']),10);self.assertEqual(number(a['positions']['token']),0)
        self.assertGreater(number(a['reserved']),number('4.6'));self.assertFalse(a['live_admitted'])

    def test_confirmed_fee_units_and_gross_debit_once(self):
        self.open_filled();a=self.j.account()
        self.assertEqual(number(a['cash']),number('5.4775'));self.assertEqual(number(a['positions']['token']),5)
        self.assertEqual(number(a['reserved']),number('.1'))
        self.assertTrue(self.fill(event='duplicate-channel')['ok'])
        self.assertEqual(a,self.j.account())

    def test_matched_and_mined_not_debited(self):
        self.prepare();self.j.response('ack','order','matched','exchange')
        for phase in ('MATCHED','MINED','RETRYING'):
            self.fill(event=phase,status=phase)
            self.assertEqual(number(self.j.account()['cash']),10)
            self.assertEqual(number(self.j.account()['positions']['token']),0)

    def test_cancel_ack_keeps_reserve_until_reconciliation(self):
        self.prepare();before=self.j.account()['reserved']
        self.j.response('cancel-request','order','cancel_requested','exchange')
        self.j.response('cancel-ack','order','cancelled','exchange')
        self.assertEqual(before,self.j.account()['reserved'])
        self.assertTrue(self.j.reconcile('proof',proof(self.j))['ok'])
        self.assertEqual(number(self.j.account()['reserved']),0)

    def test_partial_late_fill_before_cancel_ack_is_preserved(self):
        self.prepare();self.j.response('ack','order','matched','exchange')
        self.fill(quantity='2',gross='1.8',fee='.009')
        self.j.response('cancel-request','order','cancel_requested','exchange')
        self.fill(event='late-fill',trade_id='late',quantity='1',gross='.9',fee='.0045')
        self.j.response('cancel-ack','order','cancelled','exchange')
        self.assertTrue(self.j.reconcile('proof',proof(self.j))['ok'])
        a=self.j.account();self.assertEqual(number(a['cash']),number('7.2865'))
        self.assertEqual(number(a['positions']['token']),3);self.assertEqual(number(a['reserved']),number('.1'))

    def test_partial_fok_requires_manual_review(self):
        self.prepare(order_type='FOK');self.j.response('ack','order','matched','exchange')
        self.fill(quantity='2',gross='1.8',fee='.009');self.j.response('cancel','order','cancelled','exchange')
        self.assertFalse(self.j.reconcile('proof',proof(self.j))['ok'])
        self.assertTrue(self.j.account()['blocked']);self.assertEqual(number(self.j.account()['positions']['token']),2)

    def test_unknown_units_do_not_become_free_fill(self):
        self.prepare();self.j.response('ack','order','matched','exchange')
        self.assertFalse(self.fill(fee_unit='shares')['ok'])
        self.assertEqual(number(self.j.account()['cash']),10);self.assertTrue(self.j.account()['blocked'])

    def test_unknown_fee_is_not_zero(self):
        self.prepare();self.j.response('ack','order','matched','exchange')
        self.assertFalse(self.fill(fee=None)['ok']);self.assertTrue(self.j.account()['blocked'])

    def test_cash_funding_and_unknown_additional_cost_reject(self):
        self.assertFalse(self.prepare(additional_cost_cap=None)['ok'])
        self.assertEqual(self.j.state()['orders'],{})

    def test_over_budget_observed_fill_is_not_rolled_back(self):
        self.prepare();self.j.response('ack','order','matched','exchange')
        self.assertTrue(self.fill(fee='.2')['ok'])
        self.assertEqual(number(self.j.account()['cash']),number('5.3'))
        self.assertEqual(number(self.j.account()['positions']['token']),5);self.assertTrue(self.j.account()['blocked'])

    def test_pause_stops_new_entries_but_not_existing_fill_or_redemption(self):
        self.prepare();self.j.response('ack','order','matched','exchange')
        self.j.pause_entries('pause','synthetic operator stop')
        self.assertFalse(self.j.prepare_entry('denied-new','other','other-condition','other-token',[['.9','20']],'5',
            tick='.001',min_shares='5',fee_rate='.05',additional_cost_cap='0',source_ref='SYNTHETIC:new')['ok'])
        self.assertEqual(self.j.state()['faults'],[])
        self.assertTrue(self.fill()['ok']);self.assertTrue(self.j.reconcile('proof',proof(self.j))['ok'])
        self.assertTrue(self.j.account()['blocked']);self.assertTrue(self.request()['ok'])
        self.assertTrue(self.j.redemption_confirm('receipt','operation','SYNTHETIC:receipt',received='5',cost='.05')['ok'])
        self.assertEqual(number(self.j.account()['cash']),number('10.4275'))
        self.assertEqual(number(self.j.account()['positions']['token']),0)
        self.assertTrue(self.j.account()['blocked'])

    def test_request_does_not_credit_and_confirmation_once_after_restart(self):
        self.open_filled();before=self.j.account()['cash'];self.assertTrue(self.request()['ok'])
        self.assertEqual(self.j.account()['cash'],before)
        self.j.close();self.j=BoxOfficePaperJournal(self.path)
        self.assertTrue(self.j.redemption_confirm('receipt','operation','SYNTHETIC:receipt',received='5',cost='.05')['ok'])
        after=self.j.account();self.j.close();self.j=BoxOfficePaperJournal(self.path)
        self.assertTrue(self.j.redemption_confirm('receipt-copy','operation','SYNTHETIC:receipt',received='5',cost='.05')['ok'])
        self.assertEqual(after,self.j.account());self.assertEqual(number(after['reserved']),0)

    def test_losing_outcome_returns_no_principal(self):
        self.open_filled()
        self.assertTrue(self.j.redemption_request('request','operation','order',market(yes=False),cost='.05',source_ref='SYNTHETIC:loss')['ok'])
        self.assertTrue(self.j.redemption_confirm('receipt','operation','SYNTHETIC:loss',received='0',cost='.05')['ok'])
        self.assertEqual(number(self.j.account()['cash']),number('5.4275'));self.assertEqual(number(self.j.account()['positions']['token']),0)

    def test_wrong_condition_and_disputed_never_credit(self):
        self.open_filled();response=market('foreign')
        self.assertFalse(self.j.redemption_request('bad','operation','order',response,cost='0',source_ref='SYNTHETIC:bad')['ok'])
        self.assertEqual(self.j.state()['paper_redemptions'],{})

    def test_unknown_redemption_cost_rejects(self):
        self.open_filled();self.assertFalse(self.request(cost=None)['ok'])
        self.assertEqual(self.j.state()['paper_redemptions'],{})

    def test_mismatched_receipt_cannot_credit_expected_money(self):
        self.open_filled();self.request();before=self.j.account()['cash']
        self.assertFalse(self.j.redemption_confirm('bad','operation','SYNTHETIC:bad',received='4',cost='.05')['ok'])
        self.assertEqual(self.j.account()['cash'],before)
        self.assertEqual(self.j.state()['paper_redemptions']['operation']['state'],'pending')

    def test_second_operation_cannot_redeem_same_zero_position(self):
        self.open_filled();self.request();self.j.redemption_confirm('receipt','operation','SYNTHETIC:receipt',received='5',cost='.05')
        self.assertFalse(self.j.redemption_request('again','other-operation','order',market(),cost='0',source_ref='SYNTHETIC:again')['ok'])
        self.assertEqual(number(self.j.account()['cash']),number('10.4275'))

    def test_different_receipt_for_confirmed_operation_does_not_credit_twice(self):
        self.open_filled();self.request();self.j.redemption_confirm('receipt','operation','SYNTHETIC:receipt',received='5',cost='.05')
        self.assertFalse(self.j.redemption_confirm('other','operation','SYNTHETIC:other',received='5',cost='.05')['ok'])
        self.assertEqual(number(self.j.account()['cash']),number('10.4275'))

    def test_redemption_cost_overrun_booked_with_fault(self):
        self.open_filled();self.request()
        self.assertTrue(self.j.redemption_confirm('receipt','operation','SYNTHETIC:receipt',received='5',cost='.2')['ok'])
        self.assertEqual(number(self.j.account()['cash']),number('10.2775'));self.assertTrue(self.j.account()['blocked'])

    def test_unknown_survives_restart_and_late_fill_is_counted(self):
        self.prepare();self.j.response('timeout','order','timeout','exchange')
        before=self.j.account();self.j.close();self.j=BoxOfficePaperJournal(self.path)
        self.assertEqual(before,self.j.account());self.assertTrue(self.fill()['ok'])
        self.assertEqual(number(self.j.account()['positions']['token']),5)

    def test_insufficient_cash_for_second_entry_keeps_first_exit_available(self):
        self.j.close();self.path=Path(self.tmp.name)/'small.db';self.j=BoxOfficePaperJournal(self.path,capital='5')
        self.open_filled()
        result=self.j.prepare_entry('second','second-order','second-condition','second-token',[['.9','20']],'5',
            tick='.001',min_shares='5',fee_rate='.05',additional_cost_cap='.1',source_ref='SYNTHETIC:second')
        self.assertFalse(result['ok']);self.assertEqual(result['error'],'insufficient_available_cash')
        self.assertNotIn('second-order',self.j.state()['orders']);self.assertEqual(self.j.state()['faults'],[])
        self.assertEqual(number(self.j.account()['positions']['token']),5)
        self.assertTrue(self.request()['ok'])

    def test_late_fill_after_reconciled_zero_cancel_reopens_reserve(self):
        self.prepare();self.j.response('cancel','order','cancelled','exchange')
        self.assertTrue(self.j.reconcile('zero-proof',proof(self.j))['ok'])
        self.assertEqual(number(self.j.account()['reserved']),0)
        self.assertTrue(self.fill(quantity='2',gross='1.8',fee='.009')['ok'])
        self.assertTrue(self.j.account()['blocked']);self.assertEqual(number(self.j.account()['positions']['token']),2)
        self.assertGreater(number(self.j.account()['reserved']),number('.1'))
        self.assertTrue(self.j.reconcile('late-proof',proof(self.j))['ok'])
        self.assertEqual(number(self.j.account()['reserved']),number('.1'))

    def test_foreign_or_missing_database_never_reset(self):
        foreign=Path(self.tmp.name)/'foreign.db';r=FokReconciliation(foreign,capital='10');r.close()
        digest=hashlib.sha256(foreign.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError,'foreign_journal'):BoxOfficePaperJournal(foreign)
        self.assertEqual(hashlib.sha256(foreign.read_bytes()).hexdigest(),digest)
        with self.assertRaises(ValueError):BoxOfficePaperJournal(Path(self.tmp.name)/'missing.db')

    def test_no_bypass_of_entry_or_fee_unit_api(self):
        with self.assertRaises(ValueError):self.j.prepare('x','basket',[])
        with self.assertRaises(ValueError):self.j.trade('x','o','t','CONFIRMED')

    def test_sql_restore_keeps_state_and_history(self):
        self.open_filled();self.request();self.j.redemption_confirm('receipt','operation','SYNTHETIC:receipt',received='5',cost='.05')
        c=sqlite3.connect(':memory:');c.executescript('\n'.join(self.j.db.iterdump()))
        self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        for table in ('fok_state','fok_events'):
            self.assertEqual(c.execute('SELECT * FROM '+table+' ORDER BY id').fetchall(),self.j.db.execute('SELECT * FROM '+table+' ORDER BY id').fetchall())
        c.close()


if __name__=='__main__':unittest.main()
