"""Review saved public Kalshi/Polymarket books at nominal USD parity, no orders."""
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / 'reports/2026-11-19/crossvenue'
read = lambda name: json.loads((DIRECTORY / name).read_text())
fresh = read('fresh_books.json')['requests']
kalshi = fresh[0]['response']['orderbook_fp']
poly = fresh[1]['response']
market = read('kalshi_market.json')['response']['market']
series = read('kalshi_series.json')['response']['series']
assert market['ticker'] == 'KXNBAGAME-26NOV19GSWMEM-GSW'
assert market['status'] == 'active' and market['notional_value_dollars'] == '1.0000'
assert series['fee_multiplier'] == 1 and series['fee_type'] == 'quadratic_with_maker_fees'
assert 'fair price' in market['rules_secondary']
condition = '0xa6319871e39acdb207eceb1962f360b7010cff612222ca1b23456ae43260f4ae'
tokens = ['64462277187423595454491401099410474215725616712133752523716201458117617556641',
          '104728216614871395522728614877241762035159463023701864857979066359615345094962']
assert {book['asset_id'] for book in poly} == set(tokens)
assert all(book['market'] == condition for book in poly)


def levels(items):
    return [(Decimal(price), Decimal(size)) for price, size in items]


def fee(quantity, price, venue):
    rate, precision, rounding = (Decimal('.05'), Decimal('.00001'), ROUND_HALF_UP) if venue == 'polymarket' else (Decimal('.07'), Decimal('.0001'), ROUND_CEILING)
    return (quantity * rate * price * (1 - price)).quantize(precision, rounding=rounding)


def walk(book, venue, buy):
    left = Decimal(10)
    gross = fees = Decimal(0)
    for price, size in sorted(book, reverse=not buy):
        take = min(left, size)
        gross += price * take
        fees += fee(take, price, venue)
        left -= take
        if left == 0:
            break
    return dict(gross=gross, fee=fees, left=left)


books = {}
for name, token in zip(('poly_warriors', 'poly_grizzlies'), tokens):
    book = next(book for book in poly if book['asset_id'] == token)
    books[name] = dict(venue='polymarket', asks=levels((x['price'], x['size']) for x in book['asks']),
                       bids=levels((x['price'], x['size']) for x in book['bids']))
yes, no = levels(kalshi['yes_dollars']), levels(kalshi['no_dollars'])
books['kalshi_yes'] = dict(venue='kalshi', bids=yes, asks=[(1 - p, q) for p, q in no])
books['kalshi_no'] = dict(venue='kalshi', bids=no, asks=[(1 - p, q) for p, q in yes])
out = dict(version='crossvenue-case.1', rules_equivalent=False, admitted=False,
           currency_assumption='Nominal USD parity with Polymarket collateral; funding/FX costs excluded',
           rules_reason='Kalshi fair-price cancellation differs from Polymarket 50/50',
           combinations=[], immediate_unpaired_exit={}, orders_sent=0)
for a, b in [('poly_warriors', 'kalshi_no'), ('kalshi_yes', 'poly_grizzlies')]:
    first, second = (walk(books[name]['asks'], books[name]['venue'], True) for name in (a, b))
    assert first['left'] == second['left'] == 0
    cost = sum(x['gross'] + x['fee'] for x in (first, second))
    out['combinations'].append(dict(legs=[a, b], quantity=10, cost=cost,
                                    nominal_normal_result_pnl=Decimal(10) - cost))
for name, book in books.items():
    buy = walk(book['asks'], book['venue'], True)
    sell = walk(book['bids'], book['venue'], False)
    assert buy['left'] == sell['left'] == 0
    out['immediate_unpaired_exit'][name] = sell['gross'] - sell['fee'] - buy['gross'] - buy['fee']
path = Path('research-data/research/github_bots/arbitrage/two_leg_ledger.py')
spec = importlib.util.spec_from_file_location('two_leg', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
with tempfile.TemporaryDirectory() as temporary:
    ledger = module.Ledger(str(Path(temporary) / 'ledger.db'))
    before = ledger.accounts()
    legs = [dict(venue=venue, outcome=outcome, contract=contract, qty=10, limit=price,
                 max_fee=1, book_ms=fresh[index]['received_ms'], depth=10, fee_known=True)
            for venue, outcome, contract, price, index in [
                ('polymarket', 'yes', tokens[0], .26, 1),
                ('kalshi', 'no', market['ticker'], .76, 0)]]
    try:
        ledger.create_pair('actual-case', legs, rules_hash=hashlib.sha256(market['rules_secondary'].encode()).hexdigest(),
                           rules_verified=False, now=fresh[1]['received_ms'])
        raise AssertionError('unverified rules admitted')
    except ValueError as exc:
        assert str(exc) == 'rules_or_legs'
        out['ledger_refusal'] = str(exc)
    assert ledger.accounts() == before and not ledger.positions()
    ledger.db.close()
(DIRECTORY / 'review.json').write_text(json.dumps(out, indent=2, default=str), encoding='utf-8')
print(json.dumps(out, default=str))
