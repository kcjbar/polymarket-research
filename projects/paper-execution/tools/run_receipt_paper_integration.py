"""Offline adapter from saved book replay and foreign witness to separate durable journals."""
import hashlib
import json
from pathlib import Path
from decimal import Decimal
import tempfile
from receipt_paper_ledger import ReceiptPaperLedger
from fee_receipt_audit import ORDER_FILLED,words
from review_fresh_joint_baskets import MAIN_SHA
from audit_joint_basket_cost import diagnose
from run_shared_basket_paper import plans_for
from replay_arb_paper import quote

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/2026-11-21/receipt_paper_integration'
PRIMARY=ROOT/'reports/2026-11-21/fee_aggregation_primary'
EX='0xe111180000d2663c0091e4f400237545b87b996b'
COLLATERAL='0xc011a7e12a19f7b1f670d46f03b03f3342e82dfb'
OWNER='0x'+'12'*20
BLOCK='0x'+'34'*32

def identity(label):return '0x'+hashlib.sha256(label.encode()).hexdigest()
def units(x):
    value=Decimal(str(x))*1000000
    if value!=value.to_integral_value():raise ValueError('fractional_micro_units')
    return int(value)
def synthetic_receipt(label,order,token,gross,qty,fee):
    tx=identity('synthetic-tx-'+label)
    log=dict(address=EX,transactionHash=tx,blockHash=BLOCK,logIndex='0x1',removed=False,
        topics=[ORDER_FILLED,order,'0x'+'00'*12+OWNER[2:],'0x'+'00'*12+EX[2:]],
        data='0x'+''.join(f'{v:064x}' for v in [0,int(token),gross,qty,fee,0,0]))
    return dict(status='0x1',transactionHash=tx,blockHash=BLOCK,logs=[log])
def apply(ledger,r,provenance='synthetic'):
    return ledger.ingest(r,chain_id=137,canonical_block_hash=r['blockHash'],provenance=provenance)

def run(folder):
    main=Path(json.loads((ROOT/'reports/2026-11-20/shared_baskets/paper_result.json').read_text())['paper_database'])
    assert hashlib.sha256(main.read_bytes()).hexdigest()==MAIN_SHA
    raw=(ROOT/'reports/2026-11-21/shared_baskets_fresh/refresh.json').read_bytes();source=json.loads(raw)
    plans,books=plans_for(source);pair=next(x for x in plans if x['id']=='unemployment-6-10')
    legs=next(x['legs'] for x in diagnose(source) if x['id']==pair['id'])
    ledger=ReceiptPaperLedger(folder/'synthetic-pair.db',mode='synthetic_paper_receipts',owner=OWNER,collateral=COLLATERAL,exchanges=[EX],initial_cash_units=250000000)
    receipts=[]
    for leg in legs:
        q=units(leg['qty']);cost=quote(books[leg['token']],Decimal(leg['qty']),'asks',leg['rate']);order=identity('synthetic-order-'+leg['id'])
        ledger.register_intent(leg['id'],exchange=EX,order_hash=order,token=leg['token'],side='BUY',quantity_units=q,
            gross_limit_units=units(Decimal(leg['qty'])*Decimal(leg['limit'])),forecast_fee_units=units(cost['fee']))
        receipts.append((leg['id'],q,synthetic_receipt(leg['id'],order,leg['token'],units(cost['gross']),q,units(cost['fee']))))
    for iid,q,r in receipts:apply(ledger,r);ledger.confirm_terminal(iid,'filled',q,'synthetic replay completion; no actual order')
    pair_state=ledger.account();ledger.close();ledger=ReceiptPaperLedger(folder/'synthetic-pair.db')
    for _,_,r in receipts:assert apply(ledger,r)=='duplicate'
    assert ledger.account()==pair_state and pair_state['cash_units']==139540060
    ledger.close()
    witness_rows=json.loads((PRIMARY/'witness-raw.json').read_text());r=next(x['result'] for x in witness_rows if 'logs' in x.get('result',{}))
    order=json.loads((PRIMARY/'witness-selection.json').read_text())['positive_taker'][0]
    log=next(x for x in r['logs'] if x['topics'] and x['topics'][0].lower()==ORDER_FILLED and x['topics'][1].lower()==order.lower())
    side,token,making,taking,fee,_,_=words(log['data'],7);assert side==0 and fee==74750
    owner='0x'+log['topics'][2][-40:]
    witness=ReceiptPaperLedger(folder/'foreign-witness.db',mode='public_witness_validation',owner=owner,collateral=COLLATERAL,exchanges=[EX],initial_cash_units=10000000)
    witness.register_intent('foreign-order-validation',exchange=EX,order_hash=order,token=str(token),side='BUY',quantity_units=taking,gross_limit_units=making,
        forecast_fee_units=0,builder='0x'+f'{words(log["data"],7)[5]:064x}')
    apply(witness,r,'public_witness');witness.confirm_terminal('foreign-order-validation','filled',taking,'validation fixture quantity; not proof of foreign order status/FOK')
    w=witness.account();witness.close();witness=ReceiptPaperLedger(folder/'foreign-witness.db');assert apply(witness,r,'public_witness')=='duplicate';assert witness.account()==w;witness.close()
    assert w['cash_units']==6925250 and w['positions_units'][str(token)]==5980393 and w['paused']
    assert hashlib.sha256(main.read_bytes()).hexdigest()==MAIN_SHA
    return dict(mode='offline_diagnostic_only',source_sha256=hashlib.sha256(raw).hexdigest(),synthetic_pair=pair_state,
        synthetic_pair_cash_change_units=pair_state['cash_units']-250000000,foreign_witness=w,
        foreign_witness_transaction=r['transactionHash'],foreign_cash_baseline_is_hypothetical=True,
        foreign_forecast_zero_is_explicit_stress_fixture=True,foreign_order_terminal_status_is_fixture=True,
        restart_and_duplicate_checks=True,new_public_requests=0,actual_our_orders=0,actual_our_fills=0,signed_orders=0,
        forward_paper_started=False,live_admission=False,economic_net=None,other_costs=None,credited_payout=0,
        canonical_block_hash_is_explicit_input_not_live_rpc_verification=True,main_paper_unchanged=True,main_sha256=MAIN_SHA)

if __name__=='__main__':
    OUT.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='receipt-paper-replay-') as tmp:
        result=run(Path(tmp))
        # Durable proof databases stay local, separately from the canonical paper account.
        for name in ('synthetic-pair.db','foreign-witness.db'):(OUT/name).write_bytes((Path(tmp)/name).read_bytes())
    (OUT/'review.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
    print(json.dumps(dict(synthetic_cash_change=result['synthetic_pair_cash_change_units'],witness_fee=result['foreign_witness']['orders']['foreign-order-validation']['fee'],main_unchanged=True,live_admission=False)))
