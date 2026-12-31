"""Durable isolated NO simulation. No network, signer, live account or automatic fills."""
from copy import deepcopy
from decimal import Decimal as D
import json
from pathlib import Path
from boxoffice_paper_journal import BoxOfficePaperJournal
from boxoffice_resolution import resolve_yes
from fok_reconciliation import number
from no_economic_guard import assess,digest

class NoPaperJournal(BoxOfficePaperJournal):
    PURPOSE='NO_synthetic_money_journal'
    INIT_EVENT='NO-journal-created'

    def __init__(self,path,*,capital=None,collateral=None):
        exists=Path(path).exists()
        if not exists and (not isinstance(collateral,str) or not collateral):raise ValueError('explicit_account_collateral_required')
        if exists and collateral is not None:raise ValueError('existing_collateral_no_reinitialization')
        super().__init__(path,capital=capital)
        if not exists:
            self._apply('NO-collateral',['NO-collateral',collateral],lambda s:s.update(account_collateral=collateral))
        if not self.state().get('account_collateral'):
            self.close();raise ValueError('account_collateral_missing_no_invention')

    def prepare_entry(self,*args,**kwargs):raise ValueError('use_NO_submit_no_entry_bypass')

    def validation_fault(self,command,error):
        if command[0]=='NO_submit':return False
        return super().validation_fault(command,error)

    def submit(self,event,candidate_id,intent,book,*,now_ms):
        frozen=deepcopy(dict(intent=intent,book=book));digest(frozen)
        def change(s):
            if not isinstance(candidate_id,str) or not candidate_id:raise ValueError('candidate_id_required')
            records=s.setdefault('no_candidates',{});prior=records.get(candidate_id)
            if prior and prior['inputs']!=frozen:raise ValueError('immutable_candidate_use_new_id')
            if prior and prior.get('order_id'):return
            account=self.projection(s)
            inputs=dict(cash=account['cash'],reserved=account['reserved'],asof_ms=now_ms,
                orders_known=not s['faults'],fills_reconciled=s['revision']==s['checked_revision'],
                entry_paused=bool(account['blocked']))
            result=assess(frozen['intent'],frozen['book'],inputs,now_ms=now_ms)
            record=dict(inputs=frozen,decision_ms=now_ms,result=result,order_id=None)
            records[candidate_id]=record
            if not result['paper_admit']:return
            i=frozen['intent'];oid='NO:'+candidate_id
            if i['evidence']['rules']['body']['collateral']!=s['account_collateral']:
                result.update(state='WAIT_EVIDENCE',paper_admit=False,reason='account_collateral_mismatch');return
            if any(x['condition_id']==i['condition_id'] or x['token']==i['no_token'] for x in s['entry_records'].values()):
                result.update(state='REJECT_DUPLICATE',paper_admit=False,reason='condition_or_token_already_owned');return
            if oid in s['orders']:raise ValueError('order_id_conflict')
            s['orders'][oid]=dict(id=oid,token=i['no_token'],quantity=result['quantity'],limit=result['limit'],
                fee_cap=result['fee_cap'],side='BUY',order_type='FAK',basket=i['condition_id'],
                exchange_id=None,response='intent',trades={},closed=False)
            s['entry_records'][oid]=dict(condition_id=i['condition_id'],token=i['no_token'],yes_token=i['yes_token'],
                outcome='NO',collateral=i['evidence']['rules']['body']['collateral'],
                additional_cost_cap=result['other_cost_cap'],source_ref='SYNTHETIC:NO:'+digest(frozen),
                candidate_id=candidate_id,historical_admission_verified=False)
            s['baskets'].append(i['condition_id']);s['revision']+=1
            record['order_id']=oid;result['state']='PAPER_INTENT'
        applied=self._apply(event,['NO_submit',candidate_id,frozen,now_ms],change)
        record=self.state().get('no_candidates',{}).get(candidate_id,{})
        return dict(applied,state=record.get('result',{}).get('state'),order_id=record.get('order_id'),actual_orders=0,live_admitted=False)

    def observe_fill(self,event,order_id,trade_id,status,*,quantity,gross,fee,fee_unit,exchange_id):
        entry=self.state()['entry_records'][order_id]
        if fee_unit!=entry['collateral'] or fee is None:
            self.quarantine(event,'NO_unknown_fee_units',dict(order_id=order_id,trade_id=trade_id,
                quantity=str(quantity),gross=str(gross),fee=None if fee is None else str(fee),fee_unit=fee_unit,status=status))
            return dict(ok=False,error='NO_unknown_fee_units')
        return super().observe_fill(event,order_id,trade_id,status,quantity=quantity,gross=gross,fee=fee,
            fee_unit='collateral',exchange_id=exchange_id)

    def resolve_entry(self,entry,market_response):
        resolved=resolve_yes(entry['condition_id'],market_response)
        market=next(m for m in market_response if m.get('conditionId')==entry['condition_id'])
        def array(v):return json.loads(v) if isinstance(v,str) else v
        labels=array(market.get('outcomes'));tokens=array(market.get('clobTokenIds'))
        if not isinstance(tokens,list) or len(tokens)!=2 or any(not isinstance(t,str) or not t for t in tokens):
            raise ValueError('redemption_binary_tokens_required')
        mapping={label.strip().casefold():token for label,token in zip(labels,tokens)}
        if entry.get('outcome')!='NO' or mapping!={'no':entry['token'],'yes':entry['yes_token']}:
            raise ValueError('redemption_token_outcome_mismatch')
        resolved.update(entry_outcome='NO',entry_token=entry['token'])
        return resolved,resolved['no_payout']
