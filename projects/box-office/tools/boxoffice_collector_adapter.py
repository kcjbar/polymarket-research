"""Isolated, bounded I024 collector integration. Network transport is injected.

Never opens the working collector or paper account. No unattended run or sender.
"""
from copy import deepcopy
from datetime import datetime
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import time
from boxoffice_candidate_handler import BoxOfficeCandidateHandler, fingerprint
from boxoffice_period import page_period

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'reports/2026-11-26/i024_saved/observed_watch.py'
MARKER='i024-isolated-adapter.1'

def initialize_workspace(path):
    path=Path(path).resolve()
    if path.exists() and any(path.iterdir()):raise ValueError('workspace_must_be_new_or_empty')
    path.mkdir(parents=True,exist_ok=True)
    (path/'ISOLATED.json').write_text(json.dumps(dict(purpose=MARKER)),encoding='utf8')
    return path

def adapter_class(base=BASE, *, journal_class=BoxOfficeCandidateHandler):
    spec=importlib.util.spec_from_file_location('i024_isolated_legacy',base)
    legacy=importlib.util.module_from_spec(spec);spec.loader.exec_module(legacy)

    class Adapter(legacy.Watch):
        def __init__(self,workspace,*,transport=None,clock=None,capital=None,quantity=None,evidence_provider=None):
            if getattr(legacy,'_adapter_owner',False):raise ValueError('use_fresh_adapter_class_per_instance')
            legacy._adapter_owner=True
            self.workspace=Path(workspace).resolve()
            if json.loads((self.workspace/'ISOLATED.json').read_text(encoding='utf8')).get('purpose')!=MARKER:
                raise ValueError('isolated_workspace_required')
            for name in ['collector.db','candidate-paper.db']:
                p=self.workspace/name
                if p.is_symlink() or p.resolve().parent!=self.workspace:raise ValueError('external_database_forbidden')
            self.clock=clock or (lambda:time.time_ns()//1000000)
            self.transport=transport;self.quantity=quantity;self.evidence_provider=evidence_provider
            self.market_refs={};self.book_refs={};self.last_capture=None
            # Each factory has its own module; it cannot patch another collector's get/time.
            legacy.get=self.captured_get
            legacy.time=SimpleNamespace(time=lambda:self.clock()/1000,sleep=time.sleep)
            clock=self.clock
            class ClockDateTime(datetime):
                @classmethod
                def now(cls,tz=None):return datetime.fromtimestamp(clock()/1000,tz)
            legacy.datetime=ClockDateTime
            super().__init__(SimpleNamespace(db=str(self.workspace/'collector.db')))
            self.db.execute('''CREATE TABLE IF NOT EXISTS i024_capture(
                id TEXT PRIMARY KEY,kind TEXT,url TEXT,request_ms INTEGER,received_ms INTEGER,
                body TEXT NOT NULL,metadata TEXT NOT NULL)''')
            try:
                self.journal=journal_class(self.workspace/'candidate-paper.db',capital=capital)
            except Exception:
                self.db.close()
                raise

        def close(self):
            self.journal.close();self.db.close()

        def captured_get(self,url,data=None,raw=False,meta_out=None):
            if self.transport is None:raise ValueError('no_transport_configured_no_network')
            request=self.clock();meta={}
            value=self.transport(url,data=data,raw=raw,meta_out=meta)
            received=self.clock()
            if received<request:raise ValueError('clock_reversed')
            # Text is exactly what source parser sees; JSON is canonical parsed data, not wire bytes.
            body=value if raw else json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':'))
            if not isinstance(body,str):raise ValueError('text_response_required')
            import hashlib
            digest=hashlib.sha256(body.encode()).hexdigest()
            kind='source' if raw else 'books' if url.endswith('/books') else 'markets'
            identity=fingerprint(dict(url=url,request_ms=request,received_ms=received,hash=digest))
            metadata=dict(meta,body_sha256=digest,representation='decoded_utf8_text' if raw else 'canonical_parsed_json')
            self.prune_captures(received)
            count,size=self.db.execute('SELECT count(*),coalesce(sum(length(cast(body as blob))),0) FROM i024_capture').fetchone()
            if count>=4096 or size+len(body.encode())>32*1024**2:raise ValueError('capture_capacity_exhausted_no_unverified_deletion')
            self.db.execute('INSERT OR IGNORE INTO i024_capture VALUES(?,?,?,?,?,?,?)',
                (identity,kind,url,request,received,body,json.dumps(metadata,ensure_ascii=False)))
            self.last_capture=dict(id=identity,kind=kind,request_ms=request,received_ms=received,body_sha256=digest)
            if meta_out is not None:meta_out.update(meta)
            return value

        def prune_captures(self,now_ms,*,ttl_ms=86400000,batch=64):
            if ttl_ms<=0 or not 1<=batch<=64:raise ValueError('invalid_retention_limits')
            protected=set()
            def refs(value):
                if isinstance(value,dict):
                    if isinstance(value.get('id'),str):protected.add(value['id'])
                    for v in value.values():refs(v)
                elif isinstance(value,list):
                    for v in value:refs(v)
            refs(self.journal.state().get('candidate_records',{}))
            refs(self.market_refs);refs(self.book_refs);refs(self.last_capture)
            # Preserve first/current source evidence even before a candidate is formed.
            for url, in self.db.execute("SELECT DISTINCT url FROM i024_capture WHERE kind='source'"):
                for order in ('ASC','DESC'):
                    row=self.db.execute('SELECT id FROM i024_capture WHERE url=? ORDER BY received_ms '+order+' LIMIT 1',(url,)).fetchone()
                    if row:protected.add(row[0])
            rows=self.db.execute('SELECT id FROM i024_capture WHERE received_ms<? ORDER BY received_ms LIMIT 4096',(now_ms-ttl_ms,)).fetchall()
            selected=[r[0] for r in rows if r[0] not in protected][:batch]
            with self.db:
                self.db.executemany('DELETE FROM i024_capture WHERE id=?',[(x,) for x in selected])
            return len(selected)

        def markets(self):
            events=self.captured_get(f'{legacy.GAMMA}/events?active=true&closed=false&tag_slug=box-office&limit=100') or []
            capture=deepcopy(self.last_capture);out=[]
            for event in events:
                match=legacy.re.match(r'^"(.+)"\s+(?:(\d+)(?:st|nd|rd|th)\s+|Opening\s+)Weekend Box Office',event.get('title') or '')
                if not match:continue
                film,nth=match.group(1),int(match.group(2) or 1)
                for market in event.get('markets') or []:
                    bounds=legacy.bucket(market.get('question') or '')
                    def array(v):return json.loads(v) if isinstance(v,str) else v
                    tokens=array(market.get('clobTokenIds'));outcomes=array(market.get('outcomes'))
                    if not bounds or market.get('closed') or not isinstance(tokens,list) or len(tokens)!=2 or not isinstance(outcomes,list) or len(outcomes)!=2:continue
                    labels=[str(x).strip().lower() for x in outcomes]
                    if sorted(labels)!=['no','yes']:continue
                    token=tokens[labels.index('yes')];cond=market.get('conditionId')
                    if not isinstance(token,str) or not token or not isinstance(cond,str) or not cond:continue
                    # No legacy default .05 or unknown->zero fee. NULL remains NULL in compatibility mk.
                    rate=(market.get('feeSchedule') or {}).get('rate')
                    row=(cond,event.get('slug'),film,nth,*bounds,token,market.get('endDate') or event.get('endDate'),rate,market.get('question'))
                    self.db.execute('INSERT OR REPLACE INTO mk VALUES(?,?,?,?,?,?,?,?,?,?)',row)
                    self.market_refs[cond]=dict(capture=capture,primary=deepcopy(market));out.append(row)
            return out

        def quotes(self,mks):
            books={}
            for offset in range(0,len(mks),200):
                group=mks[offset:offset+200]
                response=self.captured_get(f'{legacy.CLOB}/books',data=json.dumps([dict(token_id=r[6]) for r in group]).encode()) or []
                capture=deepcopy(self.last_capture)
                expected={r[6] for r in group};seen=set()
                for book in response:
                    token=book.get('asset_id')
                    if token not in expected or token in seen:raise ValueError('unexpected_or_duplicate_book_asset')
                    seen.add(token)
                    asks=sorted((float(x['price']),float(x['size'])) for x in book.get('asks') or [])
                    bids=sorted(((float(x['price']),float(x['size'])) for x in book.get('bids') or []),reverse=True)
                    books[token]=(bids,asks)
                    try:server=int(book.get('timestamp'))
                    except (TypeError,ValueError):server=None
                    self.book_meta[token]=dict(server_ms=server,request_ms=capture['request_ms'],received_ms=capture['received_ms'])
                    self.book_refs[token]=capture
                for r in group:
                    # No missing response may borrow a previous cycle's book provenance.
                    if r[6] not in seen:self.book_meta.pop(r[6],None);self.book_refs.pop(r[6],None)
            stamp=self.clock()
            for r in mks:
                bids,asks=books.get(r[6],([],[]))
                self.db.execute('INSERT INTO q VALUES(?,?,?,?,?,?)',(stamp,r[0],bids[0][0] if bids else None,
                    bids[0][1] if bids else None,asks[0][0] if asks else None,asks[0][1] if asks else None))
            return books

        def paper(self,mks,books,src):
            results=[]
            for row in mks:
                cond,_,film,_,_,_,token,end,_,_=row
                if not end:continue
                # All old bets, including skips, are history; never rewrite them into fills.
                if self.db.execute('SELECT 1 FROM bets WHERE cond=?',(cond,)).fetchone():continue
                signal=self.db.execute('SELECT first_ms,eligible FROM source_estimate WHERE week=? AND film=?',
                    (legacy.bom_week(end),legacy.norm(film))).fetchone()
                if not signal or not signal[1]:continue
                candidate=dict(condition_id=cond,token=token,quantity=self.quantity,
                    asks=[list(x) for x in books.get(token,([],[]))[1]],
                    times=dict(signal_ms=signal[0],**self.book_meta.get(token,dict(request_ms=None,received_ms=None,server_ms=None))),
                    evidence={},film=film,provenance=dict(market=self.market_refs.get(cond),book=self.book_refs.get(token)))
                source_capture=self.db.execute('''SELECT id,request_ms,received_ms,metadata FROM i024_capture
                    WHERE kind='source' AND url=? AND received_ms<=? ORDER BY received_ms DESC LIMIT 1''',
                    (f'{legacy.BOM}/weekend/{legacy.bom_week(end)}/',signal[0])).fetchone()
                candidate['provenance']['source']=None if not source_capture else dict(id=source_capture[0],
                    request_ms=source_capture[1],received_ms=source_capture[2],metadata=json.loads(source_capture[3]))
                candidate['source_observation']=dict(film=film,source='BoxOfficeMojo',is_estimate=None)
                if source_capture:
                    body=self.db.execute('SELECT body FROM i024_capture WHERE id=?',(source_capture[0],)).fetchone()[0]
                    try:candidate['source_observation'].update(page_period(body))
                    except ValueError:pass  # Missing/holiday periods remain unavailable, never inferred from endDate.
                if self.evidence_provider:
                    candidate['evidence']=deepcopy(self.evidence_provider(deepcopy(candidate)) or {})
                cid=fingerprint(candidate)
                previous=self.journal.state().get('candidate_records',{}).get(cid)
                decision=previous['decision_ms'] if previous else self.clock()
                results.append(self.journal.submit_candidate('capture:'+cid,cid,candidate,decision_ms=decision))
            return results

        def settle(self):
            raise ValueError('use_verified_journal_redemption_legacy_settlement_disabled_in_lab')

        def run(self):raise ValueError('bounded_cycle_only_no_background_collector')

        def cycle(self):
            mks=self.markets();self.quotes(mks)
            src=self.source(sorted({legacy.bom_week(r[7]) for r in mks if r[7]}))
            return self.paper(mks,self.quotes(mks),src)

    return Adapter
