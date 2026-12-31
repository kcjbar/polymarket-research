"""One hour of public deadline-market books and trades, persisted locally."""
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/"reports"/"2026-11-19"/"yes_decay_capture"
RUN.mkdir(parents=True,exist_ok=False)
frames=(RUN/"frames.jsonl").open("a",encoding="utf-8")
def checkpoint():
    temp=RUN/"status.tmp"
    temp.write_text(json.dumps(out,ensure_ascii=True),encoding="utf-8")
    for attempt in range(3):
        try:
            temp.replace(RUN/"status.json")
            return
        except PermissionError:
            time.sleep(.05)
    # Windows readers can temporarily hold the target. Preserve capture progress.
    out['status_replace_failures']=out.get('status_replace_failures',0)+1
    (RUN/'status_fallback.json').write_text(json.dumps(out,ensure_ascii=True),encoding='utf-8')
import asyncio
from datetime import datetime,timezone
import json
import re
import time
import urllib.request
import websockets

MAX_BYTES=32*1024*1024
DURATION=3600
out={'started_ms':time.time_ns()//1000000,'duration_limit_s':DURATION,'byte_limit':MAX_BYTES,'selection':{},'http':[],'events':[],'state':'starting','received_events':0}
def get(url,data=None):
    start=time.time_ns()//1000000
    req=urllib.request.Request(url,data=None if data is None else json.dumps(data).encode(),headers={'User-Agent':'copypoly-bounded-research','Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=12) as r:
        raw=r.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:raise ValueError('HTTP response exceeds cap')
        value=json.loads(raw)
        out['http'].append({'url':url,'request':data,'sent_ms':start,'received_ms':time.time_ns()//1000000,'status':r.status,'response':value})
        return value

async def capture(tokens):
    counts={};size=0;started=time.monotonic();last_ping=started;last_checkpoint=0
    async with websockets.connect('wss://ws-subscriptions-clob.polymarket.com/ws/market',open_timeout=10,close_timeout=3,ping_interval=10,max_size=2**21,max_queue=16) as ws:
        await ws.send(json.dumps({'type':'market','assets_ids':tokens,'custom_feature_enabled':True}))
        out['subscribed_ms']=time.time_ns()//1000000
        out['state']='collecting';checkpoint()
        deadline=started+DURATION
        while time.monotonic()<deadline and size<MAX_BYTES:
            if time.monotonic()-last_checkpoint>=10:
                out.update(heartbeat_ms=time.time_ns()//1000000,counts=counts,bytes=size);checkpoint();last_checkpoint=time.monotonic()
            if time.monotonic()-last_ping>=10:
                await ws.send('PING');last_ping=time.monotonic()
            try:message=await asyncio.wait_for(ws.recv(),min(2,max(.01,deadline-time.monotonic())))
            except TimeoutError:continue
            if message in ('PONG','PING'):continue
            if not message or message[0] not in '[{':continue
            value=json.loads(message)
            for event in value if isinstance(value,list) else [value]:
                if event.get('event_type') not in ('book','price_change','last_trade_price','tick_size_change','market_resolved'):continue
                row={'sequence':out['received_events'],'received_ms':time.time_ns()//1000000,'event':event}
                amount=len(json.dumps(row))
                if size+amount>MAX_BYTES:break
                frames.write(json.dumps(row,ensure_ascii=True)+'\n');frames.flush();out['received_events']+=1;size+=amount
                kind=event['event_type'];counts[kind]=counts.get(kind,0)+1
        out.update(capture_elapsed_s=round(time.monotonic()-started,3),counts=counts,bytes=size,exit_reason='byte_cap' if size>=MAX_BYTES else 'time_limit')

try:
    server=get('https://clob.polymarket.com/time')
    out['clock_note']='CLOB /time is second-granularity; send/receive interval retained, no assumed exact offset.'
    markets=get('https://gamma-api.polymarket.com/markets?active=true&closed=false&limit=100&order=volume24hr&ascending=false')
    eligible=[];excluded={};now=time.time()
    for m in markets:
        text=' '.join(str(m.get(k,'')) for k in ('question','slug','category'))
        reason=None
        if re.search(r'bitcoin|ethereum|crypto|solana|\bbtc\b|\beth\b|up or down|\bvs\.?\b|spread:|over/under|\bnba\b|\bnfl\b|\bnhl\b|\bmlb\b|premier league|champions league|\bfc\b|counter-strike|valorant|dota|league of legends|tennis|football|basketball|winner:|world cup',text,re.I):reason='excluded_topic'
        elif not re.search(r'\b(by|before)\b',m.get('question',''),re.I):reason='not_deadline_question'
        elif not m.get('acceptingOrders') or m.get('negRisk') is not False:reason='not_plain_active_binary'
        else:
            try:
                if json.loads(m.get('outcomes','[]'))!=['Yes','No'] or len(json.loads(m.get('clobTokenIds','[]')))!=2:reason='outcome_mapping'
                days=(datetime.fromisoformat(m['endDate'].replace('Z','+00:00')).timestamp()-now)/86400
                if not 1<=days<=45:reason='outside_1_to_45_day_window'
                prices=[float(p) for p in json.loads(m.get('outcomePrices','[]'))]
                if len(prices)!=2 or not .03<=prices[0]<=.97:reason='outside_price_band'
            except Exception:reason='unknown_metadata'
        if reason:excluded[reason]=excluded.get(reason,0)+1
        else:eligible.append(m)
    out['selection'].update(rule='First by volume24hr descending, conditionId tie-break, among first 100 current Gamma markets; plain YES/NO, negRisk=false, 1–45 days, exclude crypto and sport keywords. Question must contain by/before and reported YES price .03–.97. Technical observation only.',examined=len(markets),eligible=len(eligible),excluded=excluded)
    if not eligible:raise ValueError('no eligible market in fixed source page')
    chosen=sorted(eligible,key=lambda m:(-float(m.get('volume24hr') or 0),m['conditionId']))[0]
    out['selection']['market']=chosen
    tokens=json.loads(chosen['clobTokenIds'])
    books=get('https://clob.polymarket.com/books',[{'token_id':t} for t in tokens])
    assert len(books)==2 and {b['asset_id'] for b in books}==set(tokens)
    assert all(b['market']==chosen['conditionId'] for b in books)
    out['state']='connecting';checkpoint()
    asyncio.run(capture(tokens))
    out['state']='completed'
except Exception as e:
    out['state']='failed'
    out['error']={'type':type(e).__name__,'detail':str(e)[:160]}
out['finished_ms']=time.time_ns()//1000000
frames.close();checkpoint()
print(json.dumps({'state':out['state'],'run':str(RUN),'counts':out.get('counts'),'error':out.get('error')}))
