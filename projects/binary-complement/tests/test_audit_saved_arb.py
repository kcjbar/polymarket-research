"""Deterministic checks for the independent depth/fee calculator, no network."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from audit_saved_arb import D, historical, walk


class DepthAndFeeTests(unittest.TestCase):
    def test_unequal_depth_does_not_invent_matching_quantity(self):
        result = walk([[(D('.1'), D(2)), (D('.2'), D(4))], [(D('.7'), D(5))]],
                      [D(0), D(0)], D(1))
        self.assertEqual((result['units'], result['cost'], result['profit']), (D(5), D('4.3'), D('.7')))

    def test_stops_before_losing_deeper_level(self):
        result = walk([[(D('.49'), D(3)), (D('.60'), D(10))], [(D('.49'), D(8))]],
                      [D(0), D(0)], D(1))
        self.assertEqual((result['units'], result['profit']), (D(3), D('.06')))

    def test_fees_can_remove_gross_arbitrage(self):
        result = walk([[(D('.49'), D(10))], [(D('.50'), D(10))]], [D('.05'), D('.05')], D(1))
        self.assertEqual(result['units'], 0)

    def test_missing_leg_does_not_create_profit(self):
        self.assertEqual(walk([[], [(D('.7'), D(5))]], [D(0), D(0)], D(1))['units'], 0)

    def test_observed_two_price_levels_and_rounded_fees(self):
        result = walk([[(D('.007'), D('35.56'))], [(D('.988'), D('29.6')), (D('.989'), D('5.96'))]],
                      [D('.05'), D('.05')], D(1))
        self.assertEqual((result['units'], result['gross'], result['fee'], result['profit']),
                         (D('35.56'), D('35.38816'), D('.03315'), D('.13869')))

    def test_exact_zero_is_not_positive(self):
        result = walk([[(D('.4'), D(10))], [(D('.6'), D(10))]], [D(0), D(0)], D(1))
        self.assertEqual(result['units'], 0)

    def test_aggregate_review_detects_shared_token(self):
        base = dict(payoff=1, first=.9, units=10, cost=9, profit=1,
                    c_first=.9, c_units=10, c_cost=9, c_profit=1, event='test', desc='test')
        result = historical([dict(base, legs=['shared', 'a']), dict(base, legs=['shared', 'b'])])
        self.assertEqual(len(result['overlapping_tokens']), 1)
        self.assertEqual(result['illustrative_token_disjoint']['windows'], 1)
        self.assertEqual(result['illustrative_token_disjoint']['profit'], 1)


if __name__ == '__main__': unittest.main()
