"""Bounded same-venue paper scenarios on saved I004.1 books, never real fills."""
from datetime import datetime, timezone
from decimal import ROUND_CEILING
import hashlib
import json
from pathlib import Path

from arb_paper_ledger import D, PaperLedger, consume

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'reports/2026-11-19/arb_saved/confirmation.json'


def min_notional_quantity(levels, notional):
    remaining, quantity = D(notional), D(0)
    for price, size in sorted((D(x['price']), D(x['size'])) for x in levels):
        take = min(size, remaining / price)
        quantity += take; remaining -= take * price
        if remaining <= 0:
            return quantity.quantize(D('.01'), rounding=ROUND_CEILING)
    raise ValueError('insufficient_notional_depth')


def quote(book, quantity, side, rate='.05'):
    levels = [[str(p), str(q)] for p, q in sorted(((D(x['price']), D(x['size'])) for x in book[side]), reverse=side == 'bids')]
    gross, charged = consume(levels, quantity, D(rate))
    return dict(gross=str(gross), fee=str(charged))


def legs_for(books, quantity):
    legs = []
    for name, token in zip(('A', 'B'), books):
        left = quantity; worst = None
        for price, size in sorted((D(x['price']), D(x['size'])) for x in books[token]['asks']):
            take = min(left, size); left -= take; worst = price
            if left == 0: break
        if left: raise ValueError('short_book')
        legs.append(dict(id=name, token=token, qty=str(quantity), limit=str(worst), rate='.05'))
    return legs


def run_scenarios(folder, books, quantity):
    legs = legs_for(books, quantity)
    a, b = list(books)
    scenarios = []

    def new(name):
        path = folder / (name + '.db')
        ledger = PaperLedger(path, books=books, capital='250')
        ledger.prepare('prepare', legs)
        return ledger, path

    def finished(name, ledger, details=None):
        result = dict(name=name, **ledger.account(), cash_change=str(D(ledger.account()['cash']) - 250),
                      details=details or {}, scenario_fills_are_observed=False)
        scenarios.append(result); ledger.db.close()

    for name, payouts in [('full_below6', {a:'0', b:'1'}), ('full_between6and10', {a:'1', b:'1'}), ('full_atleast10', {a:'1', b:'0'}),
                          ('exception_A_half_B_zero', {a:'.5', b:'0'})]:
        ledger, path = new(name)
        ledger.fill('fillA', 'A', str(quantity)); ledger.fill('fillB', 'B', str(quantity))
        cash_after_fills = ledger.account()['cash']
        ledger.db.close(); ledger = PaperLedger(path)
        ledger.fill('fillA', 'A', str(quantity))  # delivery repeated after restart
        assert ledger.account()['cash'] == cash_after_fills
        try:
            ledger.redemption_request('unknown_cost', 'r', payouts, None)
            raise AssertionError('unknown cost accepted')
        except ValueError as exc: assert str(exc) == 'unknown_redemption_cost'
        ledger.redemption_request('request', 'r', payouts, '0')
        assert ledger.account()['cash'] == cash_after_fills
        ledger.redemption_confirm('confirm', 'r', 'simulated-receipt')
        after = ledger.account(); ledger.db.close(); ledger = PaperLedger(path)
        ledger.redemption_confirm('confirm_after_restart', 'r', 'simulated-receipt')
        assert ledger.account() == after
        finished(name, ledger, dict(redemption_cost='0 assumed for sensitivity only',
                                   cash_after_fills=cash_after_fills, restart_and_duplicate='PASS'))

    for name, first, other, token in [('A_only_exit', 'A', 'B', a), ('B_only_exit', 'B', 'A', b)]:
        ledger, _ = new(name); ledger.fill('first_fill', first, str(quantity))
        before = ledger.account()['reserved']; ledger.cancel_request('cancel_request', other)
        assert ledger.account()['reserved'] == before
        ledger.cancel_ack('cancel_ack', other); ledger.sell('exit', token, str(quantity), '.05')
        finished(name, ledger, dict(cancel_reserve_retained=True))

    ledger, _ = new('A_full_B_partial_late_fill')
    ledger.fill('fillA', 'A', str(quantity)); ledger.fill('fillB10', 'B', '10')
    before = ledger.account()['reserved']; ledger.cancel_request('cancel_request', 'B')
    assert ledger.account()['reserved'] == before
    ledger.fill('late_fillB2', 'B', '2'); ledger.cancel_ack('cancel_ack', 'B')
    ledger.sell('exit_excess_A', a, str(quantity - 12), '.05')
    ledger.redemption_request('request', 'r', {a:'0', b:'1'}, '0')
    ledger.redemption_confirm('confirm', 'r', 'simulated-receipt')
    finished('A_full_B_partial_late_fill', ledger, dict(late_fill_shares='2', paired_shares='12', excess_A=str(quantity - 12)))

    ledger, _ = new('B_full_A_partial')
    ledger.fill('fillB', 'B', str(quantity)); ledger.fill('fillA10', 'A', '10')
    ledger.cancel_request('cancel_request', 'A'); ledger.cancel_ack('cancel_ack', 'A')
    ledger.sell('exit_excess_B', b, str(quantity - 10), '.05')
    ledger.redemption_request('request', 'r', {a:'0', b:'1'}, '0')
    ledger.redemption_confirm('confirm', 'r', 'simulated-receipt')
    finished('B_full_A_partial', ledger, dict(paired_shares='10'))

    ledger, path = new('unknown_response_restart')
    ledger.unknown('unknownB', 'B'); before = ledger.account(); ledger.db.close(); ledger = PaperLedger(path)
    try:
        ledger.prepare('new_pair', [{**leg, 'id': leg['id']+'2'} for leg in legs])
        raise AssertionError('unknown order was retried')
    except ValueError as exc: assert str(exc) == 'reconciliation_pending'
    assert ledger.account() == before
    for oid in ('A','B'): ledger.cancel_ack('confirmed_cancel'+oid, oid)
    finished('unknown_response_restart', ledger, dict(no_resubmission=True))

    ledger, _ = new('shared_depth_reservation')
    before = ledger.account()
    try:
        ledger.prepare('duplicate_depth', [{**leg, 'id': leg['id']+'2'} for leg in legs])
        raise AssertionError('reserved depth counted twice')
    except ValueError as exc: assert str(exc) == 'depth_already_reserved'
    assert ledger.account() == before
    for oid in ('A','B'):
        ledger.cancel_request('request'+oid, oid); ledger.cancel_ack('ack'+oid, oid)
    finished('shared_depth_reservation', ledger, dict(no_depth_double_count=True))
    return scenarios, legs


