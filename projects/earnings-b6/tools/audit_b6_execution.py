"""B6: fixed 72/48h earnings rule, offline replay plus bounded real-YES quote audit."""
from collections import Counter,defaultdict
from datetime import datetime,timezone
from decimal import Decimal,ROUND_CEILING,ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
from statistics import median

ROOT=Path(__file__).resolve().parents[1]
SRC = Path('research-data').resolve()
OUT=ROOT/'reports/2026-11-20/b6'
D=lambda x:Decimal(str(x))
HZ={'3d':72,'3\u0434':72,'2d':48,'2\u0434':48}
SPLIT=1782864000
CUT=1792540800


def ts(value):
    if not value:return None
    value=str(value).replace('Z','+00:00')
    if value.endswith('+00'):value+=':00'
    parsed=datetime.fromisoformat(value)
    if parsed.tzinfo is None:raise ValueError('timezone_missing')
    return parsed.timestamp()


def eligible(price):return D('.75')<=D(price)<D('.85')


def summary(rows,offset='.01',fixed_rate=None):
    cost=pay=fees=equal_dollar=D(0)
    for r in rows:
        p=min(D(r['history_price'])+D(offset),D('.999'));rate=D(r['rate'] if fixed_rate is None else fixed_rate)
        fee=rate*p*(1-p);c=p+fee;w=D(r['won'])
        cost+=c;fees+=fee;pay+=w;equal_dollar+=w/c-1
    return dict(entries=len(rows),conditions=len({r['cond'] for r in rows}),events=len({r['event'] for r in rows}),
        cost=str(cost),fees=str(fees),payout=str(pay),pnl=str(pay-cost),roi_equal_share=str((pay-cost)/cost) if cost else None,
        roi_equal_dollar=str(equal_dollar/len(rows)) if rows else None,
        wins=sum(r['won'] for r in rows))


def quote_position(ask,size,rate,won):
    if ask is None or size is None:return None
    p,available,r=D(ask),D(size),D(rate)
    if not 0<p<=1 or available<=0:return None
    q=(max(D(5),1/p)*100).to_integral_value(rounding=ROUND_CEILING)/100
    if available<q:return dict(reason='insufficient_best_size',required=str(q),available=str(available))
    fee=(q*r*p*(1-p)).quantize(D('.00001'),rounding=ROUND_HALF_UP)
    cost=q*p+fee;pay=q*D(won)
    return dict(shares=str(q),cost=str(cost),payout=str(pay),fee=str(fee),pnl=str(pay-cost))


