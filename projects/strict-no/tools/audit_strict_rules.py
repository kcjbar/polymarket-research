"""I026: offline fixed-family replay; no missing history/rate downloads."""
from collections import defaultdict,Counter
from datetime import datetime,timezone
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import re

ROOT=Path(__file__).resolve().parents[1]
SRC = Path('research-data').resolve()
OUT=ROOT/'reports/2026-11-20/strict'
D=lambda x:Decimal(str(x))
SPLIT=1785542400
C1=re.compile(r'^Will .{0,40}\b(talk|speak|call|meet)\b (to|with)\b',re.I)
C2=re.compile(r'announcement of .{0,120}(?:will )?immediately resolve',re.I|re.S)
BAD=re.compile(r'up or down|bitcoin|ethereum|solana|\bxrp\b|\bbtc\b|\beth\b',re.I)
PREFILTER=re.compile(rb'\b(?:talk|speak|call|meet)\b|announcement of',re.I)


def timestamp(value):
    if not value:return None
    text=str(value).replace('Z','+00:00')
    if text.endswith('+00'):text+=':00'
    try:parsed=datetime.fromisoformat(text)
    except ValueError:return None
    if parsed.tzinfo is None:raise ValueError('timezone_missing')
    return parsed.timestamp()


def family(question,description):
    return 'C1' if C1.search(question or '') else 'C2' if C2.search(description or '') else None


def history_point(points,target):
    eligible=[(int(t),D(p)) for t,p in points if int(t)<=target and target-int(t)<=21600]
    return max(eligible,key=lambda x:x[0]) if eligible else None


def summarize(rows):
    cost=sum((D(r['cost']) for r in rows),D(0));pay=sum((D(r['no_won']) for r in rows),D(0))
    fees=sum((D(r['fee']) for r in rows),D(0));pnl=pay-cost
    return dict(entries=len(rows),conditions=len({r['cond'] for r in rows}),events=len({r['event'] for r in rows}),
        cost=str(cost),payout=str(pay),fee=str(fees),pnl=str(pnl),roi=str(pnl/cost) if cost else None,
        after_recorded_close=sum(r['after_recorded_close'] for r in rows),
        quote_age_h_max=max((r['age_s']/3600 for r in rows),default=None),
        additional_cost_budget_per_share=str(pnl/len(rows)) if rows else None)


def positive_training(stats):
    return stats['entries']>0 and D(stats['pnl'])>0


def load_pool():
    file=OUT/'pool.json'
    if file.exists():return json.loads(file.read_text(encoding='utf-8'))
    pool=[];seen=set();files=[];n=0;parsed=0
    for p in sorted((SRC/'data/endgame/markets').glob('*.jsonl.gz')):
        files.append(dict(file=p.name,bytes=p.stat().st_size))
        with gzip.open(p,'rb') as handle:
            for line in handle:
                n+=1
                # Lossless broad prefilter for the literal English FAM terms in
                # the original ensure_ascii=False source; avoid parsing millions
                # of unrelated market objects.
                if not PREFILTER.search(line):continue
                m=json.loads(line);parsed+=1
                cd=m.get('conditionId');q=m.get('question') or '';desc=m.get('description') or ''
                if cd in seen or m.get('gameStartTime') or BAD.search(q) or float(m.get('volumeNum') or 0)<5000:continue
                fam=family(q,desc)
                if not fam:continue
                seen.add(cd)
                op=list(map(D,json.loads(m.get('outcomePrices') or '[]')));tokens=json.loads(m.get('clobTokenIds') or '[]')
                end=timestamp(m.get('endDate'))
                if len(op)!=2 or max(op)<D('.99') or len(tokens)!=2 or not end:continue
                pool.append(dict(cond=cd,family=fam,event=m.get('event_slug') or m.get('slug') or cd,question=q,
                    description=desc,resolution_source=m.get('resolutionSource'),yes_token=tokens[0],no_token=tokens[1],
                    outcomes=json.loads(m.get('outcomes') or '[]'),yes_won=int(op[0]>D('.5')),terminal_prices=list(map(str,op)),
                    end=end,closed=timestamp(m.get('closedTime')),start=timestamp(m.get('startDate'))))
        if len(files)%30==0:print('metadata files',len(files),'matched',len(pool),flush=True)
    result=dict(source_files=files,raw_rows=n,json_parsed=parsed,markets=pool)
    file.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return result


