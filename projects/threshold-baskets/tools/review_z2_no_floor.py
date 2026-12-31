"""Audit NO payoff bounds, saved case rosters and exact-outcome quotes."""
from datetime import datetime,timezone
from decimal import Decimal
import hashlib,json,os,re,subprocess
from pathlib import Path
from urllib.parse import urlencode

from audit_saved_arb import request

ROOT=Path(__file__).resolve().parents[1]
SRC = Path('research-data').resolve()
OLD=ROOT/'reports/2026-11-20/z2'
OUT=ROOT/'reports/2026-11-25/z2'
D=lambda x:Decimal(str(x))


def no_payoff_floor(n,maximum_total_yes_payout=None):
    if n<1:raise ValueError('empty basket')
    if maximum_total_yes_payout is None:return None
    maximum=D(maximum_total_yes_payout)
    if maximum<0 or maximum>n:raise ValueError('invalid YES payout bound')
    return D(n)-maximum


def actual_no_edge(prices,maximum_total_yes_payout=None,fees=None,other_costs=None):
    # Unknown inputs are never silently assigned zero.
    floor=no_payoff_floor(len(prices),maximum_total_yes_payout)
    if floor is None or fees is None or other_costs is None or any(p is None for p in prices):return None
    if len(fees)!=len(prices):raise ValueError('fee per leg required')
    if any(not D(p).is_finite() or not 0<D(p)<1 for p in prices):raise ValueError('invalid ask')
    if any(not D(f).is_finite() or D(f)<0 for f in fees) or not D(other_costs).is_finite() or D(other_costs)<0:raise ValueError('invalid costs')
    return floor-sum(map(D,prices))-sum(map(D,fees))-D(other_costs)


