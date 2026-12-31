import sys
from decimal import Decimal
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from audit_after_end import normalize,cell,aggregate,timestamp,ORIGINAL,FEE_RESELECTED
from check_after_end_quotes import entry_quote


class AfterEndAuditTests(unittest.TestCase):
    def test_sell_complement_is_labeled_separately(self):
        result=normalize(dict(price='.2',size='10',side='SELL',outcome='No'),'Yes')
        self.assertEqual(result,(Decimal('.8'),Decimal(10),1,'mirrored_sell'))

    def test_unknown_side_and_invalid_size_fail(self):
        for side,size in [('UNKNOWN',1),('BUY',0)]:
            with self.assertRaises(ValueError):normalize(dict(price='.9',size=size,side=side),'Yes')

    def test_frozen_cell_boundaries(self):
        self.assertEqual(cell(Decimal('.8'),6),(1,1))
        self.assertEqual(cell(Decimal('.95'),24),(3,2))
        self.assertIsNone(cell(Decimal('.98'),24))
        self.assertNotIn((0,2),ORIGINAL)
        self.assertIn((0,2),FEE_RESELECTED)

    def test_cost_inclusive_roi_uses_fee_in_denominator(self):
        row=dict(price='.5',shares='10',won=1,fee_topic='.01',event='a',cond='x',route='direct_buy',hold_h=1)
        result=aggregate([row],'topic')
        self.assertEqual(Decimal(result['pnl']),Decimal('4.9'))
        self.assertEqual(Decimal(result['legacy_roi']),Decimal('.98'))
        self.assertEqual(Decimal(result['cost_inclusive_roi']),Decimal('4.9')/Decimal('5.1'))

    def test_quote_keeps_adverse_price_after_signal(self):
        result=entry_quote('.99','100',0,'.05')
        self.assertEqual(result['shares'],'5')
        self.assertLess(Decimal(result['pnl']),0)
        self.assertEqual(result['price'],'0.99')

    def test_technical_minimum_and_depth(self):
        result=entry_quote('.15','100',1,'0')
        self.assertEqual(result['shares'],'6.67')
        self.assertEqual(entry_quote('.15','6',1,'0')['reason'],'insufficient_top_depth')
        self.assertIsNone(entry_quote(None,100,1,'0'))

    def test_timestamp_requires_timezone(self):
        self.assertEqual(timestamp('2026-09-12T00:00:00Z'),1789171200)
        with self.assertRaises(ValueError):timestamp('2026-09-12T00:00:00')


if __name__=='__main__':unittest.main()
