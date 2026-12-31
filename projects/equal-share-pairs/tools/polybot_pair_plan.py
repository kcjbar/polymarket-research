"""Equal-share BUY/FOK planning for synthetic research only. No sending or fills.

Fee caps are caller-declared absolute collateral bounds for the planned quantity,
not inferred tariffs. References label evidence; this module cannot verify it.
"""
from decimal import Decimal, ROUND_DOWN
import json
from audit_polybot_position_risk import number

D = Decimal
STEP = D('.01')  # Pinned share-limit SDK quantity precision, not a profit threshold.
TICKS = {D(x) for x in ('.1', '.01', '.005', '.0025', '.001', '.0001')}


def reference(value):
    return isinstance(value, str) and bool(value.strip())


def nonnegative(value):
    value = number(value)
    if value < 0:
        raise ValueError('negative_value')
    return value


def draft_pair(condition, legs, *, mapping=None, additional_costs=None, cost_reference=None):
    """Reduce to the smaller requested share amount, never increase either leg.

    Missing market/cost evidence returns a blocked draft. Invalid supplied values
    raise. `synthetic_plan_ready` permits only registration in a synthetic journal;
    it proves neither available depth nor historical metadata validity nor fills.
    """
    if not reference(condition) or len(legs) != 2:
        raise ValueError('condition_and_two_legs_required')
    if any(not reference(l.get('id')) or not reference(l.get('token')) for l in legs):
        raise ValueError('leg_identity_required')
    if len({l['id'] for l in legs}) != 2 or len({l['token'] for l in legs}) != 2:
        raise ValueError('duplicate_leg_or_token')
    prices = [number(l['price']) for l in legs]
    requested = [number(l['quantity']) for l in legs]
    if any(not 0 < p < 1 for p in prices) or any(q <= 0 for q in requested):
        raise ValueError('price_or_quantity_out_of_range')
    qty = min(requested).quantize(STEP, rounding=ROUND_DOWN)
    if qty <= 0:
        raise ValueError('quantity_rounded_to_zero')
    reasons = []
    if mapping is None:
        reasons.append('binary_rules_mapping_unknown')
    else:
        if (mapping.get('condition') != condition or len(mapping.get('tokens', [])) != 2
            or set(mapping['tokens']) != {l['token'] for l in legs}):
            raise ValueError('binary_mapping_identity_mismatch')
        if not reference(mapping.get('collateral')) or not reference(mapping.get('reference')):
            reasons.append('collateral_or_rules_reference_unknown')
    model_legs = []
    fee_caps = []
    for leg, price in zip(legs, prices):
        ident = leg['id']
        if leg.get('tick') is None:
            reasons.append(ident + ':tick_unknown')
        else:
            tick = number(leg['tick'])
            if tick not in TICKS or price % tick:
                raise ValueError('unsupported_or_off_tick_limit:' + ident)
        if leg.get('min_shares') is None:
            reasons.append(ident + ':minimum_unknown')
        else:
            minimum = number(leg['min_shares'])
            if minimum <= 0:
                raise ValueError('positive_minimum_required')
            if qty < minimum:
                reasons.append(ident + ':below_minimum_after_equalizing')
        # Limit*qty is exactly representable in six-decimal collateral units.
        if price * qty * 1000000 != (price * qty * 1000000).to_integral_value():
            raise ValueError('encoded_amount_precision')
        cap = None if leg.get('fee_cap') is None else nonnegative(leg['fee_cap'])
        if cap is None:
            reasons.append(ident + ':fee_cap_unknown')
        if leg.get('fee_asset') != 'collateral':
            reasons.append(ident + ':collateral_fee_model_not_confirmed')
        if not reference(leg.get('fee_reference')):
            reasons.append(ident + ':fee_reference_unknown')
        fee_caps.append(cap)
        model_legs.append(dict(id=ident, token=leg['token'], quantity=str(qty),
            limit=str(price), fee_cap=None if cap is None else str(cap)))
    extra = None if additional_costs is None else nonnegative(additional_costs)
    if extra is None:
        reasons.append('additional_costs_unknown')
    if not reference(cost_reference):
        reasons.append('cost_reference_unknown')
    gross = qty * sum(prices)
    total = None if extra is None or None in fee_caps else gross + sum(fee_caps) + extra
    floor = None if total is None else qty - total
    if floor is not None and floor <= 0:
        reasons.append('net_not_strictly_positive')
    return dict(version='polybot-pair-plan.1', condition=condition,
        requested_quantities=list(map(str, requested)), quantity=str(qty),
        discarded_quantities=[str(q - qty) for q in requested], legs=model_legs,
        mapping=mapping, cost_reference=cost_reference,
        market_constraints=[dict(id=l['id'], tick=None if l.get('tick') is None else str(number(l['tick'])),
            min_shares=None if l.get('min_shares') is None else str(number(l['min_shares'])),
            fee_asset=l.get('fee_asset')) for l in legs],
        fee_references=[l.get('fee_reference') for l in legs],
        additional_costs=None if extra is None else str(extra),
        payout_if_both_fully_collected=str(qty), gross_limit_cost=str(gross),
        total_limit_cost=None if total is None else str(total),
        floor_at_limits=None if floor is None else str(floor),
        strictly_positive_at_limits=None if floor is None else floor > 0,
        synthetic_plan_ready=not reasons, blocking_reasons=reasons,
        available_depth_verified=False, live_admitted=False,
        fills_confirmed=False, realized_pnl=None, two_fok_orders_are_atomic=False)


