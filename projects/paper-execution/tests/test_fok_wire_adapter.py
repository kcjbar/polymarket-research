"""Own fictional records shaped from official legacy CLOB schemas, no live fills."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from fok_reconciliation import FokReconciliation,number
from fok_wire_adapter import FokWireAdapter,parse_ack,parse_trade,parse_balance,collect_trade_pages

TX='0x'+'a'*64


def ack(**patch):
    return dict(success=True,orderID='ex-a',status='matched',makingAmount='3000000',takingAmount='5000000',
        tradeIDs=['trade-a'],transactionsHashes=[TX],errorMsg='',**patch)


def trade(**patch):
    raw=dict(event_type='trade',type='TRADE',id='trade-a',taker_order_id='ex-a',market='market-a',asset_id='ta',
        side='BUY',trader_side='TAKER',size='5',price='.5',fee_rate_bps='0',status='CONFIRMED',
        transaction_hash=TX,maker_orders=[],owner='NEVER-PERSIST-OWNER',trade_owner='NEVER-PERSIST-API-KEY')
    raw.update(patch);return raw


def order(**patch):
    raw=dict(event_type='order',type='UPDATE',id='ex-a',market='market-a',asset_id='ta',side='BUY',
        original_size='5',size_matched='5',price='.6',order_type='FOK',status='MATCHED',associate_trades=None)
    raw.update(patch);return raw


def pages(rows=None):
    rows=[trade()] if rows is None else rows
    return [dict(requested_cursor='MA==',response=dict(data=rows,next_cursor='LTE=',count=len(rows)))]


def balances():
    return dict(cash={'balance':'97500000'},positions={'ta':{'balance':'5000000'}})


class WireTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'wire.db'
        self.r=FokReconciliation(self.path,capital='100')
        self.r.prepare('intent','basket',[dict(id='a',token='ta',quantity='5',limit='.6',fee_cap='0')])
        self.a=FokWireAdapter(self.r,{'a':'market-a'},{'market-a':'0'})

    def tearDown(self):self.r.close();self.tmp.cleanup()

    def ingest(self,kind,raw,event=None):
        return self.a.ingest(event or kind,'a',kind,raw)

    def bind(self):self.assertTrue(self.ingest('ack',ack())['ok'])

    def complete(self,**patch):
        args=dict(pages=pages(),rest_orders={'a':order()},balances=balances());args.update(patch)
        return self.a.reconcile('proof',**args)

    def test_ack_amounts_are_references_not_fills(self):
        self.bind();account=self.r.account()
        self.assertEqual(number(account['cash']),100)
        self.assertEqual(number(account['positions']['ta']),0)
        evidence=self.r.state()['orders']['a']['wire_responses'][0]
        self.assertEqual(number(evidence['decimal_references']['makingAmount']),3)
        self.assertEqual(number(evidence['decimal_references']['takingAmount']),5)
        self.assertTrue(account['blocked'])

    def test_rejected_ack_and_ambiguous_units(self):
        result=parse_ack({'success':False,'errorMsg':'bad request'})
        self.assertEqual(result['status'],'rejected')
        with self.assertRaisesRegex(ValueError,'ambiguous_ack_amount_units'):
            raw=ack();raw['makingAmount']='3.0';parse_ack(raw)
        with self.assertRaises(ValueError):parse_ack({'ok':True,'orderId':'other-sdk'})

    def test_rest_and_websocket_duplicate_trade_no_double_debit(self):
        self.bind();self.assertTrue(self.ingest('ws_trade',trade())['ok'])
        self.assertTrue(self.ingest('rest_trade',trade())['ok'])
        self.assertEqual(number(self.r.account()['cash']),number('97.5'))
        self.assertEqual(number(self.r.account()['positions']['ta']),5)
        self.assertTrue(self.complete()['ok'])
        self.assertFalse(self.r.account()['blocked'])

    def test_restart_rest_duplicate_does_not_credit_again(self):
        self.bind();self.ingest('ws_trade',trade());self.r.close()
        self.r=FokReconciliation(self.path);self.a=FokWireAdapter(self.r,{'a':'market-a'},{'market-a':'0'})
        self.assertTrue(self.ingest('rest_trade',trade())['ok'])
        self.assertEqual(number(self.r.account()['cash']),number('97.5'))
        self.assertTrue(self.complete()['ok'])

    def test_order_size_matched_and_empty_associate_do_not_credit(self):
        self.bind();self.assertTrue(self.ingest('ws_order',order())['ok'])
        self.assertEqual(number(self.r.account()['cash']),100)
        self.assertTrue(self.r.account()['blocked'])
        self.assertFalse(self.complete(pages=pages([]))['ok'])

    def test_nonterminal_and_missing_hash_do_not_credit(self):
        self.bind()
        for status in ('MATCHED','MINED','RETRYING'):
            self.assertTrue(self.ingest('ws_trade',trade(status=status,transaction_hash=None),status)['ok'])
            self.assertEqual(number(self.r.account()['cash']),100)
        self.assertFalse(self.ingest('ws_trade',trade(transaction_hash=None),'bad-confirmation')['ok'])
        self.assertTrue(self.r.account()['blocked'])

    def test_nonzero_and_unknown_fee_never_assumed_zero(self):
        self.bind()
        for i,rate in enumerate(('1000',None)):
            self.assertFalse(self.ingest('rest_trade',trade(fee_rate_bps=rate),'rate'+str(i))['ok'])
        self.assertEqual(number(self.r.account()['cash']),100)
        self.assertTrue(self.r.account()['blocked'])

    def test_wire_zero_without_market_context_rejected(self):
        self.bind();self.a.zero_fee_context={}
        self.assertFalse(self.ingest('rest_trade',trade())['ok'])

    def test_direct_multiple_maker_prices_use_actual_execution_sum(self):
        self.bind();raw=trade(price='.6',maker_orders=[
            dict(order_id='m1',asset_id='ta',side='SELL',matched_amount='2',price='.5'),
            dict(order_id='m2',asset_id='ta',side='SELL',matched_amount='3',price='.55')])
        self.assertTrue(self.ingest('ws_trade',raw)['ok'])
        self.assertEqual(number(self.r.account()['cash']),number('97.35'))

    def test_complementary_and_maker_routes_quarantined(self):
        self.bind()
        raw=trade(maker_orders=[dict(order_id='m',asset_id='complement',side='BUY',matched_amount='5',price='.5')])
        self.assertFalse(self.ingest('ws_trade',raw,'complement')['ok'])
        self.assertFalse(self.ingest('ws_trade',trade(trader_side='MAKER'),'maker')['ok'])

    def test_maker_size_mismatch_rejected(self):
        self.bind();raw=trade(maker_orders=[dict(order_id='m',asset_id='ta',side='SELL',matched_amount='4',price='.5')])
        self.assertFalse(self.ingest('rest_trade',raw)['ok'])

    def test_pagination_two_pages_and_end_marker(self):
        entries=[dict(requested_cursor='MA==',response=dict(data=[trade()],next_cursor='cursor2')),
            dict(requested_cursor='cursor2',response=dict(data=[],next_cursor='LTE='))]
        result=collect_trade_pages(entries)
        self.assertTrue(result['pagination_complete']);self.assertFalse(result['wallet_complete'])
        self.assertEqual(len(result['rows']),1)

    def test_partial_cyclic_null_and_extra_pages_rejected(self):
        for cursor in ('next','MA==',None):
            with self.subTest(cursor=cursor):
                with self.assertRaises(ValueError):collect_trade_pages([dict(requested_cursor='MA==',response=dict(data=[],next_cursor=cursor))])
        with self.assertRaises(ValueError):collect_trade_pages(pages()+pages())

    def test_incomplete_snapshot_persists_block(self):
        self.bind();self.ingest('rest_trade',trade());self.assertTrue(self.complete()['ok'])
        self.assertFalse(self.a.reconcile('incomplete',pages=[],rest_orders={'a':order()},balances=balances())['ok'])
        self.assertTrue(self.r.account()['blocked'])

    def test_referenced_trade_missing_even_if_order_has_empty_associate(self):
        raw=ack();raw['tradeIDs'].append('missing-trade')
        self.ingest('ack',raw);self.ingest('rest_trade',trade())
        self.assertFalse(self.complete()['ok'])
        self.assertIn('missing_referenced_trade',str(self.r.account()['faults']))

    def test_cumulative_size_mismatch_and_foreign_account_trade(self):
        self.bind();self.ingest('rest_trade',trade())
        self.assertFalse(self.complete(rest_orders={'a':order(size_matched='0')})['ok'])
        self.assertFalse(self.a.reconcile('foreign',pages=pages([trade(taker_order_id='foreign')]),rest_orders={'a':order()},balances=balances())['ok'])

    def test_fixed_units_and_missing_balances(self):
        self.assertEqual(parse_balance({'balance':'1234567'}),'1.234567')
        with self.assertRaises(ValueError):parse_balance({'balance':'1.234567'})
        self.bind();self.ingest('rest_trade',trade())
        self.assertFalse(self.complete(balances={'cash':{'balance':'97500000'},'positions':{}})['ok'])

    def test_mismatched_balances_block_in_core(self):
        self.bind();self.ingest('rest_trade',trade())
        b=balances();b['cash']['balance']='100000000'
        self.assertFalse(self.complete(balances=b)['ok'])

    def test_secret_owner_fields_not_persisted_on_error(self):
        self.bind();self.ingest('rest_trade',trade(side='SELL'))
        dump='\n'.join(self.r.db.iterdump())
        self.assertNotIn('NEVER-PERSIST',dump)
        self.assertTrue(self.r.account()['blocked'])

    def test_conflicting_confirmed_transaction_hash_blocks(self):
        self.bind();self.ingest('ws_trade',trade())
        self.assertFalse(self.ingest('rest_trade',trade(transaction_hash='0x'+'b'*64))['ok'])
        self.assertTrue(self.r.account()['blocked'])
        self.assertEqual(number(self.r.account()['cash']),number('97.5'))

    def test_invalid_container_and_missing_identity_quarantine(self):
        self.bind()
        self.assertFalse(self.ingest('rest_trade',None)['ok'])
        self.assertFalse(self.ingest('ws_order',order(market='foreign'))['ok'])
        self.assertTrue(self.r.account()['blocked'])

    def test_page_count_mismatch(self):
        p=pages();p[0]['response']['count']=2
        with self.assertRaisesRegex(ValueError,'page_count_mismatch'):collect_trade_pages(p)

    def test_split_trade_ids_reach_full_quantity_without_double_count(self):
        raw=ack();raw['tradeIDs']=['trade-1','trade-2'];self.ingest('ack',raw)
        rows=[trade(id='trade-1',size='2'),trade(id='trade-2',size='3')]
        for i,row in enumerate(rows):self.ingest('rest_trade',row,'part'+str(i))
        self.assertEqual(number(self.r.account()['positions']['ta']),5)
        self.assertEqual(number(self.r.account()['cash']),number('97.5'))
        self.assertTrue(self.complete(pages=pages(rows))['ok'])

    def test_order_market_resolved_does_not_erase_fill(self):
        self.bind();self.ingest('rest_trade',trade())
        self.assertTrue(self.ingest('rest_order',order(status='CANCELED_MARKET_RESOLVED'))['ok'])
        self.assertEqual(number(self.r.account()['positions']['ta']),5)
        self.assertTrue(self.r.account()['blocked'])

    def test_two_and_five_leg_consumers(self):
        for n in (2,5):
            r=FokReconciliation(Path(self.tmp.name)/(str(n)+'.db'),capital='100')
            try:
                legs=[dict(id=str(i),token='t'+str(i),quantity='5',limit='.6',fee_cap='0') for i in range(n)]
                r.prepare('prepare','basket',legs)
                a=FokWireAdapter(r,{str(i):'market'+str(i) for i in range(n)},{'market'+str(i):'0' for i in range(n)})
                for i in range(n):
                    raw=ack();raw.update(orderID='ex'+str(i),tradeIDs=['trade'+str(i)])
                    self.assertTrue(a.ingest('ack'+str(i),str(i),'ack',raw)['ok'])
                    raw=trade(id='trade'+str(i),taker_order_id='ex'+str(i),market='market'+str(i),asset_id='t'+str(i))
                    self.assertTrue(a.ingest('trade'+str(i),str(i),'rest_trade',raw)['ok'])
                self.assertEqual(number(r.account()['cash']),100-number('2.5')*n)
                self.assertEqual(len(r.account()['positions']),n)
            finally:r.close()


if __name__=='__main__':unittest.main()
