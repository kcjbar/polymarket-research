"""Finite primary read transport; no credentials, redirects, orders or background loop."""
import json
import base64
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class BoundedTransport:
    def __init__(self,*,max_calls=8,max_bytes=2*1024**2,deadline_s=12,io_timeout_s=2,opener=None,clock=time.monotonic):
        if not 1<=max_calls<=32 or not 1<=max_bytes<=8*1024**2 or not 0<io_timeout_s<=deadline_s<=30:
            raise ValueError('invalid_transport_limits')
        self.remaining=max_calls;self.max_bytes=max_bytes;self.deadline_s=deadline_s
        self.io_timeout_s=io_timeout_s;self.opener=opener or urllib.request.build_opener(NoRedirect());self.clock=clock

    def __call__(self,url,*,data=None,raw=False,meta_out=None):
        u=urllib.parse.urlsplit(url)
        allowed=(u.netloc=='gamma-api.polymarket.com' and u.path=='/events' and data is None and not raw or
            u.netloc=='clob.polymarket.com' and u.path=='/books' and isinstance(data,bytes) and not raw or
            u.netloc=='www.boxofficemojo.com' and u.path.startswith('/weekend/') and data is None and raw)
        if u.scheme!='https' or u.fragment or not allowed:raise ValueError('unapproved_primary_endpoint')
        if data is not None and len(data)>65536:raise ValueError('request_too_large')
        deadline=self.clock()+self.deadline_s
        for attempt in range(2):
            remaining=deadline-self.clock()
            if self.remaining<=0 or remaining<=0:raise ValueError('transport_budget_exhausted')
            self.remaining-=1
            req=urllib.request.Request(url,data=data,headers={'User-Agent':'copypoly-I024-paper','Accept-Encoding':'identity','Content-Type':'application/json'})
            request_ms=time.time_ns()//1000000
            try:
                with self.opener.open(req,timeout=min(self.io_timeout_s,remaining)) as response:
                    if response.status!=200:raise ValueError('unexpected_http_status')
                    if response.geturl()!=url:raise ValueError('redirect_not_allowed')
                    if response.headers.get('Content-Encoding','identity').lower() not in ('identity',''):
                        raise ValueError('unsupported_content_encoding')
                    length=response.headers.get('Content-Length')
                    if length and int(length)>self.max_bytes:raise ValueError('response_too_large')
                    chunks=[];size=0
                    while True:
                        if self.clock()>=deadline:raise ValueError('response_deadline')
                        block=response.read(min(65536,self.max_bytes+1-size))
                        if not block:break
                        chunks.append(block);size+=len(block)
                        if size>self.max_bytes:raise ValueError('response_too_large')
                    body=b''.join(chunks).decode('utf8',errors='strict')
                    value=body if raw else json.loads(body,parse_constant=lambda x:(_ for _ in ()).throw(ValueError('nonfinite_json')))
                    if meta_out is not None:meta_out.update(http=200,bytes=size,attempts=attempt+1,
                        request_ms=request_ms,received_ms=time.time_ns()//1000000,http_date=response.headers.get('Date'))
                    return value
            except urllib.error.HTTPError:raise  # No repeated 429/4xx/5xx pressure.
            except (urllib.error.URLError,TimeoutError):
                if attempt:raise

class ProcessBoundedTransport:
    """Hard 16-second wall fence also covers DNS. At most eight HTTP attempts."""
    def __init__(self,*,runner=subprocess.run):self.calls=0;self.runner=runner
    def __call__(self,url,*,data=None,raw=False,meta_out=None):
        if self.calls>=4:raise ValueError('transport_cycle_budget_exhausted')
        self.calls+=1  # Reserve both possible attempts even if a child fails.
        request=dict(url=url,data=None if data is None else base64.b64encode(data).decode(),raw=raw)
        child=self.runner([sys.executable,str(Path(__file__).resolve())],input=json.dumps(request),
            capture_output=True,text=True,timeout=16)
        if child.returncode:
            try:
                error=json.loads(child.stdout)['error']
                detail=str(error.get('type'))+':'+str(error.get('message'))[:300]
            except (ValueError,KeyError,TypeError):detail='unclassified_child_failure'
            raise ValueError('primary_transport_failed_no_assumed_response:'+detail)
        response=json.loads(child.stdout)
        if meta_out is not None:meta_out.update(response['metadata'])
        return response['value']

if __name__=='__main__':
    try:
        request=json.load(sys.stdin);meta={}
        value=BoundedTransport(max_calls=2)(request['url'],data=None if request['data'] is None else base64.b64decode(request['data']),raw=request['raw'],meta_out=meta)
        print(json.dumps(dict(value=value,metadata=meta),allow_nan=False))
    except Exception as exc:
        print(json.dumps(dict(error=dict(type=type(exc).__name__,message=str(exc)[:300]))));sys.exit(1)
