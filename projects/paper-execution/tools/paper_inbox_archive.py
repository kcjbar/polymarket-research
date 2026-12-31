"""Append-only cold dedupe records. Copy/FULL commit/verify precede hot delete.

Hot inbox stores the required chain checkpoint in its DELETE transaction. A cold
commit with an uncommitted hot delete leaves safe duplicate copies. No two-file
atomic commit or automatic tombstone expiry is assumed.
"""
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

class ArchiveError(RuntimeError):pass

_encoder=json.JSONEncoder(sort_keys=True,separators=(',',':'))
def encoded(value):return _encoder.encode(value)
def sha(value):return hashlib.sha256(value.encode()).hexdigest()
def chain(previous,row_sha):return sha('["'+previous+'","'+row_sha+'"]')
FIELDS='seq,event_id,kind,source,fingerprint,result'

class InboxArchive:
    def __init__(self,path,meta,*,max_records=65536):
        if type(max_records) is not int or not 1<=max_records<=1000000:raise ValueError('bounded_archive_required')
        self.path=Path(path);self.max_records=max_records;self.db=None
        required=bool(meta.get('archive_required'))
        if required and not self.path.is_file():raise ArchiveError('required_archive_missing')
        self.db=sqlite3.connect(self.path,isolation_level=None,timeout=1,check_same_thread=False)
        try:
            self.db.execute('PRAGMA synchronous=FULL');self.db.execute('PRAGMA journal_mode=DELETE')
            page=self.db.execute('PRAGMA page_size').fetchone()[0];limit=128*1024*1024//page
            if self.db.execute('PRAGMA page_count').fetchone()[0]>limit:raise ArchiveError('archive_file_budget')
            self.db.execute('PRAGMA max_page_count='+str(limit))
            self.db.executescript('CREATE TABLE IF NOT EXISTS archive_meta(id INTEGER PRIMARY KEY,value TEXT NOT NULL); CREATE TABLE IF NOT EXISTS archive_events(ordinal INTEGER PRIMARY KEY,seq INTEGER UNIQUE NOT NULL,event_id TEXT UNIQUE NOT NULL,kind TEXT NOT NULL,source TEXT NOT NULL,fingerprint TEXT NOT NULL,result TEXT NOT NULL,row_sha TEXT NOT NULL,chain_sha TEXT NOT NULL);')
            row=self.db.execute('SELECT value FROM archive_meta WHERE id=1').fetchone()
            if row:
                self.meta=json.loads(row[0])
                if any(self.meta[k]!=meta[k] for k in ('binding','namespace')):raise ArchiveError('archive_binding_changed')
                if meta.get('archive_required') and self.meta['uuid']!=meta.get('archive_uuid'):raise ArchiveError('archive_identity_changed')
            else:
                if required:raise ArchiveError('required_archive_metadata_missing')
                self.meta=dict(binding=meta['binding'],namespace=meta['namespace'],uuid=uuid.uuid4().hex)
                self.db.execute('BEGIN IMMEDIATE');self.db.execute('INSERT INTO archive_meta VALUES(1,?)',(encoded(self.meta),));self.db.commit()
            self.seed=sha(encoded([self.meta['binding'],self.meta['namespace'],'paper-cold-v1']))
            self.validate(meta)
        except BaseException:self.db.close();raise

    def validate(self,hot_meta):
        if not self.path.is_file():raise ArchiveError('required_archive_missing')
        previous=self.seed;count=0;checkpoint=None;required_count=hot_meta.get('archive_count',0)
        for row in self.db.execute('SELECT ordinal,'+FIELDS+',row_sha,chain_sha FROM archive_events ORDER BY ordinal'):
            ordinal,*values,row_sha,chain_sha=row
            count+=1
            if count>self.max_records:raise ArchiveError('archive_record_budget')
            if ordinal!=count or sha(encoded(values))!=row_sha or chain(previous,row_sha)!=chain_sha:raise ArchiveError('archive_chain_corrupt')
            previous=chain_sha
            if count==required_count:checkpoint=chain_sha
        if required_count>count or (required_count and checkpoint!=hot_meta.get('archive_tip')):raise ArchiveError('archive_checkpoint_missing_or_stale')
        return count,previous

    def lookup(self,event_id,hot_meta):
        if not self.path.is_file():raise ArchiveError('required_archive_missing')
        # Fixed required prefix is checked on startup and before every batch.
        # Also reject a stale/replaced file while this owner is running.
        needed=hot_meta.get('archive_count',0)
        if needed:
            checkpoint=self.db.execute('SELECT chain_sha FROM archive_events WHERE ordinal=?',(needed,)).fetchone()
            if not checkpoint or checkpoint[0]!=hot_meta.get('archive_tip'):raise ArchiveError('archive_checkpoint_missing_or_stale')
        row=self.db.execute('SELECT '+FIELDS+',row_sha FROM archive_events WHERE event_id=?',(event_id,)).fetchone()
        if row and sha(encoded(list(row[:6])))!=row[6]:raise ArchiveError('archive_record_corrupt')
        return None if not row else (row[0],row[1],row[2],row[3],row[4],None,'done',row[5],None)

    def copy(self,rows,hot_meta,phase=None):
        if phase:phase('before_copy')
        self.db.execute('BEGIN IMMEDIATE')
        try:
            # One FULL-chain scan AFTER durable copy is sufficient: no hot row
            # is deleted/acknowledged until that scan succeeds. An existing
            # corrupt prefix may acquire a tail, but remains rejected in full.
            # Startup still scans in full. Read append anchor under write lock;
            # never infer historical integrity from COUNT/tail/checkpoint alone.
            if not self.path.is_file():raise ArchiveError('required_archive_missing')
            last=self.db.execute('SELECT ordinal,chain_sha FROM archive_events ORDER BY ordinal DESC LIMIT 1').fetchone()
            count,previous=last if last else (0,self.seed)
            if count>self.max_records:raise ArchiveError('archive_record_budget')
            required=hot_meta.get('archive_count',0)
            if required:
                checkpoint=self.db.execute('SELECT chain_sha FROM archive_events WHERE ordinal=?',(required,)).fetchone()
                if not checkpoint or checkpoint[0]!=hot_meta.get('archive_tip'):raise ArchiveError('archive_checkpoint_missing_or_stale')
            for row in rows:
                # Hot layout: seq,event_id,kind,source,fingerprint,raw,state,result,error.
                if row[6]!='done' or row[5] is not None or row[7] is None:raise ArchiveError('only_completed_records_can_be_archived')
                values=[*row[:5],row[7]]
                existing=self.db.execute('SELECT '+FIELDS+' FROM archive_events WHERE event_id=? OR seq=?',(row[1],row[0])).fetchall()
                if existing:
                    if len(existing)!=1 or list(existing[0])!=values:raise ArchiveError('archive_duplicate_conflict')
                    continue
                if count>=self.max_records:raise ArchiveError('archive_record_budget')
                count+=1;row_hash=sha(encoded(values));previous=chain(previous,row_hash)
                self.db.execute('INSERT INTO archive_events VALUES(?,?,?,?,?,?,?,?,?)',(count,*values,row_hash,previous))
            if phase:phase('before_copy_commit')
            self.db.commit()
        except BaseException:self.db.rollback();raise
        if phase:phase('after_copy_commit')
        count,tip=self.validate(hot_meta)
        for row in rows:
            archived=self.lookup(row[1],hot_meta)
            if archived is None or archived[:5]!=tuple(row[:5]) or archived[7]!=row[7]:raise ArchiveError('archive_verify_failed')
        if phase:phase('after_copy_verify')
        return dict(archive_required=True,archive_count=count,archive_tip=tip,archive_uuid=self.meta['uuid'])

    def close(self):self.db.close()
