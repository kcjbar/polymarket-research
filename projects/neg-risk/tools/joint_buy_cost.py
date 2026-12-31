"""Counterfactual bound for the ledger's explicit exponent-one fee model.

Not a venue fee specification. Callers must establish the actual fee/rounding
rules separately before using an analogous bound with real orders.
"""
from decimal import Decimal, InvalidOperation, ROUND_CEILING


def bound(quantity, limit, rate, fee_charge_cap):
    try:q,p,r=map(lambda x:Decimal(str(x)),(quantity,limit,rate))
    except (InvalidOperation,ValueError):raise ValueError('invalid_joint_cost_number') from None
    if not all(x.is_finite() for x in (q,p,r)) or q<=0 or not 0<p<1 or not 0<=r<=1:
        raise ValueError('invalid_joint_cost_number')
    if type(fee_charge_cap) is not int or fee_charge_cap<0 or (r and fee_charge_cap<1):
        raise ValueError('explicit_fee_charge_cap_required')
    # For 0<=r<=1, d[p+r*p*(1-p)]/dp=1+r-2*r*p>=0.
    # Each HALF_UP rounded fee may add at most half of the .00001 quantum.
    rounding=Decimal('.000005')*fee_charge_cap if r else Decimal(0)
    return q*(p+r*p*(1-p))+rounding


def highest_limit(quantity, rate, budget, fee_charge_cap, tick):
    """Largest tick strictly below the known total budget, not a promise of depth."""
    try:b,t=map(lambda x:Decimal(str(x)),(budget,tick))
    except (InvalidOperation,ValueError):raise ValueError('invalid_budget_or_tick') from None
    if not b.is_finite() or not t.is_finite() or b<=0 or not 0<t<1:
        raise ValueError('invalid_budget_or_tick')
    bound(quantity,t,rate,fee_charge_cap)
    low,high,best=1,int((1/t).to_integral_value(rounding=ROUND_CEILING))-1,None
    while low<=high:
        mid=(low+high)//2
        if bound(quantity,t*mid,rate,fee_charge_cap)<b:
            best=t*mid;low=mid+1
        else:high=mid-1
    return best
