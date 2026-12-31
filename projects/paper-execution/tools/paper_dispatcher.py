"""Single-owner, bounded, fair dispatcher for synthetic paper ledger only.

Submission is NOT durable acknowledgement. The caller retains source data until
the returned future succeeds. Export unfinished jobs before a graceful restart;
this in-memory queue is not a durable feed/outbox. No network or automatic retry.
"""
from collections import OrderedDict,deque
from concurrent.futures import Future
import json
import threading
from time import perf_counter
from paper_basket_controller import PaperBasketController
from receipt_paper_ledger import encoded


class QueueFull(RuntimeError):pass
class DispatcherBlocked(RuntimeError):pass


class Ticket:
    def __init__(self,number,kind,source,raw):
        self.number=number;self.kind=kind;self.source=source;self._raw=raw
        self.future=Future();self.future.set_running_or_notify_cancel()
        self.submitted=perf_counter();self.started=None;self.finished=None;self.state='queued'
    @property
    def payload(self):return json.loads(self._raw)


class PaperDispatcher:
    def __init__(self,ledger,*,capacity=128,controller_slots=8,max_bytes=4*1024*1024,max_job_bytes=256*1024,receipt_burst=4):
        if ledger.config['mode']!='synthetic_paper_receipts':raise ValueError('synthetic_paper_only')
        if not (type(capacity) is int and 2<=capacity<=4096 and type(controller_slots) is int and 1<=controller_slots<capacity and
                type(receipt_burst) is int and 1<=receipt_burst<=64 and 1<=max_job_bytes<=max_bytes<=64*1024*1024):raise ValueError('bounded_queue_required')
        self.ledger=ledger;self.capacity=capacity;self.controller_slots=controller_slots
        self.max_bytes=max_bytes;self.max_job_bytes=max_job_bytes;self.receipt_burst=receipt_burst
        self._lock=threading.RLock();self._owner=threading.get_ident();self._streams={'financial':OrderedDict(),'controller':OrderedDict()}
        self._jobs={};self._bytes=0;self._number=0;self._burst=0;self._failed=None;self._active=False;self._closed=False
        self.completed=deque(maxlen=capacity);self.high_water=0;self.rejections=0;self._controllers=OrderedDict()

    def _owner_only(self):
        if threading.get_ident()!=self._owner:raise RuntimeError('dispatcher_owner_thread_required')

    def _submit(self,kind,source,payload):
        if not isinstance(source,str) or not source or len(source)>128:raise ValueError('bounded_source_required')
        raw=encoded(payload);size=len(raw.encode('utf8'))
        group='controller' if kind=='controller' else 'financial'
        with self._lock:
            if self._closed:raise RuntimeError('dispatcher_closed')
            financial=sum(t.kind!='controller' for t in self._jobs.values())
            if len(self._jobs)>=self.capacity or (group=='financial' and financial>=self.capacity-self.controller_slots) or size>self.max_job_bytes or self._bytes+size>self.max_bytes:
                self.rejections+=1;raise QueueFull('not_accepted_retain_source_and_retry')
            self._number+=1;t=Ticket(self._number,kind,source,raw);self._jobs[t.number]=t;self._bytes+=size
            self._streams[group].setdefault(source,deque()).append(t);self.high_water=max(self.high_water,len(self._jobs));return t

    def receipt(self,source,receipt,*,chain_id,canonical_block_hash,provenance):
        return self._submit('receipt',source,dict(receipt=receipt,chain_id=chain_id,canonical_block_hash=canonical_block_hash,provenance=provenance))
    def terminal(self,source,intent_id,status,quantity_units,evidence):
        return self._submit('terminal',source,dict(intent_id=intent_id,status=status,quantity_units=quantity_units,evidence=evidence))
    def controller(self,source,basket_id,quotes,**kwargs):
        if any(k in kwargs for k in ('before_recovery_apply','allow_new_command')):raise ValueError('dispatcher_owns_command_guards')
        rows=[dict(side=k[0],token=k[1],value=v) for k,v in quotes.items()]
        return self._submit('controller',source,dict(basket_id=basket_id,quotes=rows,kwargs=kwargs))

    def financial_pending(self):
        with self._lock:return bool(self._streams['financial']) or self._failed is not None

    def _pop(self,financial_only=False):
        with self._lock:
            if self._failed is not None:raise DispatcherBlocked('retry_failed_before_later_jobs')
            f,c=self._streams['financial'],self._streams['controller']
            if financial_only:group='financial'
            else:group='financial' if f and (not c or self._burst<self.receipt_burst) else 'controller'
            streams=self._streams[group]
            if not streams:return None
            source,q=streams.popitem(last=False);ticket=q.popleft()
            if q:streams[source]=q
            self._burst=min(self.receipt_burst,self._burst+1) if group=='financial' else 0
            return ticket

    def _checkpoint(self):
        assert not self.ledger.db.in_transaction
        for _ in range(self.receipt_burst):
            t=self._pop(financial_only=True)
            if t is None:break
            self._execute(t)
            if self._failed is not None:return False
        return not self.financial_pending()

    def _handle(self,ticket):
        p=ticket.payload
        if ticket.kind=='receipt':return self.ledger.ingest(**p)
        if ticket.kind=='terminal':return self.ledger.confirm_terminal(p['intent_id'],p['status'],p['quantity_units'],p['evidence'])
        bid=p['basket_id']
        if bid not in self._controllers:
            self._controllers[bid]=PaperBasketController(self.ledger,bid)
            if len(self._controllers)>self.capacity:self._controllers.popitem(last=False)
        self._controllers.move_to_end(bid)
        return self._controllers[bid].step({(r['side'],r['token']):r['value'] for r in p['quotes']},**p['kwargs'],
            before_recovery_apply=self._checkpoint,allow_new_command=lambda:self._allow_new_command(ticket))

    def _allow_new_command(self,ticket):return not self.financial_pending()

    def _success(self,ticket,result):pass
    def _failure(self,ticket,error):pass

    def _execute(self,ticket):
        ticket.started=perf_counter();ticket.state='running'
        try:
            result=self._handle(ticket)
            self._success(ticket,result)
        except Exception as exc:
            ticket.state='failed';ticket.finished=perf_counter()
            with self._lock:
                if self._failed is None:self._failed=ticket
            try:self._failure(ticket,exc)
            except Exception:pass  # Unacknowledged durable input stays recoverable.
            ticket.future.set_exception(exc)
            return ticket
        ticket.state='completed';ticket.finished=perf_counter()
        with self._lock:
            self._jobs.pop(ticket.number);self._bytes-=len(ticket._raw.encode('utf8'))
            self.completed.append(dict(number=ticket.number,kind=ticket.kind,source=ticket.source,
                queue_ms=(ticket.started-ticket.submitted)*1000,service_ms=(ticket.finished-ticket.started)*1000))
        ticket.future.set_result(result)
        return ticket

    def run_one(self):
        self._owner_only()
        if self._active:raise RuntimeError('dispatcher_reentrant_pump_forbidden')
        self._active=True
        try:
            ticket=self._pop()
            return None if ticket is None else self._execute(ticket)
        finally:self._active=False

    def drain(self,max_jobs=4096):
        self._owner_only()
        if not 1<=max_jobs<=4096:raise ValueError('bounded_drain_required')
        done=[]
        for _ in range(max_jobs):
            t=self.run_one()
            if t is None:break
            done.append(t)
            if t.state=='failed':break
        return done

    def retry_failed(self):
        self._owner_only()
        with self._lock:
            if self._active:raise RuntimeError('dispatcher_active')
            if self._failed is None:raise ValueError('no_failed_job')
            old=self._failed;t=Ticket(old.number,old.kind,old.source,old._raw);self._jobs[t.number]=t;self._failed=None
            group='controller' if t.kind=='controller' else 'financial';streams=self._streams[group]
            streams.setdefault(t.source,deque()).appendleft(t);streams.move_to_end(t.source,last=False)
            return t

    def export_pending(self):
        with self._lock:
            if self._active:raise RuntimeError('export_only_between_jobs')
            return [dict(kind=t.kind,source=t.source,payload=t.payload,state=t.state) for t in self._jobs.values()]

    def restore(self,rows):
        self._owner_only()
        # Caller restores its own saved JSON. Validate and reserve the entire
        # batch before mutation, so capacity errors cannot lose a suffix.
        with self._lock:
            raw=[(r['kind'],r['source'],r['payload']) for r in rows]
            if any(k not in ('receipt','terminal','controller') for k,_,_ in raw):raise ValueError('unknown_job_kind')
            sizes=[len(encoded(p).encode('utf8')) for _,_,p in raw]
            financial=sum(t.kind!='controller' for t in self._jobs.values())+sum(k!='controller' for k,_,_ in raw)
            if len(raw)+len(self._jobs)>self.capacity or financial>self.capacity-self.controller_slots or any(s>self.max_job_bytes for s in sizes) or self._bytes+sum(sizes)>self.max_bytes:raise QueueFull('restore_not_accepted')
            if any(not isinstance(s,str) or not s or len(s)>128 for _,s,_ in raw):raise ValueError('bounded_source_required')
            return [self._submit(k,s,p) for k,s,p in raw]

    def close(self):
        self._owner_only()
        with self._lock:
            if self._jobs:raise DispatcherBlocked('unfinished_jobs_export_or_drain_before_close')
            self._closed=True

    def info(self):
        with self._lock:return dict(pending=len(self._jobs),raw_bytes=self._bytes,high_water=self.high_water,rejections=self.rejections,blocked=self._failed is not None,capacity=self.capacity)