def main():
    if os.name=='nt':
        import ctypes
        from ctypes import wintypes
        k=ctypes.windll.kernel32;k.GetCurrentProcess.restype=wintypes.HANDLE;k.SetPriorityClass.argtypes=[wintypes.HANDLE,wintypes.DWORD]
        assert k.SetPriorityClass(k.GetCurrentProcess(),0x4000)
    import duckdb
    OUT.mkdir(parents=True,exist_ok=True)
    old=json.loads((OLD/'audit.json').read_text(encoding='utf8'));cases=old['cases'];assert len(cases)==6
    events=[case['event'] for case in cases]
    src=duckdb.connect(str(SRC/'data/endgame/endgame.duckdb'),read_only=True);src.execute("set threads=1;set memory_limit='256MB'")
    rows=src.execute('''select event_slug,cond,question,description,out0,out1,tok0,tok1,
         epoch(start_ts),epoch(end_ts),epoch(closed_ts),neg_risk from markets where event_slug in (select unnest(?))''',[events]).fetchall()
    src.close()
    metadata=[dict(zip(['event','cond','question','description','out0','out1','tok0','tok1','start_s','end_s','closed_s','neg_risk'],r)) for r in rows]
    assert len(metadata)==33
    conds={r['cond'] for r in metadata};pattern=re.compile('|'.join(map(re.escape,conds)))
    roots=[SRC/name for name in ['data/endgame/tlx','data/telonex','data/archive','data/local-quote-archive','data/tlxq_vks2z91v'] if (SRC/name).exists()]
    inventory=subprocess.run(['rg','--files','--hidden','--no-ignore',*map(str,roots)],capture_output=True,text=True,timeout=25,check=True).stdout.splitlines()
    files=[Path(s) for s in inventory if s.endswith('.parquet') and pattern.search(s.replace('\\','/').rsplit('/',1)[-1])]
    assert sum(p.stat().st_size for p in files)<=32*1024**2
    c=duckdb.connect(':memory:');c.execute("set threads=1;set memory_limit='256MB'")
    c.execute('create table targets(id integer,cond varchar,t_us bigint,wanted varchar)')
    targets=[]
    for ci,case in enumerate(cases):
        for leg in case['legs']:
            targets.append(dict(id=len(targets),case=ci,cond=leg['cond'],t_us=case['t_us'],wanted='yes' if case['side']=='YES' else 'no'))
    c.executemany('insert into targets values(?,?,?,?)',[(r['id'],r['cond'],r['t_us'],r['wanted']) for r in targets])
    matched={};outcomes={}
    if files:
        c.execute('''create table quotes as select regexp_extract(filename,'(0x[0-9a-f]+)[.]parquet$',1) cond,
            timestamp_us,lower(outcome) outcome,ask,ask_sz from read_parquet(?,filename=true,union_by_name=true)''',[[p.as_posix() for p in files]])
        outcomes=dict(c.execute('select outcome,count(*) from quotes group by outcome').fetchall())
        for i,stamp,p,size in c.execute('''select t.id,q.timestamp_us,q.ask,q.ask_sz from targets t asof left join quotes q
           on t.cond=q.cond and t.wanted=q.outcome and t.t_us>=q.timestamp_us''').fetchall():
            matched[i]=dict(timestamp_us=stamp,ask=p,size=size) if stamp is not None else None
    for t in targets:t['actual_outcome_quote']=matched.get(t['id'])
    results=[]
    for ci,case in enumerate(cases):
        roster=[r for r in metadata if r['event']==case['event']]
        a={r['cond'] for r in roster};b={r['cond'] for r in case['legs']}
        legs=[t for t in targets if t['case']==ci]
        results.append(dict(event=case['event'],side=case['side'],saved_legs=len(b),catalogue_legs=len(a),
            roster_matches_saved=a==b,known_start_before_entry=sum(r['start_s'] is not None and r['start_s']<case['t_us']/1e6 for r in roster),
            all_descriptions_truncated600=all(len(r['description'] or '')==600 for r in roster),
            actual_outcome_quotes=sum(t['actual_outcome_quote'] is not None for t in legs),
            no_floor_if_total_yes_le1=str(no_payoff_floor(len(b),1)) if case['side']=='NO_mirror' else None,
            historical_roster_proven=False,historical_payout_bound_proven=False,historical_fees_proven=False,
            actual_net=None,legs=legs))
    # Three bounded primary full-event reads, no subscriptions, books or orders.
    primary_path=OUT/'current_full_events.json'
    if primary_path.exists():
        primary=json.loads(primary_path.read_text(encoding='utf8'));new_calls=0
    else:
        primary=[]
        for case in cases:
            if case['side']!='NO_mirror':continue
            url='https://gamma-api.polymarket.com/events?'+urlencode({'slug':case['event'],'limit':1})
            primary.append(dict(event=case['event'],call=request(url)))
        primary_path.write_text(json.dumps(primary,ensure_ascii=False,indent=2)+'\n',encoding='utf8');new_calls=len(primary)
    full=[]
    for item in primary:
        response=item['call'].get('response');event=next((e for e in response if e.get('slug')==item['event']),None) if isinstance(response,list) else None
        markets=event.get('markets',[]) if event else []
        saved={r['cond'] for r in metadata if r['event']==item['event']}
        matched_markets=[m for m in markets if m.get('conditionId') in saved]
        old_prefix={r['cond']:r['description'] for r in metadata if r['event']==item['event']}
        full.append(dict(event=item['event'],http=item['call'].get('http'),exact_event=event is not None,
             current_conditions=[m.get('conditionId') for m in markets],saved_conditions=sorted(saved),
             matched_conditions=len(matched_markets),
             uniform_full_text=len({m.get('description') for m in matched_markets})==1,
             archived_prefix_matches=sum((m.get('description') or '').startswith(old_prefix[m['conditionId']]) for m in matched_markets),
             texts=[dict(cond=m['conditionId'],question=m.get('question'),description=m.get('description'),
                 feeSchedule=m.get('feeSchedule'),negRisk=m.get('negRisk')) for m in matched_markets],
             historical_version_proven=False))
    result=dict(created_utc=datetime.now(timezone.utc).isoformat(),
        source_audit_sha256=hashlib.sha256((OLD/'audit.json').read_bytes()).hexdigest(),metadata=metadata,cases=results,
        quote_path_names_checked=len(inventory),quote_files=[dict(path=str(p),bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in files],
        quote_outcome_rows=outcomes,exact_NO_quotes=sum(case['actual_outcome_quotes'] for case in results if case['side']=='NO_mirror'),
        current_full_rules=full,new_primary_requests=new_calls,primary_response_sha256=hashlib.sha256(primary_path.read_bytes()).hexdigest(),
        primary_requests_in_evidence=len(primary),
        theorem='If total YES payout across the selected subset is <=1 and binary YES+NO pays1 per condition, NO payout is >=n-1. Exhaustiveness is not required for this lower bound. Ties/voids can violate the premise.',
        actual_orders=0,services_changed=0,new_collection_started=False,
        verdict='NO_subset_bound_corrected_actual_NO_quotes_and_historical_terms_waiting')
    (OUT/'review.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps(dict(cases=len(results),rosters_match=sum(x['roster_matches_saved'] for x in results),
        legs=len(targets),exact_NO_quotes=result['exact_NO_quotes'],quote_files=len(files),quote_bytes=sum(p.stat().st_size for p in files),
        primary=[{k:v for k,v in x.items() if k in ['event','http','exact_event','matched_conditions']} for x in full],new_primary_requests=new_calls),ensure_ascii=False))


if __name__=='__main__':main()
