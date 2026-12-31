"""Offline common-size / limit-price check on the confirmed five-leg snapshot."""
from decimal import Decimal
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1];FOLDER=ROOT/'reports/2026-11-20/negrisk'
D=lambda x:Decimal(str(x))


def limit_at(book, qty):
    left=qty
    for price,size in sorted((D(x['price']),D(x['size'])) for x in book['asks']):
        left-=min(left,size)
        if left==0:return price
    raise ValueError('insufficient_depth')


def validate_limits(books, ids, qty):
    prices=[limit_at(books[token],qty) for token in ids]
    return dict(quantity=str(qty),limits=[str(p) for p in prices],sum_limits=str(sum(prices)),
        max_gross_cost=str(qty*sum(prices)),ordinary_payout=str(qty),
        net_if_every_fill_at_its_limit=str(qty*(1-sum(prices))),
        each_signed_notional_at_least_one=all(qty*p>=1 for p in prices),
        each_share_minimum_satisfied=all(qty>=D(books[t]['min_order_size']) for t in ids))


def main():
    c=json.loads((FOLDER/'confirmation.json').read_text(encoding='utf-8'))
    ids=[m['token'] for m in c['markets']];books={b['asset_id']:b for b in c['fresh_books']['response']}
    qty=D(c['second_basket']['shares']);chosen=validate_limits(books,ids,qty)
    valid=[];first_dollar=None
    min_shares=max(D(books[t]['min_order_size']) for t in ids)
    # Past the chosen quantity all worst prices are non-decreasing, and their
    # sum already exceeds $1. Thus scanning only up to this size is sufficient.
    for units in range(int(min_shares*100),int(qty*100)+1):
        trial=validate_limits(books,ids,D(units)/100)
        if trial['each_signed_notional_at_least_one']:
            if first_dollar is None:first_dollar=trial['quantity']
            if D(trial['net_if_every_fill_at_its_limit'])>0:valid.append(trial['quantity'])
    out=dict(version='negrisk-limits.1',chosen=chosen,first_size_meeting_all_signed_one_usd=first_dollar,
        sizes_meeting_minimum_and_positive_worst_limit=valid,
        quantity_grid='.01',later_sizes_cannot_improve_sum_of_worst_prices=True,
        interpretation='A positive current-depth average does not prove a positive outcome for independently filled orders at their limits.',
        actual_orders=0)
    (FOLDER/'limits.json').write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(out))


if __name__=='__main__':main()
