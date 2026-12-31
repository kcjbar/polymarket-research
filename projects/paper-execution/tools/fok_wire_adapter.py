"""Offline CLOB wire adapter for SYNTHETIC v1, zero-fee BUY/taker FOK cases.

No credentials, network, signing or sending. Wire status is not chain verification.
Nonzero/unknown fees and maker/complementary routes are quarantined explicitly.
"""
from decimal import Decimal
import re
from fok_reconciliation import number

PROFILE='py-clob-client-v2/1.2.2;ctf-v1;synthetic-only'
INITIAL_CURSOR='MA=='
END_CURSOR='LTE='


def dec(value):
    if isinstance(value,bool) or value is None:
        raise ValueError('decimal_required')
    return number(value)


def canonical(value):
    return format(dec(value).normalize(),'f')


def text(value):
    if not isinstance(value,str) or not value:
        raise ValueError('nonempty_string_required')
    return value


def refs(value):
    if not isinstance(value,list) or any(not isinstance(x,str) or not x for x in value):
        raise ValueError('invalid_references')
    return sorted(set(value))


def mapping(value):
    if not isinstance(value,dict):raise ValueError('object_required')
    return value


def safe_evidence(raw):
    # Allowlist: never persist owner/API-key/auth/header fields from wire messages.
    keys={'event_type','type','id','orderID','status','success','asset_id','market','side',
          'price','size','original_size','size_matched','order_type','trader_side',
          'fee_rate_bps','makingAmount','takingAmount','taker_order_id','transaction_hash'}
    result={k:v for k,v in raw.items() if k in keys and isinstance(v,(str,int,bool,type(None)))}
    for key in ('tradeIDs','transactionsHashes','associate_trades'):
        if isinstance(raw.get(key),list):result[key]=[x for x in raw[key] if isinstance(x,str)]
    if isinstance(raw.get('maker_orders'),list):
        result['maker_orders']=[{k:v for k,v in row.items() if k in
            {'order_id','asset_id','side','price','matched_amount','fee_rate_bps'} and isinstance(v,(str,int,type(None)))}
            for row in raw['maker_orders'] if isinstance(row,dict)]
    return result


def parse_ack(raw):
    mapping(raw)
    if type(raw.get('success')) is not bool:
        raise ValueError('legacy_success_boolean_required')
    order_id=raw.get('orderID') or None
    if order_id is not None: text(order_id)
    if not raw['success']:
        if raw.get('tradeIDs') or raw.get('transactionsHashes'):
            raise ValueError('rejected_with_execution_references')
        return dict(status='rejected',exchange_id=order_id,evidence=dict(profile=PROFILE,kind='ack',trade_ids=[],hashes=[]))
    if raw.get('errorMsg'):
        raise ValueError('success_with_error')
    text(order_id)
    status=raw.get('status')
    if status not in {'live','matched','delayed','unmatched'}:
        raise ValueError('unknown_ack_status')
    # Raw API amounts are encoded base units. They are references, never fills.
    amounts={}
    for key in ('makingAmount','takingAmount'):
        if key in raw:
            value=text(raw[key])
            if not re.fullmatch(r'[0-9]+',value):
                raise ValueError('ambiguous_ack_amount_units')
            amounts[key]=str(Decimal(value)/1000000)
    return dict(status=status,exchange_id=order_id,evidence=dict(profile=PROFILE,kind='ack',
        trade_ids=refs(raw.get('tradeIDs',[])),hashes=refs(raw.get('transactionsHashes',[])),
        decimal_references=amounts,credited=False))


def parse_order(raw, intent, market):
    mapping(raw)
    if raw.get('id') != intent['exchange_id'] or raw.get('market') != market or raw.get('asset_id') != intent['token']:
        raise ValueError('order_identity_mismatch')
    if raw.get('side') != 'BUY' or raw.get('order_type') != 'FOK':
        raise ValueError('unsupported_order_side_or_type')
    if dec(raw.get('original_size')) != dec(intent['quantity']) or dec(raw.get('price')) != dec(intent['limit']):
        raise ValueError('order_terms_mismatch')
    matched=dec(raw.get('size_matched'))
    if matched > dec(intent['quantity']):
        raise ValueError('order_overfill_report')
    statuses={'LIVE':'live','MATCHED':'matched','DELAYED':'delayed','UNMATCHED':'unmatched',
        'CANCELED':'cancelled','CANCELED_MARKET_RESOLVED':'cancelled','INVALID':'rejected'}
    if raw.get('status') not in statuses:
        raise ValueError('unknown_order_status')
    associated=raw.get('associate_trades')
    return dict(status=statuses[raw['status']],exchange_id=intent['exchange_id'],evidence=dict(
        profile=PROFILE,kind='order',wire_status=raw['status'],size_matched=canonical(matched),
        associated_trade_ids=[] if associated is None else refs(associated),associated_is_complete=False))


