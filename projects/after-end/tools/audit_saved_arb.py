"""Read-only I004.1 audit: saved aggregates plus one bounded current public-book pass.

No credentials, orders, background collection or changes to shared source files.
Current books cannot reconstruct October depth or fee parameters.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path('research-data/data/arb/snap_1792512336.jsonl').resolve()
D = lambda value: Decimal(str(value))
ZERO = Decimal(0)


def number(value):
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


def request(url, payload=None):
    record = dict(url=url, sent_ms=time.time_ns() // 1000000)
    req = urllib.request.Request(url, data=None if payload is None else json.dumps(payload).encode(),
        headers={'User-Agent': 'copypoly-saved-arb-audit/1', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
            record['http'] = response.status
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError('response_size_cap')
        record['response'] = json.loads(raw)
    except (OSError, ValueError) as exc:
        record['error'] = type(exc).__name__ + ': ' + str(exc)[:160]
    record['received_ms'] = time.time_ns() // 1000000
    return record


def historical(rows):
    positive = [row for row in rows if D(row['c_profit']) > 0]
    sharing = {}
    for i, row in enumerate(positive):
        for token in row['legs']:
            sharing.setdefault(token, []).append(i)
    overlaps = [dict(token=token, windows=indices) for token, indices in sharing.items() if len(indices) > 1]
    identity_errors, impossible_depth = [], []
    for i, row in enumerate(rows):
        for prefix in ('', 'c_'):
            q, cost, profit = (D(row[prefix + key]) for key in ('units', 'cost', 'profit'))
            if abs(q * D(row['payoff']) - cost - profit) > D('0.00000001'):
                identity_errors.append(dict(window=i, prefix=prefix))
            # Original implementation includes the fee in first-price and total cost.
            if q > 0 and cost / q + D('0.00000001') < D(row[prefix + 'first']):
                impossible_depth.append(dict(window=i, prefix=prefix))
    # A deliberately conservative illustrative subset, no shared token at all.
    # This removes double-counting by exclusion, NOT by pretending October depth survived.
    used, selected = set(), []
    for row in sorted(positive, key=lambda row: -D(row['c_profit'])):
        if not used.intersection(row['legs']):
            selected.append(row); used.update(row['legs'])
    return dict(rows=len(rows), confirmed_positive=len(positive),
        recorded_cost=sum((D(row['c_cost']) for row in positive), ZERO),
        recorded_profit=sum((D(row['c_profit']) for row in positive), ZERO),
        identity_errors=identity_errors, impossible_average_below_first=impossible_depth,
        overlapping_tokens=overlaps, raw_levels_saved=False, per_leg_fee_rates_saved=False,
        historical_independent_depth_and_fee_replay_possible=False,
        illustrative_token_disjoint=dict(windows=len(selected),
            cost=sum((D(row['c_cost']) for row in selected), ZERO),
            profit=sum((D(row['c_profit']) for row in selected), ZERO),
            descriptions=[row['event'] + ' | ' + row['desc'] for row in selected]),
        interpretation='Recorded conditional basket profits, not executions, not a daily return; disjoint subset is not an optimum or a verified portfolio.')


def walk(legs, rates, payoff, cap=None):
    """Common shares per leg, consuming all ask levels until marginal net <= 0.

    Fee rounding is modelled per consumed price level; actual match fragmentation
    can change the last decimals. Returns consumed chunks for a shared-book ledger.
    This maximizes the positive marginal prefix, not the largest quantity whose
    TOTAL profit stays positive. Minimum-notional sizing may need a larger prefix.
    """
    if not legs or any(not book for book in legs):
        return dict(units=ZERO, cost=ZERO, profit=ZERO, chunks=[])
    positions = [0] * len(legs)
    remaining = [book[0][1] for book in legs]
    q = gross = fees = ZERO
    chunks = []
    while True:
        prices = [book[positions[k]][0] for k, book in enumerate(legs)]
        marginal = sum((p + r * p * (1 - p) for p, r in zip(prices, rates)), ZERO)
        if marginal >= payoff:
            break
        step = min(remaining)
        if cap is not None:
            step = min(step, max(ZERO, (cap - gross - fees) / marginal))
        if step <= 0:
            break
        step_gross = sum(prices, ZERO) * step
        step_fees = sum(((step * r * p * (1 - p)).quantize(D('.00001'), rounding=ROUND_HALF_UP)
                         for p, r in zip(prices, rates)), ZERO)
        q += step; gross += step_gross; fees += step_fees
        chunks.append(dict(units=step, prices=prices, gross=step_gross, fee=step_fees))
        if cap is not None and gross + fees >= cap - D('.00001'):
            break
        exhausted = False
        for k, book in enumerate(legs):
            remaining[k] -= step
            if remaining[k] == 0:
                positions[k] += 1
                if positions[k] == len(book):
                    exhausted = True
                else:
                    remaining[k] = book[positions[k]][1]
        if exhausted:
            break
    return dict(units=q, gross=gross, fee=fees, cost=gross + fees,
                profit=q * payoff - gross - fees, chunks=chunks)


def live_pass(rows, fetch=request):
    calls = []
    slugs = sorted({row['event'] for row in rows})
    with ThreadPoolExecutor(max_workers=4) as pool:
        event_calls = list(pool.map(lambda slug: fetch('https://gamma-api.polymarket.com/events?slug=' + urllib.parse.quote(slug)), slugs))
    calls.extend(event_calls)
    events, token_markets = {}, {}
    for slug, call in zip(slugs, event_calls):
        event = next((ev for ev in call.get('response', []) if ev.get('slug') == slug), None)
        if event is None:
            continue
        events[slug] = event
        for market in event.get('markets', []):
            tokens = market.get('clobTokenIds') or []
            tokens = json.loads(tokens) if isinstance(tokens, str) else tokens
            for token in tokens:
                token_markets[token] = market
    tokens = sorted({token for row in rows for token in row['legs']
                     if token in token_markets and token_markets[token].get('acceptingOrders') and not token_markets[token].get('closed')})
    conditions = sorted({token_markets[token]['conditionId'] for token in tokens})
    with ThreadPoolExecutor(max_workers=4) as pool:
        info_calls = list(pool.map(lambda cond: fetch('https://clob.polymarket.com/clob-markets/' + cond), conditions))
    calls.extend(info_calls)
    rates = {}
    for cond, call in zip(conditions, info_calls):
        info = call.get('response', {})
        fd = info.get('fd') or {}
        if info.get('c') != cond or fd.get('e') != 1 or fd.get('to') is not True:
            continue
        rate = D(fd['r'])
        if not rate.is_finite() or rate < 0:
            continue
        info_tokens = {item['t'] for item in info.get('t', [])}
        for token in tokens:
            if token_markets[token]['conditionId'] == cond and token in info_tokens:
                rates[token] = rate
    book_call = fetch('https://clob.polymarket.com/books', [{'token_id': token} for token in tokens]) if tokens else dict(response=[], sent_ms=0, received_ms=0)
    calls.append(book_call)
    books = {book['asset_id']: book for book in book_call.get('response', [])}
    evaluated = []
    for row in rows:
        reasons = []
        markets = [token_markets.get(token) for token in row['legs']]
        event = events.get(row['event'])
        if any(market is None for market in markets):
            reasons.append('token_mapping_missing')
        elif any(market.get('closed') or not market.get('acceptingOrders') for market in markets):
            reasons.append('market_closed_or_not_accepting')
        if any(token not in rates for token in row['legs']):
            reasons.append('exact_current_fee_parameters_missing')
        if any(token not in books for token in row['legs']):
            reasons.append('current_book_missing')
        if row['kind'].startswith(('A1', '\u04101')) and event is not None:
            all_tokens = set()
            for market in event.get('markets', []):
                ts = market.get('clobTokenIds') or '[]'
                ts = json.loads(ts) if isinstance(ts, str) else ts
                if ts: all_tokens.add(ts[0])
            if not event.get('negRisk') or event.get('negRiskAugmented') or all_tokens != set(row['legs']):
                reasons.append('exclusive_exhaustive_outcome_set_not_verified')
        rec = dict(event=row['event'], kind=row['kind'], desc=row['desc'], legs=row['legs'],
                   payoff=row['payoff'], reasons=reasons, rules_verified=False,
                   net_after_funding_and_redemption_known=False, admitted=False)
        if not reasons:
            for token, market in zip(row['legs'], markets):
                if books[token]['market'] != market['conditionId']:
                    reasons.append('book_condition_mismatch')
            if not reasons:
                legs = [sorted((D(level['price']), D(level['size'])) for level in books[token]['asks'] if D(level['size']) > 0) for token in row['legs']]
                rs = [rates[token] for token in row['legs']]
                rec['uncapped'] = walk(legs, rs, D(row['payoff']))
                rec['historical_500_cap_comparison'] = walk(legs, rs, D(row['payoff']), D(500))
                min_size = max(D(books[token]['min_order_size']) for token in row['legs'])
                rec['protocol_minimum_shares'] = min_size
                rec['positive_trading_net_with_minimum_size'] = rec['uncapped']['units'] >= min_size and rec['uncapped']['profit'] > 0
                rec['rates'] = rs
                rec['book_timestamps_ms'] = [books[token].get('timestamp') for token in row['legs']]
        evaluated.append(rec)
    return dict(requests=calls, windows=evaluated, current_only=True, orders_sent=0,
                max_parallel_reads=4, source_events=len(slugs), available_books=len(books),
                explanation='One current quote pass; no claim October levels survived, no assumed fills, no automatic rule approval.')


def confirm_saved_pass(saved):
    """One retry for the two missing fee records and one re-read of the positive pair."""
    current = saved['current']
    fee_retries = [request(call['url']) for call in current['requests']
                   if '/clob-markets/' in call['url'] and call.get('error')]
    pair = next(row for row in current['windows'] if row.get('positive_trading_net_with_minimum_size'))
    event_call = next(call for call in current['requests'] if '/events?' in call['url'] and
                      pair['event'] in call['url'])
    event = next(ev for ev in event_call['response'] if ev['slug'] == pair['event'])
    mapped = []
    for token in pair['legs']:
        market = next(m for m in event['markets'] if token in json.loads(m['clobTokenIds']))
        mapped.append(market)
    descriptions_equal = mapped[0]['description'] == mapped[1]['description']
    # This proof is deliberately specific to this candidate, not a title-only parser.
    rules_verified = (descriptions_equal and mapped[0]['question'] == 'Will US unemployment reach at least 6.0% in 2026?' and
        mapped[1]['question'] == 'Will US unemployment reach at least 10.0% in 2026?' and
        pair['legs'][0] == json.loads(mapped[0]['clobTokenIds'])[0] and
        pair['legs'][1] == json.loads(mapped[1]['clobTokenIds'])[1] and
        all(json.loads(m['outcomes']) == ['Yes', 'No'] for m in mapped))
    fee_calls = [request('https://clob.polymarket.com/clob-markets/' + m['conditionId']) for m in mapped]
    rates = []
    for m, call in zip(mapped, fee_calls):
        info = call.get('response', {})
        fd = info.get('fd', {})
        assert info.get('c') == m['conditionId'] and fd.get('e') == 1 and fd.get('to') is True
        assert D(fd['r']) == D(m['feeSchedule']['rate'])
        rates.append(D(fd['r']))
    books_call = request('https://clob.polymarket.com/books', [{'token_id': token} for token in pair['legs']])
    books = {book['asset_id']: book for book in books_call.get('response', [])}
    assert set(books) == set(pair['legs'])
    assert all(books[token]['market'] == m['conditionId'] for token, m in zip(pair['legs'], mapped))
    legs = [sorted((D(level['price']), D(level['size'])) for level in books[token]['asks'] if D(level['size']) > 0)
            for token in pair['legs']]
    result = walk(legs, rates, D(pair['payoff']))
    return dict(requests=fee_retries + fee_calls + [books_call], event=pair['event'], desc=pair['desc'],
        legs=pair['legs'], result=result, rules_verified=rules_verified, rates=rates,
        rules_description_sha256=[hashlib.sha256(m['description'].encode()).hexdigest() for m in mapped],
        payoff_cases=[dict(max_u3='below 6%', payout=1), dict(max_u3='6% to below 10%', payout=2), dict(max_u3='at least 10%', payout=1)],
        protocol_minimum_shares=max(D(books[token]['min_order_size']) for token in pair['legs']),
        net_after_funding_and_redemption_known=False, orders_sent=0,
        timing='Two bounded observations; not a measured continuous lifetime or execution guarantee.')


def main():
    parser = argparse.ArgumentParser(); parser.add_argument('--live', action='store_true'); args = parser.parse_args()
    rows = [json.loads(line) for line in SOURCE.read_text(encoding='utf-8').splitlines()]
    out = dict(version='saved-arb-audit.1', generated_utc=datetime.now(timezone.utc).isoformat(),
               source=str(SOURCE), source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
               history=historical(rows))
    if args.live: out['current'] = live_pass(rows)
    folder = ROOT / 'reports/2026-11-19/arb_saved'; folder.mkdir(parents=True, exist_ok=True)
    (folder / 'audit.json').write_text(json.dumps(out, ensure_ascii=False, indent=2, default=number), encoding='utf-8')
    summary = dict(history=out['history'])
    if args.live:
        summary['current'] = dict(requests=len(out['current']['requests']), books=out['current']['available_books'],
            evaluated=sum('uncapped' in row for row in out['current']['windows']),
            positive=[{key: row[key] for key in ('event','desc','uncapped','protocol_minimum_shares')}
                      for row in out['current']['windows'] if row.get('positive_trading_net_with_minimum_size')])
    print(json.dumps(summary, ensure_ascii=False, default=number))


if __name__ == '__main__': main()
