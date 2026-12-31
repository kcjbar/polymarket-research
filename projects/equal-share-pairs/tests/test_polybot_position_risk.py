import sys
from pathlib import Path
import unittest
from decimal import Decimal as D

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from audit_polybot_position_risk import pair_risk, after_costs, audit_rows


class PositionRiskTests(unittest.TestCase):
    def test_saved_unequal_dollar_example(self):
        r = pair_risk(['.68', '.29'], ['14.70', '34.48'])
        self.assertEqual(D(r['gross']), D('19.9952'))
        self.assertEqual(D(r['floor_before_costs']), D('-5.2952'))
        self.assertEqual(D(r['matched_floor_before_costs']), D('.441'))

    def test_both_outcomes_match_payout(self):
        r = pair_risk(['.2', '.7'], ['10', '4'])
        self.assertEqual([D(x) for x in r['payout_by_winner']], [D(10), D(4)])
        self.assertEqual(D(r['floor_before_costs']), D('-.8'))
        self.assertEqual(D(r['ceiling_before_costs']), D('5.2'))

    def test_order_symmetry(self):
        a = pair_risk(['.68', '.29'], ['14.70', '34.48'])
        b = pair_risk(['.29', '.68'], ['34.48', '14.70'])
        for key in ('gross', 'floor_before_costs', 'residual_cost', 'equalized'):
            self.assertEqual(a[key], b[key])

    def test_equal_shares_remove_residual(self):
        r = pair_risk(['.3', '.68'], ['10', '10'])
        self.assertEqual(D(r['floor_before_costs']), D('.2'))
        self.assertEqual(D(r['residual_cost']), 0)

    def test_partial_one_leg_can_lose_entire_leg_cost(self):
        r = pair_risk(['.68', '.29'], ['14.70', '34.48'])
        self.assertEqual(list(map(D, r['one_leg_loss_before_costs'])), [D('-9.996'), D('-9.9992')])

    def test_cost_partition_many_quantities(self):
        for a, b in [('1', '20'), ('20', '1'), ('10.01', '10.02'), ('7', '7')]:
            r = pair_risk(['.13', '.84'], [a, b])
            self.assertEqual(D(r['floor_before_costs']), D(r['matched_floor_before_costs']) - D(r['residual_cost']))

    def test_unknown_cost_does_not_admit(self):
        self.assertEqual(after_costs('.2', 0, None), dict(net=None, strictly_positive=None))
        self.assertFalse(pair_risk(['.3', '.6'], ['1', '1'])['live_admission'])

    def test_negative_floor_reject_even_without_cost_data(self):
        r = pair_risk(['.68', '.29'], ['14.7', '34.48'])
        self.assertTrue(r['original_floor_cannot_be_positive_with_nonnegative_costs'])
        self.assertIsNone(r['original_after_costs']['net'])

    def test_strict_zero_is_rejected(self):
        self.assertFalse(after_costs('.441', '.1', '.341')['strictly_positive'])

    def test_arbitrarily_small_plus_allowed(self):
        self.assertTrue(after_costs('.441', '.1', '.340999999999')['strictly_positive'])

    def test_invalid_numbers_rejected(self):
        for value in ('NaN', 'Infinity', '-Infinity', True, None, 'bad'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                pair_risk([value, '.4'], ['1', '1'])

    def test_invalid_domain_rejected(self):
        for prices, qty in [(['0', '.4'], ['1', '1']), (['1', '.4'], ['1', '1']), (['.5', '.4'], ['0', '1']), (['.5'], ['1', '1'])]:
            with self.assertRaises(ValueError):
                pair_risk(prices, qty)
        with self.assertRaises(ValueError):
            after_costs('1', '-.01', None)

    def test_pair_grouping_and_other_skew_excluded(self):
        rows = [dict(cond='c', ms=1, token=t, skew=0, price=p, qty='10', guard={'admit': False}) for t, p in [('yes', '.3'), ('no', '.68')]]
        self.assertEqual(len(audit_rows(rows + [dict(rows[0], skew=1)])), 1)
        self.assertIsNone(audit_rows(rows)[0]['equalized']['after_costs']['net'])

    def test_duplicate_or_missing_leg_rejected(self):
        r = dict(cond='c', ms=1, token='t', skew=0, price='.3', qty='10', guard={'admit': False})
        for rows in ([r], [r, r], [r, dict(r, token='u'), dict(r, token='v')]):
            with self.assertRaises(ValueError):
                audit_rows(rows)

    def test_pair_at_one_is_not_positive(self):
        r = pair_risk(['.4', '.6'], ['10', '10'], '0', '0')
        self.assertFalse(r['original_after_costs']['strictly_positive'])
        self.assertIsNone(r['equalized']['combined_expenses_must_be_strictly_less_than'])


if __name__ == '__main__':
    unittest.main()
