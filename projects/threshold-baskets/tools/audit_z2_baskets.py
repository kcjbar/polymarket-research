"""Bounded offline Z2 replay. Shared DuckDB is attached READ_ONLY; no orders/network."""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path('research-data/data/endgame/endgame.duckdb').resolve()
OUT = ROOT / 'reports/2026-11-20/z2'


def technical_size_ok(size, minprice, cap=100):
    """Sensitivity only: assumed 5-share/$1 leg minimum after the size cap."""
    return bool(minprice and minprice > 0 and min(size or 0, cap) >= max(5, 1/minprice))


def summarize(points, all_span):
    events = defaultdict(list)
    for p in points:
        events[p['event']].append(p)
    best = [max(v, key=lambda p: p['pnl']) for v in events.values()]
    first = [min(v, key=lambda p: p['t_us']) for v in events.values()]
    days = (max(p['t_us'] for p in points)-min(p['t_us'] for p in points))/86400e6 if points else 0
    return dict(events=len(events), snapshots=len(points), best_sum=sum(p['pnl'] for p in best),
                first_sum=sum(p['pnl'] for p in first), positive_span_days=days,
                best_per_positive_day=sum(p['pnl'] for p in best)/days if days else None,
                first_per_full_day=sum(p['pnl'] for p in first)/all_span if all_span else None,
                top=sorted(best, key=lambda p: -p['pnl'])[:10])


