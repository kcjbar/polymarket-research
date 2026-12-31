"""Bounded offline public-trade proxy for I004.4, not proof of our maker fills.

Fixed before reading outcomes of the trade subset: validation part only, 15 min
lifetime, five-share intended order, queue-ahead scenarios 0/5/25/100 shares.
Default: 256 local files / 64 MiB. --full-local: at most 2048 files / 256 MiB
to resolve coverage concerns; same trading rule, no outcome-based file selection.
No credentials, downloads, wallet selection, order submission or shared writes.
"""
from collections import defaultdict
import argparse
from datetime import datetime,timezone,timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
FOLDER=ROOT/'reports/2026-11-20/favorite'
FILLS=Path('research-data/data/telonex/fills')
MAX_FILES=256
MAX_BYTES=64*1024*1024
TTL=900
ORDER_QTY=Decimal(5)
D=lambda x:Decimal(str(x))

ELIGIBILITY_SQL='''q.mirrored=false AND lower(q.maker_side)='buy'
          AND q.maker_asset_id=q.asset_id
          AND ((t.side='YES' AND q.asset_id=t.yes_token AND q.outcome_id=0)
            OR (t.side='NO' AND q.sibling_asset_id=t.yes_token AND q.outcome_id=1))
          AND try_cast(q.price AS DOUBLE)>0 AND try_cast(q.price AS DOUBLE)<1
          AND try_cast(q.price AS DOUBLE)<=t.price AND try_cast(q.amount AS DOUBLE)>0'''


def fill_proxy(flows, price, won, ahead):
    left=ORDER_QTY;queue=D(ahead);filled=D(0)
    if not 0<D(price)<1 or queue<0:raise ValueError('invalid_intent')
    for row in flows:
        if D(row['price'])>D(price):continue
        volume=D(row['amount'])
        if volume<=0:raise ValueError('invalid_trade_volume')
        skipped=min(queue,volume);queue-=skipped;volume-=skipped
        take=min(left,volume);filled+=take;left-=take
        if left==0:break
    cost=filled*D(price);pnl=filled*D(won)-cost
    return dict(filled=str(filled),cost=str(cost),pnl=str(pnl),queue_left=str(queue))


