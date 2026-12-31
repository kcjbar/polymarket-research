from pathlib import Path
import sys
import unittest
from decimal import Decimal

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from review_i010_saved_and_current import best_ask,book_identity,price_band_admission,signal_known_before_entry


class I010Checks(unittest.TestCase):
    def test_book_asks_are_not_assumed_sorted(self):
        b={'asks':[{'price':'.9','size':5},{'price':'.62','size':392.88}]}
        self.assertEqual(best_ask(b),(Decimal('.62'),Decimal('392.88')))

    def test_wrong_token_or_condition_does_not_prove_our_quote(self):
        b={'asset_id':'YES','market':'condition-a'}
        self.assertTrue(book_identity(b,'YES','condition-a'))
        self.assertFalse(book_identity(b,'NO','condition-a'))
        self.assertFalse(book_identity(b,'YES','condition-b'))

    def test_expired_endDate_does_not_replace_result_signal(self):
        self.assertFalse(signal_known_before_entry(None,None,100))
        self.assertFalse(signal_known_before_entry(101,102,100))
        self.assertFalse(signal_known_before_entry(99,101,100))
        self.assertTrue(signal_known_before_entry(98,99,100))

    def test_original_low_price_cell_is_only_six_to_twentyfour_hours(self):
        self.assertTrue(price_band_admission('.62',12))
        self.assertFalse(price_band_admission('.62',63))
        self.assertFalse(price_band_admission('.4',63))
        self.assertTrue(price_band_admission('.9',63))

    def test_empty_and_zero_depth_are_not_tradeable_asks(self):
        self.assertIsNone(best_ask({'asks':[]}))
        self.assertIsNone(best_ask({'asks':[{'price':'.5','size':0}]}))


if __name__=='__main__':unittest.main()
