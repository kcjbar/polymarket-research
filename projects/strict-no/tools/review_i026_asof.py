"""Bounded local archive search and causal recheck of the fixed I026 sample."""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

ROOT=Path(__file__).resolve().parents[1]
SRC = Path('research-data').resolve()
OLD=ROOT/'reports/2026-11-20/strict'
OUT=ROOT/'reports/2026-11-25/i026'
D=lambda value:Decimal(str(value))
SPLIT=1785542400


def hashfile(p):return hashlib.sha256(p.read_bytes()).hexdigest()


def causal_freeze(entries,markets):
    training=[e for e in entries if e['part']=='exp']
    closes=[markets[e['cond']]['closed'] for e in training]
    if any(t is None for t in closes):return None
    # Selection and rejection use all four training cells, not only the winner.
    return max(SPLIT,max(closes))


def breakeven(q,rate):
    """One-share cost p + r*p*(1-p), no rounding or other costs assumed."""
    q,r=D(q),D(rate)
    if not 0<=q<=1 or not 0<=r<=1:raise ValueError('probability/rate outside domain')
    lo,hi=D(0),D(1)
    for _ in range(100):
        p=(lo+hi)/2
        if p+r*p*(1-p)<q:lo=p
        else:hi=p
    return (lo+hi)/2


def training_estimates(entries):
    groups=defaultdict(list)
    for e in entries:
        if e['part']=='exp':groups[(e['family'],e['days'])].append(e)
    estimates={key:D(sum(e['no_won'] for e in rows))/D(len(rows)) for key,rows in groups.items()}
    return groups,estimates


def can_enter_at(target,freeze):
    return freeze is not None and target>freeze