def main():
    OUT.mkdir(parents=True,exist_ok=True);pool=load_pool();rates_file=SRC/'data/fee_rates.json'
    rates=json.loads(rates_file.read_text(encoding='utf-8'));counts=Counter();rows=[];files=[];cal=defaultdict(list)
    for m in pool['markets']:
        f=SRC/'data/strict_rules'/(m['yes_token'][:40]+'_'+str(int(m['end']))+'.json')
        if not f.exists():counts['history_missing']+=1;continue
        raw=f.read_bytes();pts=json.loads(raw);files.append(dict(cond=m['cond'],file=f.name,bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),points=len(pts)))
        counts['history_files']+=1
        if not pts:counts['history_empty']+=1;continue
        rate=D(rates.get(m['cond']) if rates.get(m['cond']) is not None else '.04')
        counts['cached_rate' if rates.get(m['cond']) is not None else 'fallback_rate']+=1
        for days in (3,7):
            target=m['end']-days*86400;point=history_point(pts,target)
            if point is None:counts['no_fresh_point']+=1;continue
            t,py=point
            if not D('.05')<=py<=D('.95'):counts['outside_price_band']+=1;continue
            pn=min(1-py+D('.01'),D('.999'));fee=rate*pn*(1-pn)
            row=dict(cond=m['cond'],event=m['event'],family=m['family'],days=days,
                target_s=target,history_s=t,age_s=target-t,yes_price=str(py),no_price=str(pn),no_won=1-m['yes_won'],
                rate=str(rate),rate_source='saved_cache' if rates.get(m['cond']) is not None else 'fallback_004',
                fee=str(fee),cost=str(pn+fee),pnl=str(D(1-m['yes_won'])-pn-fee),
                part='exp' if m['end']<SPLIT else 'val',after_recorded_close=m['closed'] is not None and target>=m['closed'],
                before_recorded_start=m['start'] is not None and target<m['start'],
                hold_to_recorded_close_h=(m['closed']-target)/3600 if m['closed'] is not None else None)
            rows.append(row);cal[(m['family'],days)].append(row)
    cells=[];selected=[]
    for key,value in sorted(cal.items()):
        train=[r for r in value if r['part']=='exp'];val=[r for r in value if r['part']=='val']
        stats={part:summarize(rs) for part,rs in [('exp',train),('val',val)]}
        if positive_training(stats['exp']):selected.append(key)
        cells.append(dict(family=key[0],days=key[1],calibration=dict(entries=len(value),
            mean_yes=str(sum((D(r['yes_price']) for r in value),D(0))/len(value)),
            yes_fraction=str(sum(1-r['no_won'] for r in value)/len(value))),**stats))
    training=[r for r in rows if r['part']=='exp' and (r['family'],r['days']) in selected]
    validation=[r for r in rows if r['part']=='val' and (r['family'],r['days']) in selected]
    executable_time=[r for r in validation if not r['after_recorded_close'] and not r['before_recorded_start']]
    no_overlap=[r for r in executable_time if r['event'] not in {t['event'] for t in training}]
    source_code=SRC/'tools/strict_rules.py'
    result=dict(created_utc=datetime.now(timezone.utc).isoformat(),source=str(SRC/'data/strict_rules'),
        source_code_sha256=hashlib.sha256(source_code.read_bytes()).hexdigest(),fee_cache_sha256=hashlib.sha256(rates_file.read_bytes()).hexdigest(),
        pool={k:v for k,v in pool.items() if k!='markets'},markets=len(pool['markets']),families=dict(Counter(m['family'] for m in pool['markets'])),
        counts=dict(counts),history_files=files,cells=cells,selected_by_positive_training_only=selected,
        validation=summarize(validation),validation_open_at_target=summarize(executable_time),validation_without_training_events=summarize(no_overlap),
        training_validation_common_events=sorted({r['event'] for r in training}&{r['event'] for r in validation}))
    (OUT/'entries.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (OUT/'audit.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('markets',result['markets'],result['families'],'history',dict(counts))
    for c in cells:print(c['family'],c['days'],c['calibration'],'exp',c['exp']['entries'],c['exp']['roi'],'val',c['val']['entries'],c['val']['roi'])
    print('selected',selected,'validation',result['validation'],'time-valid',result['validation_open_at_target'],'event-disjoint',result['validation_without_training_events'])


if __name__=='__main__':main()
