"""Durable synthetic-paper inbox and atomic ledger completion markers.

Inbox acceptance and ledger application are separate SQLite commits. A marker in
the SAME ledger transaction prevents repeating an already committed handler when
the process dies before inbox acknowledgement. No changes to financial replay.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import uuid
from paper_dispatcher import PaperDispatcher,Ticket,QueueFull,DispatcherBlocked
from receipt_paper_ledger import encoded,_MetadataResult


def fingerprint(kind,source,raw):return hashlib.sha256(encoded([kind,source,raw]).encode()).hexdigest()

class OwnerLease:
    """OS releases this per-ledger lock even after forced process termination."""
    def __init__(self,path):
        self.file=open(str(path)+'.paper-dispatch.lock','a+b')
        try:
            if os.fstat(self.file.fileno()).st_size==0:self.file.write(b'0');self.file.flush()
            self.file.seek(0)
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BaseException:self.file.close();raise DispatcherBlocked('durable_ledger_owner_already_running')
    def close(self):self.file.close()


class Inbox:
    def __init__(self,path,binding,*,capacity,controller_slots,max_bytes,max_job_bytes,max_events=4096,max_archive_events=65536):
        if not 1<=max_events<=65536:raise ValueError('bounded_retention_required')
        self.lock=threading.RLock();self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(self.path,isolation_level=None,check_same_thread=False,timeout=1)
        self.capacity=capacity;self.controller_slots=controller_slots;self.max_bytes=max_bytes;self.max_job_bytes=max_job_bytes;self.max_events=max_events;self.archive=None
        try:
            self.db.execute('PRAGMA synchronous=FULL');self.db.execute('PRAGMA journal_mode=DELETE')
            size=self.db.execute('PRAGMA page_size').fetchone()[0];limit=64*1024*1024//size
            if self.db.execute('PRAGMA page_count').fetchone()[0]>limit:raise ValueError('inbox_file_exceeds_budget')
            self.db.execute('PRAGMA max_page_count='+str(limit))
            self.db.executescript('CREATE TABLE IF NOT EXISTS inbox_meta(id INTEGER PRIMARY KEY,value TEXT NOT NULL); CREATE TABLE IF NOT EXISTS inbox_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,event_id TEXT UNIQUE NOT NULL,kind TEXT NOT NULL,source TEXT NOT NULL,fingerprint TEXT NOT NULL,raw TEXT,state TEXT NOT NULL,result TEXT,error TEXT);')
            self.db.executescript('CREATE TABLE IF NOT EXISTS feed_streams(id TEXT PRIMARY KEY,archive_sha TEXT NOT NULL,position INTEGER NOT NULL,clock_ms INTEGER NOT NULL,connected INTEGER NOT NULL,epoch INTEGER NOT NULL); CREATE TABLE IF NOT EXISTS feed_books(stream_id TEXT NOT NULL,market_id TEXT NOT NULL,epoch INTEGER NOT NULL,book_ms INTEGER NOT NULL,value TEXT NOT NULL,PRIMARY KEY(stream_id,market_id));')
            schema=self.db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='inbox_events'").fetchone()[0]
            migrate='AUTOINCREMENT' not in schema.upper()
            if migrate:
                expected=['seq','event_id','kind','source','fingerprint','raw','state','result','error']
                if [r[1] for r in self.db.execute('PRAGMA table_info(inbox_events)')]!=expected:raise ValueError('unknown_inbox_schema')
                backup=sqlite3.connect(str(self.path)+'.pre-archive-v2.'+uuid.uuid4().hex+'.db')
                try:self.db.backup(backup)
                finally:backup.close()
            self.db.execute('BEGIN IMMEDIATE')
            if migrate:
                self.db.execute('CREATE TABLE inbox_events_v2(seq INTEGER PRIMARY KEY AUTOINCREMENT,event_id TEXT UNIQUE NOT NULL,kind TEXT NOT NULL,source TEXT NOT NULL,fingerprint TEXT NOT NULL,raw TEXT,state TEXT NOT NULL,result TEXT,error TEXT)')
                self.db.execute('INSERT INTO inbox_events_v2 SELECT * FROM inbox_events ORDER BY seq')
                self.db.execute('DROP TABLE inbox_events');self.db.execute('ALTER TABLE inbox_events_v2 RENAME TO inbox_events')
            row=self.db.execute('SELECT value FROM inbox_meta WHERE id=1').fetchone()
            if row:
                meta=json.loads(row[0])
                if meta['binding']!=binding:raise ValueError('inbox_ledger_binding_changed')
            else:
                meta=dict(binding=binding,namespace=uuid.uuid4().hex,version=1);self.db.execute('INSERT INTO inbox_meta VALUES(1,?)',(encoded(meta),))
            self.namespace=meta['namespace'];self.db.commit()
            from paper_inbox_archive import InboxArchive
            self.archive=InboxArchive(str(self.path)+'.archive.db',meta,max_records=max_archive_events)
            cold_max=self.archive.db.execute('SELECT COALESCE(MAX(seq),0) FROM archive_events').fetchone()[0]
            hot_sequence=self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='inbox_events'").fetchone()
            if cold_max>(hot_sequence[0] if hot_sequence else 0):raise ValueError('inbox_sequence_behind_archive')
            self.db.create_function('_paper_archive_ready',0,lambda:1)
            # Old binaries lack this connection-local function and cannot accept
            # new input after a schema upgrade while ignoring the cold archive.
            self.db.execute("CREATE TRIGGER IF NOT EXISTS inbox_archive_insert_guard BEFORE INSERT ON inbox_events BEGIN SELECT CASE WHEN _paper_archive_ready()!=1 THEN RAISE(ABORT,'archive_unavailable') END; END")
        except BaseException:
            self.db.rollback();self.db.close()
            if self.archive:self.archive.close()
            raise

    def _meta(self):return json.loads(self.db.execute('SELECT value FROM inbox_meta WHERE id=1').fetchone()[0])

    def lookup(self,event_id):
        with self.lock:
            meta=self._meta()
            if self.archive:
                # Fail closed even if the sought ID currently remains hot.
                archived=self.archive.lookup(event_id,meta)
            else:archived=None
            hot=self.db.execute('SELECT seq,event_id,kind,source,fingerprint,raw,state,result,error FROM inbox_events WHERE event_id=?',(event_id,)).fetchone()
            if hot and archived and (hot[:5]!=archived[:5] or hot[6]!='done' or hot[7]!=archived[7]):raise ValueError('hot_cold_identity_conflict')
            return hot or archived

    def archive_done(self,batch=128,*,phase=None):
        if type(batch) is not int or not 1<=batch<=512:raise ValueError('bounded_archive_batch_required')
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                meta=self._meta();rows=self.db.execute("SELECT seq,event_id,kind,source,fingerprint,raw,state,result,error FROM inbox_events WHERE state='done' ORDER BY seq LIMIT ?",(batch,)).fetchall()
                checkpoint=self.archive.copy(rows,meta,phase=phase)
                meta.update(checkpoint);meta['inbox_schema']=2
                self.db.execute('UPDATE inbox_meta SET value=? WHERE id=1',(encoded(meta),))
                if phase:phase('before_hot_delete')
                for row in rows:
                    deleted=self.db.execute("DELETE FROM inbox_events WHERE seq=? AND state='done'",(row[0],)).rowcount
                    if deleted!=1:raise ValueError('archive_hot_row_changed')
                if phase:phase('after_hot_delete')
                if phase:phase('before_hot_commit')
                self.db.commit()
            except BaseException:self.db.rollback();raise
            if phase:phase('after_hot_commit')
            sequence=self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='inbox_events'").fetchone()
            return dict(archived=len(rows),archive_count=checkpoint['archive_count'],hot_remaining=self.db.execute('SELECT COUNT(*) FROM inbox_events').fetchone()[0],sequence_high_water=sequence[0] if sequence else 0)

    def _advance(self,cursor,control=None):
        if cursor is None:return False
        sid,archive,pos,now=(cursor[k] for k in ('stream_id','archive_sha','position','received_ms'))
        if not isinstance(sid,str) or not 1<=len(sid)<=128 or not isinstance(archive,str) or len(archive)!=64 or any(c not in '0123456789abcdef' for c in archive) or type(pos) is not int or not 1<=pos<2**63 or type(now) is not int or not 0<=now<2**63:raise ValueError('valid_archive_cursor_required')
        old=self.db.execute('SELECT archive_sha,position,clock_ms,connected,epoch FROM feed_streams WHERE id=?',(sid,)).fetchone()
        if old:
            if archive!=old[0]:raise ValueError('feed_archive_changed')
            if pos<=old[1]:return False
            previous,clock,connected,epoch=old[1:]
        else:
            if self.db.execute('SELECT COUNT(*) FROM feed_streams').fetchone()[0]>=16:raise QueueFull('feed_stream_limit')
            previous,clock,connected,epoch=0,0,0,0
        if pos!=previous+1:raise ValueError('feed_gap_no_ack')
        if now<clock:raise ValueError('feed_clock_regressed')
        if control:
            kind=control['kind']
            if kind in ('connected','disconnected'):connected=int(kind=='connected');epoch+=1
            elif kind=='book':
                market=control['market_id'];book_ms=control['book_ms'];raw=encoded(control['snapshot']);size=len(raw.encode('utf8'))
                if not isinstance(market,str) or not 1<=len(market)<=128 or type(book_ms) is not int or not 0<=book_ms<=now:raise ValueError('valid_book_timestamp_required')
                used,count=self.db.execute('SELECT COALESCE(SUM(length(CAST(value AS BLOB))),0),COUNT(*) FROM feed_books WHERE NOT(stream_id=? AND market_id=?)',(sid,market)).fetchone()
                if size>self.max_job_bytes or used+size>8*1024*1024 or count>=1000:raise QueueFull('feed_book_cache_limit')
                self.db.execute('INSERT OR REPLACE INTO feed_books VALUES(?,?,?,?,?)',(sid,market,epoch,book_ms,raw))
            else:raise ValueError('unknown_feed_control')
        self.db.execute('INSERT OR REPLACE INTO feed_streams VALUES(?,?,?,?,?,?)',(sid,archive,pos,now,connected,epoch));return True

    def observe(self,cursor,control):
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:advanced=self._advance(cursor,control);self.db.commit();return advanced
            except BaseException:self.db.rollback();raise

    def feed_state(self,stream_id,market_id=None):
        with self.lock:
            stream=self.db.execute('SELECT archive_sha,position,clock_ms,connected,epoch FROM feed_streams WHERE id=?',(stream_id,)).fetchone()
            book=None if market_id is None else self.db.execute('SELECT epoch,book_ms,value FROM feed_books WHERE stream_id=? AND market_id=?',(stream_id,market_id)).fetchone()
            return stream,book

    def accept(self,event_id,kind,source,raw,*,cursor=None):
        if not isinstance(event_id,str) or not event_id or len(event_id)>128:raise ValueError('stable_event_id_required')
        fp=fingerprint(kind,source,raw);size=len(raw.encode('utf8'))
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                old=self.lookup(event_id)
                if old:
                    if old[4]!=fp:raise ValueError('event_id_payload_conflict')
                    self._advance(cursor)
                    self.db.commit();return old,False
                total=self.db.execute('SELECT COUNT(*) FROM inbox_events').fetchone()[0]
                count,financial,used=self.db.execute("SELECT COUNT(*),COALESCE(SUM(kind!='controller'),0),COALESCE(SUM(length(CAST(raw AS BLOB))),0) FROM inbox_events WHERE state!='done'").fetchone()
                if total>=self.max_events or count>=self.capacity or (kind!='controller' and financial>=self.capacity-self.controller_slots) or size>self.max_job_bytes or used+size>self.max_bytes:raise QueueFull('durable_input_not_accepted_retain_source')
                self.db.execute("INSERT INTO inbox_events(event_id,kind,source,fingerprint,raw,state) VALUES(?,?,?,?,?,'pending')",(event_id,kind,source,fp,raw))
                self._advance(cursor)
                row=self.lookup(event_id);self.db.commit();return row,True
            except BaseException:self.db.rollback();raise

    def unfinished(self):
        with self.lock:return self.db.execute("SELECT seq,event_id,kind,source,fingerprint,raw,state,result,error FROM inbox_events WHERE state!='done' ORDER BY seq").fetchall()

    def update(self,event_id,state,*,result=None,error=None):
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                self.db.execute('UPDATE inbox_events SET state=?,result=?,error=?,raw=CASE WHEN ?=\'done\' THEN NULL ELSE raw END WHERE event_id=?',(state,encoded(result) if state=='done' else None,error,state,event_id))
                self.db.commit()
            except BaseException:self.db.rollback();raise

    def close(self):
        with self.lock:
            self.db.close()
            if self.archive:self.archive.close()


class CommitBridge:
    """Observe original work results; inject marker only at the original commit."""
    def __init__(self,ledger):
        if getattr(ledger,'_durable_bridge',None) is not None:raise ValueError('ledger_already_has_durable_dispatcher')
        self.ledger=ledger;self.raw=ledger.db;self.transaction=ledger._transaction;self.frames=[]
        if self.raw.execute('PRAGMA synchronous').fetchone()[0]<2:raise ValueError('ledger_full_synchronous_required')
        self.raw.execute('CREATE TABLE IF NOT EXISTS paper_dispatch_results(job_id TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,result TEXT NOT NULL)')
        ledger.db=self;ledger._transaction=self._transaction;ledger._durable_bridge=self
    def __getattr__(self,name):return getattr(self.raw,name)
    def result(self,job_id,fp):
        row=self.raw.execute('SELECT fingerprint,result FROM paper_dispatch_results WHERE job_id=?',(job_id,)).fetchone()
        if row:
            if row[0]!=fp:raise ValueError('durable_marker_payload_conflict')
            return True,json.loads(row[1])
        return False,None
    def store(self,frame,result):
        raw=encoded(result)
        if len(raw.encode('utf8'))>256*1024:raise ValueError('durable_result_too_large')
        old=self.result(frame['job_id'],frame['fp'])
        if old[0]:
            if encoded(old[1])!=raw:raise ValueError('durable_result_changed')
        else:self.raw.execute('INSERT INTO paper_dispatch_results VALUES(?,?,?)',(frame['job_id'],frame['fp'],raw))
    def _transaction(self,work):
        frame=self.frames[-1] if self.frames else None
        if frame:frame['ready']=False
        def capture():
            result=work();value=result.value if isinstance(result,_MetadataResult) else result
            if frame and not (isinstance(value,dict) and value.get('state')=='_RECOVERY_CALCULATE'):
                frame['ready']=True;frame['result']=None if frame['kind']=='terminal' else value
            return result
        return self.transaction(capture)
    def commit(self):
        frame=self.frames[-1] if self.frames else None
        if frame and frame.get('ready'):self.store(frame,frame['result'])
        self.raw.commit()
    @contextmanager
    def job(self,job_id,fp,kind):
        frame=dict(job_id=job_id,fp=fp,kind=kind,ready=False);self.frames.append(frame)
        try:yield frame
        finally:self.frames.pop()
    def finish(self,frame,result):
        if self.result(frame['job_id'],frame['fp'])[0]:return
        # A WAIT returned outside a transaction has no command to double-issue.
        # Still persist its completion before delivering the success Future.
        self.raw.execute('BEGIN IMMEDIATE')
        try:self.store(frame,result);self.raw.commit()
        except BaseException:self.raw.rollback();raise
    def detach(self):
        self.ledger.db=self.raw;self.ledger._transaction=self.transaction;self.ledger._durable_bridge=None


class DurablePaperDispatcher(PaperDispatcher):
    def __init__(self,ledger,inbox_path,*,max_events=4096,max_archive_events=65536,**kwargs):
        super().__init__(ledger,**kwargs)
        dbpath=ledger.db.execute('PRAGMA database_list').fetchone()[2]
        if not dbpath:raise ValueError('persistent_ledger_required')
        if Path(inbox_path).resolve()==Path(dbpath).resolve():raise ValueError('inbox_requires_separate_database')
        binding=hashlib.sha256(encoded([str(Path(dbpath).resolve()).lower(),ledger.config]).encode()).hexdigest()
        self.lease=OwnerLease(dbpath)
        self._events={};self.bridge=None
        try:
            self.inbox=Inbox(inbox_path,binding,capacity=self.capacity,controller_slots=self.controller_slots,max_bytes=self.max_bytes,max_job_bytes=self.max_job_bytes,max_events=max_events,max_archive_events=max_archive_events)
            self.bridge=CommitBridge(ledger)
            rows=self.inbox.unfinished()
            if len(rows)>self.capacity or sum(len(r[5].encode('utf8')) for r in rows)>self.max_bytes:raise QueueFull('saved_inbox_exceeds_runtime_limits')
            for row in rows:self._load(row)
        except BaseException:
            if self.bridge:self.bridge.detach()
            if hasattr(self,'inbox'):self.inbox.close()
            self.lease.close();raise

    def _load(self,row):
        seq,event_id,kind,source,fp,raw,state,result,error=row
        t=super()._submit(kind,source,json.loads(raw));t.event_id=event_id;t.durable=True;t._job_id=self.inbox.namespace+':'+str(seq);t._fp=fp
        self._events[event_id]=t
        if state=='failed':
            q=self._streams['controller' if kind=='controller' else 'financial'][source];q.remove(t)
            if not q:del self._streams['controller' if kind=='controller' else 'financial'][source]
            t.state='failed';t.future.set_exception(DispatcherBlocked(error or 'saved_failed_job'))
            if self._failed is None:self._failed=t
        return t

    def accept(self,event_id,kind,source,payload,*,cursor=None):
        if kind not in ('receipt','terminal','controller'):raise ValueError('unknown_job_kind')
        if not isinstance(source,str) or not source or len(source)>128:raise ValueError('bounded_source_required')
        raw=encoded(payload)
        with self._lock:
            if self._closed:raise RuntimeError('dispatcher_closed')
            # Inbox done is committed just before the base dispatcher removes
            # its active ticket. A producer can enter in that narrow interval.
            # Reserve BOTH capacities before persisting a new envelope, so it
            # cannot be durably accepted yet fail in-memory admission as "full".
            if self.inbox.lookup(event_id) is None:
                size=len(raw.encode('utf8'));financial=sum(t.kind!='controller' for t in self._jobs.values())
                if len(self._jobs)>=self.capacity or (kind!='controller' and financial>=self.capacity-self.controller_slots) or size>self.max_job_bytes or self._bytes+size>self.max_bytes:
                    self.rejections+=1;raise QueueFull('durable_input_not_accepted_retain_source')
            row,created=self.inbox.accept(event_id,kind,source,raw,cursor=cursor)
            if row[6]=='done':
                t=Ticket(row[0],kind,source,raw);t.event_id=event_id;t.durable=True;t.state='completed';t.future.set_result(json.loads(row[7]));return t
            if event_id in self._events:return self._events[event_id]
            # A crash after inbox commit but before this in-memory enqueue is
            # recovered from unfinished() on restart. Submission has not yet
            # returned to the caller in that window.
            return self._load(row)

    def _submit(self,*args,**kwargs):raise ValueError('durable_submission_requires_event_id')
    def receipt(self,source,receipt,*,event_id,chain_id,canonical_block_hash,provenance):
        return self.accept(event_id,'receipt',source,dict(receipt=receipt,chain_id=chain_id,canonical_block_hash=canonical_block_hash,provenance=provenance))
    def terminal(self,source,intent_id,status,quantity_units,evidence,*,event_id):
        return self.accept(event_id,'terminal',source,dict(intent_id=intent_id,status=status,quantity_units=quantity_units,evidence=evidence))
    def controller(self,source,basket_id,quotes,*,event_id,**kwargs):
        if any(k in kwargs for k in ('before_recovery_apply','allow_new_command')):raise ValueError('dispatcher_owns_command_guards')
        return self.accept(event_id,'controller',source,dict(basket_id=basket_id,quotes=[dict(side=k[0],token=k[1],value=v) for k,v in quotes.items()],kwargs=kwargs))

    def _handle(self,ticket):
        found,value=self.bridge.result(ticket._job_id,ticket._fp)
        if found:return value
        with self.bridge.job(ticket._job_id,ticket._fp,ticket.kind):return super()._handle(ticket)
    def _success(self,ticket,result):
        self.bridge.finish(dict(job_id=ticket._job_id,fp=ticket._fp),result)
        self.inbox.update(ticket.event_id,'done',result=result);self._events.pop(ticket.event_id,None)
    def _failure(self,ticket,error):self.inbox.update(ticket.event_id,'failed',error=type(error).__name__+':'+str(error)[:512])
    def retry_failed(self):
        self._owner_only()
        with self._lock:
            if self._active or self._failed is None:raise DispatcherBlocked('no_idle_failed_job')
            old=self._failed;self.inbox.update(old.event_id,'pending');t=super().retry_failed()
            for field in ('event_id','durable','_job_id','_fp'):setattr(t,field,getattr(old,field))
            self._events[t.event_id]=t
            for other in self._jobs.values():
                if other.state=='failed':self._failed=other;break
            return t
    def restore(self,rows):raise ValueError('durable_inbox_restores_automatically')
    def archive_done(self,batch=128,*,phase=None):
        self._owner_only()
        with self._lock:
            if self._active:raise DispatcherBlocked('archive_only_between_jobs')
            self._active=True
            try:return self.inbox.archive_done(batch,phase=phase)
            finally:self._active=False
    def shutdown(self):
        self._owner_only()
        with self._lock:
            if self._active:raise DispatcherBlocked('dispatcher_active')
            self._closed=True;self.bridge.detach();self.inbox.close();self.lease.close()
    def close(self):
        super().close();self.shutdown()