def main():
    if os.name=='nt':
        import ctypes
        from ctypes import wintypes
        kernel=ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype=wintypes.HANDLE
        kernel.SetPriorityClass.argtypes=[wintypes.HANDLE,wintypes.DWORD]
        assert kernel.SetPriorityClass(kernel.GetCurrentProcess(),0x00004000)
    OUT.mkdir(parents=True,exist_ok=True)
    entries=json.loads((OLD/'entries.json').read_text(encoding='utf8'))
    audit=json.loads((OLD/'audit.json').read_text(encoding='utf8'))
    execution=json.loads((OLD/'execution.json').read_text(encoding='utf8'))
    rules=json.loads((OLD/'full_rules.json').read_text(encoding='utf8'))
    markets={m['cond']:m for m in json.loads((OLD/'pool.json').read_text(encoding='utf8'))['markets']}
    targets=execution['observations'];assert len(targets)==18
    frozen=causal_freeze(entries,markets)
    assert frozen==1785897174
    selected={tuple(x) for x in audit['selected_by_positive_training_only']}
    assert selected=={('C1',7),('C2',3),('C2',7)}
    groups,estimates=training_estimates(entries)
    # Search path names only. Full raw catalog / unrelated market files aren't scanned.
    keys=set()
    for t in targets:
        m=markets[t['cond']];keys.update([t['cond'],m['yes_token'][:40],m['no_token'][:40]])
    pattern=re.compile('|'.join(map(re.escape,keys)))
    roots=[SRC/name for name in ['data/endgame/tlx','data/telonex','data/archive','data/local-quote-archive','data/tlxq_vks2z91v','data/strict_rules','data/after_end','data/arb'] if (SRC/name).exists()]
    result=subprocess.run(['rg','--files','--hidden','--no-ignore',*map(str,roots)],capture_output=True,text=True,timeout=25,check=True)
    paths=result.stdout.splitlines()
    matches=[Path(p) for p in paths if pattern.search(p.replace('\\','/').rsplit('/',1)[-1])]
    files=[dict(path=str(p),bytes=p.stat().st_size,sha256=hashfile(p)) for p in matches]
    quotes=[p for p in matches if p.suffix=='.parquet']
    assert sum(p.stat().st_size for p in quotes)<=32*1024**2,'Quote byte budget exceeded'
    import duckdb
    c=duckdb.connect(':memory:');c.execute("SET threads=1;SET memory_limit='256MB'")
    c.execute('create table targets(id integer,cond varchar,t_us bigint)')
    c.executemany('insert into targets values(?,?,?)',[(x['id'],x['cond'],x['t_us']) for x in targets])
    coverage={}
    if quotes:
        rows=c.execute('''with q as (
          select regexp_extract(filename,'(0x[0-9a-f]+)[.]parquet$',1) cond,timestamp_us,ask,ask_sz
          from read_parquet(?,filename=true,union_by_name=true) where lower(outcome)='no'
        ) select t.id,count(q.timestamp_us),min(q.timestamp_us),max(q.timestamp_us),
          count(*) filter(where q.timestamp_us<=t.t_us and q.ask>0 and q.ask<1 and q.ask_sz>0)
          from targets t left join q on t.cond=q.cond group by t.id''',[[p.as_posix() for p in quotes]]).fetchall()
        coverage={i:dict(no_rows=n,first_us=first,last_us=last,positive_no_books_at_or_before_target=before) for i,n,first,last,before in rows}
    outrows=[]
    for t in targets:
        e=t['signal'];q=estimates[(e['family'],e['days'])]
        known=can_enter_at(e['target_s'],frozen)
        unavailable=[x for x in entries if x['part']=='exp' and (markets[x['cond']]['closed'] is None or markets[x['cond']]['closed']>=e['target_s'])]
        outrows.append(dict(cond=t['cond'],family=e['family'],days=e['days'],target_s=e['target_s'],
            probability_from_training=str(q),training_outcomes_not_yet_closed=len(unavailable),
            causally_after_selection=known,modeled_no_price=e['no_price'],cached_rate=e['rate'],
            modeled_cost=e['cost'],modeled_realized_pnl=e['pnl'],
            modeled_expected_pnl=str(q-D(e['cost'])),breakeven_no_ask_before_other_costs=str(breakeven(q,e['rate'])),
            historically_executable=False,quote_coverage=coverage.get(t['id'],{})))
    admissible=[r for r in outrows if r['causally_after_selection']]
    positive=[r for r in admissible if D(r['modeled_expected_pnl'])>0]
    total=lambda field,rows:sum((D(r[field]) for r in rows),D(0))
    output=dict(created_utc=datetime.now(timezone.utc).isoformat(),
        source_hashes={n:hashfile(OLD/(n+'.json')) for n in ['pool','entries','audit','execution','full_rules']},
        selection_freeze_s=frozen,selection_freeze_utc=datetime.fromtimestamp(frozen,timezone.utc).isoformat(),
        original_targets=18,causally_eligible_targets=len(admissible),removed_before_selection=[r['cond'] for r in outrows if not r['causally_after_selection']],
        conditional_realized_pnl_eligible=str(total('modeled_realized_pnl',admissible)),
        conditional_expected_pnl_eligible=str(total('modeled_expected_pnl',admissible)),
        conditional_expected_positive_entries=len(positive),conditional_expected_positive_pnl=str(total('modeled_expected_pnl',positive)),
        cells=[dict(family=k[0],days=k[1],n=len(v),no_wins=sum(x['no_won'] for x in v),q=str(estimates[k]),selected=k in selected) for k,v in sorted(groups.items())],
        path_roots=list(map(str,roots)),path_names_checked=len(paths),matched_files=files,
        matching_parquet_files=len(quotes),matching_parquet_bytes=sum(p.stat().st_size for p in quotes),
        targets_with_positive_no_book_at_or_before=sum(bool(x.get('positive_no_books_at_or_before_target')) for x in coverage.values()),
        current_full_rules_available=rules['available'],current_full_rules_third_calendar=rules['third_calendar_clause'],
        fee_cache_unchanged=hashfile(SRC/'data/fee_rates.json')==audit['fee_cache_sha256'],historical_fee_effective_time_proven=False,
        rows=outrows,actual_orders=0,new_network_requests=0,new_collection_started=False,
        verdict='waiting_actual_NO_books_historical_rules_and_costs',
        limitations=['Matching file-name search is not a search inside every database or arbitrary archive.',
          'Recorded close is only a necessary timing control, not proof that outcome/source was publicly available then.',
          'q is a diagnostic empirical training estimate in heterogeneous rule families, not a validated probability for strict +3-day cases.',
          'Price 1-YES+0.01 and saved rates remain conditional; positive modeled expectation is not admission or realized profit.'])
    (OUT/'review.json').write_text(json.dumps(output,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps({k:v for k,v in output.items() if k not in ['rows','matched_files','path_roots','source_hashes','limitations']},ensure_ascii=False))


if __name__=='__main__':main()
