from pathlib import Path
import sys
import unittest
from decimal import Decimal

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from review_z2_no_floor import no_payoff_floor,actual_no_edge


class NoPayoffTests(unittest.TestCase):
    def test_missing_other_does_not_break_NO_lower_bound(self):
        # If an omitted outcome wins, all selected NO claims pay1.
        self.assertEqual(no_payoff_floor(4,1),3)
        self.assertEqual(no_payoff_floor(4,0),4)

    def test_two_full_YES_winners_destroy_the_old_n_minus_one_floor(self):
        self.assertEqual(no_payoff_floor(5,2),3)
        self.assertEqual(actual_no_edge(['.7']*5,2,[0]*5,0),Decimal('-.5'))

    def test_fractional_tie_preserves_bound_only_if_total_YES_is_one(self):
        self.assertEqual(no_payoff_floor(5,Decimal('.5')+Decimal('.5')),4)
        self.assertEqual(no_payoff_floor(5,Decimal('.5')*5),Decimal('2.5'))

    def test_unknown_terms_cannot_be_zero_fees_or_implicit_floor(self):
        self.assertIsNone(actual_no_edge(['.4','.4'],None,[0,0],0))
        self.assertIsNone(actual_no_edge(['.4','.4'],1,None,0))
        self.assertIsNone(actual_no_edge(['.4','.4'],1,[0,0],None))

    def test_exact_zero_is_not_positive(self):
        edge=actual_no_edge(['.4','.4'],1,['.1','.1'],0)
        self.assertEqual(edge,0)
        self.assertFalse(edge>0)

    def test_missing_leg_fee_and_invalid_ask_are_rejected(self):
        with self.assertRaises(ValueError):actual_no_edge(['.4','.4'],1,[0],0)
        with self.assertRaises(ValueError):actual_no_edge(['1.2','.4'],1,[0,0],0)

    def test_impossible_payout_bound_is_rejected(self):
        with self.assertRaises(ValueError):no_payoff_floor(3,4)


if __name__=='__main__':unittest.main()
