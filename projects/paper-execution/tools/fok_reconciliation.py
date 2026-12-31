"""Durable reconciliation of normalized SYNTHETIC BUY/FOK observations.

Not a wire API adapter or a sender. Does not open the existing paper account.
Only CONFIRMED trades affect the projection; discrepancy records survive restart.
"""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3


def number(value):
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise ValueError('invalid_number')
    return result


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


class FokReconciliation:
    def __init__(self, path, *, capital=None, require_budget=False):
        path = Path(path)
        # Missing state is not permission to invent a replacement balance.
        if not path.exists() and capital is None:
            raise ValueError('state_missing_no_reset')
        if capital is not None and number(capital) <= 0:
            raise ValueError('invalid_capital')
        existed = path.exists()
        self.db = sqlite3.connect(path, isolation_level=None)
        if existed and not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fok_state'").fetchone():
            self.db.close()
            raise ValueError('foreign_database_no_changes')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS fok_state(id INTEGER PRIMARY KEY CHECK(id=1), value TEXT);
          CREATE TABLE IF NOT EXISTS fok_events(id TEXT PRIMARY KEY, command TEXT NOT NULL, result TEXT NOT NULL);''')
        row = self.db.execute('SELECT value FROM fok_state WHERE id=1').fetchone()
        if row is None:
            if capital is None or existed:
                self.db.close()
                raise ValueError('state_missing_no_reset')
            initial = dict(mode='synthetic_reconciliation_only', initial=str(number(capital)),
                orders={}, baskets=[], faults=[], revision=0, checked_revision=0)
            if require_budget:initial['require_basket_policy']=True
            self.db.execute('INSERT INTO fok_state VALUES(1,?)', (encode(initial),))
        elif capital is not None:
            self.db.close()
            raise ValueError('existing_state_no_reinitialization')
        elif json.loads(row[0]).get('mode') != 'synthetic_reconciliation_only':
            self.db.close()
            raise ValueError('unsupported_account_mode')
        elif require_budget and not json.loads(row[0]).get('require_basket_policy'):
            self.db.close()
            raise ValueError('existing_legacy_account_requires_explicit_adoption')

    def close(self):
        self.db.close()

    def state(self):
        return json.loads(self.db.execute('SELECT value FROM fok_state WHERE id=1').fetchone()[0])

    @staticmethod
    def totals(state, order):
        confirmed = [t for t in order['trades'].values() if t['status'] == 'CONFIRMED']
        qty = sum((number(t['quantity']) for t in confirmed), Decimal(0))
        debit = sum((number(t['gross'])+number(t['fee']) for t in confirmed), Decimal(0))
        fees = sum((number(t['fee']) for t in confirmed), Decimal(0))
        reserve = (max(Decimal(0), number(order['quantity'])-qty)*number(order['limit'])
                   + max(Decimal(0), number(order['fee_cap'])-fees))
        if order['closed']:
            reserve = Decimal(0)
        return qty, debit, reserve

    @classmethod
    def policy_cost(cls, state, policy):
        if policy['additional_costs'] is None:
            return None
        cost=number(policy['additional_costs'])
        for leg in policy['legs']:
            order=state['orders'].get(leg['id'])
            q=paid=fees=Decimal(0)
            if order:
                q,paid,_=cls.totals(state,order)
                fees=sum((number(t['fee']) for t in order['trades'].values() if t['status']=='CONFIRMED'),Decimal(0))
            cost+=paid+max(Decimal(0),number(leg['quantity'])-q)*number(leg['limit'])+max(Decimal(0),number(leg['fee_cap'])-fees)
        return cost

    @classmethod
    def policy_funding(cls,state):
        needed=Decimal(0)
        for policy in state.get('basket_policies',{}).values():
            cost=cls.policy_cost(state,policy)
            if cost is None:return None
            paid=sum((cls.totals(state,state['orders'][l['id']])[1] for l in policy['legs'] if l['id'] in state['orders']),Decimal(0))
            needed+=max(Decimal(0),cost-paid)
        return needed

    @classmethod
    def projection(cls, state):
        cash, reserve, positions = number(state['initial']), Decimal(0), {}
        for order in state['orders'].values():
            qty, debit, locked = cls.totals(state, order)
            cash -= debit
            reserve += locked
            token = order['token']
            positions[token] = str(number(positions.get(token, '0'))+qty)
        budgets={key:dict(max_cost=None if cls.policy_cost(state,p) is None else str(cls.policy_cost(state,p)),
            payout=p['payout'],blocked=cls.policy_cost(state,p) is None or cls.policy_cost(state,p)>=number(p['payout']))
            for key,p in state.get('basket_policies',{}).items()}
        result=dict(cash=str(cash), reserved=str(reserve), available=str(cash-reserve), positions=positions,
            blocked=bool(state['faults']) or state['checked_revision'] != state['revision'] or bool(state.get('entry_hold'))
                or any(p['blocked'] for p in budgets.values()) or bool(budgets) and cls.policy_funding(state) is not None and cls.policy_funding(state)>cash,
            faults=state['faults'], mode=state['mode'])
        if budgets:
            result['budgets']=budgets
            result['budget_funding_required']=None if cls.policy_funding(state) is None else str(cls.policy_funding(state))
        if state.get('entry_hold'):result['entry_hold']=state['entry_hold']
        return result

    def account(self):
        return self.projection(self.state())

    def validation_fault(self,command,error):
        """Subclasses may distinguish a safe admission denial from an accounting fault."""
        return True

    def _apply(self, event, command, change):
        if not isinstance(event, str) or not event:
            raise ValueError('event_id_required')
        payload = encode(command)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            state = self.state()
            old = self.db.execute('SELECT command,result FROM fok_events WHERE id=?',(event,)).fetchone()
            if old and old[0] == payload:
                self.db.commit()
                return json.loads(old[1])
            if old:
                state['faults'].append('conflicting_event:'+event)
                state.setdefault('conflicts',[]).append(dict(event=event,command=command))
                result = dict(ok=False, error='conflicting_event')
            else:
                candidate = deepcopy(state)
                try:
                    change(candidate)
                    state = candidate
                    result = dict(ok=True)
                except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    # Never erase conflicting observations or silently resume after restart.
                    if self.validation_fault(command,exc):state['faults'].append(event+':'+str(exc))
                    result = dict(ok=False, error=str(exc))
                self.db.execute('INSERT INTO fok_events VALUES(?,?,?)',(event,payload,encode(result)))
            self.db.execute('UPDATE fok_state SET value=? WHERE id=1',(encode(state),))
            self.db.commit()
            return result
        except BaseException:
            self.db.rollback()
            raise

    def prepare(self, event, basket, legs):
        def change(s):
            policy=s.get('basket_policies',{}).get(basket)
            if (s.get('require_basket_policy') or s.get('basket_policies')) and policy is None:
                raise ValueError('basket_policy_required_no_bypass')
            if policy:
                expected={l['id']:l for l in policy['legs']}
                if any(l['id'] not in expected or l!=expected[l['id']] for l in legs):
                    raise ValueError('immutable_plan_terms_mismatch')
                cost=self.policy_cost(s,policy)
                if cost is None:raise ValueError('unknown_additional_costs')
                if cost>=number(policy['payout']):raise ValueError('basket_budget_not_strictly_positive')
                if self.policy_funding(s)>Decimal(self.projection(s)['cash']):raise ValueError('complete_plan_not_funded')
            if self.projection(s)['blocked']:
                raise ValueError('reconciliation_pending')
            if not basket or basket in s['baskets'] and policy is None:
                raise ValueError('duplicate_basket')
            if not legs or len({l['id'] for l in legs}) != len(legs) or len({l['token'] for l in legs}) != len(legs):
                raise ValueError('leg_identity')
            for prior in s['baskets']:
                if policy and prior==basket:continue
                if {l['token'] for l in legs} == {o['token'] for o in s['orders'].values() if o['basket']==prior}:
                    raise ValueError('duplicate_token_basket')
            if len({number(l['quantity']) for l in legs}) != 1:
                raise ValueError('unequal_quantity')
            for leg in legs:
                if leg['id'] in s['orders'] or not leg['token'] or number(leg['quantity']) <= 0 or not 0 < number(leg['limit']) < 1:
                    raise ValueError('invalid_intent')
                number(leg['fee_cap'])
                s['orders'][leg['id']] = dict(**leg,basket=basket,side='BUY',order_type='FOK',
                    exchange_id=None,response='intent',trades={},closed=False)
            if number(self.projection(s)['cash']) < number(self.projection(s)['reserved']):
                raise ValueError('insufficient_available_cash')
            if basket not in s['baskets']:s['baskets'].append(basket)
            s['revision'] += 1
        return self._apply(event,['prepare',basket,legs],change)

    def configure_basket(self,event,basket,legs,*,payout,additional_costs,cost_reference,adopt_existing=False):
        """Persist a complete immutable plan. Unknown costs block every entry.

        Adopting already settled synthetic facts is explicit, never a new first fill.
        """
        def change(s):
            if self.projection(s)['blocked']:raise ValueError('reconciliation_pending')
            policies=s.setdefault('basket_policies',{})
            if not basket or basket in policies or not isinstance(cost_reference,str) or not cost_reference:
                raise ValueError('policy_identity_or_cost_reference')
            if len(legs)<2 or len({l['id'] for l in legs})!=len(legs) or len({l['token'] for l in legs})!=len(legs):
                raise ValueError('complete_plan_required')
            if any(set(l)!={'id','token','quantity','limit','fee_cap'} for l in legs):raise ValueError('plan_fields')
            quantity=number(legs[0]['quantity'])
            if quantity<=0 or number(payout)!=quantity or any(number(l['quantity'])!=quantity
                or not l['id'] or not l['token'] or not 0<number(l['limit'])<1 for l in legs):
                raise ValueError('plan_quantity_or_payout')
            for leg in legs:number(leg['fee_cap'])
            if additional_costs is not None:number(additional_costs)
            tokens={l['token'] for l in legs}
            if any(tokens=={l['token'] for l in p['legs']} for p in policies.values()):raise ValueError('duplicate_policy_tokens')
            expected={l['id']:l for l in legs}
            for oid,o in s['orders'].items():
                if o['basket'] in policies:continue
                if not adopt_existing or o['basket']!=basket or oid not in expected or not o['closed'] or any(o[k]!=v for k,v in expected[oid].items()):
                    raise ValueError('uncovered_or_unreconciled_prior_intent')
            policies[basket]=dict(legs=deepcopy(legs),payout=str(payout),additional_costs=additional_costs,
                cost_reference=cost_reference,adopted_existing=adopt_existing)
            s['require_basket_policy']=True
        return self._apply(event,['configure_basket',basket,legs,dict(payout=payout,additional_costs=additional_costs,
            cost_reference=cost_reference,adopt_existing=adopt_existing)],change)

    def quarantine(self, event, reason, evidence):
        def change(s):
            s['faults'].append('wire_quarantine:'+reason)
        return self._apply(event,['wire_quarantine',reason,evidence],change)

    def response(self, event, order_id, status, exchange_id=None, *, evidence=None):
        def change(s):
            if status not in {'submitted','timeout','live','matched','delayed','unmatched','rejected','cancel_requested','cancelled'}:
                raise ValueError('unsupported_response')
            o = s['orders'][order_id]
            if exchange_id is not None:
                if not isinstance(exchange_id,str) or not exchange_id:
                    raise ValueError('invalid_exchange_id')
                if o['exchange_id'] not in (None,exchange_id) or any(
                    x['exchange_id'] == exchange_id and k != order_id for k,x in s['orders'].items()):
                    raise ValueError('exchange_identity_conflict')
                o['exchange_id'] = exchange_id
            o['response'] = status
            if evidence is not None:
                o.setdefault('wire_responses',[]).append(evidence)
            # Rejection/cancel acknowledgement is not a complete trade/balance reconciliation.
            o['closed'] = False
            s['revision'] += 1
        command=['response',order_id,status,exchange_id]
        if evidence is not None: command.append(evidence)
        return self._apply(event,command,change)

    def trade(self, event, order_id, trade_id, status, *, token, exchange_id, quantity, gross, fee, side='BUY', evidence=None):
        data = dict(token=token,exchange_id=exchange_id,quantity=str(quantity),gross=str(gross),fee=str(fee),side=side)
        def change(s):
            o = s['orders'][order_id]
            if not trade_id or status not in {'MATCHED','MINED','RETRYING','CONFIRMED','FAILED'}:
                raise ValueError('invalid_trade_status_or_id')
            if token != o['token'] or side != 'BUY' or not exchange_id or exchange_id != o['exchange_id']:
                raise ValueError('trade_identity_mismatch')
            if number(quantity) <= 0 or number(gross) <= 0:
                raise ValueError('invalid_trade_amount')
            number(fee)
            old = o['trades'].get(trade_id)
            if evidence is not None:
                o.setdefault('wire_trades',{}).setdefault(trade_id,[]).append(evidence)
            if old:
                if any(old[k] != v for k,v in data.items()):
                    raise ValueError('conflicting_trade_amounts')
                if old['status'] == status or old['status'] == 'CONFIRMED' and status in {'MATCHED','MINED','RETRYING'}:
                    return  # duplicate or stale nonterminal notification, no double debit
                if old['status'] in {'CONFIRMED','FAILED'}:
                    s['faults'].append('terminal_trade_conflict:'+order_id+':'+trade_id)
                    if old['status'] == 'CONFIRMED':
                        return  # keep last confirmed projection; manual reconciliation required
            o['trades'][trade_id] = dict(**data,status=status)
            o['closed'] = False
            s['revision'] += 1
            q,debit,_ = self.totals(s,o)
            confirmed = [t for t in o['trades'].values() if t['status']=='CONFIRMED']
            # Actual observations stay booked even if they breach a former risk limit.
            if (q > number(o['quantity']) or any(number(t['gross']) > number(t['quantity'])*number(o['limit']) for t in confirmed)
                or sum((number(t['fee']) for t in confirmed),Decimal(0)) > number(o['fee_cap'])
                or Decimal(self.projection(s)['available']) < 0):
                s['faults'].append('execution_budget_breach:'+order_id)
            for basket,policy in s.get('basket_policies',{}).items():
                cost=self.policy_cost(s,policy)
                if cost is not None and cost>=number(policy['payout']):
                    s['faults'].append('basket_budget_breach:'+basket)
        command=['trade',order_id,trade_id,status,data]
        if evidence is not None: command.append(evidence)
        return self._apply(event,command,change)

    def _validate_snapshot(self,s,snapshot,*,allow_faults=False,allow_anomalies=False):
        if snapshot.get('source') != 'synthetic' or snapshot.get('complete') is not True or snapshot.get('revision') != s['revision']:
            raise ValueError('incomplete_or_stale_snapshot')
        if set(snapshot['orders']) != set(s['orders']):
            raise ValueError('missing_orders')
        for oid,o in s['orders'].items():
            proof = snapshot['orders'][oid]
            if any(t['status'] not in {'CONFIRMED','FAILED'} for t in o['trades'].values()):
                raise ValueError('pending_settlement')
            if len(proof['trade_ids']) != len(set(proof['trade_ids'])) or set(proof['trade_ids']) != set(o['trades']):
                raise ValueError('trade_set_mismatch')
            q,debit,_ = self.totals(s,o)
            anomalous=q not in (Decimal(0),number(o['quantity']))
            if anomalous and not allow_anomalies:
                raise ValueError('partial_fok_quarantine')
            statuses={'cancelled_with_fill','filled_with_anomaly'} if anomalous else ({'filled'} if q else {'cancelled','rejected'})
            if proof['status'] not in statuses:
                raise ValueError('terminal_state_mismatch')
            if number(proof['quantity']) != q or number(proof['debit']) != debit or proof['exchange_id'] != o['exchange_id']:
                raise ValueError('order_totals_mismatch')
        account = self.projection(s)
        if number(snapshot['cash']) != number(account['cash']) or set(snapshot['positions']) != set(account['positions']) or any(
            number(snapshot['positions'][t]) != number(q) for t,q in account['positions'].items()):
            raise ValueError('account_mismatch')
        if s['faults'] and not allow_faults:
            raise ValueError('manual_reconciliation_required')

    def reconcile(self, event, snapshot):
        """Synthetic complete order/trade/balance proof; never treat this as API authentication."""
        def change(s):
            self._validate_snapshot(s,snapshot)
            for o in s['orders'].values():
                o['closed'] = True
            s['checked_revision'] = s['revision']
        return self._apply(event,['reconcile',snapshot],change)

    def audit_digest(self):
        events=self.db.execute('SELECT id,command,result FROM fok_events ORDER BY id').fetchall()
        return hashlib.sha256(encode(dict(state=self.state(),events=events)).encode()).hexdigest()

    def manual_review(self,event,decision):
        """Explicit synthetic review, never a cash reset or trade-history rewrite."""
        def change(s):
            if decision.get('source')!='synthetic' or decision.get('expected_digest')!=self.audit_digest():
                raise ValueError('review_source_or_stale_digest')
            if not s['faults']:raise ValueError('no_faults_to_review')
            if not all(isinstance(decision.get(k),str) and decision[k].strip() for k in ('reviewer','reason')):
                raise ValueError('review_identity_and_reason_required')
            refs=decision.get('evidence_refs')
            if not isinstance(refs,list) or not refs or any(not isinstance(x,str) or not x.startswith('SYNTHETIC:') for x in refs):
                raise ValueError('synthetic_evidence_references_required')
            freeze=decision.get('resolution')=='hold_confirmed_positions_no_new_entries'
            if not freeze and decision.get('resolution')!='confirm_current_projection':raise ValueError('unsupported_review_resolution')
            if not freeze and any('budget_breach' in fault for fault in s['faults']):
                raise ValueError('budget_breach_requires_entry_hold')
            self._validate_snapshot(s,decision['snapshot'],allow_faults=True,allow_anomalies=freeze)
            archived=deepcopy(s['faults'])
            s.setdefault('manual_reviews',[]).append(dict(event=event,decision=deepcopy(decision),resolved_faults=archived))
            s['faults']=[]
            for o in s['orders'].values():o['closed']=True
            s['checked_revision']=s['revision']
            if freeze:s['entry_hold']='manual_review:'+event
        return self._apply(event,['manual_review',decision],change)
