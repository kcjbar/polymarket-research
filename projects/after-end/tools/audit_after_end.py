"""I010: offline replay of fixed original cells; missing cached trades stay missing."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import random
import re
from statistics import median
from types import ModuleType

ROOT=Path(__file__).resolve().parents[1]
SRC = Path('research-data').resolve()
OUT=ROOT/'reports/2026-11-20/after_end'
D=lambda x:Decimal(str(x))
START,STOP=1785283200,1793059200
SPLIT=1789171200  # 2026-09-12 UTC
PB=[(D('.50'),D('.80')),(D('.80'),D('.90')),(D('.90'),D('.95')),(D('.95'),D('.98'))]
ORIGINAL={(0,1),(1,2),(2,2),(3,2)}
FEE_RESELECTED=ORIGINAL|{(0,2)}
CRYPTO=re.compile(r'up or down|bitcoin|ethereum|solana|\bxrp\b|\bbtc\b|\beth\b|dogecoin|price of',re.I)


def timestamp(value):
    if not value:return None
    value=str(value).strip().replace(' ','T').replace('Z','+00:00')
    if value.endswith('+00'):value+=':00'
    try:
        parsed=datetime.fromisoformat(value)
    except ValueError:return None
    if parsed.tzinfo is None:raise ValueError('timezone_missing')
    return parsed.timestamp()


def normalize(trade, winner):
    p,sz=D(trade.get('price') or 0),D(trade.get('size') or 0)
    if not 0<=p<=1 or sz<=0:raise ValueError('invalid_price_or_size')
    if trade.get('side')=='BUY':return p,sz,int(trade.get('outcome')==winner),'direct_buy'
    if trade.get('side')=='SELL':return 1-p,sz,int(trade.get('outcome')!=winner),'mirrored_sell'
    raise ValueError('unknown_side')


def cell(price,hours):
    band=next((i for i,(lo,hi) in enumerate(PB) if lo<=price<hi),None)
    if band is None or hours<0:return None
    return band,0 if hours<6 else 1 if hours<24 else 2


def aggregate(rows, model):
    by_event=defaultdict(lambda:[D(0),D(0)])
    invested=fees=payout=D(0);direct=0;holds=[];qty=D(0)
    for r in rows:
        p,q=D(r['price']),D(r['shares'])
        fee=D(r['fee_'+model])*q
        cost=p*q;paid=cost+fee;pay=D(r['won'])*q
        invested+=cost;fees+=fee;payout+=pay;qty+=q
        by_event[r['event']][0]+=paid;by_event[r['event']][1]+=pay-paid
        direct+=r['route']=='direct_buy';holds.append(r['hold_h'])
    profit=payout-invested-fees
    ordered=sorted(by_event.items(),key=lambda item:item[1][1],reverse=True)
    biggest=ordered[0] if ordered else None
    return dict(entries=len(rows),conditions=len({r['cond'] for r in rows}),events=len(by_event),
        direct_buys=direct,mirrored_sells=len(rows)-direct,shares=str(qty),
        invested=str(invested),fees=str(fees),payout=str(payout),pnl=str(profit),
        legacy_roi=str(profit/invested) if invested else None,
        cost_inclusive_roi=str(profit/(invested+fees)) if invested+fees else None,
        hold_to_recorded_close_h=dict(median=median(holds),maximum=max(holds)) if holds else None,
        top_event=dict(event=biggest[0],pnl=str(biggest[1][1])) if biggest else None,
        pnl_without_top_event=str(profit-biggest[1][1]) if biggest else None,
        top_events=[dict(event=k,cost=str(v[0]),pnl=str(v[1])) for k,v in ordered[:8]])


def load_pool():
    target=OUT/'pool.json'
    if target.exists():return json.loads(target.read_text(encoding='utf-8'))
    pool=[];files=[];read_rows=0
    lo=datetime.fromtimestamp(START,timezone.utc).date().isoformat()
    hi=datetime.fromtimestamp(STOP,timezone.utc).date().isoformat()
    for f in sorted((SRC/'data/endgame/markets').glob('*.jsonl.gz')):
        # Collector partitions by endDate; use only the declared original date window.
        if not lo<=f.name[:10]<hi:continue
        files.append(dict(file=f.name,bytes=f.stat().st_size))
        for line in gzip.open(f,'rt',encoding='utf-8'):
            m=json.loads(line);read_rows+=1
            if m.get('gameStartTime') or float(m.get('volumeNum') or 0)<5000:continue
            if CRYPTO.search(m.get('question') or '') or CRYPTO.search(m.get('event_title') or ''):continue
            end,closed=timestamp(m.get('endDate')),timestamp(m.get('closedTime'))
            op=json.loads(m.get('outcomePrices') or '[]');prices=[D(x) for x in op]
            if not end or not closed or closed-end<3600 or len(prices)!=2 or max(prices)<D('.99') or not START<=end<STOP:continue
            outcomes=json.loads(m.get('outcomes') or '[]')
            pool.append(dict(cond=m['conditionId'],event=m.get('event_slug') or m.get('slug'),end=end,closed=closed,
                winner=outcomes[prices.index(max(prices))],outcomes=outcomes,terminal_prices=op,
                question=m.get('question'),description=m.get('description'),resolutionSource=m.get('resolutionSource'),
                tokens=json.loads(m.get('clobTokenIds') or '[]'),sports_market_type=m.get('sportsMarketType'),
                tick=m.get('orderPriceMinTickSize')))
        if len(files)%20==0:print('metadata files',len(files),'eligible',len(pool),flush=True)
    eligible=len(pool);random.Random(7).shuffle(pool);selected=pool[:3000]
    result=dict(source_files=files,read_rows=read_rows,eligible=eligible,
        duplicate_selected_conditions=len(selected)-len({m['cond'] for m in selected}),markets=selected,
        partition_assumption='endDate partition as documented in endgame_fetch.py; no frozen 2026-10-28 membership')
    target.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return result


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    fee_source=SRC/'tools/feemodel.py';fee_bytes=fee_source.read_bytes()
    fee_module=ModuleType('legacy_feemodel');fee_module.__file__=str(fee_source)
    exec(compile(fee_bytes,str(fee_source),'exec'),fee_module.__dict__)
    pool=load_pool();markets=pool['markets'];missing=[];rows=[];counts=Counter();file_meta=[]
    seen_markets=set()
    for m in markets:
        repeated_market=m['cond'] in seen_markets;seen_markets.add(m['cond'])
        f=SRC/'data/after_end'/(m['cond']+'.json')
        if not f.exists():missing.append(m['cond']);continue
        data_bytes=f.read_bytes();trades=json.loads(data_bytes)
        file_meta.append(dict(cond=m['cond'],bytes=len(data_bytes),sha256=hashlib.sha256(data_bytes).hexdigest(),rows=len(trades)))
        counts['cached_conditions']+=1;counts['raw_rows']+=len(trades)
        if len(trades)>=5000:counts['files_at_api_cap']+=1
        rate=D(fee_module.rate_of(m['question']))
        got=False;seen=set()
        for x in trades:
            t=int(x['timestamp'])
            if not m['end']<=t<m['closed']:continue
            got=True
            try:p,q,won,route=normalize(x,m['winner'])
            except ValueError:counts['invalid_rows']+=1;continue
            c=cell(p,(t-m['end'])/3600)
            if c is None:continue
            key=tuple(str(x.get(k,'')) for k in ('transactionHash','asset','side','price','size','timestamp','proxyWallet'))
            duplicate=key in seen;seen.add(key)
            if duplicate:counts['identical_trade_keys']+=1
            if x.get('conditionId')!=m['cond']:counts['condition_mismatch']+=1
            if x.get('outcome') not in m['outcomes']:counts['unknown_outcome']+=1
            rows.append(dict(cond=m['cond'],event=m['event'],t=t,price=str(p),shares=str(q),won=won,route=route,
                outcome=x.get('outcome') if route=='direct_buy' else next((o for o in m['outcomes'] if o!=x.get('outcome')),None),
                repeated_market_metadata=repeated_market,
                cell=list(c),part='val' if m['end']>=SPLIT else 'exp',hold_h=(m['closed']-t)/3600,
                fee_old=str(D('.1')*min(p,1-p)),fee_topic=str(rate*p*(1-p)),fee_zero='0',
                fee_rate_topic=str(rate),trade_key=list(key),duplicate=duplicate))
        counts['markets_with_window_trades']+=got
    print('selected',len(markets),'cached',counts['cached_conditions'],'missing',len(missing),'entries',len(rows),flush=True)
    summaries={}
    for name,selection in [('original_four',ORIGINAL),('fee_reselected_five',FEE_RESELECTED)]:
        subset=[r for r in rows if tuple(r['cell']) in selection and r['part']=='val']
        first={}
        for r in sorted(subset,key=lambda r:(r['t'],r['cond'],r['trade_key'])):
            first.setdefault(r['cond'],r)
        variants=dict(all_archived_rows=subset,direct_buy_only=[r for r in subset if r['route']=='direct_buy'],
            unique_market_metadata=[r for r in subset if not r['repeated_market_metadata']],
            unique_direct_buy_only=[r for r in subset if not r['repeated_market_metadata'] and r['route']=='direct_buy'],
            without_identical_keys=[r for r in subset if not r['duplicate']],first_observed_per_market=list(first.values()))
        summaries[name]={variant:{model:aggregate(value,model) for model in ('old','topic','zero')} for variant,value in variants.items()}
    cells=[]
    for b in range(4):
        for t in range(3):
            cells.append(dict(cell=[b,t],**{part:aggregate([r for r in rows if r['cell']==[b,t] and r['part']==part],'topic') for part in ('exp','val')}))
    result=dict(created_utc=datetime.now(timezone.utc).isoformat(),source=str(SRC/'data/after_end'),
        fee_source_sha256=hashlib.sha256(fee_bytes).hexdigest(),
        pool={k:v for k,v in pool.items() if k!='markets'},selected_markets=len(markets),missing_conditions=missing,
        counts=dict(counts),cache_files=file_meta,summaries=summaries,cells=cells,
        selected_non_binary_terminal_prices=sum(sorted(map(D,m['terminal_prices']))!=[D(0),D(1)] for m in markets))
    # Preserve the analysis tie-break order with report-local ordinals.
    ordered = sorted(rows, key=lambda row: (row['t'], row['cond'], row['trade_key']))
    for index, row in enumerate(ordered):
        row['trade_key'] = [index]
    (OUT/'entries.json').write_text(json.dumps(rows,ensure_ascii=False)+'\n',encoding='utf-8')
    (OUT/'audit.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    for name,variants in summaries.items():
        for variant,models in variants.items():
            a=models['topic'];print(name,variant,a['entries'],a['events'],a['pnl'],a['legacy_roi'])


if __name__=='__main__':main()
