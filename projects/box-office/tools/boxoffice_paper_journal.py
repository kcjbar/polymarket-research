"""I024 synthetic money journal. No signer, network or live admission.

Reuses durable normalized trade reconciliation, not the live service or wallet.
Only explicitly denominated collateral fees are supported; other units quarantine.
"""
from copy import deepcopy
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3
from fok_reconciliation import FokReconciliation,number
from boxoffice_entry_quote import quote
from boxoffice_resolution import resolve_yes

PURPOSE='I024_synthetic_money_journal'


class BoxOfficePaperJournal(FokReconciliation):
    PURPOSE=PURPOSE
    INIT_EVENT='I024-journal-created'
    def __init__(self,path,*,capital=None):
        path=Path(path);exists=path.exists()
        if exists:
            c=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
            try:
                try:row=c.execute('SELECT value FROM fok_state WHERE id=1').fetchone()
                except sqlite3.DatabaseError:raise ValueError('foreign_journal_no_changes')
                if row is None or json.loads(row[0]).get('purpose')!=self.PURPOSE:raise ValueError('foreign_journal_no_changes')
            finally:c.close()
        super().__init__(path,capital=capital)
        if not exists:
            def initialize(s):s.update(purpose=self.PURPOSE,entry_records={},paper_redemptions={},paper_receipts={})
            self._apply(self.INIT_EVENT,[self.INIT_EVENT],initialize)

    @classmethod
    def projection(cls,state):
        a=super().projection(state);cash=D(a['cash']);positions={t:D(q) for t,q in a['positions'].items()}
        ops=state.get('paper_redemptions',{})
        for op in ops.values():
            if op['state']=='confirmed':
                cash+=number(op['received'])-number(op['actual_cost'])
                positions[op['token']]=positions.get(op['token'],D(0))-number(op['quantity'])
        extra=D(0)
        for oid,entry in state.get('entry_records',{}).items():
            o=state['orders'][oid];held=positions.get(o['token'],D(0))>0 or not o['closed']
            pending=[op for op in ops.values() if op['order_id']==oid and op['state']=='pending']
            cap=number(entry['additional_cost_cap']) if held else D(0)
            extra+=max([cap]+[number(op['requested_cost']) for op in pending])
        reserved=D(a['reserved'])+extra
        a.update(cash=str(cash),positions={t:str(q) for t,q in positions.items()},reserved=str(reserved),
            available=str(cash-reserved),additional_cost_reserve=str(extra),purpose=cls.PURPOSE,
            blocked=a['blocked'] or bool(state.get('entry_pause')) or any(op['state']=='pending' for op in ops.values()),
            live_admitted=False,actual_orders=0,actual_redemptions=0)
        if state.get('entry_pause'):a['entry_pause']=state['entry_pause']
        return a

    def prepare(self,*args,**kwargs):raise ValueError('use_I024_prepare_entry')
    def trade(self,*args,**kwargs):raise ValueError('use_I024_observe_fill_with_fee_units')

    def validation_fault(self,command,error):
        # A denied NEW intent changes no money and must not disable verified old exits.
        # The denial is still durably recorded in fok_events with ok=false.
        return command[0]!='I024_prepare'

    def prepare_entry(self,event,order_id,condition_id,token,asks,quantity,*,tick,min_shares,fee_rate,
        additional_cost_cap,source_ref,order_type='FAK'):
        command=['I024_prepare',order_id,condition_id,token,asks,str(quantity),dict(tick=tick,min_shares=min_shares,
            fee_rate=fee_rate,additional_cost_cap=additional_cost_cap,source_ref=source_ref,order_type=order_type)]
        def change(s):
            if self.projection(s)['blocked']:raise ValueError('entry_paused_or_reconciliation_pending')
            if not isinstance(source_ref,str) or not source_ref.startswith('SYNTHETIC:'):raise ValueError('synthetic_reference_required')
            if order_type not in ('FAK','FOK') or not all(isinstance(x,str) and x for x in (order_id,condition_id,token)):
                raise ValueError('entry_identity_or_type')
            if order_id in s['orders'] or any(e['condition_id']==condition_id or e['token']==token for e in s['entry_records'].values()):
                raise ValueError('duplicate_condition_or_token')
            q=quote(asks,quantity,tick=tick,min_shares=min_shares,fee_rate=fee_rate,additional_costs=additional_cost_cap)
            if additional_cost_cap is None:raise ValueError('unknown_additional_cost_cap')
            if number(q['reserve_model'])+number(additional_cost_cap)>D(self.projection(s)['available']):
                raise ValueError('insufficient_available_cash')
            s['orders'][order_id]=dict(id=order_id,token=token,quantity=q['quantity'],limit=q['limit'],
                fee_cap=q['fee_cap_model'],side='BUY',order_type=order_type,basket=condition_id,
                exchange_id=None,response='intent',trades={},closed=False)
            s['entry_records'][order_id]=dict(condition_id=condition_id,token=token,quote=q,
                source_ref=source_ref,additional_cost_cap=str(additional_cost_cap),fee_unit='collateral',
                historical_admission_verified=False)
            s['baskets'].append(condition_id);s['revision']+=1
        return self._apply(event,command,change)

    def observe_fill(self,event,order_id,trade_id,status,*,quantity,gross,fee,fee_unit,exchange_id):
        if fee_unit!='collateral' or fee is None:
            self.quarantine(event,'unknown_or_unsupported_fee_units',dict(order_id=order_id,trade_id=trade_id,
                status=status,quantity=str(quantity),gross=str(gross),fee=None if fee is None else str(fee),fee_unit=fee_unit))
            return dict(ok=False,error='unknown_or_unsupported_fee_units')
        o=self.state()['orders'][order_id]
        return super().trade(event,order_id,trade_id,status,token=o['token'],exchange_id=exchange_id,
            quantity=quantity,gross=gross,fee=fee,evidence=dict(source='synthetic_fixture',fee_unit=fee_unit,
                source_ref=self.state()['entry_records'][order_id]['source_ref']))

    def _validate_snapshot(self,s,snapshot,*,allow_faults=False,allow_anomalies=False):
        if not allow_anomalies:
            for o in s['orders'].values():
                q,_,_=self.totals(s,o);target=number(o['quantity'])
                if q not in (D(0),target) and not (o['order_type']=='FAK' and q<target and o['response']=='cancelled'):
                    raise ValueError('partial_or_anomalous_order_requires_review')
        return super()._validate_snapshot(s,snapshot,allow_faults=allow_faults,allow_anomalies=True)

    def pause_entries(self,event,reason):
        def change(s):
            if not isinstance(reason,str) or not reason:raise ValueError('pause_reason_required')
            s['entry_pause']=reason
        return self._apply(event,['I024_pause_entries',reason],change)

    def redemption_request(self,event,operation,order_id,market_response,*,cost,source_ref):
        def change(s):
            if cost is None:raise ValueError('redemption_cost_unknown')
            number(cost)
            if not isinstance(source_ref,str) or not source_ref.startswith('SYNTHETIC:'):raise ValueError('synthetic_reference_required')
            if operation in s['paper_redemptions']:raise ValueError('redemption_operation_exists')
            if s['faults'] or s['revision']!=s['checked_revision'] or any(not o['closed'] for o in s['orders'].values()):
                raise ValueError('unreconciled_orders')
            if any(op['state']=='pending' for op in s['paper_redemptions'].values()):raise ValueError('redemption_pending')
            entry=s['entry_records'][order_id];token=entry['token'];a=self.projection(s)
            quantity=number(a['positions'].get(token,'0'))
            if quantity<=0:raise ValueError('no_position_to_redeem')
            resolved,payout=self.resolve_entry(entry,market_response)
            expected=quantity*number(payout)
            # A pause of new entries never disables a verified exit/redemption.
            if number(cost)>D(a['available'])+number(entry['additional_cost_cap']):raise ValueError('redemption_cost_not_funded')
            s['paper_redemptions'][operation]=dict(state='pending',order_id=order_id,token=token,
                quantity=str(quantity),expected=str(expected),requested_cost=str(cost),resolved=resolved,
                source_ref=source_ref,positions_at_request=deepcopy(a['positions']))
        return self._apply(event,['I024_redemption_request',operation,order_id,market_response,dict(cost=cost,source_ref=source_ref)],change)

    def resolve_entry(self,entry,market_response):
        resolved=resolve_yes(entry['condition_id'],market_response)
        return resolved,resolved['yes_payout']

    def redemption_confirm(self,event,operation,receipt,*,received,cost):
        def change(s):
            if not isinstance(receipt,str) or not receipt.startswith('SYNTHETIC:'):raise ValueError('synthetic_receipt_required')
            number(received);number(cost);op=s['paper_redemptions'][operation]
            seen=s['paper_receipts'].get(receipt)
            if seen is not None:
                if seen!=operation or op.get('received')!=str(received) or op.get('actual_cost')!=str(cost):
                    raise ValueError('conflicting_redemption_receipt')
                return
            if op['state']!='pending':raise ValueError('operation_already_confirmed')
            if self.projection(s)['positions']!=op['positions_at_request'] or s['revision']!=s['checked_revision'] or s['faults']:
                raise ValueError('position_or_observation_changed_while_redeeming')
            if number(received)!=number(op['expected']):raise ValueError('redemption_received_mismatch')
            op.update(state='confirmed',receipt=receipt,received=str(received),actual_cost=str(cost))
            s['paper_receipts'][receipt]=operation
            if number(cost)>number(op['requested_cost']) or D(self.projection(s)['available'])<0:
                s['faults'].append('redemption_cost_breach:'+operation)
        return self._apply(event,['I024_redemption_confirm',operation,receipt,dict(received=received,cost=cost)],change)
