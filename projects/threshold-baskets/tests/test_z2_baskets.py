import sys
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from audit_z2_baskets import summarize, technical_size_ok
from check_z2_raw_cases import gross_pnl


class BasketAuditTests(unittest.TestCase):
    def test_first_signal_does_not_choose_later_best(self):
        points=[dict(event='a',t_us=2*86400e6,pnl=4),
                dict(event='a',t_us=86400e6,pnl=1),
                dict(event='b',t_us=3*86400e6,pnl=2)]
        result=summarize(points,10)
        self.assertEqual(result['best_sum'],6)
        self.assertEqual(result['first_sum'],3)
        self.assertEqual(result['first_per_full_day'],.3)
        self.assertEqual(result['best_per_positive_day'],3)
        self.assertEqual(result['events'],2)

    def test_cap_can_invalidate_per_leg_notional(self):
        self.assertFalse(technical_size_ok(1000,.001))
        self.assertTrue(technical_size_ok(1000,.001,cap=1000))

    def test_technical_size_not_economic_threshold(self):
        self.assertTrue(technical_size_ok(5,.2))
        self.assertFalse(technical_size_ok(4.99,.9))
        self.assertFalse(technical_size_ok(100,0))
        self.assertFalse(technical_size_ok(None,.2))

    def test_no_repeated_spending_for_same_event(self):
        result=summarize([dict(event='a',t_us=1,pnl=.01),
                          dict(event='a',t_us=2,pnl=.01)],1)
        self.assertEqual(result['best_sum'],.01)
        self.assertEqual(result['first_sum'],.01)

    def test_yes_purchase_does_not_require_an_unrelated_bid(self):
        legs=[dict(ask=.2,ask_sz=10,bid=None,bid_sz=None),
              dict(ask=.3,ask_sz=20,bid=.1,bid_sz=2)]
        self.assertEqual(gross_pnl(legs,True),'5.0')
        self.assertIsNone(gross_pnl(legs,False))

    def test_all_no_payout_is_n_minus_one(self):
        legs=[dict(bid=.4,bid_sz=10)]*3
        self.assertEqual(gross_pnl(legs,False),'2.0')


if __name__=='__main__':unittest.main()
