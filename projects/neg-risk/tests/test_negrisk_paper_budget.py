import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from arb_paper_ledger import D,PaperLedger


def book(levels):
    return dict(asks=[dict(price=str(p),size=str(q)) for p,q in levels],
                bids=[dict(price='.01',size='100')])


class BasketBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=str(Path(self.temp.name)/'paper.db')
        self.books={str(i):book([(p,10)]) for i,p in enumerate(['.5','.14','.1','.1','.2'])}
        self.books['1']=book([('.04',5),('.14',5)])
        self.legs=[dict(id=str(i),token=str(i),qty='10',limit=p,rate='0')
                   for i,p in enumerate(['.5','.14','.1','.1','.2'])]
        self.l=PaperLedger(self.path,self.books,capital='100')

    def tearDown(self):
        self.l.db.close();self.temp.cleanup()

    def lead(self):
        self.l.prepare('lead',[self.legs[1]],expected_legs=1,basket='basket')
        self.l.fill('lead-fill','1','10')

    def remaining(self):
        return [l for i,l in enumerate(self.legs) if i!=1]

    def test_default_two_leg_interface_still_rejects_five(self):
        before=self.l.state()
        with self.assertRaisesRegex(ValueError,'pair_shape'):self.l.prepare('bad',self.legs)
        self.assertEqual(self.l.state(),before)

    def test_unsafe_simultaneous_plan_rolls_back_every_reserve(self):
        before=self.l.state()
        with self.assertRaisesRegex(ValueError,'basket_budget_exceeded'):
            self.l.prepare('bad',self.legs,expected_legs=5,basket='basket',buy_budget='10')
        self.assertEqual(self.l.state(),before)

    def test_actual_first_cost_and_remaining_worst_cost_are_added(self):
        self.lead()
        self.l.prepare('rest',self.remaining(),expected_legs=4,basket='basket',buy_budget='10')
        self.assertEqual(self.l.basket_max_cost(self.l.state(),'basket'),D('9.9'))
        for leg in self.remaining():self.l.fill('fill'+leg['id'],leg['id'],'10')
        self.assertEqual(D(self.l.account()['cash']),D('90.1'))

    def test_zero_fee_does_not_add_an_artificial_epsilon(self):
        self.lead()
        self.assertEqual(D(self.l.state()['orders']['1']['fee_cap']),0)

    def test_expensive_first_fill_blocks_the_remaining_stage(self):
        self.l.db.close();self.books['1']=book([('.14',10)])
        self.l=PaperLedger(str(Path(self.temp.name)/'stress.db'),self.books,capital='100')
        self.lead();before=self.l.state()
        with self.assertRaisesRegex(ValueError,'basket_budget_exceeded'):
            self.l.prepare('rest',self.remaining(),expected_legs=4,basket='basket',buy_budget='10')
        self.assertEqual(self.l.state(),before)

    def test_exact_zero_total_result_is_rejected(self):
        self.l.db.close();self.books['1']=book([('.1',10)])
        self.l=PaperLedger(str(Path(self.temp.name)/'zero.db'),self.books,capital='100')
        self.lead()
        with self.assertRaisesRegex(ValueError,'basket_budget_exceeded'):
            self.l.prepare('zero',self.remaining(),expected_legs=4,basket='basket',buy_budget='10')

    def test_budget_survives_restart_and_cannot_be_raised(self):
        self.lead();rest=self.remaining()
        self.l.prepare('rest',rest,expected_legs=4,basket='basket',buy_budget='10')
        self.l.db.close();self.l=PaperLedger(self.path)
        self.assertEqual(self.l.state()['buy_budgets']['basket'],'10')
        self.assertEqual(self.l.basket_max_cost(self.l.state(),'basket'),D('9.9'))
        # Cancel one order to make depth available; raising the root budget is
        # still forbidden, regardless of sufficient account cash.
        self.l.cancel_request('request','0');self.l.cancel_ack('ack','0');before=self.l.state()
        with self.assertRaisesRegex(ValueError,'basket_budget_changed'):
            self.l.prepare('raise',[{**rest[0],'id':'replacement'}],expected_legs=1,basket='basket',buy_budget='11')
        self.assertEqual(self.l.state(),before)

    def test_stage_quantity_cannot_change_the_basket_identity(self):
        self.lead();before=self.l.state()
        with self.assertRaisesRegex(ValueError,'basket_quantity_changed'):
            self.l.prepare('resize',[{**self.legs[0],'qty':'9'}],expected_legs=1,basket='basket')
        self.assertEqual(self.l.state(),before)

    def test_cancel_does_not_release_budget_reserve_until_ack(self):
        self.lead()
        self.l.prepare('rest',self.remaining(),expected_legs=4,basket='basket',buy_budget='10')
        reserve=self.l.account()['reserved'];self.l.cancel_request('request','0')
        self.assertEqual(self.l.account()['reserved'],reserve)
        self.l.fill('late','0','2');self.l.cancel_ack('ack','0')
        self.assertEqual(self.l.state()['positions']['0'],'2')
        self.assertLess(D(self.l.account()['reserved']),D(reserve))


if __name__=='__main__':unittest.main()
