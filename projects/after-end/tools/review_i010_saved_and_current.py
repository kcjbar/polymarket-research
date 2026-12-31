"""Check missing saved inputs and take one bounded public discovery snapshot."""
from collections import Counter
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import hashlib,json,os,re
from pathlib import Path
from urllib.parse import urlencode

from audit_saved_arb import request
from audit_after_end import cell,ORIGINAL,timestamp

ROOT=Path(__file__).resolve().parents[1]
SRC = Path('research-data').resolve()
OLD=ROOT/'reports/2026-11-20/after_end'
OUT=ROOT/'reports/2026-11-25/i010'
CRYPTO=re.compile(r'up or down|bitcoin|ethereum|solana|\bxrp\b|\bbtc\b|\beth\b|dogecoin|price of',re.I)
D=lambda x:Decimal(str(x))


def price_band_admission(price,hours):
    return cell(D(price),hours) in ORIGINAL


def signal_known_before_entry(published_s,received_s,entry_s):
    return published_s is not None and received_s is not None and published_s<=received_s<=entry_s


def parse_list(value):
    if isinstance(value,list):return value
    try:return json.loads(value or '[]')
    except (TypeError,ValueError):return []


def best_ask(book):
    values=[]
    for r in book.get('asks',[]):
        p,q=D(r['price']),D(r['size'])
        if p.is_finite() and q.is_finite() and 0<p<1 and q>0:values.append((p,q))
    return min(values,key=lambda x:x[0]) if values else None


def book_identity(book,token,condition):
    return isinstance(book,dict) and str(book.get('asset_id'))==str(token) and book.get('market')==condition


