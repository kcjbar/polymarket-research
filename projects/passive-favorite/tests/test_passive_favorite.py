import sys
import importlib.util
from pathlib import Path
import unittest
import urllib.request

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from audit_passive_favorite import favorite,summary,timestamp,D
from probe_favorite_fills import fill_proxy,ELIGIBILITY_SQL
from check_favorite_quotes import Redirect


class FavoriteTests(unittest.TestCase):
    def test_original_band_boundaries_and_no_mirror(self):
        self.assertEqual(favorite('.95',1)[:3],('YES',D('.95'),1))
        self.assertIsNone(favorite('.995',1))
        self.assertEqual(favorite('.05',0)[:3],('NO',D('.95'),1))
        self.assertIsNone(favorite('.005',0))

    def test_falling_price_is_retained_but_our_cost_is_original_bid(self):
        row=fill_proxy([dict(price='.4',amount='100')],'.98',0,0)
        self.assertEqual(D(row['filled']),5)
        self.assertEqual(D(row['cost']),D('4.90'))
        self.assertEqual(D(row['pnl']),D('-4.90'))

    def test_queue_consumes_volume_before_partial_own_fill(self):
        row=fill_proxy([dict(price='.98',amount='2'),dict(price='.97',amount='7')],'.98',1,5)
        self.assertEqual(D(row['filled']),4)
        self.assertEqual(D(row['pnl']),D('.08'))

    def test_higher_bid_trade_does_not_imply_our_fill(self):
        row=fill_proxy([dict(price='.99',amount='100')],'.98',1,0)
        self.assertEqual(D(row['filled']),0)

    def test_cost_and_adverse_fill_weight_can_remove_the_ideal_plus(self):
        rows=[dict(price='.98',won=1,event='e',condition=str(i),holding_to_recorded_close_days=1) for i in range(50)]
        rows.append(dict(price='.98',won=0,event='e',condition='loss',holding_to_recorded_close_days=1))
        result=summary(rows)
        self.assertGreater(D(result['hypothetical_pnl_one_share_each']),0)
        self.assertLess(D(result['cost_sensitivity'][1]['pnl']),0)
        self.assertLess(D(result['adverse_fill_sensitivity'][1]['weighted_pnl']),0)

    def test_repeated_horizons_are_not_independent_events(self):
        row=dict(price='.98',won=1,event='same',condition='same',holding_to_recorded_close_days=1)
        result=summary([row,row]);self.assertEqual(result['entries'],2)
        self.assertEqual(result['events'],1);self.assertEqual(result['conditions'],1)

    @unittest.skipUnless(importlib.util.find_spec('duckdb'), 'Run with --with duckdb for the SQL regression check')
    def test_normalized_onchain_filter_accepts_outcome_token_not_raw_zero(self):
        import duckdb
        c=duckdb.connect();c.execute('set threads=1')
        c.execute('create table q(mirrored bool,maker_side varchar,maker_asset_id varchar,asset_id varchar,sibling_asset_id varchar,outcome_id integer,price varchar,amount varchar)')
        c.execute("create table t as select 'NO' as side,'Y' as yes_token,.98 as price")
        c.executemany('insert into q values(?,?,?,?,?,?,?,?)',[
            (False,'buy','N','N','Y',1,'.4','10'),
            (False,'buy','0','N','Y',1,'.4','10'),
            (True,'buy','N','N','Y',1,'.4','10'),
            (False,'sell','N','N','Y',1,'.4','10'),
            (False,'buy','N','N','Y',1,'.99','10'),
            (False,'buy','Y','Y','N',0,'.4','10')])
        self.assertEqual(c.execute('select count(*) from q,t where '+ELIGIBILITY_SQL).fetchone()[0],1)
        c.close()

    def test_authorization_is_not_forwarded_to_another_host(self):
        request=urllib.request.Request('https://api.telonex.io/a',headers={'Authorization':'Bearer test-token'})
        changed=Redirect().redirect_request(request,None,302,'Found',{},'https://storage.example/object')
        self.assertFalse(any(k.lower()=='authorization' for k in changed.headers))
        same=Redirect().redirect_request(request,None,302,'Found',{},'https://api.telonex.io/b')
        self.assertTrue(any(k.lower()=='authorization' for k in same.headers))
        insecure=Redirect().redirect_request(request,None,302,'Found',{},'http://api.telonex.io/b')
        self.assertFalse(any(k.lower()=='authorization' for k in insecure.headers))

    def test_naive_time_is_not_assumed_to_be_execution_host_timezone(self):
        with self.assertRaisesRegex(ValueError,'timezone_missing'):timestamp('2026-09-15T12:00:00')


if __name__=='__main__':unittest.main()
