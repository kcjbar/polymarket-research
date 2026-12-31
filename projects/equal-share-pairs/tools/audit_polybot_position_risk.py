"""Offline, conditional binary payout arithmetic. Never simulates or submits fills."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = Path('research-data').resolve()
FOLDER = ROOT / 'reports/2026-11-21/polybot_position_risk'
SOURCE_HASHES = {
    'strategy-service/src/main/java/com/polybot/hft/polymarket/strategy/service/QuoteCalculator.java':
        '7b5a0a4d3304f99f3f9745b4caded995b4ff8d6367a22f1f8e02dff0e75e52c8',
    'executor-service/src/main/java/com/polybot/hft/executor/sim/PaperExchangeSimulator.java':
        '9b9c97318391bc05090c8f75ab52ad45e53a07b14f11f6f41d04c9fbce5a01a8',
}
D = Decimal


def number(value):
    if value is None or isinstance(value, bool):
        raise ValueError('number_required')
    try:
        result = D(str(value))
    except InvalidOperation as exc:
        raise ValueError('number_required') from exc
    if not result.is_finite():
        raise ValueError('finite_number_required')
    return result


def after_costs(floor, fees=None, other_costs=None):
    """Positive only if both expense inputs are known; unknown is never zero."""
    floor = number(floor)
    costs = [None if x is None else number(x) for x in (fees, other_costs)]
    if any(x is not None and x < 0 for x in costs):
        raise ValueError('nonnegative_cost_required')
    if None in costs:
        return dict(net=None, strictly_positive=None)
    net = floor - sum(costs)
    return dict(net=str(net), strictly_positive=net > 0)


def pair_risk(prices, quantities, fees=None, other_costs=None):
    if len(prices) != 2 or len(quantities) != 2:
        raise ValueError('two_legs_required')
    p = list(map(number, prices)); q = list(map(number, quantities))
    if any(not 0 < x < 1 for x in p) or any(x <= 0 for x in q):
        raise ValueError('price_or_quantity_out_of_range')
    paired = min(q)
    gross = sum(pi * qi for pi, qi in zip(p, q))
    matched_cost = paired * sum(p)
    matched_floor = paired - matched_cost
    residual_cost = gross - matched_cost
    floor = paired - gross
    if floor != matched_floor - residual_cost:
        raise AssertionError('cost_partition_identity')
    return dict(prices=list(map(str, p)), quantities=list(map(str, q)),
        gross=str(gross), payout_by_winner=list(map(str, q)),
        minimum_payout=str(paired), maximum_payout=str(max(q)),
        floor_before_costs=str(floor), ceiling_before_costs=str(max(q) - gross),
        matched_cost=str(matched_cost), matched_floor_before_costs=str(matched_floor),
        residual_shares=str(max(q) - paired), residual_cost=str(residual_cost),
        one_leg_loss_before_costs=[str(-pi * qi) for pi, qi in zip(p, q)],
        original_after_costs=after_costs(floor, fees, other_costs),
        original_floor_cannot_be_positive_with_nonnegative_costs=floor <= 0,
        equalized=dict(quantity=str(paired), gross=str(matched_cost),
            floor_before_costs=str(matched_floor),
            combined_expenses_must_be_strictly_less_than=str(matched_floor) if matched_floor > 0 else None,
            after_costs=after_costs(matched_floor, fees, other_costs)),
        fills_verified=False, live_admission=False)


def audit_rows(rows):
    groups = defaultdict(list)
    for row in rows:
        if row['skew'] == 0:
            groups[(row['cond'], row['ms'])].append(row)
    result = []
    for (condition, timestamp), pair in sorted(groups.items()):
        if len(pair) != 2 or len({r['token'] for r in pair}) != 2:
            raise ValueError('two_distinct_tokens_per_snapshot_required')
        item = pair_risk([r['price'] for r in pair], [r['qty'] for r in pair])
        item.update(condition=condition, ms=timestamp,
            tokens=[r['token'] for r in pair],
            old_guard_admit=[r['guard']['admit'] for r in pair])
        result.append(item)
    return result


def limits(rows, field):
    values = [D(r[field]) for r in rows]
    return dict(min=str(min(values)), max=str(max(values)))


def main():
    verified = {}
    source = BASE / 'data/audit/github-bots-intake-2026-11-07/ent0n29__polybot/files'
    for name, expected in SOURCE_HASHES.items():
        digest = hashlib.sha256((source / name).read_bytes()).hexdigest()
        if digest != expected:
            raise ValueError('saved_java_source_changed:' + name)
        verified[name] = digest
    path = BASE / 'data/audit/polybot-java-replay/decisions.json'
    raw = path.read_bytes(); digest = hashlib.sha256(raw).hexdigest()
    ref = json.loads((BASE / 'reports/GITHUB_POLYBOT_REPLAY_2026-11-07.json').read_text(encoding='utf-8-sig'))
    if digest != ref['decisions_sha256']:
        raise ValueError('saved_decisions_changed')
    pairs = audit_rows(json.loads(raw))
    if len(pairs) != 425 or len({p['condition'] for p in pairs}) != 5:
        raise ValueError('archive_scope_changed')
    summary = dict(snapshot_pairs=len(pairs), conditions=5, rows_used=len(pairs) * 2,
        original_negative_floor=sum(D(p['floor_before_costs']) < 0 for p in pairs),
        equalized_positive_before_costs=sum(D(p['matched_floor_before_costs']) > 0 for p in pairs),
        ranges={field: limits(pairs, field) for field in ('gross', 'minimum_payout',
            'floor_before_costs', 'ceiling_before_costs', 'matched_floor_before_costs',
            'residual_shares', 'residual_cost')},
        old_guard_counts=dict(Counter(str(a) for p in pairs for a in p['old_guard_admit'])),
        by_condition={c: dict(snapshots=len(sub := [p for p in pairs if p['condition'] == c]),
            original_floor=limits(sub, 'floor_before_costs'),
            equalized_floor=limits(sub, 'matched_floor_before_costs')) for c in sorted({p['condition'] for p in pairs})})
    output = dict(version='polybot-position-risk.1', summary=summary, pairs=pairs,
        decisions_sha256=digest, source_sha256=verified,
        payout_assumption='Two complementary exhaustive binary outcomes, same collateral, one dollar per winning share; mapping inherited from prior archive review, not proved by distinct token IDs.',
        prices_assumption='Both BUY orders fully filled at saved limit prices, no rewards/rebates; not an observed fill or a depth estimate.',
        full_costs_known=False, historical_fees=None, merge_or_redeem_cost=None,
        hold_time=None, probability=None, expected_pnl=None, realized_pnl=None,
        independent_trades=None, summed_snapshot_income=None,
        actual_http_calls=0, actual_orders=0, new_paid_credits_used=0,
        original_equal_dollar_bundle_rejected=all(D(p['floor_before_costs']) <= 0 for p in pairs),
        equalized_live_admission=False)
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / 'result.json').write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