def main():
    if os.name=='nt':
        import ctypes
        from ctypes import wintypes
        k=ctypes.windll.kernel32;k.GetCurrentProcess.restype=wintypes.HANDLE;k.SetPriorityClass.argtypes=[wintypes.HANDLE,wintypes.DWORD]
        assert k.SetPriorityClass(k.GetCurrentProcess(),0x4000)
    OUT.mkdir(parents=True,exist_ok=True)
    audit=json.loads((OLD/'audit.json').read_text(encoding='utf8'))
    pool=json.loads((OLD/'pool.json').read_text(encoding='utf8'))
    missing=sorted(set(audit['missing_conditions']));assert len(missing)==1781
    appeared=[cd for cd in missing if (SRC/'data/after_end'/(cd+'.json')).exists()]
    stat_changes=[]
    for row in audit['cache_files']:
        path=SRC/'data/after_end'/(row['cond']+'.json')
        size=path.stat().st_size if path.exists() else None
        if size!=row['bytes']:stat_changes.append(dict(cond=row['cond'],old_bytes=row['bytes'],current_bytes=size))
    # Do not reread 500k trades/2.8m metadata rows just to repeat a rejected case.
    primary_file=OUT/'current_snapshot.json'
    if primary_file.exists():
        current=json.loads(primary_file.read_text(encoding='utf8'));new_requests=0
    else:
        now=datetime.now(timezone.utc);start=now-timedelta(days=7);stop=now-timedelta(hours=6)
        params=dict(closed='false',limit=100,end_date_min=start.isoformat(),end_date_max=stop.isoformat(),order='endDate',ascending='false')
        call=request('https://gamma-api.polymarket.com/markets?'+urlencode(params));response=call.get('response')
        rows=response if isinstance(response,list) else [];candidates=[];reasons=Counter()
        for m in rows:
            end=timestamp(m.get('endDate'));outcomes=parse_list(m.get('outcomes'));tokens=parse_list(m.get('clobTokenIds'))
            text=(m.get('question') or '')+' '+str((m.get('events') or [{}])[0].get('title',''))
            reason=('outside_requested_time' if end is None or not start.timestamp()<=end<=stop.timestamp() else
                'closed_or_not_accepting' if m.get('closed') or not m.get('acceptingOrders') else
                'sports_or_crypto' if m.get('gameStartTime') or m.get('sportsMarketType') or CRYPTO.search(text) else
                'outside_original_volume_universe' if D(m.get('volumeNum') or m.get('volume') or 0)<5000 else
                'nonbinary_or_unknown_tokens' if len(tokens)!=2 or [str(x).lower() for x in outcomes]!=['yes','no'] else None)
            if reason:reasons[reason]+=1;continue
            candidates.append(m)
        # Choose by immutable condition ordering, never by future winner or PnL.
        candidates.sort(key=lambda m:m.get('conditionId') or '')
        chosen=candidates[:1];book_checks=[];new_requests=1
        for m in chosen:
            for token,outcome in zip(parse_list(m.get('clobTokenIds')),parse_list(m.get('outcomes'))):
                b=request('https://clob.polymarket.com/book?'+urlencode({'token_id':token}));new_requests+=1
                response=b.get('response');identity=book_identity(response,token,m['conditionId'])
                quote=best_ask(response) if identity else None
                observed=b['received_ms']/1000
                hours=(observed-timestamp(m['endDate']))/3600
                book_checks.append(dict(cond=m['conditionId'],outcome=outcome,token=str(token),call=b,identity_verified=identity,
                    best_ask=str(quote[0]) if quote else None,top_size=str(quote[1]) if quote else None,
                    hours_after_current_endDate=hours,original_price_time_cell=price_band_admission(quote[0],hours) if quote else False,
                    primary_result_signal_proven=False,independent_probability_model_proven=False,
                    applicable_costs_proven=False,money_admitted=False))
        current=dict(checked_utc=now.isoformat(),window_start=start.isoformat(),window_end=stop.isoformat(),
            gamma_call=call,returned_markets=len(rows),page_cap=100,pagination_complete=False,
            candidate_count=len(candidates),screen_rejections=dict(reasons),chosen=chosen,book_checks=book_checks,
            selection='first condition lexically; max one market/two public books; no target winner used',
            public_requests=new_requests,orders=0,new_collection_started=False)
        primary_file.write_text(json.dumps(current,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    result=dict(created_utc=datetime.now(timezone.utc).isoformat(),
        saved_input_sha256={name:hashlib.sha256((OLD/(name+'.json')).read_bytes()).hexdigest() for name in ['pool','audit','quotes']},
        original_source_sha256=hashlib.sha256((SRC/'tools/after_end.py').read_bytes()).hexdigest(),
        missing_saved_conditions=1781,newly_available_caches=appeared,cache_file_size_changes=stat_changes,
        frozen_review_pool_records=len(pool['markets']),frozen_review_pool_unique_conditions=len({m['cond'] for m in pool['markets']}),
        original_28oct_pool_recovered=False,
        bounded_manifest_search=['source script: pool remains in memory, not persisted as a selection manifest',
          'main data/audit root filenames and after/endgame matching subdirectory names',
          'research-data/archive filenames; no after_end/3000 manifest match'],
        old_negative_quote_scenario_rerun=False,current_public_snapshot=current,
        new_primary_requests=new_requests,orders=0,services_changed=0,
        verdict='historical_claim_not_recovered_current_discovery_not_money_admitted',
        limitations=['File sizes do not prove cached trade content unchanged; no full historical source rehash/replay done.',
          'Current bounded page is not the complete market universe or a historical sample.',
          'A quote/cell match alone is not a source signal, calibrated probability, known applicable costs or positive net.',
          'Known-result and probabilistic strategies are different modes; uncertainty can be modeled, never assumed zero.'])
    (OUT/'review.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps(dict(new_saved_caches=len(appeared),cache_sizes_changed=len(stat_changes),
        current_http=current['gamma_call'].get('http'),current_markets=current['returned_markets'],candidates=current['candidate_count'],
        books=[{k:v for k,v in r.items() if k in ['cond','outcome','best_ask','top_size','original_price_time_cell']} for r in current['book_checks']],
        new_primary_requests=new_requests,orders=0),ensure_ascii=False))


if __name__=='__main__':main()
