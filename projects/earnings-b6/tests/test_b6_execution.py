from decimal import Decimal
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from audit_b6_execution import eligible,quote_position,summary,ts


class B6ExecutionTests(unittest.TestCase):
    def test_original_band_boundaries(self):
        self.assertTrue(eligible('.75'));self.assertTrue(eligible('.84999'))
        self.assertFalse(eligible('.85'));self.assertFalse(eligible('.74999'))

    def test_losing_observed_quote_is_not_dropped(self):
        result=quote_position('.82','345.64','.04',0)
        self.assertEqual(result['cost'],'4.12952');self.assertEqual(result['pnl'],'-4.12952')

    def test_quantity_requires_sufficient_actual_top_depth(self):
        self.assertEqual(quote_position('.82','4','.04',1)['reason'],'insufficient_best_size')
        self.assertIsNone(quote_position(None,'100','.04',1))

    def test_actual_ask_not_replaced_by_history_assumption(self):
        result=quote_position('.95','100','0',1)
        self.assertEqual(result['cost'],'4.75000')

    def test_equal_dollar_and_equal_share_estimators_differ(self):
        rows=[dict(cond='a',event='a',history_price='.75',rate='0',won=1),
              dict(cond='b',event='b',history_price='.84',rate='0',won=0)]
        result=summary(rows)
        self.assertEqual(Decimal(result['cost']),Decimal('1.61'))
        self.assertNotEqual(result['roi_equal_share'],result['roi_equal_dollar'])

    def test_fee_sensitivity_is_separate_from_saved_rate(self):
        row=dict(cond='a',event='a',history_price='.8',rate='0',won=1)
        self.assertEqual(Decimal(summary([row])['fees']),0)
        self.assertGreater(Decimal(summary([row],fixed_rate='.04')['fees']),0)

    def test_empty_history_not_a_zero_return(self):
        self.assertIsNone(summary([])['roi_equal_share'])

    def test_timestamp_is_aware(self):
        self.assertEqual(ts('2026-07-01T00:00:00Z'),1782864000)
        with self.assertRaises(ValueError):ts('2026-07-01T00:00:00')


if __name__=='__main__':unittest.main()