def main():
    import duckdb
    OUT.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(':memory:')
    con.execute("SET memory_limit='768MB'; SET threads=2; SET preserve_insertion_order=false")
    con.execute("SET temp_directory='"+(OUT/'tmp').as_posix()+"'")
    con.execute("ATTACH '"+SOURCE.as_posix()+"' AS src (READ_ONLY)")
    con.execute('''CREATE TEMP TABLE eligible AS
        SELECT event_slug FROM src.markets
        WHERE neg_risk AND event_slug IS NOT NULL AND kind IN ('other','weather','mention') AND lower(out0)='yes'
        GROUP BY 1 HAVING count(*)>=3
        AND count(*)=count(*) FILTER(WHERE cond IN(SELECT DISTINCT cond FROM src.q))
        AND max(epoch(close_ts))-min(epoch(close_ts))<=3600
        AND sum((winner=0)::INT)=1 AND count(winner)=count(*)''')
    con.execute('''CREATE TEMP TABLE members AS SELECT m.* FROM src.markets m JOIN eligible USING(event_slug)''')
    events = [r[0] for r in con.execute('SELECT event_slug FROM eligible ORDER BY 1').fetchall()]
    print('eligible', len(events), flush=True)
    con.execute('''CREATE TEMP TABLE local_q AS SELECT q.* FROM src.q q
        SEMI JOIN members m USING(cond)''')
    print('filtered q', con.execute('SELECT count(*) FROM local_q').fetchone()[0], flush=True)
    span = con.execute('''SELECT (max(t1)-min(t1)+85500)/86400 FROM
        (SELECT event_slug,min(epoch(close_ts)) AS t1 FROM members WHERE lower(out0)='yes' GROUP BY 1)''').fetchone()[0]
    scenarios = defaultdict(list)
    grids = 0
    resume = '--resume-positive' in sys.argv
    if resume:
        saved=json.loads((OUT/'positive_snapshots.json').read_text(encoding='utf-8'))
        selected={(p['event'],p['t_us']) for v in saved.values() for p in v}
        con.execute('CREATE TEMP TABLE requested(event_slug VARCHAR,t_us BIGINT)')
        con.executemany('INSERT INTO requested VALUES (?,?)',sorted(selected))
        events=sorted({ev for ev,t in selected})
    grid_sql = ('SELECT e.event_slug,e.n,r.t_us FROM ev e JOIN requested r USING(event_slug)' if resume else
        'SELECT event_slug,n,unnest(range(t1-86400000000::BIGINT,t1-600000000::BIGINT,300000000::BIGINT)) AS t_us FROM ev')
    for offset in range(0, len(events), 50):
        rows = con.execute('''WITH ev AS (
          SELECT event_slug,count(*) AS n,min(epoch_us(close_ts)) AS t1
          FROM members WHERE event_slug IN(SELECT unnest(?::VARCHAR[])) AND lower(out0)='yes' GROUP BY 1
        ), grid AS (
          '''+grid_sql+'''
        ), pts AS (
          SELECT g.*,m.cond FROM grid g JOIN members m USING(event_slug)
        ), a AS (
          SELECT p.*,q.timestamp_us AS q_us,CAST(q.ask AS DECIMAL(18,9)) AS ask,q.ask_sz,
            CAST(q.bid AS DECIMAL(18,9)) AS bid,q.bid_sz
          FROM pts p ASOF JOIN local_q q ON p.cond=q.cond AND p.t_us>=q.timestamp_us
        ) SELECT event_slug,t_us,n,count(*) AS have,
          sum(ask),min(ask_sz),sum(least(ask,1-ask)),sum(ask*(1-ask)),
          sum(bid),min(bid_sz),sum(least(bid,1-bid)),sum(bid*(1-bid)),
          bool_and(ask>0 AND ask<=1 AND ask_sz>0),bool_and(bid>=0 AND bid<1 AND bid_sz>0),
          max(t_us-q_us)/1e6 AS max_age_s,
          min(ask),min(1-bid),bool_and(ask IS NOT NULL),bool_and(bid IS NOT NULL)
          FROM a GROUP BY 1,2,3''', [events[offset:offset+50]]).fetchall()
        grids += len(rows)
        for ev,t,n,have,ask,az,oldy,fy,bid,bz,oldn,fn,validy,validn,age,miny,minn,ally,alln in rows:
            if have != n:
                continue
            for side,edge,size,oldfee,fee,valid,minprice,allprice in [
                ('YES',1-ask if ask is not None else None,az,oldy,fy,validy,miny,ally),
                ('NO_mirror',bid-1 if bid is not None else None,bz,oldn,fn,validn,minn,alln)]:
                if not allprice or edge is None:
                    continue
                for label,net,admissible in [
                    ('legacy_fee0',edge,True),('legacy_fallback_1000bps',edge-Decimal('.1')*oldfee,True),
                    ('scenario_rate005',edge-Decimal('.05')*fee,valid),
                    ('fee0_valid_depth',edge,valid),
                    ('fee0_age60',edge,valid and age<=60),
                    ('fee0_age300',edge,valid and age<=300),
                    ('fee0_min5_usd1',edge,valid and technical_size_ok(size,minprice)),
                ]:
                    if admissible and net>0:
                        quantity=min(size or 0,100)
                        scenarios[side+':'+label].append(dict(event=ev,t_us=t,n=n,quantity=quantity,
                            edge=float(net),pnl=float(net*Decimal(str(quantity))),max_age_s=age,min_leg_price=float(minprice)))
        if offset % 500 == 0:
            print('events processed', min(offset+50,len(events)), flush=True)
    result = dict(created_utc=datetime.now(timezone.utc).isoformat(),source=str(SOURCE),
        source_bytes=SOURCE.stat().st_size,eligible_events=con.execute('SELECT count(*) FROM eligible').fetchone()[0],
        grid_snapshots=grids,grid_scope='saved gross-positive timestamps' if resume else 'full original grid',
        financial_price_precision='DECIMAL(18,9); strict Decimal >0, no epsilon',
        full_span_days=span,fees_table_present=False,
        scenarios={k:summarize(v,span) for k,v in sorted(scenarios.items())},
        shared_conditions=con.execute('SELECT count(*) FROM (SELECT cond FROM members GROUP BY 1 HAVING count(DISTINCT event_slug)>1)').fetchone()[0])
    result['original_grid_snapshots']=con.execute('''WITH ev AS (
        SELECT event_slug,min(epoch_us(close_ts)) AS t1 FROM members WHERE lower(out0)='yes' GROUP BY 1
      ), earliest AS (
        SELECT m.event_slug,min(q.timestamp_us) AS first_q FROM members m JOIN local_q q USING(cond) GROUP BY 1
      ), grid AS (
        SELECT event_slug,unnest(range(t1-86400000000::BIGINT,t1-600000000::BIGINT,300000000::BIGINT)) AS t_us FROM ev
      ) SELECT count(*) FROM grid JOIN earliest USING(event_slug) WHERE t_us>=first_q''').fetchone()[0]
    # Store all gross-positive snapshots, not repeated spending of the same depth.
    (OUT/'positive_snapshots.json').write_text(json.dumps({k:v for k,v in scenarios.items() if k.endswith(':legacy_fee0')},ensure_ascii=False),encoding='utf-8')
    (OUT/'audit.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str)+'\n',encoding='utf-8')
    cases=[]
    for side in ('YES','NO_mirror'):
        for case in result['scenarios'].get(side+':fee0_valid_depth',{}).get('top',[])[:3]:
            legs=con.execute('''SELECT m.cond,m.question,m.tok0,m.tok1,m.winner,CAST(m.end_ts AS VARCHAR),CAST(m.closed_ts AS VARCHAR),
              q.timestamp_us,q.bid,q.bid_sz,q.ask,q.ask_sz
              FROM (SELECT *,?::BIGINT AS t_us FROM members WHERE event_slug=?) m
              ASOF LEFT JOIN local_q q ON m.cond=q.cond AND q.timestamp_us<=m.t_us''',[case['t_us'],case['event']]).fetchall()
            cases.append(dict(side=side,**case,legs=[dict(zip(['cond','question','yes_token','no_token','winner','end_ts','closed_ts','q_us','bid','bid_sz','ask','ask_sz'],r)) for r in legs]))
    result['cases']=cases
    (OUT/'audit.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('scenarios','cases')},ensure_ascii=False))
    for k,s in result['scenarios'].items():
        print(k, s['events'],s['snapshots'],'best',round(s['best_sum'],6),'first',round(s['first_sum'],6),'old/day',s['best_per_positive_day'])


if __name__=='__main__':
    main()
