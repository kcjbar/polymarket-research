"""Durable diagnostic receipt ledger: exact posterior accounting, no broker or signer.

It cannot start a live/forward account. Synthetic receipts and foreign public
witnesses use distinct immutable modes; neither is evidence of our real fills.
"""
from copy import deepcopy
from collections import OrderedDict
import hashlib
import json
import re
import sqlite3
import sys
from fee_receipt_audit import ORDER_FILLED,unique_logs,words


def encoded(x):return json.dumps(x,sort_keys=True,separators=(',',':'))
def digest(x):return hashlib.sha256(encoded(x).encode()).hexdigest()
def uint(x):
    if type(x) is not int or x<0:raise ValueError('nonnegative_integer_units_required')
    return x
def hexvalue(x,size):
    if not isinstance(x,str) or not re.fullmatch('0x[0-9a-fA-F]{'+str(size*2)+'}',x):raise ValueError('invalid_hex_identity')
    return x.lower()
def topic_address(x):
    x=hexvalue(x,32)
    if x[2:26]!='0'*24:raise ValueError('invalid_address_topic')
    return '0x'+x[-40:]


class _ProjectedUpdate(str):
    """Private transaction result: the projection was already written atomically."""

class _MetadataResult:
    """Private result after proving no financial source changed in this work."""
    __slots__=('value',)
    def __init__(self,value):self.value=value


