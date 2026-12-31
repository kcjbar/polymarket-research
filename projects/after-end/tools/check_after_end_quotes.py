"""Bounded existing-quote check for first direct BUY signals of original I010 cells."""
from datetime import datetime,timezone
from decimal import Decimal,ROUND_CEILING,ROUND_HALF_UP
import json
from pathlib import Path

from audit_after_end import OUT,SRC,ORIGINAL
D=lambda x:Decimal(str(x))


def entry_quote(ask,size,won,rate):
    """Technical 5-share/$1 sensitivity, not verified historical order minima."""
    if ask is None or size is None:return None
    p,available=D(ask),D(size)
    if not 0<p<=1 or available<=0:return None
    q=(max(D(5),1/p)*100).to_integral_value(rounding=ROUND_CEILING)/100
    if available<q:return dict(reason='insufficient_top_depth',required=str(q),available=str(available))
    fee=(q*D(rate)*p*(1-p)).quantize(D('.00001'),rounding=ROUND_HALF_UP)
    cost=q*p+fee;pay=q*D(won)
    return dict(shares=str(q),price=str(p),fee=str(fee),cost=str(cost),payout=str(pay),pnl=str(pay-cost))


def main():
    import duckdb
    entries=json.loads((OUT/'entries.json').read_text(encoding='utf-8'))
    first={}
    for row in sorted(entries,key=lambda r:(r['t'],r['cond'],r['trade_key'])):
        if row['part']=='val' and row['route']=='direct_buy' and tuple(row['cell']) in ORIGINAL:
            first.setdefault(row['cond'],row)
    targets=[];files=set();no_file=[]
    for row in first.values():
        day=datetime.fromtimestamp(row['t'],timezone.utc).strftime('%Y-%m-%d')
        file=SRC/'data/endgame/tlx'/day/(row['cond']+'.parquet')
        if file.exists():files.add(file)
        else:no_file.append(row['cond'])
        for delay in (1,5):
            if row['hold_h']*3600<=delay:continue
            targets.append(dict(id=len(targets),cond=row['cond'],outcome=row['outcome'].lower(),t_us=(row['t']+delay)*1000000,
                delay=delay,won=row['won'],rate=row['fee_rate_topic'],signal=row,file_exists=file.exists()))
    total_bytes=sum(p.stat().st_size for p in files)
    if total_bytes>64*1024*1024:raise SystemExit('Bounded local quote budget exceeded; no scan performed')
    con=duckdb.connect(':memory:');con.execute("SET memory_limit='256MB'; SET threads=1")
    con.execute('CREATE TABLE targets(id INTEGER,cond VARCHAR,outcome VARCHAR,t_us BIGINT)')
    con.executemany('INSERT INTO targets VALUES (?,?,?,?)',[(t['id'],t['cond'],t['outcome'],t['t_us']) for t in targets])
    matched={}
    if files:
        result=con.execute('''WITH q AS (
          SELECT regexp_extract(filename,'(0x[0-9a-f]+)\\.parquet$',1) AS cond,lower(outcome) AS outcome,
                 timestamp_us,ask,ask_sz FROM read_parquet(?,filename=true)
        ) SELECT t.id,q.timestamp_us,q.ask,q.ask_sz FROM targets t
          ASOF LEFT JOIN q ON t.cond=q.cond AND t.outcome=q.outcome AND t.t_us>=q.timestamp_us''',
          [[p.as_posix() for p in sorted(files)]]).fetchall()
        matched={i:(ts,p,q) for i,ts,p,q in result}
    observations=[];summary=[]
    for t in targets:
        q_us,ask,size=matched.get(t['id'],(None,None,None))
        quote=entry_quote(ask,size,t['won'],t['rate'])
        observations.append(dict(**t,quote_us=q_us,quote_age_s=(t['t_us']-q_us)/1e6 if q_us is not None else None,
            ask=ask,ask_size=size,modeled=quote))
    for delay in (1,5):
        sub=[r for r in observations if r['delay']==delay];modeled=[r for r in sub if r['modeled'] and 'pnl' in r['modeled']]
        summary.append(dict(delay_s=delay,targets=len(sub),same_outcome_quote=sum(r['quote_us'] is not None for r in sub),
            sufficient_top_depth=len(modeled),cost=str(sum((D(r['modeled']['cost']) for r in modeled),D(0))),
            pnl=str(sum((D(r['modeled']['pnl']) for r in modeled),D(0))),
            pnl_zero_fee=str(sum((D(r['modeled']['pnl'])+D(r['modeled']['fee']) for r in modeled),D(0))),
            max_quote_age_s=max((r['quote_age_s'] for r in modeled),default=None)))
    out=dict(created_utc=datetime.now(timezone.utc).isoformat(),first_direct_markets=len(first),files=len(files),bytes=total_bytes,
        missing_day_file=len(no_file),summary=summary,observations=observations,
        scope='first direct BUY per market; original four cells; only existing actual-outcome books; no mirrored NO asks')
    (OUT/'quotes.json').write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in out.items() if k!='observations'},ensure_ascii=False))


if __name__=='__main__':main()
