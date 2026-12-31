"""Manual bounded AAA observation, with books before/after every source read.

uv run --no-project --python 3.12 --with tzdata python tools/aaa_boundary_capture.py
  --date 2026-11-18 --previous reports/2026-11-17/aaa_snapshot/20261117T191227Z.json
No scheduling, credentials, orders, or inferred paper fills.
"""
import argparse
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import time
import urllib.request
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
VERSION='aaa-boundary.1'
CONDITION='0xcfab678b5b2a4888a0adbd15b4c67aee129645da792b303293119937424f4ef7'

def parse_source(html):
    day=re.search(r'Price as of\s*(\d{2}/\d{2}/\d{2})',html)
    values=[]
    for name in ('Current','Yesterday'):
        hit=re.search(r'<td>\s*'+name+r' Avg\.\s*</td>\s*<td>\s*\$([\d.]+)',html,re.S)
        if not hit:raise ValueError('missing_'+name.lower()+'_regular')
        try:value=Decimal(hit[1])
        except InvalidOperation:raise ValueError('invalid_price')
        if not value.is_finite() or value<=0:raise ValueError('invalid_price')
        values.append(str(value))
    if not day:raise ValueError('missing_source_date')
    return {'price_as_of':datetime.strptime(day[1],'%m/%d/%y').date().isoformat(),
            'regular_usd':values[0],'yesterday_regular_usd':values[1]}

def assess(source,previous,target_day,request_ms,received_ms,probe=False):
    target=datetime.combine(target_day,datetime.min.time()).replace(hour=10,tzinfo=ZoneInfo('America/New_York'))
    boundary_ms=int(target.timestamp()*1000)
    previous_day=datetime.strptime(previous['source']['price_as_of'],'%m/%d/%y').date()
    reasons=[]
    if previous.get('condition')!=CONDITION:reasons.append('previous_market_mismatch')
    if previous_day!=target_day-timedelta(days=1):reasons.append('previous_baseline_wrong_date')
    if source['price_as_of']!=target_day.isoformat():reasons.append('source_wrong_date')
    if Decimal(source['yesterday_regular_usd'])!=Decimal(previous['source']['regular_usd']):reasons.append('yesterday_does_not_match_baseline')
    if received_ms<request_ms:reasons.append('clock_reversed')
    if request_ms<boundary_ms<=received_ms:reasons.append('source_request_straddles_boundary')
    elif received_ms<boundary_ms:reasons.append('before_rule_time')
    if received_ms>=int((target.replace(hour=0)+timedelta(days=1)).timestamp()*1000):reasons.append('outside_target_date')
    if probe:reasons.append('technical_rehearsal')
    return {'target_utc':target.astimezone(timezone.utc).isoformat(),
            'source_fields_and_time_candidate':not reasons,'reasons':reasons,
            'prior_day_rule_observation_verified':previous.get('qualified_rule_observation') is True,
            'qualified_rule_observation':False,
            'qualification_note':'A candidate needs review of the boundary/first-valid sample, gaps and fallback; baseline comparison is not proof of yesterday 10:00 observation.'}