class ReceiptPaperLedger:
    MODES={'synthetic_paper_receipts':'synthetic','public_witness_validation':'public_witness'}
    ROW_CACHE_MAX_BYTES=32*1024*1024
    ROW_CACHE_MAX_ENTRIES=10000
    ACCOUNT_CACHE_MAX_RAW_BYTES=4*1024*1024
    INCREMENTAL_NEW_BUYS=True
    INCREMENTAL_TERMINALS=True
    CONTROLLER_METADATA_ELISION=True
    FINANCIAL_TABLES=('config','intents','receipts','issues','projection')
    def __init__(self,path,**configuration):
        self._row_cache=OrderedDict();self._row_cache_bytes=0
        self._row_cache_hits=0;self._row_cache_misses=0
        self._source_revision=0
        self.clear_account_cache()
        self.db=sqlite3.connect(path,isolation_level=None)
        try:self._initialize(**configuration);self._install_source_guard()
        except BaseException:self.db.close();raise

    def _initialize(self,*,mode=None,owner=None,chain_id=None,collateral=None,exchanges=None,initial_cash_units=None,initial_positions=None):
        self.db.executescript('''CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY,value TEXT);
          CREATE TABLE IF NOT EXISTS intents(id TEXT PRIMARY KEY,value TEXT);
          CREATE TABLE IF NOT EXISTS receipts(chain INTEGER,tx TEXT,block_hash TEXT,effect_hash TEXT,active INTEGER,value TEXT,PRIMARY KEY(chain,tx));
          CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY,kind TEXT,value TEXT);
          CREATE TABLE IF NOT EXISTS issues(id TEXT PRIMARY KEY,kind TEXT,value TEXT,resolved INTEGER DEFAULT 0);
          CREATE TABLE IF NOT EXISTS projection(id INTEGER PRIMARY KEY,value TEXT);
          CREATE INDEX IF NOT EXISTS intents_receipt_identity ON intents(
            json_extract(value,'$.exchange'),json_extract(value,'$.order_hash'));''')
        row=self.db.execute('SELECT value FROM config WHERE id=1').fetchone()
        if row:
            self.config=json.loads(row[0])
            if mode is not None and mode!=self.config['mode']:raise ValueError('journal_mode_changed')
            if owner is not None and hexvalue(owner,20)!=self.config['owner']:raise ValueError('journal_owner_changed')
            for key,value in [('chain_id',chain_id),('collateral',hexvalue(collateral,20) if collateral else None),('exchanges',sorted({hexvalue(x,20) for x in exchanges}) if exchanges else None),('initial_cash_units',initial_cash_units),('initial_positions',initial_positions)]:
                if value is not None and value!=self.config[key]:raise ValueError('journal_configuration_changed')
            return
        if mode not in self.MODES or owner is None or collateral is None or not exchanges or initial_cash_units is None:
            raise ValueError('explicit_diagnostic_configuration_required')
        if chain_id is None:chain_id=137
        if type(chain_id) is not int or chain_id<=0:raise ValueError('invalid_chain')
        positions={str(uint(int(t))):uint(q) for t,q in (initial_positions or {}).items()}
        self.config=dict(mode=mode,owner=hexvalue(owner,20),chain_id=chain_id,collateral=hexvalue(collateral,20),
                         exchanges=sorted({hexvalue(x,20) for x in exchanges}),initial_cash_units=uint(initial_cash_units),initial_positions=positions,
                         collateral_decimals=6,our_real_fills=False,forward_account=False)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self.db.execute('INSERT INTO config VALUES(1,?)',(encoded(self.config),));self._rebuild();self.db.commit()
        except BaseException:self.db.rollback();raise

    def close(self):self.clear_row_cache();self.clear_account_cache();self.db.close()
    def _intents(self,ids=None):
        if ids is None:return {i:json.loads(v) for i,v in self.db.execute('SELECT id,value FROM intents')}
        ids=list(dict.fromkeys(ids));result={}
        # Bound parameters, primary-key lookups, including on older SQLite builds
        # with a small variable limit. Empty scope must never mean the whole book.
        for offset in range(0,len(ids),500):
            part=ids[offset:offset+500]
            result.update((i,json.loads(v)) for i,v in self.db.execute(
                'SELECT id,value FROM intents WHERE id IN ('+','.join('?' for _ in part)+')',part))
        return result
    def _history(self,kind,value):self.db.execute('INSERT INTO history(kind,value) VALUES(?,?)',(kind,encoded(value)))
    def _issue(self,kind,value):
        key=digest([kind,value]);self.db.execute('INSERT OR IGNORE INTO issues VALUES(?,?,?,0)',(key,kind,encoded(value)))

    def _install_source_guard(self):
        # TEMP triggers are connection-local, including writes via other triggers
        # and already prepared/cached SQL. No persistent schema/data migration.
        self.db.create_function('_paper_source_changed',0,self._source_changed)
        for table in self.FINANCIAL_TABLES:
            for action in ('INSERT','UPDATE','DELETE'):
                self.db.execute(f'CREATE TEMP TRIGGER IF NOT EXISTS _paper_guard_{table}_{action} AFTER {action} ON main.{table} BEGIN SELECT _paper_source_changed(); END')
        self._source_guard_signature=self._guard_signature();self._guard_schema=self._schema_versions()

    def _guard_signature(self):
        return tuple(self.db.execute("SELECT name,tbl_name,sql FROM sqlite_temp_master WHERE type='trigger' AND name LIKE '_paper_guard_%' ORDER BY name"))

    def _source_changed(self):
        self._source_revision+=1;return 0

    def _schema_versions(self):
        return tuple(self.db.execute(f'PRAGMA {schema}.schema_version').fetchone()[0] for schema in ('main','temp'))

    def _controller_transaction(self,work):
        """Allow controller bookkeeping to commit without replaying source history.

        Only this private controller path opts in. Ordinary ledger transactions
        remain conservative. Revision snapshots are per transaction and monotonic,
        so rolled-back or savepoint writes can only cause extra replay, never hide
        a source change. DDL is forbidden inside controller work: it could remove
        a guard. History/recovery revisions are not filtered or suppressed.
        """
        if not self.CONTROLLER_METADATA_ELISION:return self._transaction(work)
        def guarded():
            schema=self._schema_versions();revision=self._source_revision;before=self.db.total_changes
            if schema!=self._guard_schema:
                if self._guard_signature()!=self._source_guard_signature:raise ValueError('controller_source_guard_changed')
                self._guard_schema=schema
            result=work()
            if self._schema_versions()!=schema:raise ValueError('controller_schema_mutation')
            if self._source_revision!=revision or self.db.total_changes==before:return result
            try:
                _,valid=self._projection_snapshot(verify=True)
                if not valid:return result
            except (ValueError,KeyError,TypeError,IndexError):return result
            return _MetadataResult(result)
        result=self._transaction(guarded)
        return result.value if isinstance(result,_MetadataResult) else result

    def _transaction(self,work):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            # Connection-local, monotonic SQLite count includes trigger writes.
            # Snapshot after acquiring the writer lock, never cache across calls:
            # another connection may already have committed a fresh projection.
            # Ordinary writes conservatively replay. Explicitly validated results
            # below may reuse or have already written the atomic projection.
            before=self.db.total_changes
            result=work()
            if self.db.total_changes!=before and not isinstance(result,(_ProjectedUpdate,_MetadataResult)):self._rebuild()
            self.db.commit()
            if isinstance(result,_MetadataResult):return result.value
            return str(result) if isinstance(result,_ProjectedUpdate) else result
        except BaseException:self.db.rollback();raise

    def _rows(self,receipt):
        events=[]
        for exchange in self.config['exchanges']:
            for log in unique_logs([receipt],exchange,self.config['chain_id']):
                if not log['topics'] or log['topics'][0].lower()!=ORDER_FILLED:continue
                if len(log['topics'])!=4:raise ValueError('invalid_order_topics')
                side,token,making,taking,fee,builder,metadata=words(log['data'],7)
                if side not in (0,1) or (side==1 and fee>taking):raise ValueError('invalid_order_cash_flow')
                index=int(log['logIndex'],16)
                if not 0<=index<2**63:raise ValueError('invalid_log_index')
                events.append(dict(chain=self.config['chain_id'],exchange=exchange,tx=hexvalue(log['transactionHash'],32),index=index,
                    order_hash=hexvalue(log['topics'][1],32),owner=topic_address(log['topics'][2]),side='BUY' if side==0 else 'SELL',
                    token=str(token),making=making,taking=taking,fee=fee,builder=f'0x{builder:064x}',metadata=f'0x{metadata:064x}'))
        return sorted(events,key=lambda x:(x['tx'],x['index']))

    def clear_row_cache(self):
        """Drop derived decoding only; no financial state is cached here."""
        self._row_cache.clear();self._row_cache_bytes=0
        self._row_cache_hits=0;self._row_cache_misses=0

    def row_cache_info(self):
        return dict(entries=len(self._row_cache),estimated_bytes=self._row_cache_bytes,
            max_bytes=self.ROW_CACHE_MAX_BYTES,max_entries=self.ROW_CACHE_MAX_ENTRIES,
            hits=self._row_cache_hits,misses=self._row_cache_misses)

    def _cached_rows(self,raw):
        # Exact stored receipt text + every decoder configuration input. Tx alone
        # is insufficient: replacement blocks, removals and different log effects
        # must not alias. Values in decoded rows are immutable strings/integers.
        scope=(self.config['chain_id'],tuple(self.config['exchanges']))
        key=(scope,raw);entry=self._row_cache.pop(key,None)
        if entry is not None:
            self._row_cache_hits+=1;self._row_cache[key]=entry
            return [dict(row) for row in entry[0]]
        self._row_cache_misses+=1;rows=self._rows(json.loads(raw))
        frozen=tuple(tuple(row.items()) for row in rows)
        size=sys.getsizeof(key)+sys.getsizeof(raw)+sys.getsizeof(scope)+sys.getsizeof(scope[1])+sys.getsizeof(frozen)
        size+=sum(sys.getsizeof(row)+sum(sys.getsizeof(pair)+sys.getsizeof(pair[0])+sys.getsizeof(pair[1]) for pair in row) for row in frozen)
        if size<=self.ROW_CACHE_MAX_BYTES and self.ROW_CACHE_MAX_ENTRIES>0:
            while self._row_cache and (len(self._row_cache)>=self.ROW_CACHE_MAX_ENTRIES or self._row_cache_bytes+size>self.ROW_CACHE_MAX_BYTES):
                _,discarded=self._row_cache.popitem(last=False);self._row_cache_bytes-=discarded[1]
            self._row_cache[key]=(frozen,size);self._row_cache_bytes+=size
        return rows

    def _rebuild(self,*,use_row_cache=True):
        intents=self._intents();by_order={(x['exchange'],x['order_hash']):i for i,x in intents.items()}
        totals={i:dict(quantity=0,gross=0,fee=0,events=0) for i in intents}
        cash=self.config['initial_cash_units'];positions=deepcopy(self.config['initial_positions']);identities=set();unknown=[]
        for chain,tx,value in self.db.execute('SELECT chain,tx,value FROM receipts WHERE active=1 ORDER BY chain,tx'):
            events=self._cached_rows(value) if use_row_cache else self._rows(json.loads(value))
            for event in events:
                key=(chain,tx,event['index'])
                if key in identities:continue
                identities.add(key);iid=by_order.get((event['exchange'],event['order_hash']))
                if iid is None:
                    if event['owner']==self.config['owner']:
                        unknown.append(event['order_hash']);self._issue('unmapped_own_order',dict(tx=tx,order=event['order_hash']))
                    continue
                intent=intents[iid]
                if event['owner']!=intent['owner'] or event['token']!=intent['token'] or event['side']!=intent['side'] or event['builder']!=intent['builder']:
                    unknown.append(event['order_hash']);self._issue('intent_identity_mismatch',dict(intent=iid,event=event));continue
                q=event['taking'] if intent['side']=='BUY' else event['making'];gross=event['making'] if intent['side']=='BUY' else event['taking']
                t=totals[iid];t['quantity']+=q;t['gross']+=gross;t['fee']+=event['fee'];t['events']+=1
                delta=-gross-event['fee'] if intent['side']=='BUY' else gross-event['fee'];cash+=delta
                positions[event['token']]=positions.get(event['token'],0)+(q if intent['side']=='BUY' else -q)
        reserve=0;reserved_positions={}
        for iid,intent in intents.items():
            t=totals[iid];terminal=intent.get('terminal');mismatch=terminal is not None and terminal['reported_quantity_units']!=t['quantity']
            if t['fee']>intent['forecast_fee_units']:self._issue('fee_above_forecast',dict(intent=iid,actual=t['fee'],forecast=intent['forecast_fee_units']))
            if t['quantity']>intent['quantity_units']:self._issue('quantity_above_intent',dict(intent=iid,actual=t['quantity']))
            if intent['side']=='BUY' and t['gross']>intent['gross_limit_units']:self._issue('gross_above_intent',dict(intent=iid,actual=t['gross']))
            if mismatch:self._issue('terminal_quantity_mismatch',dict(intent=iid,reported=terminal['reported_quantity_units'],actual=t['quantity']))
            if terminal and terminal['status']=='filled' and t['quantity']!=intent['quantity_units']:
                self._issue('incomplete_filled_terminal',dict(intent=iid,actual=t['quantity'],planned=intent['quantity_units']))
            if terminal is None or mismatch:
                if intent['side']=='BUY':reserve+=max(0,intent['gross_limit_units']+intent['forecast_fee_units']-t['gross']-t['fee'])
                else:reserved_positions[intent['token']]=reserved_positions.get(intent['token'],0)+max(0,intent['quantity_units']-t['quantity'])
        if cash<reserve or any(q<0 for q in positions.values()):self._issue('balance_deficit',dict(cash=cash,reserved=reserve,positions=positions))
        issues=[dict(id=i,kind=k,value=json.loads(v)) for i,k,v in self.db.execute('SELECT id,kind,value FROM issues WHERE resolved=0 ORDER BY id')]
        paused=bool(issues);projection=dict(mode=self.config['mode'],cash_units=cash,positions_units=positions,reserved_units=reserve,reserved_positions_units=reserved_positions,
            available_for_new_entries_units=0 if paused else max(0,cash-reserve),paused=paused,issues=issues,unmapped_or_mismatched_orders=sorted(set(unknown)),orders=totals,
            actual_our_fills=0,source_events=totals and sum(x['events'] for x in totals.values()) or 0,credited_payout_units=0)
        self._store_projection(projection)

    def _store_projection(self,projection):
        projection.pop('state_digest',None);projection['state_digest']=digest(projection)
        self.db.execute('INSERT OR REPLACE INTO projection VALUES(1,?)',(encoded(projection),))

    def _append_new_buy_receipt(self,chain,tx,events):
        """Append-only, clean-prefix BUY path; any ambiguity uses full replay.

        Called only inside the source observation's writer transaction, after
        proving (chain,tx) did not exist. Never subtract/reverse old observations.
        Projection comes from SQLite, not process memory, so restart/another writer
        sees the last atomic result. Complex changes retain the full replay.
        """
        try:
            state=self.account()
            if state['paused'] or state['issues'] or state['unmapped_or_mismatched_orders']:return False
            if state['state_digest']!=digest({k:v for k,v in state.items() if k!='state_digest'}):return False
        except (ValueError,KeyError,TypeError,IndexError):return False
        intents={};ordered={};resolved={};accepted=[];seen=set()
        for event in events:
            key=(chain,tx,event['index'])
            if key in seen:continue
            seen.add(key);identity=(event['exchange'],event['order_hash'])
            if identity not in resolved:
                rows=self.db.execute("SELECT rowid,id,value FROM intents WHERE json_extract(value,'$.exchange')=? AND json_extract(value,'$.order_hash')=?",identity).fetchall()
                if len(rows)>1:return False
                resolved[identity]=rows[0] if rows else None
            row=resolved[identity]
            if row is None:
                if event['owner']==self.config['owner']:return False
                continue
            rowid,iid,raw=row;intent=intents.setdefault(iid,json.loads(raw));ordered[iid]=rowid
            if intent['side']!='BUY' or event['owner']!=intent['owner'] or event['token']!=intent['token'] or event['side']!=intent['side'] or event['builder']!=intent['builder']:return False
            if iid not in state['orders']:return False
            accepted.append((iid,event))
        # No financial/issue writes until eligibility of the entire receipt is known.
        def reserve(intent,total):
            terminal=intent.get('terminal')
            if terminal is None or terminal['reported_quantity_units']!=total['quantity']:
                return max(0,intent['gross_limit_units']+intent['forecast_fee_units']-total['gross']-total['fee'])
            return 0
        old_reserve={iid:reserve(intent,state['orders'][iid]) for iid,intent in intents.items()}
        for iid,event in accepted:
            t=state['orders'][iid];q=event['taking'];gross=event['making']
            t['quantity']+=q;t['gross']+=gross;t['fee']+=event['fee'];t['events']+=1
            state['cash_units']-=gross+event['fee']
            state['positions_units'][event['token']]=state['positions_units'].get(event['token'],0)+q
        for iid in sorted(intents,key=ordered.get):
            intent=intents[iid];t=state['orders'][iid];terminal=intent.get('terminal')
            if t['fee']>intent['forecast_fee_units']:self._issue('fee_above_forecast',dict(intent=iid,actual=t['fee'],forecast=intent['forecast_fee_units']))
            if t['quantity']>intent['quantity_units']:self._issue('quantity_above_intent',dict(intent=iid,actual=t['quantity']))
            if t['gross']>intent['gross_limit_units']:self._issue('gross_above_intent',dict(intent=iid,actual=t['gross']))
            if terminal is not None and terminal['reported_quantity_units']!=t['quantity']:self._issue('terminal_quantity_mismatch',dict(intent=iid,reported=terminal['reported_quantity_units'],actual=t['quantity']))
            if terminal and terminal['status']=='filled' and t['quantity']!=intent['quantity_units']:self._issue('incomplete_filled_terminal',dict(intent=iid,actual=t['quantity'],planned=intent['quantity_units']))
            state['reserved_units']+=reserve(intent,t)-old_reserve[iid]
        if state['cash_units']<state['reserved_units'] or any(q<0 for q in state['positions_units'].values()):self._issue('balance_deficit',dict(cash=state['cash_units'],reserved=state['reserved_units'],positions=state['positions_units']))
        state['issues']=[dict(id=i,kind=k,value=json.loads(v)) for i,k,v in self.db.execute('SELECT id,kind,value FROM issues WHERE resolved=0 ORDER BY id')]
        state['paused']=bool(state['issues']);state['available_for_new_entries_units']=0 if state['paused'] else max(0,state['cash_units']-state['reserved_units'])
        state['source_events']+=len(accepted)
        self._store_projection(state);return True

    def clear_account_cache(self):
        self._account_cache=None;self._account_cache_hits=0
        self._account_cache_misses=0;self._account_verifications=0

    def account_cache_info(self):
        return dict(entries=int(self._account_cache is not None),hits=self._account_cache_hits,
            misses=self._account_cache_misses,verifications=self._account_verifications,
            max_raw_bytes=self.ACCOUNT_CACHE_MAX_RAW_BYTES,
            raw_bytes=0 if self._account_cache is None else self._account_cache[3])

    def _projection_snapshot(self,*,verify=False):
        """Private decoded snapshot keyed by the EXACT row read on every call.

        No revision/data_version shortcut: peer commits, rollback and same-digest
        corruption still select the current SQLite row. The internal object never
        leaves this module; public views copy their returned mutable data. At most
        one bounded raw projection is retained, checksum validation is lazy per row.
        """
        raw=self.db.execute('SELECT value FROM projection WHERE id=1').fetchone()[0]
        cached=self._account_cache
        if cached is not None and raw==cached[0]:
            self._account_cache_hits+=1;state,valid=cached[1],cached[2]
        else:
            self._account_cache_misses+=1;state=json.loads(raw);valid=None
            size=len(raw.encode('utf8'))
            cached=[raw,state,valid,size] if size<=self.ACCOUNT_CACHE_MAX_RAW_BYTES else None
            self._account_cache=cached
        if verify and valid is None:
            valid=state['state_digest']==digest({k:v for k,v in state.items() if k!='state_digest'})
            self._account_verifications+=1
            if cached is not None:cached[2]=valid
        return state,valid

    def account_for(self,order_ids,tokens):
        """Detached short read with GLOBAL totals/digest and only selected maps.

        The digest identifies the original full account, not this smaller view.
        Recovery snapshots continue to use the unchanged full account() API.
        """
        state,_=self._projection_snapshot();ids=set(order_ids);tokens=set(tokens)
        result={k:deepcopy(v) for k,v in state.items() if k not in ('orders','positions_units','reserved_positions_units')}
        result['orders']={i:deepcopy(state['orders'][i]) for i in ids if i in state['orders']}
        for field in ('positions_units','reserved_positions_units'):
            result[field]={t:state[field][t] for t in tokens if t in state[field]}
        return result

    def account(self):return json.loads(self.db.execute('SELECT value FROM projection WHERE id=1').fetchone()[0])

    def register_intent(self,iid,*,exchange,order_hash,token,side,quantity_units,gross_limit_units,forecast_fee_units,builder='0x'+'00'*32,link_existing=False):
        definition=dict(exchange=hexvalue(exchange,20),order_hash=hexvalue(order_hash,32),owner=self.config['owner'],token=str(uint(int(token))),side=side,
            quantity_units=uint(quantity_units),gross_limit_units=uint(gross_limit_units),forecast_fee_units=uint(forecast_fee_units),builder=hexvalue(builder,32))
        if not iid or side not in ('BUY','SELL') or quantity_units==0 or definition['exchange'] not in self.config['exchanges']:raise ValueError('invalid_intent')
        def work():
            existing=self._intents()
            if iid in existing:
                old={k:v for k,v in existing[iid].items() if k not in ('cancel_requested','terminal')}
                if old!=definition:raise ValueError('conflicting_intent')
                return 'duplicate'
            if any((x['exchange'],x['order_hash'])==(definition['exchange'],definition['order_hash']) for x in existing.values()):raise ValueError('order_hash_already_bound')
            account=self.account()
            if link_existing:
                if definition['order_hash'] not in account['unmapped_or_mismatched_orders']:raise ValueError('no_existing_receipt_to_link')
            else:
                if account['paused']:raise ValueError('reconciliation_pending')
                if side=='BUY' and gross_limit_units+forecast_fee_units>account['available_for_new_entries_units']:raise ValueError('insufficient_available_cash')
                if side=='SELL' and quantity_units>account['positions_units'].get(definition['token'],0)-account['reserved_positions_units'].get(definition['token'],0):raise ValueError('insufficient_available_position')
            self.db.execute('INSERT INTO intents VALUES(?,?)',(iid,encoded(definition)));self._history('register_intent',dict(id=iid,value=definition,link_existing=link_existing));return 'registered'
        return self._transaction(work)

    def ingest(self,receipt,*,chain_id,canonical_block_hash,provenance):
        receipt=deepcopy(receipt)
        if chain_id!=self.config['chain_id'] or provenance!=self.MODES[self.config['mode']]:raise ValueError('wrong_chain_or_evidence_mode')
        tx=hexvalue(receipt['transactionHash'],32);block=hexvalue(receipt['blockHash'],32);canonical=hexvalue(canonical_block_hash,32)
        if receipt.get('status') not in ('0x0','0x1'):raise ValueError('unknown_receipt_status')
        removed=any(x.get('removed') for x in receipt['logs'] if x['address'].lower() in self.config['exchanges'])
        active=receipt.get('status')=='0x1' and block==canonical and not removed
        events=self._rows(receipt) if active else []
        effect=digest(dict(block=block,status=receipt.get('status'),events=events))
        def work():
            old=self.db.execute('SELECT block_hash,effect_hash,active FROM receipts WHERE chain=? AND tx=?',(chain_id,tx)).fetchone()
            if old and old[0]==block and old[1]==effect and old[2]==int(active):return 'duplicate'
            self._history('receipt_observation',dict(chain=chain_id,tx=tx,block=block,canonical=canonical,active=active,receipt=receipt,provenance=provenance))
            if old and old[0]==block and old[1]!=effect and old[2] and active:
                self._issue('conflicting_receipt',dict(tx=tx,block=block,new_effect=effect));return 'quarantined_conflict'
            if old and old[2] and (old[0]!=block or not active):self._issue('reorg_requires_reconciliation',dict(tx=tx,old_block=old[0],new_block=block,canonical=canonical))
            elif removed or block!=canonical:self._issue('noncanonical_receipt',dict(tx=tx,block=block,canonical=canonical))
            self.db.execute('INSERT OR REPLACE INTO receipts VALUES(?,?,?,?,?,?)',(chain_id,tx,block,effect,int(active),encoded(receipt)))
            if old is None and active and self.INCREMENTAL_NEW_BUYS and self._append_new_buy_receipt(chain_id,tx,events):return _ProjectedUpdate('applied')
            return 'applied' if active else 'inactive_receipt'
        return self._transaction(work)

    def request_cancel(self,iid,evidence):
        if not evidence:raise ValueError('evidence_required')
        def work():
            value=self._intents()[iid];value['cancel_requested']=True
            self.db.execute('UPDATE intents SET value=? WHERE id=?',(encoded(value),iid));self._history('cancel_request',dict(intent=iid,evidence=evidence))
        return self._transaction(work)

    def confirm_terminal(self,iid,status,reported_quantity_units,evidence):
        if status not in ('filled','cancelled') or not evidence:raise ValueError('invalid_terminal_evidence')
        uint(reported_quantity_units);evidence=deepcopy(evidence)
        def work():
            old=self._intents([iid])[iid];value=dict(old)
            value['terminal']=dict(status=status,reported_quantity_units=reported_quantity_units,evidence=evidence)
            self.db.execute('UPDATE intents SET value=? WHERE id=?',(encoded(value),iid));self._history('terminal',dict(intent=iid,value=value['terminal']))
            if self.INCREMENTAL_TERMINALS and self._update_buy_terminal(iid,old,value):return _ProjectedUpdate('terminal_projected')
        # Public terminal confirmation has always returned None, including when
        # a reference transaction wrapper chooses to replay again for validation.
        self._transaction(work)

    def _update_buy_terminal(self,iid,old,new):
        """Update only a BUY reservation/status on a clean committed projection.

        Actual filled quantities/cash/positions remain receipt-derived. Uncertain
        prefix, SELL, missing totals or bad digest use the unchanged full replay.
        Every acknowledgement still records history, even when financially equal:
        its revision invalidates concurrent recovery calculations, including ABA.
        """
        if old['side']!='BUY':return False
        try:
            state=self.account()
            if state['paused'] or state['issues'] or state['unmapped_or_mismatched_orders']:return False
            if state['state_digest']!=digest({k:v for k,v in state.items() if k!='state_digest'}):return False
            total=state['orders'][iid]
        except (ValueError,KeyError,TypeError,IndexError):return False
        def reserve(intent):
            terminal=intent.get('terminal')
            if terminal is None or terminal['reported_quantity_units']!=total['quantity']:
                return max(0,intent['gross_limit_units']+intent['forecast_fee_units']-total['gross']-total['fee'])
            return 0
        state['reserved_units']+=reserve(new)-reserve(old)
        terminal=new['terminal']
        if terminal['reported_quantity_units']!=total['quantity']:
            self._issue('terminal_quantity_mismatch',dict(intent=iid,reported=terminal['reported_quantity_units'],actual=total['quantity']))
        if terminal['status']=='filled' and total['quantity']!=new['quantity_units']:
            self._issue('incomplete_filled_terminal',dict(intent=iid,actual=total['quantity'],planned=new['quantity_units']))
        if state['cash_units']<state['reserved_units'] or any(q<0 for q in state['positions_units'].values()):
            self._issue('balance_deficit',dict(cash=state['cash_units'],reserved=state['reserved_units'],positions=state['positions_units']))
        state['issues']=[dict(id=i,kind=k,value=json.loads(v)) for i,k,v in self.db.execute('SELECT id,kind,value FROM issues WHERE resolved=0 ORDER BY id')]
        state['paused']=bool(state['issues']);state['available_for_new_entries_units']=0 if state['paused'] else max(0,state['cash_units']-state['reserved_units'])
        self._store_projection(state);return True

    def reconcile(self,*,expected_state_digest,cash_units,positions_units,evidence):
        if not evidence:raise ValueError('evidence_required')
        def work():
            state=self.account()
            if expected_state_digest!=state['state_digest']:raise ValueError('stale_reconciliation')
            if uint(cash_units)!=state['cash_units'] or positions_units!=state['positions_units']:raise ValueError('balance_snapshot_mismatch')
            if state['unmapped_or_mismatched_orders'] or state['cash_units']<state['reserved_units'] or any(x<0 for x in state['positions_units'].values()):raise ValueError('unresolved_account_state')
            if any(x['kind']=='conflicting_receipt' for x in state['issues']):raise ValueError('authoritative_order_or_receipt_resolution_required')
            intents=self._intents()
            if any(x.get('terminal') and x['terminal']['reported_quantity_units']!=state['orders'][iid]['quantity'] for iid,x in intents.items()):raise ValueError('terminal_snapshot_mismatch')
            if any(x.get('terminal',{}).get('status')=='filled' and x['quantity_units']!=state['orders'][iid]['quantity'] for iid,x in intents.items()):raise ValueError('authoritative_order_or_receipt_resolution_required')
            self._history('reconcile',dict(state_digest=expected_state_digest,evidence=evidence,reviewed_issues=state['issues']))
            self.db.execute('UPDATE issues SET resolved=1 WHERE resolved=0');return 'reconciled'
        return self._transaction(work)
