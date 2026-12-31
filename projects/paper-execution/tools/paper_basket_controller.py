"""Durable command planner for synthetic paper only. It never submits an order.

A recorded command is outstanding until its bound order has an explicit matching
terminal proof. Restart does not resend it. All quantities/money are integer units.
"""
import json
from copy import deepcopy
from decimal import Decimal
from partial_pair_recovery import compare
from receipt_paper_ledger import encoded,digest,uint
from paper_admission_evidence import assess,check_unsigned

class _PendingInputs(Exception):
    """Abort the whole command transaction, including a new recovery intent."""

class PaperBasketController:
    def __init__(self,ledger,basket_id,*,buy_ids=None,payout_vectors=None,initial_unsent_evidence=None):
        if ledger.config['mode']!='synthetic_paper_receipts':raise ValueError('synthetic_paper_only')
        self.ledger=ledger;self.id=basket_id
        ledger.db.executescript('''CREATE TABLE IF NOT EXISTS paper_cycles(id TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE IF NOT EXISTS paper_commands(id TEXT PRIMARY KEY,cycle TEXT,value TEXT);
            CREATE TABLE IF NOT EXISTS paper_admission_inputs(digest TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS paper_commands_cycle ON paper_commands(cycle);''')
        row=ledger.db.execute('SELECT value FROM paper_cycles WHERE id=?',(basket_id,)).fetchone()
        if row:
            self.config=json.loads(row[0])
            if buy_ids is not None and buy_ids!=self.config['buy_ids']:raise ValueError('cycle_binding_changed')
            if payout_vectors is not None and payout_vectors!=self.config['payout_vectors']:raise ValueError('cycle_payout_changed')
            return
        if not basket_id or not buy_ids or len(buy_ids)!=2 or len(set(buy_ids))!=2:raise ValueError('two_unique_buy_ids_required')
        intents=ledger._intents(buy_ids)
        orders=[intents[x] for x in buy_ids];tokens=[x['token'] for x in orders]
        if not initial_unsent_evidence or any(ledger.account()['orders'][x]['events'] or intents[x].get('terminal') for x in buy_ids):raise ValueError('explicit_clean_unsent_initial_state_required')
        if len(set(tokens))!=2 or len({x['quantity_units'] for x in orders})!=1 or any(x['side']!='BUY' for x in orders):raise ValueError('equal_quantity_distinct_buy_assets_required')
        if not payout_vectors or any(set(v)!=set(tokens) or any(type(q) is not int or q not in (0,1) for q in v.values()) for v in payout_vectors):raise ValueError('explicit_binary_payout_vectors_required')
        self.config=dict(buy_ids=buy_ids,payout_vectors=payout_vectors,abort=False,initial_unsent_evidence=initial_unsent_evidence)
        def work():
            for _,raw in ledger.db.execute('SELECT id,value FROM paper_cycles'):
                if set(json.loads(raw)['buy_ids'])&set(buy_ids):raise ValueError('intent_already_in_cycle')
            ledger.db.execute('INSERT INTO paper_cycles VALUES(?,?)',(basket_id,encoded(self.config)))
            ledger._history('paper_cycle_bound',dict(cycle=basket_id,config=self.config))
        self._transaction(work)

    def _transaction(self,work):
        # Frozen earlier ledgers can still replay the same controller scenarios.
        return getattr(self.ledger,'_controller_transaction',self.ledger._transaction)(work)

    def commands(self):return [json.loads(v) for v, in self.ledger.db.execute('SELECT value FROM paper_commands WHERE cycle=? ORDER BY rowid',(self.id,))]

    def request_abort(self,evidence):
        if not evidence:raise ValueError('abort_reason_required')
        def work():
            self.config=json.loads(self.ledger.db.execute('SELECT value FROM paper_cycles WHERE id=?',(self.id,)).fetchone()[0])
            self.config['abort']=True
            self.ledger.db.execute('UPDATE paper_cycles SET value=? WHERE id=?',(encoded(self.config),self.id));self.ledger._history('paper_abort_requested',dict(cycle=self.id,evidence=evidence))
        self._transaction(work)

    def step(self,quotes,*,snapshot_id,other_cost_units=None,failure_allowance_units=None,
             recovery_view=None,per_order_extra_units=None,admission_evidence=None,
             before_recovery_apply=None,allow_new_command=None):
        """Injected diagnostic snapshot only. Unknown costs/risk never imply zero.

        quotes[(side,token)] = {quantity_units,gross_units,fee_units}; absent quote
        means unavailable depth. Abort exits may be partial. Costs refer to total
        cycle extras and an explicit scenario loss allowance, not observed estimates.
        recovery_view enables partial recovery with {state_digest,legs,books}.
        Its books must already exclude consumed depth for exactly that ledger state.
        per_order_extra_units applies to new recovery commands; original ancillary
        expenses belong in other_cost_units. Previously issued repair extras persist.
        """
        if not snapshot_id:raise ValueError('snapshot_reference_required')
        for x in (other_cost_units,failure_allowance_units,per_order_extra_units):
            if x is not None:uint(x)
        quotes=deepcopy(quotes);recovery_view=deepcopy(recovery_view);admission_evidence=deepcopy(admission_evidence)
        if admission_evidence is not None and not isinstance(admission_evidence,dict):raise ValueError('admission_object_required')
        assessment=assess(admission_evidence)
        if admission_evidence is not None:
            other_cost_units=assessment['other_cost_units'];per_order_extra_units=assessment['per_order_extra_units'];failure_allowance_units=assessment['failure_allowance_units']
        policy=dict(snapshot_id=snapshot_id,view_digest=digest(recovery_view),
            quotes_digest=digest(sorted((str(k),v) for k,v in quotes.items())),
            other_cost_units=other_cost_units,per_order_extra_units=per_order_extra_units,failure_allowance_units=failure_allowance_units,
            admission_digest=digest(admission_evidence))
        prepared=None
        def context(state,intents,commands):
            revision=self.ledger.db.execute('SELECT COALESCE(MAX(id),0) FROM history').fetchone()[0]
            # Full cross-account validation remains on both recovery phases. The
            # ordinary tick uses scoped intents; no weaker recovery fingerprint.
            return digest(dict(state=state,intents=self.ledger._intents(),commands=commands,config=self.config,history_revision=revision,policy=policy))
        def work():
            self.config=json.loads(self.ledger.db.execute('SELECT value FROM paper_cycles WHERE id=?',(self.id,)).fetchone()[0])
            if admission_evidence is not None:
                key=digest(admission_evidence);value=encoded(admission_evidence)
                existing=self.ledger.db.execute('SELECT value FROM paper_admission_inputs WHERE digest=?',(key,)).fetchone()
                if existing and existing[0]!=value:raise ValueError('admission_record_corrupted')
                if existing is None:
                    self.ledger.db.execute('INSERT INTO paper_admission_inputs VALUES(?,?)',(key,value))
                    self.ledger._history('paper_admission_evidence_seen',dict(cycle=self.id,digest=key,context_id=admission_evidence.get('context_id')))
            if admission_evidence is not None and not self.config.get('admission_required'):
                self.config['admission_required']=True
                self.ledger.db.execute('UPDATE paper_cycles SET value=? WHERE id=?',(encoded(self.config),self.id))
            if prepared is None and (recovery_view is not None or self.config.get('recovery') or self.config.get('admission_required')):
                if self.config.get('decision_inputs')!=policy:
                    self.config['decision_inputs']=policy
                    self.config['decision_revision']=self.config.get('decision_revision',0)+1
                    self.ledger.db.execute('UPDATE paper_cycles SET value=? WHERE id=?',(encoded(self.config),self.id))
            commands=self.commands()
            bound_ids=list(dict.fromkeys(self.config['buy_ids']+[c['order_id'] for c in commands]))
            intents=self.ledger._intents(bound_ids)
            # The full original snapshot/fingerprint remains on every recovery
            # path, including both validation phases. Ordinary ticks need only
            # their own orders/token maps plus the unchanged global cash/digest.
            if prepared is not None or recovery_view is not None or self.config.get('recovery') or not hasattr(self.ledger,'account_for'):
                state=self.ledger.account()
            else:
                state=self.ledger.account_for(bound_ids,{v['token'] for v in intents.values()})
            def terminal(iid):
                if iid not in intents:return False
                t=intents[iid].get('terminal');actual=state['orders'][iid]['quantity']
                return bool(t and t['reported_quantity_units']==actual and (t['status']!='filled' or actual==intents[iid]['quantity_units']))
            outstanding=[]
            for command in commands:
                if command['status']=='pending' and terminal(command['order_id']):
                    command['status']='resolved';self.ledger.db.execute('UPDATE paper_commands SET value=? WHERE id=?',(encoded(command),command['id']))
                if command['status']=='pending':outstanding.append(command)
            def wait(state_name,**details):return dict(state=state_name,command=None,live_admission=False,**({'admission':assessment} if self.config.get('admission_required') else {}),**details)
            def emit(kind,iid,**details):
                if kind in ('BUY','SELL') and allow_new_command is not None and not allow_new_command():
                    raise _PendingInputs()
                if kind=='BUY' and self.config.get('admission_required'):
                    if assessment['issues']:return wait('WAIT_ADMISSION_EVIDENCE')
                    check=check_unsigned(admission_evidence,self.ledger._intents([iid])[iid])
                    if not check['ok']:return wait(check['state'])
                    details.update(admission_digest=digest(admission_evidence),unsigned_template_digest=check['template_digest'],order_type=check['order_type'])
                cmd=dict(id=digest([self.id,len(commands),kind,iid]),cycle=self.id,kind=kind,order_id=iid,status='pending',
                    state_digest=state['state_digest'],snapshot_id=snapshot_id,**details)
                self.ledger.db.execute('INSERT INTO paper_commands VALUES(?,?,?)',(cmd['id'],self.id,encoded(cmd)))
                self.ledger._history('paper_command_recorded',cmd)
                return dict(state='PAPER_COMMAND',command=cmd,live_admission=False)
            if prepared is not None and context(state,intents,commands)!=prepared['context']:
                self.ledger._history('paper_recovery_plan_discarded',dict(cycle=self.id,expected=prepared['context'],reason='decision_context_changed'))
                return wait('WAIT_RECOVERY_REPLAN',reconciliation_pending=state['paused'])
            if state['paused']:return wait('WAIT_RECONCILE')
            buy_ids=list(dict.fromkeys(self.config['buy_ids']+[c['order_id'] for c in commands if c['kind']=='BUY']))
            for iid in buy_ids:
                if state['orders'][iid]['quantity']>intents[iid]['quantity_units']:return wait('WAIT_RECONCILE')
            partial=any(terminal(i) and state['orders'][i]['quantity']!=intents[i]['quantity_units'] for i in self.config['buy_ids'])
            if self.config.get('recovery') or (partial and recovery_view is not None):
                self.config['recovery']=True
                self.ledger.db.execute('UPDATE paper_cycles SET value=? WHERE id=?',(encoded(self.config),self.id))
                return self._recovery_step(state,intents,commands,outstanding,terminal,emit,wait,
                    recovery_view,other_cost_units if admission_evidence is not None or not self.config.get('admission_required') else None,
                    per_order_extra_units if admission_evidence is not None or not self.config.get('admission_required') else None,
                    failure_allowance_units if admission_evidence is not None or not self.config.get('admission_required') else None,prepared,context,admission_evidence)
            if self.config['abort']:
                # Cancellation is allowed for an unknown BUY; never resend that BUY.
                for iid in buy_ids:
                    if terminal(iid):continue
                    if any(c['kind']=='CANCEL' and c['order_id']==iid for c in outstanding):return wait('WAIT_CANCEL_STATUS')
                    return emit('CANCEL',iid,local_unsent=not any(c['kind']=='BUY' and c['order_id']==iid for c in commands))
                if outstanding:return wait('WAIT_EXIT_RECEIPT')
                residual={intents[i]['token']:state['orders'][i]['quantity'] for i in buy_ids}
                for c in commands:
                    if c['kind']=='SELL' and c['order_id'] in state['orders']:residual[c['token']]-=state['orders'][c['order_id']]['quantity']
                if any(q<0 for q in residual.values()):return wait('WAIT_RECONCILE')
                for token,quantity in residual.items():
                    if quantity==0:continue
                    q=quotes.get(('SELL',token))
                    if not q or not 0<q['quantity_units']<=quantity:return wait('WAIT_EXIT_DEPTH',residual_units=residual)
                    for key in ('quantity_units','gross_units','fee_units'):uint(q[key])
                    if q['fee_units']>q['gross_units']:raise ValueError('sell_fee_exceeds_proceeds')
                    iid='paper-exit-'+digest([self.id,len(commands),token])[:20]
                    return emit('SELL',iid,token=token,**q)
                return wait('CLOSED',residual_units=residual)
            if outstanding:return wait('WAIT_RECEIPT_OR_STATUS')
            # Externally observed activity without this controller's command is not permission to retry.
            for iid in buy_ids:
                t=state['orders'][iid]
                if t['quantity'] and not terminal(iid):return wait('WAIT_RECEIPT_OR_STATUS')
                if terminal(iid) and t['quantity']!=intents[iid]['quantity_units']:return wait('NEEDS_ABORT',reason='partial_or_cancelled_buy')
            remaining=[i for i in buy_ids if not terminal(i)]
            if not remaining:return wait('HOLD_TO_SETTLEMENT',credited_payout_units=0)
            costs=[]
            if self.config.get('admission_required'):
                if admission_evidence is None:return wait('WAIT_ADMISSION_EVIDENCE')
                for iid in remaining:
                    check=check_unsigned(admission_evidence,intents[iid])
                    if not check['ok']:return wait(check['state'],blocked_order_id=iid)
            for iid in remaining:
                intent=intents[iid];q=quotes.get(('BUY',intent['token']))
                if not q:return wait('WAIT_ENTRY_DEPTH')
                for key in ('quantity_units','gross_units','fee_units'):uint(q[key])
                if q['quantity_units']!=intent['quantity_units']:return wait('WAIT_ENTRY_DEPTH')
                if q['gross_units']>intent['gross_limit_units']:return wait('WAIT_INTENT_LIMIT')
                costs.append((q['gross_units']+q['fee_units'],iid,q))
            if self.config.get('admission_required') and admission_evidence is None:return wait('WAIT_ADMISSION_EVIDENCE')
            if other_cost_units is None:return wait('WAIT_OTHER_COSTS')
            if failure_allowance_units is None:return wait('WAIT_EXECUTION_RISK')
            spent=sum(state['orders'][i]['gross']+state['orders'][i]['fee'] for i in buy_ids)
            future=sum(x[0] for x in costs);payout=min(sum(intents[i]['quantity_units']*v[intents[i]['token']] for i in buy_ids) for v in self.config['payout_vectors'])
            net=payout-spent-future-other_cost_units-failure_allowance_units
            if net<=0:return wait('NONPOSITIVE_CONDITIONAL_NET',conditional_net_units=net)
            # Reuse this cycle's own reservation, while preserving other consumers' reserves.
            own_reserve=sum(max(0,intents[i]['gross_limit_units']+intents[i]['forecast_fee_units']-state['orders'][i]['gross']-state['orders'][i]['fee']) for i in remaining)
            if future+other_cost_units>state['cash_units']-state['reserved_units']+own_reserve:return wait('WAIT_AVAILABLE_CASH')
            _,iid,q=min(costs,key=lambda x:(x[0],x[1]))
            return emit('BUY',iid,token=intents[iid]['token'],conditional_net_units=net,other_cost_units=other_cost_units,
                failure_allowance_units=failure_allowance_units,**q)
        def commit_work():
            try:return self._transaction(work)
            except _PendingInputs:return dict(state='WAIT_PENDING_RECEIPTS',command=None,live_admission=False)
        first=commit_work()
        if first['state']!='_RECOVERY_CALCULATE':return first
        # The snapshot transaction is committed before the expensive search.
        # No read or write lock remains while receipts arrive on other connections.
        result=compare(**first['_request'])
        # A single-writer dispatcher may have received observations during pure
        # compute. Apply a bounded portion outside SQL, then retain the original
        # full context check below. Defer if its input backlog is not yet clear.
        if before_recovery_apply is not None and not before_recovery_apply():
            return dict(state='WAIT_PENDING_RECEIPTS',command=None,live_admission=False)
        prepared=dict(context=first['_context'],result=result)
        return commit_work()

    def _recovery_step(self,state,intents,commands,outstanding,terminal,emit,wait,view,other_cost,per_order_cost,risk,prepared,context,admission_evidence):
        """Short validation/commit phases only; volume search runs between them."""
        original=self.config['buy_ids']
        bound=list(dict.fromkeys(original+[c['order_id'] for c in commands if c['kind'] in ('BUY','SELL')]))
        # Freeze every original residual before replacing quantities. New unknown
        # recovery orders are not retried; explicit abort can request their cancel.
        for iid in bound:
            if iid not in intents:
                return wait('WAIT_RECOVERY_STATUS')
            if terminal(iid):continue
            if iid not in original and not self.config['abort']:return wait('WAIT_RECOVERY_STATUS')
            if any(c['kind']=='CANCEL' and c['order_id']==iid for c in outstanding):return wait('WAIT_CANCEL_STATUS')
            return emit('CANCEL',iid,local_unsent=not any(c['kind'] in ('BUY','SELL') and c['order_id']==iid for c in commands),recovery=True)
        if outstanding:return wait('WAIT_RECOVERY_STATUS')
        if not view or view.get('state_digest')!=state['state_digest']:return wait('WAIT_RECOVERY_BOOKS')
        legs=view['legs'];books=view['books'];tokens=[intents[i]['token'] for i in original]
        if len(legs)!=2 or set(l['token'] for l in legs)!=set(tokens):raise ValueError('recovery_asset_binding_mismatch')
        vectors={tuple(v[t] for t in tokens) for v in self.config['payout_vectors']}
        if vectors!={(0,1),(1,0),(1,1)}:raise ValueError('recovery_requires_verified_nested_vectors')
        if any(intents[i]['builder']!='0x'+'00'*32 for i in original):return wait('WAIT_RECOVERY_TEMPLATE')
        for leg in legs:
            rate=Decimal(str(leg['rate']))
            if not rate.is_finite() or not 0<=rate<=1:raise ValueError('invalid_recovery_rate')
        positions={t:0 for t in tokens};cash=0
        for iid in bound:
            intent=intents[iid];total=state['orders'][iid];sign=1 if intent['side']=='BUY' else -1
            positions[intent['token']]+=sign*total['quantity'];cash-=sign*total['gross']+total['fee']
        if any(q<0 for q in positions.values()):return wait('WAIT_RECONCILE')
        prior_costs=[c['assumed_order_extra_units'] for c in commands if c.get('recovery') and c['kind'] in ('BUY','SELL')]
        historic_extra=None if any(x is None for x in prior_costs) else sum(prior_costs)
        effective_other=None if other_cost is None or historic_extra is None else other_cost+historic_extra
        known=all(x is not None for x in (effective_other,per_order_cost,risk))
        # Once an already obtained basket has positive ordinary net, stop adding
        # exposure. Dust remains visible; no settlement is posted.
        current_net=None if not known else cash+min(positions.values())-effective_other-risk
        if not self.config['abort'] and current_net is not None and current_net>0:
            return wait('HOLD_RECOVERED',conditional_net_units=current_net,positions_units=positions,credited_payout_units=0)
        if not any(positions.values()):return wait('CLOSED',credited_payout_units=0)
        if not self.config['abort'] and not known:return wait('WAIT_RECOVERY_COSTS')
        # All own intents are terminal. Preserve every other ledger reservation.
        available=state['cash_units']-state['reserved_units']
        if available<0:return wait('WAIT_AVAILABLE_CASH')
        if prepared is None:
            return wait('_RECOVERY_CALCULATE',_context=context(state,intents,commands),
                _request=dict(legs=legs,books=books,positions=positions,cash_change_units=cash,available_cash_units=available,
                    statuses_confirmed=True,other_cost_units=effective_other,per_order_extra_units=per_order_cost,failure_allowance_units=risk))
        result=prepared['result']
        candidate=result['selected'] if not self.config['abort'] else None
        if candidate is None:
            if not self.config['abort']:
                self.config['abort']=True
                self.ledger.db.execute('UPDATE paper_cycles SET value=? WHERE id=?',(encoded(self.config),self.id))
                self.ledger._history('paper_recovery_no_positive_exit',dict(cycle=self.id,state_digest=state['state_digest'],best_net=result['best_conditional']['conditional_net_units']))
            candidate=result['exit']
            if candidate is None:return wait('WAIT_EXIT_DEPTH',positions_units=positions)
        if not candidate['actions']:return wait('HOLD_RECOVERED',conditional_net_units=candidate['conditional_net_units'],credited_payout_units=0)
        if self.config.get('admission_required'):
            missing=[]
            for planned in candidate['actions']:
                if planned['side']!='BUY':continue
                definition=dict(token=planned['token'],side='BUY',quantity_units=planned['quantity_units'],gross_limit_units=planned['limit_notional_units'],builder='0x'+'00'*32)
                checked=check_unsigned(admission_evidence,definition)
                if not checked['ok']:missing.append(dict(state=checked['state'],**definition))
            if missing:return wait(missing[0]['state'],unsigned_required=missing)
        # Execute only one action. The remaining candidate is evidence, never a
        # queued second order. The next command requires a new state-bound view.
        action=min(candidate['actions'],key=lambda a:(a['side']=='BUY',a['limit_notional_units']+a['fee_units'],a['token']))
        iid='paper-repair-'+digest([self.id,len(commands),action['side'],action['token']])[:20]
        parent=next(intents[i] for i in original if intents[i]['token']==action['token'])
        definition=dict(exchange=parent['exchange'],order_hash='0x'+digest([self.id,iid]),owner=self.ledger.config['owner'],token=action['token'],side=action['side'],
            quantity_units=action['quantity_units'],gross_limit_units=action['limit_notional_units'] if action['side']=='BUY' else 0,
            forecast_fee_units=action['fee_units'],builder='0x'+'00'*32)
        if action['side']=='BUY' and self.config.get('admission_required'):
            check=check_unsigned(admission_evidence,definition)
            if not check['ok']:return wait(check['state'],unsigned_required=dict(token=definition['token'],side='BUY',quantity_units=definition['quantity_units'],maker_units=definition['gross_limit_units']))
        if action['side']=='BUY' and definition['gross_limit_units']+definition['forecast_fee_units']>state['available_for_new_entries_units']:return wait('WAIT_AVAILABLE_CASH')
        if action['side']=='SELL' and action['quantity_units']>state['positions_units'].get(action['token'],0)-state['reserved_positions_units'].get(action['token'],0):return wait('WAIT_AVAILABLE_POSITION')
        self.ledger.db.execute('INSERT INTO intents VALUES(?,?)',(iid,encoded(definition)))
        self.ledger._history('paper_recovery_intent_bound',dict(cycle=self.id,id=iid,parent_ids=bound,value=definition))
        return emit(action['side'],iid,recovery=True,parent_ids=bound,assumed_order_extra_units=per_order_cost,
            conditional_net_units=candidate['conditional_net_units'],other_cost_units=other_cost,failure_allowance_units=risk,
            calculation_context=prepared['context'],remaining_plan_is_not_queued=True,**action_without_side(action))


def action_without_side(action):return {k:v for k,v in action.items() if k!='side'}
