"""One source/book snapshot; no loop, order submission, credentials or fill model.

Windows: uv run --no-project --python 3.12 --with tzdata python tools/aaa_snapshot.py
"""
import argparse
from datetime import datetime,timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import time
import urllib.request
from zoneinfo import ZoneInfo

VERSION='aaa-snapshot.1'
ROOT=Path(__file__).resolve().parents[1]

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--condition',default='0xcfab678b5b2a4888a0adbd15b4c67aee129645da792b303293119937424f4ef7')
    p.add_argument('--output-dir',type=Path,default=ROOT/'reports/2026-11-17/aaa_snapshot')
    a=p.parse_args()
    if not re.fullmatch('0x[0-9a-f]{64}',a.condition):raise ValueError('invalid condition ID')
    a.output_dir.mkdir(parents=True,exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    out={'version':VERSION,'kind':'technical_baseline','condition':a.condition,'requests':[],'fills_created':0,'qualified_rule_observation':False}
    def request(url,data=None,raw=False):
        start=time.time_ns()//1000000
        req=urllib.request.Request(url,data=None if data is None else json.dumps(data).encode(),headers={'User-Agent':'Mozilla/5.0 (copypoly-research)','Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=12) as r:
            body=r.read(2*1024*1024+1)
            if len(body)>2*1024*1024:raise ValueError('response size cap')
            out['requests'].append({'url':url,'request':data,'sent_ms':start,'received_ms':time.time_ns()//1000000,'http':r.status,'sha256':hashlib.sha256(body).hexdigest()})
        return body if raw else json.loads(body)
    try:
        body=request('https://gasprices.aaa.com/',raw=True)
        html=body.decode('utf-8',errors='replace')
        date=re.search(r'Price as of\s*(\d{2}/\d{2}/\d{2})',html)
        current=re.search(r'<td>\s*Current Avg\.\s*</td>\s*<td>\s*\$([\d.]+)',html,re.S)
        yesterday=re.search(r'<td>\s*Yesterday Avg\.\s*</td>\s*<td>\s*\$([\d.]+)',html,re.S)
        if not(date and current and yesterday):raise ValueError('AAA table or date unavailable')
        price=Decimal(current[1]);previous=Decimal(yesterday[1])
        if not(price>0 and previous>0):raise ValueError('nonpositive AAA price')
        observed=datetime.fromtimestamp(out['requests'][-1]['received_ms']/1000,timezone.utc)
        eastern=observed.astimezone(ZoneInfo('America/New_York'))
        out['source']={'price_as_of':date[1],'regular_usd':str(price),'yesterday_regular_usd':str(previous),'observed_utc':observed.isoformat(),'observed_et':eastern.isoformat(),'date_is_today_et':datetime.strptime(date[1],'%m/%d/%y').date()==eastern.date(),'previous_date_price_independently_verified':False,'publication_latency_measured':False}
        (a.output_dir/(stamp+'.html')).write_bytes(body)
        rows=request('https://gamma-api.polymarket.com/markets?condition_ids='+a.condition+'&limit=5')
        matches=[m for m in rows if m.get('conditionId')==a.condition]
        if len(matches)!=1:raise ValueError('market identity mismatch')
        m=matches[0];out['market']=m
        if not m.get('acceptingOrders') or m.get('closed'):raise ValueError('market not accepting orders')
        tokens=json.loads(m.get('clobTokenIds') or '[]')
        if len(tokens)!=2:raise ValueError('not two tokens')
        if 'gasprices.aaa.com' not in m.get('description',''):raise ValueError('market references a different source')
        books=request('https://clob.polymarket.com/books',[{'token_id':t} for t in tokens])
        if {b['asset_id'] for b in books}!=set(tokens) or any(b['market']!=a.condition for b in books):raise ValueError('book identity mismatch')
        out['books']=books;out['identity_checks']='PASS'
        out['not_qualified_reason']='Daytime baseline; no 10:00 ET boundary capture or independently verified previous-date price. No publication-to-book latency or financial verdict.'
    except Exception as e:out['error']={'type':type(e).__name__,'detail':str(e)[:140]}
    path=a.output_dir/(stamp+'.json')
    path.write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'file':str(path),'source':out.get('source'),'identity_checks':out.get('identity_checks'),'qualified_rule_observation':False,'error':out.get('error')}))

if __name__=='__main__':main()
