"""I004.4: independently replay the fixed historical favorite calibration.

No requests, fitting new price bands, sample-size admission gates or fake fills.
Full execution evidence is assessed separately from these ideal-price outcomes.
"""
from collections import defaultdict
from datetime import datetime,timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from statistics import median

ROOT=Path(__file__).resolve().parents[1]
SOURCE = Path('research-data/data/edge').resolve()
OUT=ROOT/'reports/2026-11-20/favorite'
D=lambda x:Decimal(str(x))
HZ={'3d':72,'3\u0434':72,'1d':24,'1\u0434':24,'6h':6,'6\u0447':6,'1h':1,'1\u0447':1}
BANDS=[(D('.95'),D('.97')),(D('.97'),D('.98')),(D('.98'),D('.99')),(D('.99'),D('.995'))]
SPLIT='2026-09-15'


def timestamp(text):
    if not text:return None
    value=datetime.fromisoformat(text.replace('Z','+00:00'))
    if value.tzinfo is None:raise ValueError('timezone_missing')
    return int(value.timestamp())


def favorite(price, yes_won):
    p=D(price)
    if not 0<=p<=1:raise ValueError('invalid_price')
    for side,fp,won in [('YES',p,yes_won),('NO',1-p,1-yes_won)]:
        band=next((i for i,(lo,hi) in enumerate(BANDS) if lo<=fp<hi),None)
        if band is not None:return side,fp,int(won),band
    return None


