from copy import deepcopy
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from partial_pair_recovery import compare

def fixture():
    legs=[dict(token='1',rate='0'),dict(token='2',rate='0')]
    books={t:dict(min_order_size='.01',tick_size='.01',asks=[dict(price=p,size='100')],bids=[dict(price=b,size='100')]) for t,p,b in [('1','.4','.3'),('2','.5','.4')]}
    return legs,books,{'1':5000000,'2':0},-2100000,10000000

class PartialRecoveryTests(unittest.TestCase):
    def run_compare(self,*args,**kw):
        options=dict(statuses_confirmed=True,other_cost_units=0,per_order_extra_units=0,failure_allowance_units=0,reference_target_units=5000000);options.update(kw)
        return compare(*(args or fixture()),**options)
    def test_already_paid_fees_are_not_forgotten_or_doubled(self):
        r=self.run_compare()['restore_reference'];self.assertEqual(r['cash_change_units'],-4600000);self.assertEqual(r['conditional_net_units'],400000)
    def test_exit_accounts_for_loss_and_does_not_credit_payout(self):
        r=self.run_compare();self.assertEqual(r['exit']['conditional_net_units'],-600000);self.assertTrue(r['exit']['fully_exited']);self.assertEqual(r['credited_payout_units'],0)
    def test_unknown_costs_prevent_selection_and_funding_claim(self):
        r=self.run_compare(other_cost_units=None);self.assertEqual(r['state'],'WAIT_COSTS_OR_RISK');self.assertIsNone(r['selected']);self.assertIsNone(r['best_conditional']['funded_without_future_sale_proceeds'])
    def test_unknown_status_prevents_replacement(self):
        r=self.run_compare(statuses_confirmed=False);self.assertEqual(r['state'],'WAIT_STATUS');self.assertIsNone(r['selected'])
    def test_missing_risk_and_missing_per_order_cost_are_unknown(self):
        for kw in [dict(failure_allowance_units=None),dict(per_order_extra_units=None)]:self.assertIsNone(self.run_compare(**kw)['selected'])
    def test_exact_zero_edge_fails_and_one_unit_passes(self):
        args=list(fixture());args[4]=2500000
        self.assertFalse(self.run_compare(*args,other_cost_units=400000)['restore_reference']['positive_conditional_candidate'])
        # The quote is positive, but must also have enough cash to fund extra expenses.
        args[4]=3000000
        r=self.run_compare(*args,other_cost_units=399999)['restore_reference'];self.assertEqual(r['conditional_net_units'],1);self.assertTrue(r['positive_conditional_candidate'])
    def test_per_order_expenses_and_loss_allowance_are_counted(self):
        r=self.run_compare(other_cost_units=50000,per_order_extra_units=100000,failure_allowance_units=20000)['restore_reference'];self.assertEqual(r['conditional_net_units'],230000)
    def test_small_buy_notional_is_rejected(self):
        legs,books,pos,cash,free=fixture();books['2']['asks'][0]['price']='.1'
        r=self.run_compare(legs,books,pos,cash,free);self.assertEqual(r['restore_reference_rejection'],'buy_notional_below_one');self.assertIsNone(r['restore_reference'])
        books['2']['asks']=[dict(price='.1',size='4'),dict(price='.25',size='100')]
        r=self.run_compare(legs,books,pos,cash,free)['restore_reference'];self.assertIsNotNone(r)
        self.assertEqual(r['actions'][0]['gross_units'],650000);self.assertEqual(r['actions'][0]['limit_notional_units'],1250000)
        r=self.run_compare(legs,books,pos,cash,1000000)['restore_reference'];self.assertFalse(r['funded_without_future_sale_proceeds'])
    def test_book_minimum_size_is_enforced(self):
        legs,books,pos,cash,free=fixture();books['2']['min_order_size']='6'
        self.assertEqual(self.run_compare(legs,books,pos,cash,free)['restore_reference_rejection'],'size_grid_or_minimum')
    def test_dust_is_not_rounded_away_on_exit(self):
        legs,books,pos,cash,free=fixture();pos['1']=5005000;r=self.run_compare(legs,books,pos,cash,free)
        self.assertEqual(r['exit']['positions_units']['1'],5000);self.assertFalse(r['exit']['fully_exited'])
    def test_empty_exit_depth_is_not_zero_loss(self):
        legs,books,pos,cash,free=fixture();books['1']['bids']=[]
        r=self.run_compare(legs,books,pos,cash,free);self.assertIsNone(r['exit'])
    def test_no_buy_funding_from_hypothetical_sale(self):
        legs,books,pos,cash,free=fixture();pos['2']=10000000
        r=self.run_compare(legs,books,pos,cash,0,reference_target_units=7500000)['restore_reference'];self.assertTrue(any(a['side']=='SELL' for a in r['actions']));self.assertFalse(r['funded_without_future_sale_proceeds']);self.assertFalse(r['positive_conditional_candidate'])
    def test_input_books_are_not_consumed_twice(self):
        args=fixture();before=deepcopy(args);a=self.run_compare(*args);b=self.run_compare(*args);self.assertEqual(a,b);self.assertEqual(args,before)
    def test_invalid_cost_and_ambiguous_status_rejected(self):
        with self.assertRaises(ValueError):self.run_compare(other_cost_units=-1)
        with self.assertRaises(ValueError):self.run_compare(statuses_confirmed=None)
    def test_invalid_tick_does_not_create_template(self):
        legs,books,pos,cash,free=fixture();books['2']['tick_size']='.03'
        r=self.run_compare(legs,books,pos,cash,free);self.assertEqual(r['restore_reference_rejection'],'invalid_limit_tick')
    def test_untradeable_dust_can_always_be_held_without_faking_exit(self):
        legs,books,pos,cash,free=fixture();pos={'1':1000000,'2':0}
        for book in books.values():book['min_order_size']='5';book['asks']=[];book['bids']=[]
        r=self.run_compare(legs,books,pos,-400000,0);self.assertIsNone(r['exit']);self.assertIsNone(r['selected']);self.assertEqual(r['best_conditional']['kind'],'HOLD_EXISTING');self.assertEqual(r['best_conditional']['positions_units'],pos)

if __name__=='__main__':unittest.main()