def parse_trade(raw, intent, market, zero_fee_context):
    mapping(raw)
    if raw.get('taker_order_id') != intent['exchange_id'] or raw.get('market') != market or raw.get('asset_id') != intent['token']:
        raise ValueError('trade_identity_mismatch')
    if raw.get('trader_side') != 'TAKER' or raw.get('side') != 'BUY':
        raise ValueError('maker_or_nonbuy_requires_separate_adapter')
    status=raw.get('status')
    if status not in {'MATCHED','MINED','RETRYING','CONFIRMED','FAILED'}:
        raise ValueError('unknown_trade_status')
    # fee_rate_bps is a rate, not an actual paid fee or its denomination.
    if market not in zero_fee_context or dec(zero_fee_context[market]) != 0 or dec(raw.get('fee_rate_bps')) != 0:
        raise ValueError('nonzero_or_unknown_fee_requires_settlement_amounts')
    qty=dec(raw.get('size'));price=dec(raw.get('price'))
    if qty<=0 or not 0<price<1:
        raise ValueError('invalid_trade_quantity_or_price')
    makers=raw.get('maker_orders')
    if makers is None: makers=[]
    if not isinstance(makers,list):raise ValueError('invalid_maker_orders')
    gross=qty*price;calculation='trade_price'
    if makers:
        for maker in makers: mapping(maker)
        if len({text(m['order_id']) for m in makers}) != len(makers):
            raise ValueError('duplicate_maker_order')
        gross=Decimal(0);matched=Decimal(0)
        for maker in makers:
            if maker.get('asset_id') != intent['token'] or maker.get('side') != 'SELL':
                raise ValueError('complementary_or_mixed_route_requires_settlement_amounts')
            mq=dec(maker.get('matched_amount'));mp=dec(maker.get('price'))
            if mq<=0 or not 0<mp<1: raise ValueError('invalid_maker_execution')
            matched+=mq;gross+=mq*mp
        if matched != qty:raise ValueError('maker_quantity_sum_mismatch')
        calculation='sum_direct_maker_executions'
    tx=raw.get('transaction_hash')
    if status=='CONFIRMED' and (not isinstance(tx,str) or not re.fullmatch('0x[0-9a-fA-F]{64}',tx)):
        raise ValueError('confirmed_without_full_transaction_hash')
    return dict(trade_id=text(raw.get('id')),status=status,token=intent['token'],exchange_id=intent['exchange_id'],
        quantity=canonical(qty),gross=canonical(gross),fee='0',evidence=dict(profile=PROFILE,
            kind='trade',wire_status=status,transaction_hash=tx,calculation=calculation,fee_basis='explicit_zero_context_and_wire_rate',
            chain_verified=False))


def collect_trade_pages(pages):
    """Validate raw legacy pagination, not wallet coverage or a stable snapshot."""
    expected=INITIAL_CURSOR;seen=set();rows=[]
    if not isinstance(pages,list) or not pages:raise ValueError('no_pages')
    for entry in pages:
        mapping(entry)
        if expected==END_CURSOR or expected in seen or entry.get('requested_cursor')!=expected:
            raise ValueError('broken_or_extra_pagination')
        seen.add(expected);page=mapping(entry['response'])
        if not isinstance(page.get('data'),list):raise ValueError('missing_trade_page_data')
        cursor=text(page.get('next_cursor'))
        if cursor in seen:raise ValueError('cursor_cycle')
        if 'count' in page and (type(page['count']) is not int or page['count']!=len(page['data'])):
            raise ValueError('page_count_mismatch')
        rows.extend(page['data']);expected=cursor
    if expected!=END_CURSOR:raise ValueError('pagination_incomplete')
    return dict(rows=rows,pagination_complete=True,wallet_complete=False)


def parse_balance(raw):
    mapping(raw)
    value=text(raw.get('balance'))
    if not re.fullmatch('[0-9]+',value):raise ValueError('balance_base_units_required')
    return canonical(Decimal(value)/1000000)


