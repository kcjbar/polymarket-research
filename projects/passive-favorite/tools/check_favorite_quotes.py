"""At most three small historical quote files; no long collection or order API.

Cases chosen by signal time/condition before looking at their outcome. Credentials
stay in memory and Authorization is removed on cross-host redirects.
"""
from datetime import datetime,timezone
from decimal import Decimal
import json
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

ROOT=Path(__file__).resolve().parents[1]
FOLDER=ROOT/'reports/2026-11-20/favorite'
MAX_BYTES=6*1024*1024
D=lambda x:Decimal(str(x))


class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        out=super().redirect_request(req,fp,code,msg,headers,newurl)
        if out and (urllib.parse.urlsplit(req.full_url).netloc!=urllib.parse.urlsplit(newurl).netloc
                    or urllib.parse.urlsplit(newurl).scheme!='https'):
            out.remove_header('Authorization')
        return out


def main():
    import duckdb
    result=json.loads((FOLDER/'fills_proxy.json').read_text(encoding='utf-8'))
    entries=[r for r in json.loads((FOLDER/'entries.json').read_text(encoding='utf-8')) if r['part']=='validation']
    ids={r['id'] for r in result['scenarios'][0]['rows'] if D(r['filled'])>0}
    cases=[];seen=set()
    for i in sorted(ids,key=lambda i:(entries[i]['target_s'],entries[i]['condition'],entries[i]['horizon'])):
        if entries[i]['condition'] in seen:continue
        seen.add(entries[i]['condition']);cases.append(entries[i])
        if len(cases)==3:break
    key=None
    env=Path('research-data/.env')
    if env.exists():
        for line in env.read_text(encoding='utf-8').splitlines():
            if line.startswith('TELONEX_API_KEY='):key=line.split('=',1)[1].strip().strip('"').strip("'")
    out=dict(version='favorite-quotes.1',key_present=bool(key),maximum_files=3,maximum_bytes_per_file=MAX_BYTES,
        case_selection='First three distinct conditions by signal time among proxy-positive flow cases; outcomes not used',cases=[],actual_orders=0)
    opener=urllib.request.build_opener(Redirect())
    c=duckdb.connect();c.execute('SET threads=1');c.execute("SET memory_limit='128MB'")
    for index,row in enumerate(cases):
        rec=dict(condition=row['condition'],event=row['event'],horizon=row['horizon'],side=row['side'],
                 signal_price=row['price'],target_s=row['target_s'],post_only_acceptance_verified=False)
        out['cases'].append(rec)
        if not key:rec['status']='credential_missing';continue
        day=datetime.fromtimestamp(row['target_s'],timezone.utc).strftime('%Y-%m-%d')
        params=urllib.parse.urlencode(dict(market_id=row['condition'],outcome='Yes' if row['side']=='YES' else 'No'))
        url='https://api.telonex.io/v1/downloads/polymarket/quotes/'+day+'?'+params
        req=urllib.request.Request(url,headers={'Authorization':'Bearer '+key,'User-Agent':'non-rewards-favorite-research'})
        try:
            with opener.open(req,timeout=8) as response:
                raw=response.read(MAX_BYTES+1);rec['http']=response.status
            if len(raw)>MAX_BYTES:rec['status']='byte_limit_exceeded';continue
            if not (raw.startswith(b'PAR1') and raw.endswith(b'PAR1')):rec['status']='not_parquet';continue
            file=FOLDER/('quote_case_'+str(index)+'.parquet');file.write_bytes(raw);rec['bytes']=len(raw)
            info=c.execute('select distinct market_id,asset_id,outcome from read_parquet(?)',[str(file)]).fetchall()
            if len(info)!=1 or info[0][0]!=row['condition'] or info[0][2].lower()!=('yes' if row['side']=='YES' else 'no'):
                rec['status']='quote_identity_mismatch';continue
            entry=c.execute('''select timestamp_us,bid_price,bid_size,ask_price,ask_size from read_parquet(?)
              where timestamp_us<=? order by timestamp_us desc limit 1''',[str(file),row['target_s']*1000000]).fetchone()
            exit_quote=c.execute('''select timestamp_us,bid_price,bid_size,ask_price,ask_size from read_parquet(?)
              where timestamp_us<=? order by timestamp_us desc limit 1''',[str(file),(row['target_s']+900)*1000000]).fetchone()
            if entry is None:rec['status']='no_prior_quote';continue
            rec.update(status='prior_quote_found',entry_quote=dict(zip(['timestamp_us','bid','bid_size','ask','ask_size'],entry)),
                quote_age_seconds=(row['target_s']*1000000-entry[0])/1000000,
                exit_quote=None if exit_quote is None else dict(zip(['timestamp_us','bid','bid_size','ask','ask_size'],exit_quote)))
            if entry[3] is not None:
                rec['would_cross_saved_ask']=D(row['price'])>=D(entry[3])
                rec['post_only_quote_compatibility']='would_reject_if_book_unchanged' if rec['would_cross_saved_ask'] else 'noncrossing_if_book_unchanged'
            if entry[1] is not None:
                p,bid=D(row['price']),D(entry[1])
                rec['visible_same_price_queue']=entry[2] if p==bid else ('0 if new best bid' if p>bid else 'unknown below top level')
            if exit_quote and exit_quote[1] is not None:
                rec['exit_bid_change_per_share_before_fee']=str(D(exit_quote[1])-D(row['price']))
                rec['exit_fee_verified']=False
        except urllib.error.HTTPError as exc:
            rec['http']=exc.code;rec['status']='http_error'
        except (OSError,ValueError,duckdb.Error) as exc:
            rec['status']='read_error';rec['error_type']=type(exc).__name__
    (FOLDER/'quotes_probe.json').write_text(json.dumps(out,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    print(json.dumps(out,ensure_ascii=False,default=str))


if __name__=='__main__':main()
