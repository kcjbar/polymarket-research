from copy import deepcopy
from decimal import Decimal as D
import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import audit_polymm_schedule as a


def fixture():
    provider=dict(id=a.EVENT,sport_key='basketball_nba',home_team='Memphis Grizzlies',away_team='Golden State Warriors',
        commence_time='2026-11-20T01:10:00Z',bookmakers=[dict(key='draftkings',markets=[dict(key='h2h',outcomes=[
            dict(name='Golden State Warriors',price='3.68'),dict(name='Memphis Grizzlies',price='1.3')])])])
    espn=dict(id=a.ESPN_EVENT,date='2026-11-20T01:00Z',competitions=[dict(date='2026-11-20T01:00Z',competitors=[
        dict(homeAway='home',team=dict(displayName='Memphis Grizzlies')),dict(homeAway='away',team=dict(displayName='Golden State Warriors'))])])
    market=dict(conditionId=a.CONDITION,gameStartTime='2026-11-20 01:00:00+00',outcomes=['Warriors','Grizzlies'],clobTokenIds=['away','home'],
        feeSchedule=dict(rate='.05',exponent=1,takerOnly=True))
    clob=dict(c=a.CONDITION,gst='2026-11-20T01:00:00Z',t=[dict(o='Warriors',t='away'),dict(o='Grizzlies',t='home')],fd=dict(r='.05',e=1,to=True))
    books=[dict(asset_id=t,market=a.CONDITION,tick_size='.01',min_order_size='5',
        bids=[dict(price=bid,size='100')],asks=[dict(price=ask,size='100')]) for t,bid,ask in [('away','.25','.26'),('home','.74','.75')]]
    return provider,espn,market,clob,books