def main():
    source = json.loads(SOURCE.read_text(encoding='utf-8'))
    assert source['rules_verified']
    assert source['rates'] == ['0.05', '0.05'], 'This saved-case replay requires the verified saved fee rates'
    books_by_token = {book['asset_id']:book for book in source['requests'][-1]['response']}
    books = {token:books_by_token[token] for token in source['legs']}
    assert all(book['tick_size'] == '0.001' for book in books.values())
    quantities = [min_notional_quantity(book['asks'], '1') for book in books.values()]
    q = max(quantities + [D(book['min_order_size']) for book in books.values()])
    folder = ROOT / 'reports/2026-11-19/arb_paper' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    folder.mkdir(parents=True)
    scenarios, legs = run_scenarios(folder, books, q)
    buy = [quote(book, q, 'asks') for book in books.values()]
    cost = sum((D(x['gross']) + D(x['fee']) for x in buy), D(0))
    profit = q - cost
    assert all(D(x['gross']) >= 1 for x in buy) and profit > 0
    full = next(s for s in scenarios if s['name'] == 'full_below6')
    assert D(full['cash_change']) == profit
    loss_A = -D(next(s for s in scenarios if s['name'] == 'A_only_exit')['cash_change'])
    loss_B = -D(next(s for s in scenarios if s['name'] == 'B_only_exit')['cash_change'])
    out = dict(version='arb-paper-replay.1', source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
        books_are_historical=True, actual_orders=0, actual_fills=0, actual_redemptions=0,
        scenarios_are_counterfactual=True, minimum_actual_buy_notional_assumption='1 per leg, tested conservatively; not server-verified',
        q=str(q), legs=legs, buys=buy, cost=str(cost), minimum_payout=str(q), paired_trading_profit=str(profit),
        earlier_marginal_profitable_prefix='35.56; larger minimum-valid basket includes slightly losing marginal levels while its TOTAL stays positive',
        scenarios=scenarios,
        overhead_sensitivity=[dict(additional_cost=str(extra), net=str(profit-extra), positive=profit-extra>0)
                              for extra in map(D, ['0','.01','.05','.10',str(profit),'.15','.50'])],
        all_or_nothing_failure_model=dict(
            A_first_success_probability_must_exceed=str(loss_A / (loss_A + profit)),
            B_first_success_probability_must_exceed=str(loss_B / (loss_B + profit)),
            assumption='Only success-with-minimum-payout or first-leg-full/second-none plus immediate static-book exit. No gas; not an estimated probability.'),
        actual_fee_overhead_known=False, server_order_acceptance_verified=False,
        live_admitted=False, sqlite_integrity='ok')
    for path in folder.glob('*.db'):
        import sqlite3
        with sqlite3.connect(path) as db: assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    (folder/'result.json').write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    pointer = dict(result=str((folder/'result.json').relative_to(ROOT)))
    (ROOT/'reports/2026-11-19/arb_paper/latest.json').write_text(json.dumps(pointer), encoding='utf-8')
    print(json.dumps(dict(result=pointer['result'], quantity=out['q'], cost=out['cost'],
        paired_trading_profit=out['paired_trading_profit'],
        scenarios=[dict(name=s['name'], cash_change=s['cash_change']) for s in scenarios],
        actual_orders=0, live_admitted=False), ensure_ascii=False))


if __name__ == '__main__': main()
