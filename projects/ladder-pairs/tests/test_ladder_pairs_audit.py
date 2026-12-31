from decimal import Decimal
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from audit_ladder_pairs import allocate,episodes,old_parser,parser_flags,rounded_pair


def point(no='b',ms=1,quantity='10'):
    return dict(yes_cond='a',no_cond=no,ms=ms,p_yes='.3',p_no='.6',r_yes='0',r_no='0',
        yes_size=quantity,no_size='10',quantity=quantity,pnl='1')


class LadderAuditTests(unittest.TestCase):
    def test_shared_leg_cannot_be_spent_twice(self):
        a=allocate([point('b'),point('c')])
        self.assertEqual(a['entries'],1)
        self.assertEqual(Decimal(a['pnl']),1)

    def test_later_unchanged_quote_does_not_restore_depth(self):
        a=allocate([point('b'),point('c',ms=600001)])
        self.assertEqual(a['entries'],1)

    def test_observed_larger_capacity_only_adds_difference(self):
        a=allocate([point('b'),point('c',ms=600001,quantity='15')])
        self.assertEqual(a['entries'],2)
        self.assertEqual(a['rows'][1]['modeled']['quantity'],'5')

    def test_exact_zero_is_not_admitted(self):
        row=point();row['p_no']='.7'
        self.assertEqual(allocate([row])['entries'],0)
        self.assertEqual(rounded_pair('.3','.7',0,0,5)['pnl'],'0.00000')

    def test_small_positive_is_kept_without_daily_threshold(self):
        row=point();row['p_no']='.699999'
        self.assertEqual(allocate([row])['entries'],1)

    def test_episode_gap_has_no_hindsight_merging(self):
        self.assertEqual(len(episodes([point(ms=1),point(ms=660001),point(ms=1320002)])),2)

    def test_missing_year_and_reversed_expiry_are_flagged(self):
        parser=old_parser()
        pair=dict(group=['e','t','d'],yes_cond='a',no_cond='b')
        markets={'a':dict(q='Will Israel annex any territory by December 31?',end_iso='2027-01-01T04:59:00Z'),
                 'b':dict(q='Will Israel annex any territory by June 30?',end_iso='2027-07-01T03:59:00Z')}
        self.assertEqual(set(parser_flags(pair,markets,parser)),{'question_deadline_year_missing','recorded_expiry_order_not_later'})

    def test_previous_parser_repairs_are_preserved(self):
        parser=old_parser()
        self.assertEqual(parser['date_key']('by December 2026 meeting'),20261231)
        self.assertIsNone(parser['direction']('approval hit 30% in 2026','n'))
        self.assertEqual(parser['direction']('FDV above $100M','n'),-1)


if __name__=='__main__':unittest.main()
