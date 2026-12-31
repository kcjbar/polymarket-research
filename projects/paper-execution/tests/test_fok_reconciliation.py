"""Normalized synthetic observations, never live API assertions."""
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from fok_reconciliation import FokReconciliation, number


def synthetic_snapshot(ledger, statuses=None):
    s=ledger.state(); a=ledger.account(); orders={}
    for oid,o in s['orders'].items():
        q,debit,_=ledger.totals(s,o)
        orders[oid]=dict(exchange_id=o['exchange_id'],trade_ids=list(o['trades']),quantity=str(q),debit=str(debit),
            status=(statuses or {}).get(oid,'filled' if q else 'cancelled'))
    return dict(source='synthetic',complete=True,revision=s['revision'],orders=orders,cash=a['cash'],positions=a['positions'])


class FokTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'reconcile.db'
        self.r=FokReconciliation(self.path,capital='100')
        self.legs=[dict(id='a',token='ta',quantity='5',limit='.6',fee_cap='.1')]
        self.assertTrue(self.r.prepare('prepare','basket-a',self.legs)['ok'])

    def tearDown(self):
        self.r.close();self.tmp.cleanup()

    def bind(self):
        self.assertTrue(self.r.response('matched','a','matched','ex-a')['ok'])

    def fill(self,status='CONFIRMED',event='trade',**kwargs):
        data=dict(token='ta',exchange_id='ex-a',quantity='5',gross='2.5',fee='.01')
        data.update(kwargs)
        return self.r.trade(event,'a','trade-a',status,**data)

    def test_matched_and_mined_do_not_credit(self):
        self.bind()
        for status in ('MATCHED','MINED','RETRYING'):
            self.assertTrue(self.fill(status,event=status)['ok'])
            self.assertEqual(number(self.r.account()['cash']),100)
            self.assertEqual(number(self.r.account()['reserved']),number('3.1'))
            self.assertTrue(self.r.account()['blocked'])

    def test_timeout_restart_keeps_reserve_and_cannot_prepare(self):
        self.r.response('timeout','a','timeout')
        before=self.r.account();self.r.close();self.r=FokReconciliation(self.path)
        self.assertEqual(before,self.r.account())
        self.assertFalse(self.r.prepare('second','b',[dict(self.legs[0],id='b',token='tb')])['ok'])
        self.assertEqual(number(self.r.account()['reserved']),number('3.1'))

    def test_cancel_request_and_ack_do_not_release(self):
        self.bind()
        for status in ('cancel_requested','cancelled'):
            self.r.response(status,'a',status,'ex-a')
            self.assertEqual(number(self.r.account()['reserved']),number('3.1'))
        self.assertTrue(self.r.reconcile('proof',synthetic_snapshot(self.r))['ok'])
        self.assertFalse(self.r.account()['blocked'])
        self.assertEqual(number(self.r.account()['reserved']),0)

    def test_rejected_reconciles_zero_with_no_exchange_id(self):
        self.r.response('reject','a','rejected')
        self.assertTrue(self.r.account()['blocked'])
        self.assertTrue(self.r.reconcile('proof',synthetic_snapshot(self.r,{'a':'rejected'}))['ok'])
        self.assertEqual(number(self.r.account()['cash']),100)
        self.assertEqual(number(self.r.account()['reserved']),0)

    def test_confirmed_trade_duplicate_stale_and_restart_debit_once(self):
        self.bind();self.assertTrue(self.fill()['ok'])
        expected=self.r.account()
        self.assertEqual(number(expected['cash']),number('97.49'))
        self.assertEqual(number(expected['positions']['ta']),5)
        self.assertTrue(self.fill()['ok'])
        self.assertTrue(self.fill(event='duplicate-other-event')['ok'])
        self.assertTrue(self.fill('MINED',event='stale')['ok'])
        self.assertEqual(expected,self.r.account())
        self.r.close();self.r=FokReconciliation(self.path)
        self.assertTrue(self.fill(event='duplicate-after-restart')['ok'])
        self.assertEqual(expected,self.r.account())
        self.assertTrue(self.r.reconcile('proof',synthetic_snapshot(self.r))['ok'])
        self.assertFalse(self.r.account()['blocked'])
        self.assertEqual(number(self.r.account()['reserved']),0)

    def test_partial_fok_kept_then_quarantined(self):
        self.bind();self.assertTrue(self.fill(quantity='2',gross='1')['ok'])
        self.assertEqual(number(self.r.account()['positions']['ta']),2)
        self.assertFalse(self.r.reconcile('proof',synthetic_snapshot(self.r))['ok'])
        self.assertTrue(self.r.account()['blocked'])
        self.assertIn('partial_fok_quarantine',str(self.r.account()['faults']))

    def test_late_fill_after_reconciled_cancel_reopens_block(self):
        self.bind();self.r.response('cancel','a','cancelled','ex-a')
        self.r.reconcile('proof',synthetic_snapshot(self.r))
        self.assertFalse(self.r.account()['blocked'])
        self.assertTrue(self.fill()['ok'])
        self.assertTrue(self.r.account()['blocked'])
        self.assertEqual(number(self.r.account()['positions']['ta']),5)

    def test_wrong_identity_and_missing_fee_quarantine(self):
        self.bind()
        self.assertFalse(self.fill(token='foreign')['ok'])
        self.assertFalse(self.fill(event='no-fee',fee=None)['ok'])
        self.assertTrue(self.r.account()['blocked'])
        self.assertEqual(number(self.r.account()['cash']),100)

    def test_conflicting_event_is_durable(self):
        self.bind();self.fill()
        self.assertFalse(self.fill(gross='2.6')['ok'])
        self.r.close();self.r=FokReconciliation(self.path)
        self.assertIn('conflicting_event:trade',self.r.account()['faults'])
        self.assertEqual(self.r.state()['conflicts'][0]['command'][-1]['gross'],'2.6')
        self.assertEqual(number(self.r.account()['cash']),number('97.49'))

    def test_conflicting_trade_under_another_event(self):
        self.bind();self.fill()
        self.assertFalse(self.fill(event='other',gross='2.6')['ok'])
        self.assertIn('conflicting_trade_amounts',str(self.r.account()['faults']))

    def test_budget_breach_is_booked_not_rolled_back(self):
        self.bind();self.assertTrue(self.fill(gross='3.5',fee='.2')['ok'])
        self.assertEqual(number(self.r.account()['cash']),number('96.3'))
        self.assertEqual(number(self.r.account()['positions']['ta']),5)
        self.assertIn('execution_budget_breach:a',self.r.account()['faults'])

    def test_failed_trade_does_not_credit(self):
        self.bind();self.fill('FAILED')
        self.assertEqual(number(self.r.account()['cash']),100)
        self.assertTrue(self.r.reconcile('proof',synthetic_snapshot(self.r))['ok'])
        self.assertFalse(self.r.account()['blocked'])

    def test_overfill_is_preserved_for_manual_reconciliation(self):
        self.bind();self.assertTrue(self.fill(quantity='6',gross='3')['ok'])
        self.assertEqual(number(self.r.account()['positions']['ta']),6)
        self.assertEqual(number(self.r.account()['cash']),number('96.99'))
        self.assertTrue(self.r.account()['blocked'])
        self.assertIn('execution_budget_breach:a',self.r.account()['faults'])

    def test_duplicate_basket_under_alias_blocked(self):
        self.bind();self.fill();self.r.reconcile('proof',synthetic_snapshot(self.r))
        self.assertFalse(self.r.prepare('alias','different-name',[dict(self.legs[0],id='other')])['ok'])
        self.assertEqual(number(self.r.account()['positions']['ta']),5)

    def test_unknown_exchange_status_and_wrong_side_blocked(self):
        self.bind()
        self.assertFalse(self.r.response('new-status','a','surprise','ex-a')['ok'])
        self.assertFalse(self.fill(event='wrong-side',side='SELL')['ok'])
        self.assertTrue(self.r.account()['blocked'])

    def test_known_trade_id_cannot_move_to_wrong_exchange_order(self):
        self.bind()
        self.assertFalse(self.fill(exchange_id='another-exchange-order')['ok'])
        self.assertEqual(number(self.r.account()['cash']),100)

    def test_duplicate_event_cannot_hide_pending_settlement(self):
        self.bind();self.fill('MINED')
        self.assertFalse(self.r.reconcile('proof',synthetic_snapshot(self.r))['ok'])
        self.assertEqual(number(self.r.account()['cash']),100)
        self.assertTrue(self.r.account()['blocked'])

    def test_failed_then_confirmed_books_but_blocks(self):
        self.bind();self.fill('FAILED');self.fill(event='late-confirmation')
        self.assertEqual(number(self.r.account()['cash']),number('97.49'))
        self.assertIn('terminal_trade_conflict',str(self.r.account()['faults']))

    def test_stale_incomplete_and_balance_mismatch_snapshots(self):
        self.bind();self.fill()
        for i,patch in enumerate(({'revision':0},{'complete':False},{'cash':'100'},{'positions':{}})):
            proof=synthetic_snapshot(self.r);proof.update(patch)
            self.assertFalse(self.r.reconcile('bad-proof-'+str(i),proof)['ok'])
        self.assertTrue(self.r.account()['blocked'])
        self.assertGreater(number(self.r.account()['reserved']),0)

    def test_snapshot_cannot_clear_conflict(self):
        self.bind();self.fill();self.fill(event='bad',token='wrong')
        self.assertFalse(self.r.reconcile('proof',synthetic_snapshot(self.r))['ok'])

    def test_missing_database_no_reset_and_foreign_database_untouched(self):
        other=Path(self.tmp.name)/'missing.db'
        with self.assertRaisesRegex(ValueError,'state_missing'):FokReconciliation(other)
        self.assertFalse(other.exists())
        c=sqlite3.connect(other);c.execute('CREATE TABLE unrelated(x)');c.close()
        digest=hashlib.sha256(other.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError,'foreign_database'):FokReconciliation(other,capital='100')
        self.assertEqual(hashlib.sha256(other.read_bytes()).hexdigest(),digest)

    def test_existing_database_no_reinitialization(self):
        with self.assertRaisesRegex(ValueError,'no_reinitialization'):FokReconciliation(self.path,capital='200')
        self.assertEqual(number(self.r.account()['cash']),100)

    def test_sql_restore_state_and_event_history(self):
        self.bind();self.fill()
        restored=sqlite3.connect(':memory:');restored.executescript('\n'.join(self.r.db.iterdump()))
        self.assertEqual(restored.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        self.assertEqual(restored.execute('SELECT * FROM fok_state').fetchall(),self.r.db.execute('SELECT * FROM fok_state').fetchall())
        self.assertEqual(restored.execute('SELECT * FROM fok_events ORDER BY id').fetchall(),self.r.db.execute('SELECT * FROM fok_events ORDER BY id').fetchall())
        restored.close()

    def test_two_and_five_leg_consumers(self):
        for n in (2,5):
            with self.subTest(legs=n):
                path=Path(self.tmp.name)/('legs'+str(n)+'.db')
                r=FokReconciliation(path,capital='100')
                try:
                    legs=[dict(id=str(i),token='t'+str(i),quantity='5',limit='.2',fee_cap='0') for i in range(n)]
                    self.assertTrue(r.prepare('prepare','set',legs)['ok'])
                    for i in range(n):
                        r.response('response'+str(i),str(i),'matched','ex'+str(i))
                        r.trade('trade'+str(i),str(i),'common-batch-trade','CONFIRMED',token='t'+str(i),exchange_id='ex'+str(i),quantity='5',gross='1',fee='0')
                    self.assertTrue(r.reconcile('proof',synthetic_snapshot(r))['ok'])
                    self.assertEqual(number(r.account()['cash']),100-n)
                    self.assertEqual(len(r.account()['positions']),n)
                    self.assertFalse(r.account()['blocked'])
                finally:r.close()


if __name__=='__main__':unittest.main()