def main():
    import duckdb
    parser=argparse.ArgumentParser();parser.add_argument('--full-local',action='store_true');args=parser.parse_args()
    file_limit=2048 if args.full_local else MAX_FILES
    byte_limit=256*1024*1024 if args.full_local else MAX_BYTES
    entries=json.loads((FOLDER/'entries.json').read_text(encoding='utf-8'))
    targets=[r for r in entries if r['part']=='validation']
    target_map={i:r for i,r in enumerate(targets)}
    event_days=set()
    for row in targets:
        start=datetime.fromtimestamp(row['target_s'],timezone.utc)
        stop=datetime.fromtimestamp(min(row['target_s']+TTL,row['closed_s']),timezone.utc)
        event_days.add((row['event'],start.strftime('%Y-%m-%d')))
        event_days.add((row['event'],stop.strftime('%Y-%m-%d')))
    paths=list(FILLS.glob('*.parquet'));pool=[]
    for path in paths:
        if '__' not in path.stem:continue
        slug,day=path.stem.rsplit('__',1)
        pieces=slug.split('-')
        if any(('-'.join(pieces[:i]),day) in event_days for i in range(1,len(pieces)+1)):pool.append(path)
    pool.sort(key=lambda p:hashlib.sha256(p.name.encode()).digest())
    selected=[];total_bytes=0
    for path in pool:
        size=path.stat().st_size
        if len(selected)==file_limit:break
        if total_bytes+size>byte_limit:continue
        selected.append(path);total_bytes+=size
    assert selected,'No matching local files; do not infer absence of fills'
    c=duckdb.connect();c.execute('SET threads=1');c.execute("SET memory_limit='256MB'")
    c.execute('CREATE TABLE targets(id INTEGER, cond VARCHAR, yes_token VARCHAR, side VARCHAR, start_us BIGINT, stop_us BIGINT, price DOUBLE)')
    c.executemany('INSERT INTO targets VALUES(?,?,?,?,?,?,?)',[(i,r['condition'],r['yes_token'],r['side'],r['target_s']*1000000,
        min(r['target_s']+TTL,r['closed_s'])*1000000,float(r['price'])) for i,r in target_map.items()])
    filenames=[str(p) for p in selected]
    file_info=c.execute('''SELECT filename, any_value(market_id),count(*),count(distinct market_id)
        FROM read_parquet(?,filename=true) GROUP BY filename''',[filenames]).fetchall()
    condition_days={(condition,Path(filename).stem.rsplit('__',1)[1]) for filename,condition,n,distinct_count in file_info if n and distinct_count==1}
    coverage=[i for i,r in target_map.items() if (r['condition'],datetime.fromtimestamp(r['target_s'],timezone.utc).strftime('%Y-%m-%d')) in condition_days]
    query=f'''SELECT DISTINCT t.id,q.block_timestamp_us,q.tx_hash,q.log_index,q.order_hash,q.asset_id,
          q.price,q.amount,q.outcome_id
        FROM read_parquet(?) q JOIN targets t ON q.market_id=t.cond
          AND q.block_timestamp_us>=t.start_us AND q.block_timestamp_us<t.stop_us
        WHERE {ELIGIBILITY_SQL}
        ORDER BY t.id,q.block_timestamp_us,q.log_index,q.order_hash'''
    result=c.execute(query,[filenames]).fetchall()
    flows=defaultdict(list)
    for i,ts,tx,log_index,order_hash,asset_id,price,amount,outcome in result:
        flows[i].append(dict(timestamp_us=ts,price=price,amount=amount,tx=tx,log_index=log_index,order_hash=order_hash))
    scenarios=[]
    for ahead in (0,5,25,100):
        rows=[]
        for i,row in target_map.items():
            outcome=fill_proxy(flows.get(i,[]),row['price'],row['won'],ahead)
            rows.append(dict(id=i,condition=row['condition'],event=row['event'],horizon=row['horizon'],side=row['side'],
                signal_price=row['price'],won=row['won'],has_local_market_day=i in coverage,**outcome))
        filled=[r for r in rows if D(r['filled'])>0];cost=sum((D(r['cost']) for r in filled),D(0));pnl=sum((D(r['pnl']) for r in filled),D(0))
        scenarios.append(dict(queue_ahead_shares=ahead,signals_with_modeled_fill=len(filled),
            events=len({r['event'] for r in filled}),conditions=len({r['condition'] for r in filled}),
            filled_shares=str(sum((D(r['filled']) for r in filled),D(0))),modeled_cost=str(cost),
            modeled_hold_to_outcome_pnl=str(pnl),modeled_roi=None if cost==0 else str(pnl/cost),
            winning_signals=sum(r['won'] for r in filled),rows=rows))
    calibration=json.loads((FOLDER/'calibration.json').read_text(encoding='utf-8'))
    train_selected={(r['horizon'],r['band'],r['theme']) for r in calibration['cells'] if r['selected_on_train']}
    for scenario in scenarios:
        subset=[r for r in scenario['rows'] if D(r['filled'])>0 and
            (target_map[r['id']]['horizon'],target_map[r['id']]['band'],target_map[r['id']]['theme']) in train_selected]
        cost=sum((D(r['cost']) for r in subset),D(0));pnl=sum((D(r['pnl']) for r in subset),D(0))
        scenario['training_positive_cells_only']=dict(signals=len(subset),events=len({r['event'] for r in subset}),
            cost=str(cost),pnl=str(pnl),roi=None if cost==0 else str(pnl/cost))
    out=dict(version='favorite-fills-proxy.1',scope='Subset of existing public fills; hypothetical orders, not our confirmed fills or an unbiased market sample',
        parameters=dict(ttl_seconds=TTL,intended_shares=str(ORDER_QTY),file_limit=file_limit,byte_limit=byte_limit,
            queue_ahead=[0,5,25,100],selection='Validation signals, filename date/event-prefix match, then SHA256 filename ordering; no outcome selection'),
        source=dict(local_archive_files=len(paths),candidate_files=len(pool),selected_files=len(selected),selected_bytes=total_bytes,
            selected=[dict(name=p.name,bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in selected]),
        targets=len(targets),targets_with_local_market_day=len(coverage),covered_events=len({target_map[i]['event'] for i in coverage}),
        eligible_nonmirrored_maker_buy_prints=len(result),signals_with_eligible_prints=len(flows),
        scenarios=scenarios,actual_own_orders=0,actual_own_fills=0,queue_observed=False,
        post_only_acceptance_verified=False,full_ledger_or_early_exit_verified=False,live_admitted=False,
        limitations=['No bid/ask/queue at signal; old price can be up to two hours stale.',
            'An actual maker buy at or below our fixed bid is only a possible flow proxy, never proof of our allocation.',
            'Provider maker_asset_id is a normalized outcome token, not raw collateral ID 0; maker_side plus asset/outcome mapping and mirrored=false are verified.',
            'Missing filenames/rows do not prove no execution; archive coverage and event-prefix lookup are incomplete.',
            'All eligible drops below the original price band are retained; they are not filtered as failed signals.',
            'Own hypothetical cost is the original signal bid, not the later better price of another maker.',
            'No early exit, actual redemption cost or rebate credited. Same condition can have multiple horizon intents.'])
    if args.full_local and (FOLDER/'fills_proxy.json').exists() and not (FOLDER/'fills_proxy_256.json').exists():
        (FOLDER/'fills_proxy_256.json').write_bytes((FOLDER/'fills_proxy.json').read_bytes())
    (FOLDER/'fills_proxy.json').write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in out.items() if k not in ('scenarios','source')},ensure_ascii=False))
    print(json.dumps({k:v for k,v in out['source'].items() if k!='selected'}))
    print(json.dumps([{k:v for k,v in s.items() if k!='rows'} for s in scenarios]))


if __name__=='__main__':main()
