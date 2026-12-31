"""Read-only CTF Exchange V2 collateral fee reconciliation, independent of book levels.

OrderFilled is the per-order source. FeeCharged is only a transaction-wide
cross-check. OrdersMatched repeats taker amounts and must not be added again.
"""
from decimal import Decimal

ORDER_FILLED='0xd543adfd945773f1a62f74f0ee55a5e3b9b1a28262980ba90b1a89f2ea84d8ee'
FEE_CHARGED='0x55bb3cade9d43b798a4fe5ffdd05024b2d7870df53920673bfc7e68047cd0ab1'


def contract_fee_cap(gross_units,max_fee_bps):
    """Aggregate upper bound across settlements when a nonzero onchain cap exists."""
    if type(gross_units) is not int or gross_units<0 or type(max_fee_bps) is not int or not 0<=max_fee_bps<10000:
        raise ValueError('invalid_units_or_bps')
    # Fees.sol explicitly skips its check at zero; this is not a zero-fee schedule.
    if max_fee_bps==0:return None
    return gross_units*max_fee_bps//10000


def unique_logs(receipts,exchange,chain_id=137):
    seen={}
    for receipt in receipts:
        if receipt.get('status')!='0x1':raise ValueError('unsuccessful_receipt')
        for log in receipt['logs']:
            if log['address'].lower()!=exchange.lower():continue
            if log.get('removed'):raise ValueError('reorg_requires_reconciliation')
            if log.get('blockHash')!=receipt['blockHash'] or log.get('transactionHash')!=receipt['transactionHash']:
                raise ValueError('receipt_log_identity_mismatch')
            key=(chain_id,log['transactionHash'],int(log['logIndex'],16))
            normalized=(log['blockHash'],log['address'].lower(),tuple(x.lower() for x in log['topics']),log['data'].lower())
            if key in seen and seen[key][0]!=normalized:raise ValueError('conflicting_log')
            seen[key]=(normalized,log)
    return [x[1] for _,x in sorted(seen.items())]


def words(data,count):
    if not isinstance(data,str) or not data.startswith('0x') or len(data)!=2+64*count or any(c not in '0123456789abcdefABCDEF' for c in data[2:]):raise ValueError('invalid_event_payload')
    return [int(data[i:i+64],16) for i in range(2,len(data),64)]


def order_totals(receipts,exchange,order_hash,chain_id=137):
    fees=making=taking=0;side=token=None;events=[]
    for log in unique_logs(receipts,exchange,chain_id):
        if not log['topics'] or log['topics'][0].lower()!=ORDER_FILLED:continue
        if len(log['topics'])!=4:raise ValueError('invalid_order_event_topics')
        if log['topics'][1].lower()!=order_hash.lower():continue
        s,t,m,k,f,_,_=words(log['data'],7)
        if s not in (0,1):raise ValueError('invalid_order_side')
        if side is not None and (s!=side or t!=token):raise ValueError('order_asset_or_side_changed')
        if s==1 and f>k:raise ValueError('sell_fee_exceeds_proceeds')
        side,token=s,t;making+=m;taking+=k;fees+=f
        events.append(dict(tx=log['transactionHash'],index=int(log['logIndex'],16),fee_units=f,making_units=m,taking_units=k))
    if side is None:raise ValueError('target_order_not_found')
    return dict(order_hash=order_hash,side='BUY' if side==0 else 'SELL',token_id=str(token),making_units=making,taking_units=taking,
        fee_units=fees,fee_decimal=str(Decimal(fees)/1000000),events=events,
        collateral_out_units=making+fees if side==0 else 0,collateral_in_units=taking-fees if side==1 else 0,
        shares_units=taking if side==0 else making)


def transaction_fee_totals(receipt,exchange,chain_id=137):
    per_order=charged=0
    for log in unique_logs([receipt],exchange,chain_id):
        if not log['topics']:continue
        if log['topics'][0].lower()==ORDER_FILLED:per_order+=words(log['data'],7)[4]
        elif log['topics'][0].lower()==FEE_CHARGED:charged+=words(log['data'],1)[0]
    return dict(order_fees_units=per_order,fee_charged_units=charged,agree=per_order==charged,
                add_fee_charged_to_order_fees=False)
