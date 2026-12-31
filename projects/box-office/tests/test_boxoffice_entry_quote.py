from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from boxoffice_entry_quote import quote,size_for_budget


class EntryQuoteTests(unittest.TestCase):
    def q(self,asks=None,quantity='5',**patch):
        params=dict(tick='.001',min_shares='5',fee_rate='.05',additional_costs='0');params.update(patch)
        return quote(asks or [['.9','20']],quantity,**params)

    def test_floor_quantity_and_exact_amount_units(self):
        q=self.q(quantity='5.319148936170213')
        self.assertEqual(q['quantity'],'5.31');self.assertEqual(q['taker_units'],5310000)
        self.assertEqual(q['maker_units'],4779000)

    def test_full_depth_and_actual_cost_differ_from_limit_cap(self):
        q=self.q([['.6','10'],['.2','2']],quantity='5')
        self.assertEqual(D(q['gross']),D('2.2'));self.assertEqual(D(q['max_maker']),3)
        self.assertEqual(len(q['used_levels']),2)
        self.assertLessEqual(D(q['gross_plus_fee_model']),D(q['reserve_model']))

    def test_unknown_fee_minimum_and_tick_never_default(self):
        for patch in (dict(fee_rate=None),dict(min_shares=None),dict(tick=None)):
            with self.assertRaises(ValueError):self.q(**patch)

    def test_unknown_cost_and_probability_keep_net_unknown(self):
        q=self.q(additional_costs=None)
        self.assertIsNone(q['net_if_yes']);self.assertIsNone(q['expected_net_at_limits'])
        self.assertIsNone(self.q()['expected_net_at_limits'])
        self.assertFalse(q['live_admitted']);self.assertFalse(q['actual_fill_confirmed'])

    def test_minimum_checked_after_rounding(self):
        with self.assertRaisesRegex(ValueError,'minimum'):self.q(quantity='4.9999')
        with self.assertRaisesRegex(ValueError,'minimum'):self.q(min_shares='5.315',quantity='5.319')

    def test_insufficient_depth_does_not_return_a_fake_full_fill(self):
        with self.assertRaisesRegex(ValueError,'insufficient_depth'):self.q([['.9','2']])

    def test_tick_and_duplicate_price_depth_rejected(self):
        with self.assertRaisesRegex(ValueError,'off_tick'):self.q([['.9001','20']])
        with self.assertRaisesRegex(ValueError,'duplicate_price'):self.q([['.9','10'],['.9','10']])

    def test_known_zero_fee_has_no_artificial_fee_buffer(self):
        q=self.q(fee_rate='0')
        self.assertEqual(D(q['fee_model_rounded']),0);self.assertEqual(D(q['fee_cap_model']),0)

    def test_invalid_nan_negative_and_boolean_rejected(self):
        for value in ('NaN','Infinity','-1',True):
            with self.assertRaises(ValueError):self.q(quantity=value)
        with self.assertRaises(ValueError):self.q(probability='1.01')

    def test_expected_net_uses_explicit_probability_not_known_win(self):
        self.assertGreater(D(self.q(probability='1')['expected_net_at_limits']),0)
        self.assertLess(D(self.q(probability='.5')['expected_net_at_limits']),0)
        self.assertFalse(self.q(probability='.5')['positive_expected_net_at_limits'])

    def test_any_strict_plus_and_exact_zero_differ(self):
        q=self.q(fee_rate='0',probability='.900001')
        self.assertTrue(q['positive_expected_net_at_limits'])
        self.assertFalse(self.q(fee_rate='0',probability='.9')['positive_expected_net_at_limits'])

    def test_old_five_gross_exceeds_five_including_fee(self):
        old=self.q(quantity=str(D(5)/D('.9')))
        self.assertGreater(D(old['gross_plus_fee_model']),5)
        q=size_for_budget([['.9','20']],'5',tick='.001',min_shares='5',fee_rate='.05',additional_costs='0')
        self.assertLessEqual(D(q['reserve_model']),5)
        self.assertLess(D(q['quantity']),D(old['quantity']))

    def test_budget_counts_worst_limit_not_only_average_depth_cost(self):
        q=size_for_budget([['.2','5'],['.8','20']],'5',tick='.001',min_shares='5',fee_rate='0',additional_costs='0')
        self.assertEqual(D(q['quantity']),D('6.25'));self.assertEqual(D(q['reserve_model']),5)

    def test_extra_costs_take_budget_and_unknown_does_not_size(self):
        q=size_for_budget([['.9','20']],'5',tick='.001',min_shares='5',fee_rate='0',additional_costs='.5')
        self.assertEqual(D(q['quantity']),5)
        for extra in (None,'1'):
            with self.assertRaises(ValueError):size_for_budget([['.9','20']],'5',tick='.001',min_shares='5',fee_rate='0',additional_costs=extra)

    def test_price_cap_stops_at_original_strategy_limit(self):
        with self.assertRaisesRegex(ValueError,'insufficient_depth'):self.q([['.94','2'],['.96','20']],max_price='.95')

    def test_default_has_no_extra_ninety_five_cent_admission_threshold(self):
        q=self.q([['.99','20']],fee_rate='0',probability='1')
        self.assertTrue(q['positive_expected_net_at_limits'])

    def test_larger_fee_or_cost_cannot_increase_sized_quantity(self):
        params=dict(tick='.001',min_shares='5',fee_rate='0',additional_costs='0')
        a=size_for_budget([['.4','100']],'5',**params)
        b=size_for_budget([['.4','100']],'5',**dict(params,fee_rate='.05',additional_costs='.1'))
        self.assertLess(D(b['quantity']),D(a['quantity']))


if __name__=='__main__':unittest.main()
