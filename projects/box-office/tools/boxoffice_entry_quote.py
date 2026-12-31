"""Decimal-only hypothetical share-limit BUY quote; no fills, cash or network IO.

Fee rounding/cap is a declared model, not a verified exchange receipt policy.
"""
from decimal import Decimal,InvalidOperation,ROUND_DOWN,ROUND_CEILING,ROUND_HALF_UP

D=Decimal
STEP=D('.01')
FEE_STEP=D('.00001')
TICKS={D(x) for x in ('0.1','0.01','0.005','0.0025','0.001','0.0001')}


def num(value,name):
    if value is None or isinstance(value,bool):raise ValueError(name+'_unknown_or_invalid')
    try:value=D(str(value))
    except (InvalidOperation,ValueError):raise ValueError(name+'_unknown_or_invalid')
    if not value.is_finite() or value<0:raise ValueError(name+'_unknown_or_invalid')
    return value


def normalize(asks,tick):
    tick=num(tick,'tick')
    if tick not in TICKS:raise ValueError('unsupported_pinned_sdk_tick')
    rows=[];seen=set()
    if not isinstance(asks,list):raise ValueError('asks_list_required')
    for row in asks:
        if not isinstance(row,(list,tuple)) or len(row)!=2:raise ValueError('price_size_required')
        price,size=num(row[0],'price'),num(row[1],'size')
        if not 0<price<1 or price%tick:raise ValueError('price_out_of_range_or_off_tick')
        if price in seen:raise ValueError('duplicate_price_level_ambiguous_depth')
        seen.add(price)
        if size:rows.append((price,size))
    if not rows:raise ValueError('empty_asks')
    return sorted(rows)


def quote(asks,requested_quantity,*,tick,min_shares,fee_rate,additional_costs=None,probability=None,max_price=None):
    levels=normalize(asks,tick);minimum=num(min_shares,'minimum')
    if minimum<=0:raise ValueError('positive_minimum_required')
    rate=num(fee_rate,'fee_rate')
    if rate>1:raise ValueError('fee_coefficient_out_of_range')
    requested=num(requested_quantity,'quantity');quantity=requested.quantize(STEP,rounding=ROUND_DOWN)
    if quantity<=0 or quantity<minimum:raise ValueError('rounded_quantity_below_market_minimum')
    ceiling=1-num(tick,'tick') if max_price is None else num(max_price,'max_price')
    if not 0<ceiling<1:raise ValueError('max_price_out_of_range')
    left=quantity;gross=fee_exact=fee_rounded=D(0);used=[]
    for price,size in levels:
        if price>ceiling:break
        take=min(size,left)
        if take:
            charged=take*rate*price*(1-price)
            gross+=take*price;fee_exact+=charged;fee_rounded+=charged.quantize(FEE_STEP,rounding=ROUND_HALF_UP)
            used.append(dict(price=str(price),quantity=str(take)))
            left-=take
        if not left:break
    if left:raise ValueError('insufficient_depth_at_price_cap')
    limit=D(used[-1]['price']);maker=quantity*limit
    if maker*1000000!=(maker*1000000).to_integral_value():raise ValueError('encoded_amount_precision')
    # p*(1-p)<=1/4. Additional rounding allowance assumes <=one fee rounding per consumed level.
    fee_cap=D(0) if rate==0 else (quantity*rate/4+len(used)*FEE_STEP).quantize(FEE_STEP,rounding=ROUND_CEILING)
    reserve=maker+fee_cap
    extra=None if additional_costs is None else num(additional_costs,'additional_costs')
    prob=None if probability is None else num(probability,'probability')
    if prob is not None and prob>1:raise ValueError('probability_out_of_range')
    net=None if extra is None else quantity-gross-fee_rounded-extra
    expected=None if extra is None or prob is None else prob*quantity-reserve-extra
    return dict(requested_quantity=str(requested),quantity=str(quantity),discarded_fraction=str(requested-quantity),
        limit=str(limit),used_levels=used,gross=str(gross),fee_formula_exact=str(fee_exact),
        fee_model_rounded=str(fee_rounded),gross_plus_fee_model=str(gross+fee_rounded),
        max_maker=str(maker),fee_cap_model=str(fee_cap),reserve_model=str(reserve),
        maker_units=int(maker*1000000),taker_units=int(quantity*1000000),
        additional_costs=None if extra is None else str(extra),
        net_if_yes=None if net is None else str(net),
        net_at_limits_if_yes=None if extra is None else str(quantity-reserve-extra),
        expected_net_at_limits=None if expected is None else str(expected),
        positive_expected_net_at_limits=None if expected is None else expected>0,
        fee_rounding_policy_verified=False,fee_cap_assumes_one_rounding_per_depth_level=True,
        actual_fill_confirmed=False,live_admitted=False)


def size_for_budget(asks,budget,*,tick,min_shares,fee_rate,additional_costs,max_price=None):
    budget=num(budget,'budget');extra=num(additional_costs,'additional_costs')
    levels=normalize(asks,tick);minimum=num(min_shares,'minimum')
    ceiling=1-num(tick,'tick') if max_price is None else num(max_price,'max_price')
    if minimum<=0 or budget<=extra:raise ValueError('budget_below_minimum')
    eligible=[(p,s) for p,s in levels if p<=ceiling]
    if not eligible:raise ValueError('insufficient_depth_at_price_cap')
    low=int((minimum/STEP).to_integral_value(rounding=ROUND_CEILING))
    upper=min(sum((s for p,s in eligible),D(0)),(budget-extra)/eligible[0][0])
    high=int((upper/STEP).to_integral_value(rounding=ROUND_DOWN));best=None
    while low<=high:
        units=(low+high)//2
        candidate=quote(asks,str(units*STEP),tick=tick,min_shares=min_shares,fee_rate=fee_rate,
            additional_costs=str(extra),max_price=max_price)
        if D(candidate['reserve_model'])+extra<=budget:best=candidate;low=units+1
        else:high=units-1
    if best is None:raise ValueError('budget_below_minimum')
    best['total_budget_model']=str(budget)
    best['budget_includes_extra_and_fee_cap']=True
    return best
