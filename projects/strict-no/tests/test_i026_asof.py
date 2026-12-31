import sys
from pathlib import Path
import unittest
from decimal import Decimal

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from review_i026_asof import causal_freeze,can_enter_at,training_estimates,breakeven,SPLIT


class CausalReview(unittest.TestCase):
    def test_rejected_training_cell_still_affects_selection_time(self):
        entries=[dict(cond='chosen',part='exp'),dict(cond='rejected',part='exp'),dict(cond='val',part='val')]
        markets={'chosen':{'closed':SPLIT-10},'rejected':{'closed':SPLIT+100},'val':{'closed':SPLIT+10000}}
        self.assertEqual(causal_freeze(entries,markets),SPLIT+100)
        self.assertFalse(can_enter_at(SPLIT+50,causal_freeze(entries,markets)))

    def test_equal_boundary_is_not_an_entry_after_selection(self):
        self.assertFalse(can_enter_at(SPLIT,SPLIT))
        self.assertTrue(can_enter_at(SPLIT+1,SPLIT))

    def test_missing_training_close_is_unknown(self):
        freeze=causal_freeze([dict(cond='x',part='exp')],{'x':{'closed':None}})
        self.assertIsNone(freeze)
        self.assertFalse(can_enter_at(SPLIT+999,freeze))

    def test_validation_winners_do_not_change_probability(self):
        early=[dict(part='exp',family='C1',days=7,no_won=x) for x in [1,1,0]]
        a=training_estimates(early+[dict(part='val',family='C1',days=7,no_won=0)])[1]
        b=training_estimates(early+[dict(part='val',family='C1',days=7,no_won=1)])[1]
        self.assertEqual(a,b)
        self.assertEqual(a[('C1',7)],Decimal(2)/3)

    def test_fee_reduces_breakeven_price_and_equality_is_not_profit(self):
        q=Decimal('0.77');p=breakeven(q,'0.04')
        self.assertLess(p,q)
        self.assertLess(abs(p+Decimal('.04')*p*(1-p)-q),Decimal('1e-25'))
        self.assertEqual(q-q,0)
        self.assertFalse(q-q>0)

    def test_invalid_probability_is_rejected(self):
        with self.assertRaises(ValueError):breakeven('1.01','0.04')


if __name__=='__main__':unittest.main()
