import sys
from pathlib import Path
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from arb_paper_ledger import D, PaperLedger
from replay_arb_paper import min_notional_quantity


def book(asks, bids):
    levels = lambda xs: [dict(price=str(p), size=str(q)) for p, q in xs]
    return dict(asks=levels(asks), bids=levels(bids))


class PaperLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.path = str(Path(self.temp.name) / 'paper.db')
        self.books = dict(A=book([('.007','35.56'),('.01','196.25')],[('.005','20'),('.004','20'),('.003','20'),('.002','566')]),
                          B=book([('.988','29.6'),('.989','116.62')],[('.976','17.1'),('.975','100')]))
        self.legs = [dict(id='A',token='A',qty='110.67',limit='.01',rate='.05'),
                     dict(id='B',token='B',qty='110.67',limit='.989',rate='.05')]
        self.l = PaperLedger(self.path, self.books, capital='250'); self.l.prepare('prepare', self.legs)

    def tearDown(self):
        self.l.db.close(); self.temp.cleanup()

    def test_minimum_notional_uses_deeper_book(self):
        self.assertEqual(min_notional_quantity(self.books['A']['asks'], 1), D('110.67'))
        self.assertLess(D('35.56') * D('.007'), 1)

    def test_reserved_depth_is_not_counted_twice_and_transaction_rolls_back(self):
        before = self.l.state()
        with self.assertRaisesRegex(ValueError, 'depth_already_reserved'):
            self.l.prepare('again', [{**x,'id':x['id']+'2'} for x in self.legs])
        self.assertEqual(self.l.state(), before)

    def test_cancel_request_holds_reserve_and_late_fill_is_accounted(self):
        self.l.fill('first', 'B', '10'); before = self.l.account()['reserved']
        self.l.cancel_request('request', 'B'); self.assertEqual(self.l.account()['reserved'], before)
        self.l.fill('late', 'B', '2'); self.l.cancel_ack('ack', 'B')
        self.assertEqual(self.l.state()['positions']['B'], '12')
        self.assertEqual(self.l.state()['orders']['B']['filled'], '12')
        with self.assertRaisesRegex(ValueError, 'invalid_fill'): self.l.fill('too_late', 'B', '1')

    def test_unknown_survives_restart_without_retry(self):
        self.l.unknown('unknown', 'B'); before = self.l.account()
        self.l.db.close(); self.l = PaperLedger(self.path)
        with self.assertRaisesRegex(ValueError, 'reconciliation_pending'):
            self.l.prepare('retry', [{**x,'id':x['id']+'2'} for x in self.legs])
        self.assertEqual(self.l.account(), before)

    def test_replayed_fill_never_debits_twice(self):
        self.l.fill('fillA', 'A', '110.67'); before = self.l.account()
        self.l.db.close(); self.l = PaperLedger(self.path)
        self.l.fill('fillA', 'A', '110.67'); self.assertEqual(self.l.account(), before)
        with self.assertRaisesRegex(ValueError, 'conflicting_event'): self.l.fill('fillA', 'A', '1')
        self.assertEqual(self.l.account(), before)

    def test_failed_exit_does_not_destroy_positions_or_book(self):
        self.l.fill('fillA', 'A', '110.67'); before = self.l.state()
        with self.assertRaisesRegex(ValueError, 'insufficient_position'): self.l.sell('oversell','A','111','.05')
        self.assertEqual(self.l.state(), before)

    def test_redemption_needs_known_cost_and_confirmed_receipt_once(self):
        self.l.fill('fillA', 'A', '110.67'); self.l.fill('fillB', 'B', '110.67')
        before = self.l.account()
        with self.assertRaisesRegex(ValueError, 'unknown_redemption_cost'):
            self.l.redemption_request('unknown', 'r', dict(A='0',B='1'), None)
        self.assertEqual(self.l.account(), before)
        self.l.redemption_request('request', 'r', dict(A='0',B='1'), '.05')
        self.assertEqual(self.l.account(), before)
        self.l.db.close(); self.l = PaperLedger(self.path)
        self.l.redemption_confirm('confirm', 'r', 'simulated-only')
        self.assertEqual(D(self.l.account()['cash']), D('250.08576'))
        credited = self.l.account(); self.l.db.close(); self.l = PaperLedger(self.path)
        self.l.redemption_confirm('duplicate', 'r', 'simulated-only')
        self.assertEqual(self.l.account(), credited)
        with self.assertRaisesRegex(ValueError, 'redemption_conflict'):
            self.l.redemption_confirm('other_receipt', 'r', 'new-simulated')


if __name__ == '__main__': unittest.main()