class FokWireAdapter:
    def __init__(self, ledger, markets, zero_fee_context):
        if ledger.state()['mode']!='synthetic_reconciliation_only':raise ValueError('synthetic_ledger_required')
        self.ledger=ledger;self.markets=dict(markets);self.zero_fee_context=dict(zero_fee_context)

    def ingest(self,event,order_id,kind,raw):
        try:
            mapping(raw)
            intent=self.ledger.state()['orders'][order_id]
            market=self.markets[order_id]
            if kind=='ack':
                return self.ledger.response(event,order_id,**parse_ack(raw))
            if kind in {'rest_order','ws_order'}:
                if kind=='ws_order' and raw.get('event_type')!='order':raise ValueError('wrong_ws_order_event')
                return self.ledger.response(event,order_id,**parse_order(raw,intent,market))
            if kind in {'rest_trade','ws_trade'}:
                if kind=='ws_trade' and raw.get('event_type')!='trade':raise ValueError('wrong_ws_trade_event')
                parsed=parse_trade(raw,intent,market,self.zero_fee_context)
                if parsed['status']=='CONFIRMED' and any(x.get('wire_status')=='CONFIRMED'
                    and x.get('transaction_hash')!=parsed['evidence']['transaction_hash']
                    for x in intent.get('wire_trades',{}).get(parsed['trade_id'],[])):
                    raise ValueError('conflicting_confirmed_transaction_hash')
                return self.ledger.trade(event,order_id,**parsed)
            raise ValueError('unsupported_wire_kind')
        except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
            self.ledger.quarantine(event,str(exc),dict(order_id=order_id,kind=kind,
                fields=safe_evidence(raw) if isinstance(raw,dict) else {'invalid_container':True}))
            return dict(ok=False,error=str(exc))

    def synthetic_snapshot(self, *, pages, rest_orders, balances):
        """Only offline fixtures; pagination_complete alone must never close live state."""
        collected=collect_trade_pages(pages)
        mapping(rest_orders);mapping(balances);mapping(balances.get('positions'))
        s=self.ledger.state()
        if set(rest_orders)!=set(s['orders']):raise ValueError('missing_rest_orders')
        known={o['exchange_id']:oid for oid,o in s['orders'].items() if o['exchange_id']}
        associated={oid:set() for oid in s['orders']}
        for raw in collected['rows']:
            mapping(raw)
            oid=known.get(raw.get('taker_order_id'))
            if oid is None:raise ValueError('untracked_trade_or_maker_route')
            parsed=parse_trade(raw,s['orders'][oid],self.markets[oid],self.zero_fee_context)
            if parsed['status'] not in {'CONFIRMED','FAILED'}:raise ValueError('pending_trade_in_snapshot')
            stored=s['orders'][oid]['trades'].get(parsed['trade_id'])
            if stored is None or any(stored[k]!=parsed[k] for k in ('status','token','exchange_id','quantity','gross','fee')):
                raise ValueError('wire_trade_not_applied_or_conflicting')
            associated[oid].add(parsed['trade_id'])
        proof={}
        for oid,o in s['orders'].items():
            raw=rest_orders[oid];parsed=parse_order(raw,o,self.markets[oid])
            q,debit,_=self.ledger.totals(s,o)
            if associated[oid]!=set(o['trades']):raise ValueError('trade_history_incomplete')
            referenced=set().union(*(set(x.get('trade_ids',[])) | set(x.get('associated_trade_ids',[])) for x in o.get('wire_responses',[])))
            if not referenced.issubset(associated[oid]):raise ValueError('missing_referenced_trade')
            if dec(raw['size_matched'])!=q:raise ValueError('cumulative_size_mismatch')
            if q==dec(o['quantity']) and raw['status']=='MATCHED':terminal='filled'
            elif q==0 and raw['status'] in {'CANCELED','CANCELED_MARKET_RESOLVED','INVALID'}:
                terminal='rejected' if raw['status']=='INVALID' else 'cancelled'
            else:raise ValueError('nonterminal_or_partial_fok')
            proof[oid]=dict(exchange_id=o['exchange_id'],trade_ids=sorted(associated[oid]),
                status=terminal,quantity=str(q),debit=str(debit))
        account=self.ledger.account()
        if set(balances['positions'])!=set(account['positions']):raise ValueError('missing_token_balances')
        return dict(source='synthetic',complete=True,revision=s['revision'],orders=proof,
            cash=parse_balance(balances['cash']),positions={t:parse_balance(b) for t,b in balances['positions'].items()})

    def reconcile(self,event,*,pages,rest_orders,balances):
        try:
            snapshot=self.synthetic_snapshot(pages=pages,rest_orders=rest_orders,balances=balances)
            return self.ledger.reconcile(event,snapshot)
        except (ValueError,KeyError,TypeError,ArithmeticError) as exc:
            self.ledger.quarantine(event,str(exc),dict(profile=PROFILE,kind='snapshot_validation_failure'))
            return dict(ok=False,error=str(exc))