def summary(rows):
    if not rows:return dict(entries=0,events=0)
    prices=[D(r['price']) for r in rows];payouts=[D(r['won']) for r in rows]
    cost=sum(prices);payout=sum(payouts);profit=payout-cost
    gains=sum(w-p for p,w in zip(prices,payouts) if w==1)
    losses=sum(p for p,w in zip(prices,payouts) if w==0)
    hold=[r['holding_to_recorded_close_days'] for r in rows]
    return dict(entries=len(rows),events=len({r['event'] for r in rows}),conditions=len({r['condition'] for r in rows}),
        wins=int(payout),mean_price=str(cost/len(rows)),win_frequency=str(payout/len(rows)),
        hypothetical_cost_one_share_each=str(cost),hypothetical_pnl_one_share_each=str(profit),
        one_share_capital_roi=str(profit/cost),equal_dollar_roi=str(sum(w/p-1 for p,w in zip(prices,payouts))/len(rows)),
        mean_profit_per_share=str(profit/len(rows)),loss_fill_ratio_break_even=None if losses==0 else str(gains/losses),
        holding_to_recorded_close_days=dict(min=min(hold),median=median(hold),max=max(hold)),
        cost_sensitivity=[dict(extra_cost_per_share=str(extra),pnl=str(profit-extra*len(rows)),
            roi=str((profit-extra*len(rows))/(cost+extra*len(rows)))) for extra in map(D,['0','.001','.002','.005','.01'])],
        adverse_fill_sensitivity=[dict(losing_to_winning_fill_probability_ratio=str(k),
            weighted_pnl=str(gains/k-losses),scope='winning fills weighted 1/k, losing fills 1; not estimated probabilities')
            for k in map(D,['1','1.1','1.25','1.5','2'])])


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    snaps=[];seen=set();duplicate_snap_conditions=[]
    snap_file=SOURCE/'snaps.jsonl';market_file=SOURCE/'markets.jsonl'
    for line in snap_file.read_text(encoding='utf-8').splitlines():
        row=json.loads(line)
        if row['cond'] in seen:duplicate_snap_conditions.append(row['cond'])
        seen.add(row['cond']);snaps.append(row)
    markets={};market_lines=0;target_duplicates=[]
    sha=hashlib.sha256()
    with market_file.open('rb') as fh:
        for line in fh:
            sha.update(line);market_lines+=1;row=json.loads(line)
            if row['cond'] in seen:
                if row['cond'] in markets:target_duplicates.append(row['cond'])
                markets[row['cond']]=row
    assert not duplicate_snap_conditions and not target_duplicates
    entries=[];missing_metadata=0;time_errors=[]
    for snap in snaps:
        market=markets.get(snap['cond'])
        if market is None:missing_metadata+=1;continue
        end,closed=timestamp(market['end']),timestamp(market['closed'])
        if not end or not closed:time_errors.append(snap['cond']);continue
        for horizon,price in snap['s'].items():
            item=favorite(price,int(market['won']))
            if item is None:continue
            side,p,won,band=item;target=end-HZ[horizon]*3600
            if target>=closed:time_errors.append(snap['cond']);continue
            entries.append(dict(condition=snap['cond'],event=market['ev'],yes_token=market['yes'],
                theme=market['theme'],part='train' if market['closed'][:10]<SPLIT else 'validation',
                horizon=horizon,band=band,side=side,price=str(p),won=won,target_s=target,closed_s=closed,
                holding_to_recorded_close_days=(closed-target)/86400))
    key=lambda r:(r['horizon'],r['band'],r['theme'])
    cells=defaultdict(lambda:defaultdict(list))
    for row in entries:cells[key(row)][row['part']].append(row)
    selected={k for k,parts in cells.items() if parts['train'] and D(summary(parts['train'])['equal_dollar_roi'])>0}
    selected_validation=[r for r in entries if r['part']=='validation' and key(r) in selected]
    table=[]
    for horizon in HZ:
        for band,(lo,hi) in enumerate(BANDS):
            rs=[r for r in entries if r['horizon']==horizon and r['band']==band]
            table.append(dict(horizon=horizon,band=f'{lo}–{hi}',all=summary(rs),
                train=summary([r for r in rs if r['part']=='train']),
                validation=summary([r for r in rs if r['part']=='validation'])))
    train_events={r['event'] for r in entries if r['part']=='train'}
    validation_events={r['event'] for r in entries if r['part']=='validation'}
    output=dict(version='passive-favorite.1',source=dict(markets=str(market_file),market_sha256=sha.hexdigest(),
        snaps=str(snap_file),snaps_sha256=hashlib.sha256(snap_file.read_bytes()).hexdigest(),market_lines=market_lines,
        sampled_markets=len(snaps),with_price_snapshots=sum(bool(s['s']) for s in snaps),matched_metadata=len(markets)),
        integrity=dict(duplicate_snap_conditions=duplicate_snap_conditions,target_metadata_duplicates=target_duplicates,
            missing_metadata=missing_metadata,time_errors=time_errors,events_in_both_time_parts=len(train_events&validation_events)),
        rule='Original favorite bands [.95,.995), original four horizons, hold to recorded outcome; zero maker fee conditional on actual maker status',
        scope='Reused development/validation archive; historical price is not bid/ask or an order acceptance observation',
        full_sample=summary(entries),training=summary([r for r in entries if r['part']=='train']),
        validation=summary([r for r in entries if r['part']=='validation']),
        validation_without_training_events=summary([r for r in entries if r['part']=='validation' and r['event'] not in train_events]),
        by_horizon=[dict(horizon=h,train=summary([r for r in entries if r['horizon']==h and r['part']=='train']),
            validation=summary([r for r in entries if r['horizon']==h and r['part']=='validation'])) for h in HZ],
        training_positive_cells=len(selected),training_positive_validation=summary(selected_validation),
        selection_scope='Only train ROI>0 in original horizon/band/theme cells; no minimum N or statistical gate, not a fresh holdout',
        horizon_band_table=table,
        cells=[dict(horizon=k[0],band=k[1],theme=k[2],selected_on_train=k in selected,
            train=summary(parts['train']),validation=summary(parts['validation'])) for k,parts in sorted(cells.items())],
        actual_orders=0,actual_fills=0,own_queue_verified=False,live_admitted=False)
    (OUT/'calibration.json').write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf-8')
    (OUT/'entries.json').write_text(json.dumps(entries,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:output[k] for k in ['source','integrity','full_sample','validation','training_positive_cells','training_positive_validation']},ensure_ascii=False))


if __name__=='__main__':main()
