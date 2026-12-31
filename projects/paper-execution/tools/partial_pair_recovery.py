"""Bounded executable-size scenario comparison on saved books; never sends orders."""
from collections import Counter
from decimal import Decimal,ROUND_FLOOR
from replay_arb_paper import quote
from run_receipt_paper_integration import units
from receipt_paper_ledger import uint

GRID=10000  # Two decimal share precision, expressed in 1e-6 units.

def compare(legs,books,positions,cash_change_units,available_cash_units,*,statuses_confirmed,
            other_cost_units=None,per_order_extra_units=None,failure_allowance_units=None,reference_target_units=None):
    if len(legs)!=2 or len({l['token'] for l in legs})!=2:raise ValueError('two_distinct_assets_required')
    tokens=[l['token'] for l in legs]
    if set(positions)!=set(tokens) or type(cash_change_units) is not int:raise ValueError('bound_cash_and_positions_required')
    for value in [available_cash_units,*positions.values()]:uint(value)
    for value in (other_cost_units,per_order_extra_units,failure_allowance_units):
        if value is not None:uint(value)
    if reference_target_units is not None:uint(reference_target_units)
    if type(statuses_confirmed) is not bool:raise ValueError('explicit_status_confirmation_required')
    known=all(x is not None for x in (other_cost_units,per_order_extra_units,failure_allowance_units))
    cache={};rejected=Counter();seen=set();candidates=[]
    def cost(i,side,quantity):
        key=(i,side,quantity)
        if key in cache:return cache[key]
        l=legs[i];book=books[l['token']];q=Decimal(quantity)/1000000
        if quantity%GRID or q<Decimal(book['min_order_size']):raise ValueError('size_grid_or_minimum')
        try:v=quote(book,q,'asks' if side=='BUY' else 'bids',l['rate'])
        except ValueError:raise ValueError('insufficient_depth') from None
        gross,fee=units(v['gross']),units(v['fee'])
        # The lowest/highest consumed tick becomes the explicit limit of a new template.
        remaining=q;limit=None
        for row in sorted(book['asks' if side=='BUY' else 'bids'],key=lambda x:Decimal(x['price']),reverse=side=='SELL'):
            take=min(remaining,Decimal(row['size']))
            if take:limit=Decimal(row['price']);remaining-=take
            if not remaining:break
        if limit is None or limit/Decimal(book['tick_size'])!=(limit/Decimal(book['tick_size'])).to_integral_value():raise ValueError('invalid_limit_tick')
        notional=units(q*limit)
        if side=='BUY' and notional<1000000:raise ValueError('buy_notional_below_one')
        result=dict(token=l['token'],side=side,quantity_units=quantity,gross_units=gross,fee_units=fee,limit=str(limit),limit_notional_units=notional)
        cache[key]=result;return result
    def evaluate(target):
        actions=[];final=dict(positions);cash=cash_change_units;buy_debit=buy_reserve=0
        for i,t in enumerate(tokens):
            difference=target-positions[t];quantity=abs(difference)//GRID*GRID
            if not quantity:continue
            side='BUY' if difference>0 else 'SELL';a=cost(i,side,quantity);actions.append(a)
            if side=='BUY':
                final[t]+=quantity;cash-=a['gross_units']+a['fee_units'];buy_debit+=a['gross_units']+a['fee_units']
                buy_reserve+=a['limit_notional_units']+a['fee_units']
            else:final[t]-=quantity;cash+=a['gross_units']-a['fee_units']
        signature=tuple((a['token'],a['side'],a['quantity_units']) for a in actions)
        if signature in seen:return
        seen.add(signature)
        # Ordinary nested-market vectors [0,1], [1,1], [1,0]; no credited settlement.
        floor=cash+min(final.values())
        extras=None if not known else other_cost_units+len(actions)*per_order_extra_units+failure_allowance_units
        net=None if extras is None else floor-extras
        # Do not finance a BUY with a hypothetical, not yet confirmed SELL.
        funding=None if extras is None else buy_reserve+extras<=available_cash_units
        entry_allowed=bool(statuses_confirmed and known and funding and net>0)
        return dict(target_units=target,actions=actions,positions_units=final,cash_change_units=cash,
            ordinary_min_payout_units=min(final.values()),conditional_floor_before_other_costs_units=floor,
            estimated_future_fee_units=sum(a['fee_units'] for a in actions),
            future_buy_debit_units=buy_debit,
            future_buy_reserve_units=buy_reserve,
            extra_cost_units=extras,conditional_net_units=net,funded_without_future_sale_proceeds=funding,
            unmatched_units=max(final.values())-min(final.values()),positive_conditional_candidate=entry_allowed,
            fully_exited=not any(final.values()),actual_our_fills=0,live_admission=False)
    max_held=max(positions.values());best_prices=[]
    for t in tokens:
        prices=[Decimal(x['price']) for x in books[t]['asks'] if Decimal(x['size'])>0]
        best_prices.append(min(prices) if prices else None)
    upper=max_held
    if all(p is not None and p>0 for p in best_prices):
        # For z>=max(current positions), even fees=0 cannot buy beyond this cash bound.
        upper=max(upper,int((Decimal(available_cash_units)+sum(Decimal(positions[t])*p for t,p in zip(tokens,best_prices)))/sum(best_prices)))
    # Down-rounding two buy sizes may leave <one grid unit per asset unspent.
    upper=(upper//GRID+2)*GRID
    target_set=set(range(0,upper+1,GRID))|{0,*positions.values()}
    reference_error=None
    for target in dict.fromkeys([0,*([reference_target_units] if reference_target_units is not None else []),*positions.values(),*sorted(target_set)]):
        try:r=evaluate(target)
        except ValueError as exc:
            rejected[str(exc)]+=1
            if target==reference_target_units:reference_error=str(exc)
            continue
        if r:candidates.append(r)
    if () not in seen:
        floor=cash_change_units+min(positions.values());extras=None if not known else other_cost_units+failure_allowance_units
        net=None if extras is None else floor-extras;funded=None if extras is None else extras<=available_cash_units
        candidates.append(dict(target_units=None,kind='HOLD_EXISTING',actions=[],positions_units=dict(positions),cash_change_units=cash_change_units,
            ordinary_min_payout_units=min(positions.values()),conditional_floor_before_other_costs_units=floor,estimated_future_fee_units=0,future_buy_debit_units=0,future_buy_reserve_units=0,
            extra_cost_units=extras,conditional_net_units=net,funded_without_future_sale_proceeds=funded,
            unmatched_units=max(positions.values())-min(positions.values()),positive_conditional_candidate=bool(statuses_confirmed and known and funded and net>0),
            fully_exited=not any(positions.values()),actual_our_fills=0,live_admission=False))
    if not candidates:raise ValueError('no_hold_or_recovery_candidate')
    def rank(x):return (x['conditional_net_units'] if known else x['conditional_floor_before_other_costs_units'],-len(x['actions']),-x['unmatched_units'])
    ranked=sorted(candidates,key=rank,reverse=True)
    positives=[x for x in ranked if x['positive_conditional_candidate']]
    zero_or_reduced=[x for x in candidates if all(a['side']=='SELL' for a in x['actions'])]
    exits=[x for x in zero_or_reduced if x['target_units']==0]
    exact_match_existing=[x for x in candidates if x['target_units'] in positions.values()]
    cost_scenarios=[]
    for base,per_order,risk in [(50000,0,0),(100000,0,0),(250000,0,0),(0,50000,0),(0,0,100000)]:
        ranked_extra=sorted(candidates,key=lambda x:(x['conditional_floor_before_other_costs_units']-base-per_order*len(x['actions'])-risk,-len(x['actions'])),reverse=True)
        feasible=[x for x in ranked_extra if x['future_buy_reserve_units']+base+per_order*len(x['actions'])+risk<=available_cash_units]
        best=feasible[0] if feasible else None;net=best['conditional_floor_before_other_costs_units']-base-per_order*len(best['actions'])-risk if best else None
        cost_scenarios.append(dict(assumed_base_cost_units=base,assumed_per_order_cost_units=per_order,assumed_risk_allowance_units=risk,
            best_target_units=None if best is None else best['target_units'],best_net_units=net,actions=None if best is None else best['actions'],
            positive=bool(net is not None and net>0),costs_are_assumptions_not_verified=True))
    return dict(state='WAIT_STATUS' if not statuses_confirmed else 'WAIT_COSTS_OR_RISK' if not known else 'POSITIVE_SCENARIO' if positives else 'NO_POSITIVE_SCENARIO',
        best_conditional=ranked[0],selected=positives[0] if positives else None,
        exit=exits[0] if exits else None,best_reduction=max(zero_or_reduced,key=rank) if zero_or_reduced else None,
        match_existing_options=sorted(exact_match_existing,key=rank,reverse=True),
        restore_reference=next((x for x in candidates if x['target_units']==reference_target_units),None),restore_reference_rejection=reference_error,
        cost_sensitivity=cost_scenarios,
        top_options=ranked[:5],examined_targets=len(target_set),distinct_feasible_candidates=len(candidates),rejections=dict(rejected),
        search_upper_units=upper,search_basis='one-cent common-target grid plus exact current holdings; fundable growth bound',
        mixed_asymmetric_adjustments_not_exhaustive=True,unknown_costs_not_zero=not known,
        all_values_are_synthetic_projections=True,credited_payout_units=0,economic_net=None,live_admission=False)