def register_model(journal, event, basket, plan):
    """Register immutable full-budget terms; never calls prepare or any sender."""
    if not plan['synthetic_plan_ready']:
        return dict(ok=False, error='draft_not_ready', reasons=plan['blocking_reasons'])
    if journal.state().get('mode') != 'synthetic_reconciliation_only':
        raise ValueError('synthetic_journal_only')
    evidence = dict(mode='SYNTHETIC:declared-inputs-only', condition=plan['condition'],
        mapping=plan['mapping'], cost_reference=plan['cost_reference'], fee_references=plan['fee_references'])
    evidence['market_constraints'] = plan['market_constraints']
    return journal.configure_basket(event, basket, plan['legs'],
        payout=plan['payout_if_both_fully_collected'], additional_costs=plan['additional_costs'],
        cost_reference=json.dumps(evidence, sort_keys=True))


def confirmed_position_risk(journal, basket):
    """Read confirmed synthetic facts only. Never credits a payout or an exit.

    A potential future fill can change these quantities, so this is a snapshot,
    not a guarantee for open/unknown orders. Two equal targets are not two fills.
    """
    state = journal.state()
    policy = state['basket_policies'][basket]
    if len(policy['legs']) != 2:
        raise ValueError('two_leg_policy_required')
    quantities = []; debits = []; closed = []
    for leg in policy['legs']:
        order = state['orders'].get(leg['id'])
        q, debit, _ = journal.totals(state, order) if order else (D(0), D(0), D(0))
        quantities.append(q); debits.append(debit); closed.append(bool(order and order['closed']))
    minimum = min(quantities); residue = abs(quantities[0] - quantities[1])
    extra = policy['additional_costs']
    floor = None if extra is None else minimum - sum(debits) - number(extra)
    target = number(policy['payout'])
    status = ('unpaired' if residue else 'empty' if not minimum else
        'complete_pair' if minimum == target and all(closed) else 'paired_partial_or_open')
    return dict(mode=state['mode'], confirmed_quantities=list(map(str, quantities)),
        confirmed_debit_including_fees=str(sum(debits)), paired_quantity=str(minimum),
        residual_shares=str(residue), status=status, all_orders_closed=all(closed),
        snapshot_floor_before_settlement=None if floor is None else str(floor),
        account_blocked=journal.account()['blocked'], actual_venue_fills_verified=False,
        realized_pnl=None, payout_credited=False)