class PolyMMTests(unittest.TestCase):
    def test_600_seconds_remains_unexplained_not_tolerance(self):
        p,e,m,c,b=fixture();r=a.compare_schedule(p,e,m,c)
        self.assertEqual(D(r['difference_seconds']),600);self.assertIsNone(r['discrepancy_cause'])
        self.assertFalse(r['automatic_schedule_join']);self.assertFalse(r['actual_tipoff_observed'])
    def test_timezone_format_equivalence_not_a_false_mismatch(self):
        p,e,m,c,b=fixture();p['commence_time']='2026-11-19T20:00:00-05:00'
        self.assertTrue(a.compare_schedule(p,e,m,c)['schedule_exact_match'])
    def test_naive_datetime_and_foreign_day_rejected(self):
        for value in ('2026-11-20T01:00:00','2026-11-21T01:10:00Z'):
            p,e,m,c,b=fixture();p['commence_time']=value
            with self.assertRaises(ValueError):a.compare_schedule(p,e,m,c)
    def test_canonical_sources_must_agree(self):
        p,e,m,c,b=fixture();c['gst']='2026-11-20T01:05:00Z'
        with self.assertRaisesRegex(ValueError,'sources_disagree'):a.compare_schedule(p,e,m,c)
    def test_home_away_sport_and_event_mismatch_rejected(self):
        for change in (dict(home_team='Golden State Warriors'),dict(sport_key='other'),dict(id='other')):
            p,e,m,c,b=fixture();p.update(change)
            with self.assertRaises(ValueError):a.compare_schedule(p,e,m,c)
    def test_espn_competitor_order_not_home_away_order(self):
        p,e,m,c,b=fixture();e['competitions'][0]['competitors'].reverse()
        self.assertTrue(a.compare_schedule(p,e,m,c)['identity_candidate'])
    def test_two_taker_legs_negative_after_fees(self):
        p,e,m,c,b=fixture();r=a.quote_review(p,m,c,b)
        self.assertEqual(r['pair_pnl_if_complete'],'-0.28995');self.assertFalse(any(x['passes_positive_net'] for x in r['legs']))
    def test_any_small_positive_net_not_old_five_percent_filter(self):
        p,e,m,c,b=fixture();line=p['bookmakers'][0]['markets'][0]
        line['outcomes'][0]['price']='3.65';line['outcomes'][1]['price']='1.35'
        r=a.quote_review(p,m,c,b);away=next(x for x in r['legs'] if x['outcome']=='Warriors')
        self.assertTrue(away['passes_positive_net']);self.assertLess(D(away['expected_net_if_taker_filled']),D('.01'))
    def test_fee_missing_or_disagreeing_not_zero(self):
        for patch in (dict(rate='.04'),dict(rate=None),dict(exponent=2)):
            p,e,m,c,b=fixture();m['feeSchedule'].update(patch)
            with self.assertRaises(ValueError):a.quote_review(p,m,c,b)
    def test_outcome_book_and_provider_arrays_can_be_reordered(self):
        p,e,m,c,b=fixture();reference=a.quote_review(p,m,c,b)
        m['outcomes'].reverse();m['clobTokenIds'].reverse();b.reverse();p['bookmakers'][0]['markets'][0]['outcomes'].reverse()
        r=a.quote_review(p,m,c,b)
        self.assertEqual({x['outcome']:x['expected_net_if_taker_filled'] for x in reference['legs']},
            {x['outcome']:x['expected_net_if_taker_filled'] for x in r['legs']})
    def test_resting_bid_positive_is_not_confirmed_maker_fill(self):
        p,e,m,c,b=fixture();r=a.quote_review(p,m,c,b);q=r['legs'][0]['resting_best_bid_sensitivity']
        self.assertGreater(D(q['expected_net_if_maker_filled_at_zero_fee']),0)
        self.assertFalse(q['actual_fill_verified']);self.assertFalse(q['queue_and_adverse_selection_measured']);self.assertFalse(r['live_admitted'])
    def test_insufficient_ask_depth_cannot_be_complete_pair(self):
        p,e,m,c,b=fixture();b[0]['asks'][0]['size']='1'
        r=a.quote_review(p,m,c,b);self.assertFalse(r['pair_complete_depth']);self.assertIsNone(r['pair_pnl_if_complete'])
    def test_foreign_book_off_tick_or_subminimum_quantity_rejected(self):
        p,e,m,c,b=fixture();b[0]['market']='foreign'
        with self.assertRaises(ValueError):a.quote_review(p,m,c,b)
        p,e,m,c,b=fixture();b[0]['asks'][0]['price']='.261'
        with self.assertRaises(ValueError):a.quote_review(p,m,c,b)
        p,e,m,c,b=fixture()
        with self.assertRaises(ValueError):a.quote_review(p,m,c,b,quantity='4')
    def test_actual_saved_case(self):
        root=Path(__file__).resolve().parents[1]/'reports/2026-11-19/polymm_live'
        if not (root/'matched_1795076833.json').is_file():
            self.skipTest('Original archived provider response is not bundled')
        probe=json.loads((root/'matched_1795076833.json').read_text(encoding='utf8'))['probe'];calls=probe['calls']
        p=a.find_events(probe)[0]
        m=next(m for call in calls if isinstance(call['response'],list) for event in call['response'] if isinstance(event,dict)
            for m in event.get('markets',[]) if m.get('conditionId')==a.CONDITION)
        c=next(call['response'] for call in calls if isinstance(call['response'],dict) and call['response'].get('c')==a.CONDITION)
        b=next(call['response'] for call in calls if isinstance(call['response'],list) and call['response'] and 'asset_id' in call['response'][0])
        e=next(e for e in json.loads((root/'espn.json').read_text(encoding='utf8'))['events'] if e['id']==a.ESPN_EVENT)
        self.assertEqual(D(a.compare_schedule(p,e,m,c)['difference_seconds']),600)
        self.assertEqual(a.quote_review(p,m,c,b)['pair_pnl_if_complete'],'-0.28995')


if __name__=='__main__':unittest.main()