def main():
    import duckdb
    OUT.mkdir(parents=True,exist_ok=True)
    folder=SRC/'data/earn';markets=json.loads((folder/'markets.json').read_text(encoding='utf-8'))
    snaps=json.loads((folder/'snaps.json').read_text(encoding='utf-8'))
    assert len({m['cond'] for m in markets})==len(markets)
    rows=[]
    for m in markets:
        assert m['won'] in (0,1) and D(m['rate']).is_finite() and D(m['rate'])>=0
        for hz,hours in HZ.items():
            p=snaps.get(m['cond'],{}).get(hz)
            if p is None or not eligible(p):continue
            end,closed=ts(m['end']),ts(m['closed']);target=end-hours*3600
            rows.append(dict(cond=m['cond'],event=m['ev'],question=m['q'],yes_token=m['yes'],horizon=hours,
                history_price=str(p),rate=str(m['rate']),won=m['won'],target_s=target,closed_s=closed,end_s=end,
                period='early' if (m['closed'] or '')[:10]<'2026-07-01' else 'late',
                target_period='early' if target<SPLIT else 'late',
                after_recorded_close=closed is not None and target>=closed,
                holding_to_recorded_close_h=(closed-target)/3600 if closed is not None else None))
    first={}
    for row in sorted(rows,key=lambda r:(r['target_s'],r['cond'])):first.setdefault(row['cond'],row)
    targets=[];files=set()
    for i,r in enumerate(rows):
        day=datetime.fromtimestamp(r['target_s'],timezone.utc).strftime('%Y-%m-%d')
        file=SRC/'data/endgame/tlx'/day/(r['cond']+'.parquet')
        if file.exists():files.add(file)
        targets.append(dict(id=i,cond=r['cond'],day=day,t_us=int(r['target_s']*1000000),signal=r,file_exists=file.exists()))
    size=sum(p.stat().st_size for p in files)
    if size>64*1024*1024:raise SystemExit('Local raw quote cap exceeded; no scan')
    con=duckdb.connect(':memory:');con.execute("SET memory_limit='512MB';SET threads=1")
    con.execute('CREATE TABLE targets(id INTEGER,cond VARCHAR,day VARCHAR,t_us BIGINT)')
    con.executemany('INSERT INTO targets VALUES (?,?,?,?)',[(r['id'],r['cond'],r['day'],r['t_us']) for r in targets])
    matched={}
    if files:
        raw=con.execute('''WITH q AS (
          SELECT regexp_extract(filename,'(0x[0-9a-f]+)\\.parquet$',1) AS cond,
                 regexp_extract(filename,'/(20[0-9-]{8})/',1) AS day,timestamp_us,ask,ask_sz
          FROM read_parquet(?,filename=true) WHERE lower(outcome)='yes'
        ) SELECT t.id,q.timestamp_us,q.ask,q.ask_sz FROM targets t ASOF LEFT JOIN q
          ON t.cond=q.cond AND t.day=q.day AND t.t_us>=q.timestamp_us''',[[p.as_posix() for p in sorted(files)]]).fetchall()
        matched={i:(t,p,q) for i,t,p,q in raw}
    observations=[]
    for target in targets:
        stamp,ask,quantity=matched.get(target['id'],(None,None,None));row=target['signal']
        observations.append(dict(**target,quote_us=stamp,quote_age_s=(target['t_us']-stamp)/1e6 if stamp is not None else None,
            ask=ask,ask_size=quantity,within_original_price_assumption=ask is not None and D(ask)<=D(row['history_price'])+D('.01'),
            modeled_position=quote_position(ask,quantity,row['rate'],row['won'])))
    # Independent cross-check of minute archive. Not a substitute for raw time
    # and size: q aggregates price and size separately and records minute-end.
    con.execute("ATTACH '"+(SRC/'data/endgame/endgame.duckdb').as_posix()+"' AS historical (READ_ONLY)")
    minutes=con.execute('''WITH q AS (
          SELECT q.cond,q.timestamp_us,q.ask,q.ask_sz FROM historical.q q
          SEMI JOIN targets t ON q.cond=t.cond
        ) SELECT t.id,q.timestamp_us,q.ask,q.ask_sz FROM targets t ASOF LEFT JOIN q
          ON t.cond=q.cond AND t.t_us>=q.timestamp_us''').fetchall()
    minute_points=[dict(id=i,quote_us=t,ask=p,ask_size=s,age_s=(targets[i]['t_us']-t)/1e6 if t is not None else None) for i,t,p,s in minutes]
    future_file=SRC/'data/earn_fwd/markets.json';fwd=json.loads(future_file.read_text(encoding='utf-8'))
    future=[m for m in fwd if ts(m.get('closed')) is not None and ts(m['closed'])>=CUT]
    possible=[(m,h) for m in future for h in (72,48) if m.get('end')]
    result=dict(created_utc=datetime.now(timezone.utc).isoformat(),source=str(folder),
        input_sha256={name:hashlib.sha256((folder/name).read_bytes()).hexdigest() for name in ('markets.json','snaps.json')},
        markets=len(markets),snapshots=len(snaps),rate_distribution=dict(Counter(str(m['rate']) for m in markets)),
        sensitivity={offset:summary(rows,offset) for offset in ('.01','.03','.05')},
        uniform_rate004=summary(rows,fixed_rate='.04'),
        uniform_rate005=summary(rows,fixed_rate='.05'),
        periods={p:summary([r for r in rows if r['period']==p]) for p in ('early','late')},
        target_periods={p:summary([r for r in rows if r['target_period']==p]) for p in ('early','late')},
        changed_period_at_target=sum(r['period']!=r['target_period'] for r in rows),
        first_per_market=summary(list(first.values())),after_recorded_close=sum(r['after_recorded_close'] for r in rows),
        holdings_days=dict(minimum=min(r['holding_to_recorded_close_h']/24 for r in rows),
            median=median(r['holding_to_recorded_close_h']/24 for r in rows),maximum=max(r['holding_to_recorded_close_h']/24 for r in rows)),
        raw_quote_coverage=dict(files=len(files),bytes=size,matches=sum(r['quote_us'] is not None for r in observations)),
        minute_quote_coverage=dict(any_previous=sum(r['quote_us'] is not None for r in minute_points),
            within_two_hours=sum(r['age_s'] is not None and r['age_s']<=7200 for r in minute_points)),
        forward_archive=dict(markets=len(fwd),after_cut_markets=len(future),
            overlapping_base_conditions=len({m['cond'] for m in future}&{m['cond'] for m in markets}),
            potential_horizon_points=len(possible),potential_points_before_cut=sum(ts(m['end'])-h*3600<CUT for m,h in possible),
            snapshots_saved=(future_file.parent/'snaps.json').exists(),
            interpretation='95 metadata markets and old log are not reproducible 37 fills or a continuous collector'))
    (OUT/'entries.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (OUT/'quotes.json').write_text(json.dumps(dict(raw=observations,minute=minute_points),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (OUT/'audit.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    for offset,stats in result['sensitivity'].items():print(offset,stats)
    print('periods',result['periods'],'changed period',result['changed_period_at_target'])
    print('raw/minute',result['raw_quote_coverage'],result['minute_quote_coverage'])
    for r in observations:
        if r['file_exists']:print('raw case',r)
    print('forward',result['forward_archive'])


if __name__=='__main__':main()
