"""Pure strict resolver of saved binary Gamma responses; no cash or network IO."""
from decimal import Decimal,InvalidOperation
import json


def resolve_yes(condition_id,response):
    if not isinstance(condition_id,str) or not condition_id or not isinstance(response,list):
        raise ValueError('condition_and_market_list_required')
    matches=[m for m in response if isinstance(m,dict) and m.get('conditionId')==condition_id]
    if len(matches)!=1:raise ValueError('exact_unique_condition_required')
    market=matches[0]
    if market.get('closed') is not True or market.get('umaResolutionStatus')!='resolved':
        raise ValueError('final_resolved_market_required')
    def array(value):
        if isinstance(value,str):value=json.loads(value)
        if not isinstance(value,list) or len(value)!=2:raise ValueError('binary_outcomes_required')
        return value
    labels=array(market.get('outcomes'));prices=array(market.get('outcomePrices'))
    if any(not isinstance(x,str) for x in labels):raise ValueError('named_outcomes_required')
    labels=[x.strip().casefold() for x in labels]
    if sorted(labels)!=['no','yes']:raise ValueError('unique_yes_no_required')
    if any(isinstance(x,bool) for x in prices):raise ValueError('numeric_prices_required')
    try:prices=[Decimal(str(x)) for x in prices]
    except InvalidOperation:raise ValueError('numeric_prices_required')
    if any(not x.is_finite() or x not in (Decimal(0),Decimal(1)) for x in prices) or sum(prices)!=1:
        raise ValueError('unambiguous_final_binary_payout_required')
    return dict(condition_id=condition_id,yes_payout=str(prices[labels.index('yes')]),
        no_payout=str(prices[labels.index('no')]),source='saved_gamma_resolved',actual_redemption=False)