def verify_books(books,tokens,condition=CONDITION):
    if not isinstance(books,list) or len(books)!=2:raise ValueError('book_count_mismatch')
    if {b.get('asset_id') for b in books}!=set(tokens) or any(b.get('market')!=condition for b in books):raise ValueError('book_identity_mismatch')
    return books

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date',required=True,type=date.fromisoformat)
    p.add_argument('--previous',required=True,type=Path)
    p.add_argument('--probe-now',action='store_true',help='One technical cycle now, never a qualified observation')
    p.add_argument('--duration',type=int,default=120)
    a=p.parse_args()
    if not 1<=a.duration<=120:raise SystemExit('Duration must be 1..120 seconds')
    previous=json.loads(a.previous.read_text(encoding='utf-8-sig'))
    et=ZoneInfo('America/New_York')
    target=datetime.combine(a.date,datetime.min.time()).replace(hour=10,tzinfo=et)
    now=datetime.now(timezone.utc)
    if not a.probe_now and not -60<=(now-target).total_seconds()<=60:
        raise SystemExit('Outside manual start window 09:59–10:01 ET; nothing requested, no scheduled wait created.')
    directory=ROOT/'reports'/now.date().isoformat()/'aaa_boundary'
    directory.mkdir(parents=True,exist_ok=True)
    stamp=now.strftime('%Y%m%dT%H%M%SZ')
    raw_dir=ROOT/'data/aaa_raw'/now.date().isoformat()/stamp
    out={'version':VERSION,'kind':'technical_rehearsal' if a.probe_now else 'manual_boundary_capture',
         'started_utc':now.isoformat(),'target_date':a.date.isoformat(),'condition':CONDITION,
         'previous_file':str(a.previous.resolve()),'previous_sha256':hashlib.sha256(a.previous.read_bytes()).hexdigest(),
         'duration_limit_s':a.duration,'max_cycles':1 if a.probe_now else 12,'cycles':[],
         'fills_created':0,'qualified_rule_observation':False}
    deadline=time.monotonic()+a.duration
    def fetch(url,data=None,raw=False):
        remaining=deadline-time.monotonic()
        if remaining<=0:raise TimeoutError('observation_deadline')
        sent=time.time_ns()//1000000
        req=urllib.request.Request(url,data=None if data is None else json.dumps(data).encode(),headers={'User-Agent':'Mozilla/5.0 (copypoly-research)','Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=min(8,remaining)) as r:
            body=r.read(2*1024*1024+1)
            if len(body)>2*1024*1024:raise ValueError('response_size_cap')
            meta={'sent_ms':sent,'received_ms':time.time_ns()//1000000,'http':r.status,'sha256':hashlib.sha256(body).hexdigest()}
        return (body if raw else json.loads(body)),meta
    try:
        rows,meta=fetch('https://gamma-api.polymarket.com/markets?condition_ids='+CONDITION+'&limit=5')
        markets=[m for m in rows if m.get('conditionId')==CONDITION]
        if len(markets)!=1:raise ValueError('market_identity_mismatch')
        market=markets[0]
        if market.get('closed') or market.get('acceptingOrders') is not True:raise ValueError('market_not_open')
        if json.loads(market.get('outcomes','[]'))!=['Yes','No']:raise ValueError('outcomes_mismatch')
        if 'gasprices.aaa.com' not in market.get('description',''):raise ValueError('source_mismatch')
        out['market']=market;out['metadata_request']=meta
        tokens=json.loads(market['clobTokenIds'])
        if len(tokens)!=2 or len(set(tokens))!=2:raise ValueError('token_mapping_invalid')
        out['fee_rate']=(market.get('feeSchedule') or {}).get('rate')
        for i in range(out['max_cycles']):
            cycle={'index':i};cycle_started=time.monotonic()
            try:
                before,meta=fetch('https://clob.polymarket.com/books',[{'token_id':t} for t in tokens])
                cycle['books_before']={'request':meta,'books':verify_books(before,tokens)}
                html,meta=fetch('https://gasprices.aaa.com/',raw=True)
                raw_dir.mkdir(parents=True,exist_ok=True)
                raw_path=raw_dir/(str(i)+'.html');raw_path.write_bytes(html)
                source=parse_source(html.decode('utf-8',errors='replace'))
                cycle['source']={'request':meta,'fields':source,'raw_local_only':str(raw_path)}
                cycle['assessment']=assess(source,previous,a.date,meta['sent_ms'],meta['received_ms'],a.probe_now)
                after,meta=fetch('https://clob.polymarket.com/books',[{'token_id':t} for t in tokens])
                cycle['books_after']={'request':meta,'books':verify_books(after,tokens)}
                cycle['book_after_source_received_gap_ms']=meta['sent_ms']-cycle['source']['request']['received_ms']
            except Exception as e:cycle['error']={'type':type(e).__name__,'detail':str(e)[:140]}
            out['cycles'].append(cycle)
            (directory/(stamp+'.json')).write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            if a.probe_now:break
            pause=min(max(0,10-(time.monotonic()-cycle_started)),max(0,deadline-time.monotonic()))
            if pause:time.sleep(pause)
            if time.monotonic()>=deadline:break
    except Exception as e:out['error']={'type':type(e).__name__,'detail':str(e)[:140]}
    out['finished_utc']=datetime.now(timezone.utc).isoformat()
    path=directory/(stamp+'.json');path.write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'file':str(path),'cycles':len(out['cycles']),'cycle_errors':[x['error'] for x in out['cycles'] if 'error' in x],'candidate_samples':sum(x.get('assessment',{}).get('source_fields_and_time_candidate',False) for x in out['cycles']),'qualified_rule_observation':False,'error':out.get('error')}))

if __name__=='__main__':main()
