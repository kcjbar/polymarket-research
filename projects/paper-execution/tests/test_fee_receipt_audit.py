from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from fee_receipt_audit import ORDER_FILLED,FEE_CHARGED,contract_fee_cap,order_totals,transaction_fee_totals

EXCHANGE='0x'+'aa'*20
ORDER='0x'+'11'*32
MATCHED='0x174b3811690657c217184f89418266767c87e4805d09680c39fc9c031c0cab7c'


def payload(values):return '0x'+''.join(f'{x:064x}' for x in values)


def receipt(fee=100,tx='0x'+'22'*32,side=0,token=123):
    block='0x'+'33'*32
    def log(index,topic,data,topics):return dict(address=EXCHANGE,transactionHash=tx,blockHash=block,logIndex=hex(index),removed=False,topics=[topic]+topics,data=payload(data))
    filled=log(1,ORDER_FILLED,[side,token,1000000,2000000,fee,0,0],[ORDER,'0x'+'44'*32,'0x'+'55'*32])
    matched=log(2,MATCHED,[side,token,1000000,2000000],[ORDER,'0x'+'44'*32])
    charged=log(3,FEE_CHARGED,[fee],['0x'+'66'*32])
    return dict(status='0x1',transactionHash=tx,blockHash=block,logs=[filled,matched,charged])


class FeeReceiptTests(unittest.TestCase):
    def test_parallel_events_do_not_triple_count(self):
        r=receipt();v=order_totals([r],EXCHANGE,ORDER)
        self.assertEqual(v['fee_units'],100);self.assertEqual(v['making_units'],1000000)
        self.assertEqual(v['collateral_out_units'],1000100)
        self.assertEqual(transaction_fee_totals(r,EXCHANGE)['fee_charged_units'],100)

    def test_repeated_receipt_is_idempotent(self):
        r=receipt();self.assertEqual(order_totals([r,r],EXCHANGE,ORDER),order_totals([r],EXCHANGE,ORDER))

    def test_same_order_across_settlements_sums_exact_integer_fees(self):
        a=receipt(100);b=receipt(250,tx='0x'+'77'*32)
        value=order_totals([a,b],EXCHANGE,ORDER)
        self.assertEqual(value['fee_units'],350);self.assertEqual(value['fee_decimal'],'0.00035')
        self.assertEqual(value['making_units'],2000000)

    def test_conflicting_log_is_not_silently_deduplicated(self):
        a=receipt(100);b=receipt(101)
        with self.assertRaisesRegex(ValueError,'conflicting_log'):order_totals([a,b],EXCHANGE,ORDER)

    def test_removed_log_requires_reconciliation(self):
        r=receipt();r['logs'][0]['removed']=True
        with self.assertRaisesRegex(ValueError,'reorg_requires_reconciliation'):order_totals([r],EXCHANGE,ORDER)

    def test_receipt_identity_mismatch_rejected(self):
        r=receipt();r['logs'][0]['blockHash']='0x'+'ff'*32
        with self.assertRaisesRegex(ValueError,'receipt_log_identity_mismatch'):order_totals([r],EXCHANGE,ORDER)

    def test_order_token_cannot_change_across_receipts(self):
        with self.assertRaisesRegex(ValueError,'order_asset_or_side_changed'):
            order_totals([receipt(),receipt(tx='0x'+'77'*32,token=456)],EXCHANGE,ORDER)

    def test_receiver_fee_is_not_assigned_wholly_to_each_order(self):
        r=receipt();other=deepcopy(r['logs'][0]);other['logIndex']='0x4';other['topics'][1]='0x'+'99'*32
        other['data']=payload([0,456,500000,1000000,50,0,0]);r['logs'].append(other);r['logs'][2]['data']=payload([150])
        self.assertEqual(order_totals([r],EXCHANGE,ORDER)['fee_units'],100)
        self.assertTrue(transaction_fee_totals(r,EXCHANGE)['agree'])

    def test_zero_contract_rate_means_unknown_upper_bound(self):self.assertIsNone(contract_fee_cap(1000000,0))

    def test_nonzero_contract_cap_covers_split_settlements(self):
        for bps in (1,100,500,9999):
            chunks=[1,17,200,1000000,1111007]
            self.assertLessEqual(sum(contract_fee_cap(x,bps) for x in chunks),contract_fee_cap(sum(chunks),bps))

    def test_invalid_units_and_bps_rejected(self):
        for gross,bps in [(-1,500),(1,-1),(1,10000),(1,True),(1,None)]:
            with self.assertRaises(ValueError):contract_fee_cap(gross,bps)

    def test_actual_high_buy_fee_is_recorded_not_erased_by_forecast(self):
        value=order_totals([receipt(fee=2000000)],EXCHANGE,ORDER)
        self.assertEqual(value['collateral_out_units'],3000000)

    def test_sell_fee_cannot_exceed_proceeds(self):
        with self.assertRaisesRegex(ValueError,'sell_fee_exceeds_proceeds'):order_totals([receipt(fee=3000000,side=1)],EXCHANGE,ORDER)

    def test_unsuccessful_receipt_rejected(self):
        r=receipt();r['status']='0x0'
        with self.assertRaisesRegex(ValueError,'unsuccessful_receipt'):order_totals([r],EXCHANGE,ORDER)

    def test_wrong_exchange_cannot_supply_target_order(self):
        with self.assertRaisesRegex(ValueError,'target_order_not_found'):order_totals([receipt()],'0x'+'ff'*20,ORDER)


if __name__=='__main__':unittest.main()
