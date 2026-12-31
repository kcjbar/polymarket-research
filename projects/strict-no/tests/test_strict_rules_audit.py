from decimal import Decimal
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from audit_strict_rules import family,history_point,positive_training,summarize,timestamp,PREFILTER
from check_strict_rule_texts import rule_features
from replay_strict_sizing import position


class StrictAuditTests(unittest.TestCase):
    def test_future_history_never_used_and_age_is_bounded(self):
        self.assertEqual(history_point([[99,.3],[101,.9]],100),(99,Decimal('.3')))
        self.assertIsNone(history_point([[1,.3]],21602))
        self.assertEqual(history_point([[1,.3]],21601),(1,Decimal('.3')))

    def test_families_preserve_original_broad_definition(self):
        self.assertEqual(family('Will Trump meet with X in September?',''),'C1')
        self.assertEqual(family('', 'An announcement of resignation will immediately resolve this market to "Yes".'),'C2')
        self.assertIsNone(family('Will X win the election?',''))

    def test_training_small_positive_kept_and_negative_not_rescued(self):
        self.assertTrue(positive_training(dict(entries=1,pnl='.0000001')))
        self.assertFalse(positive_training(dict(entries=22,pnl='-.1')))
        self.assertFalse(positive_training(dict(entries=30,pnl='0')))

    def test_missing_validation_is_not_zero_roi(self):
        self.assertIsNone(summarize([])['roi'])

    def test_cost_denominator_includes_fee(self):
        row=dict(cond='x',event='e',cost='.8',fee='.01',no_won=1,after_recorded_close=False,age_s=0)
        result=summarize([row]);self.assertEqual(result['roi'],'0.25')
        self.assertEqual(result['pnl'],'0.2')

    def test_truncated_prefix_cannot_prove_absence_of_clause(self):
        desc='x'*600+' If it cannot be confirmed by the third calendar day, this market will resolve to "No".'
        self.assertFalse(rule_features(desc[:600])['no_if_unconfirmed_clause'])
        self.assertTrue(rule_features(desc)['no_if_unconfirmed_clause'])
        self.assertFalse(rule_features(desc.replace('"No"','"Yes"'))['no_if_unconfirmed_clause'])

    def test_prefilter_ignores_automatically_but_keeps_real_candidates(self):
        self.assertIsNone(PREFILTER.search(b'{"automaticallyResolved":true}'))
        self.assertIsNotNone(PREFILTER.search('Will “X” call with Y?'.encode('utf-8')))
        self.assertIsNotNone(PREFILTER.search(b'An announcement of resignation will immediately resolve'))

    def test_size_sensitivity_rounds_to_notional_and_keeps_losses(self):
        p=position('.09','0',0)
        self.assertEqual(p['shares'],'11.12');self.assertEqual(Decimal(p['pnl']),Decimal('-1.0008'))
        self.assertEqual(position('.9','0',1)['shares'],'5')

    def test_timestamp_requires_explicit_timezone(self):
        self.assertEqual(timestamp('2026-08-01T00:00:00Z'),1785542400)
        with self.assertRaises(ValueError):timestamp('2026-08-01T00:00:00')


if __name__=='__main__':unittest.main()
