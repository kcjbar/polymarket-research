"""NO paper-intent assessment only. Reviews are caller evidence, not attestations.

No sender, account mutation, historical fills or shared legacy guard changes.
"""
from decimal import Decimal as D, ROUND_DOWN
import hashlib
import json
from boxoffice_entry_quote import normalize,num

VERSION='no-economic-guard.2'

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()

def evidence(intent,kind,now_ms):
    proof=intent.get('evidence',{}).get(kind)
    if not isinstance(proof,dict) or not isinstance(proof.get('body'),dict):raise ValueError(kind+'_unknown')
    body=proof['body']
    if proof.get('sha256')!=digest(body):raise ValueError(kind+'_hash_mismatch')
    if not all(isinstance(proof.get(k),str) and proof[k] for k in ('source_ref','review_ref')):
        raise ValueError(kind+'_source_or_review_missing')
    if body.get('condition_id')!=intent['condition_id'] or body.get('token')!=intent['no_token']:
        raise ValueError(kind+'_identity_mismatch')
    times=[body.get('asof_ms'),proof.get('received_ms'),body.get('expires_ms')]
    if any(type(x) is not int for x in times) or not 0<times[0]<=times[1]<=now_ms<=times[2]:
        raise ValueError(kind+'_future_expired_or_unknown')
    return body

def assess(intent,book,account,*,now_ms):
    result=dict(version=VERSION,state='WAIT_EVIDENCE',reason=None,expected_net=None,paper_admit=False,
        live_admitted=False,orders_created=0,fills_created=0,account_changed=False)
    try:
        if type(now_ms) is not int or now_ms<=0:raise ValueError('decision_time_invalid')
        if not all(isinstance(intent.get(k),str) and intent[k] for k in ('condition_id','event_id','no_token','yes_token')):
            raise ValueError('market_identity_unknown')
        if intent['yes_token']==intent['no_token']:raise ValueError('binary_mapping_invalid')
        mapping=intent.get('outcomes')
        if not isinstance(mapping,dict) or mapping!={'NO':intent['no_token'],'YES':intent['yes_token']}:
            raise ValueError('binary_mapping_invalid')
        if book.get('origin')!='direct_NO' or book.get('condition_id')!=intent['condition_id'] or book.get('token')!=intent['no_token']:
            raise ValueError('not_the_actual_NO_book')
        times=[book.get(k) for k in ('request_ms','received_ms','server_ms')]
        if any(type(x) is not int for x in times):raise ValueError('book_times_unknown')
        request,received,server=times
        if not 0<request<=received<=now_ms or now_ms-request>10000 or not 0<server<=received+1000:
            raise ValueError('book_stale_or_future')
        rules=evidence(intent,'rules',now_ms);venue=evidence(intent,'venue',now_ms)
        probability=evidence(intent,'probability',now_ms);fees=evidence(intent,'fees',now_ms);costs=evidence(intent,'costs',now_ms)
        if not isinstance(rules.get('full_text'),str) or not rules['full_text'].strip() or rules.get('event_id')!=intent['event_id'] or rules.get('payout_no')!='1' or not isinstance(rules.get('collateral'),str) or not rules['collateral']:
            raise ValueError('rules_payout_or_collateral_unknown')
        if probability.get('rules_sha256')!=digest(rules) or probability.get('method') not in ('calibrated_model','reviewed_final_rules') or not isinstance(probability.get('basis'),str) or not probability['basis'].strip():
            raise ValueError('probability_basis_or_rules_unknown')
        p=num(probability.get('p_no'),'probability')
        if p>1:raise ValueError('probability_out_of_range')
        quantity=num(intent.get('quantity'),'quantity').quantize(D('.01'),rounding=ROUND_DOWN)
        minimum=num(venue.get('min_size'),'minimum')
        if minimum<=0 or quantity<=0 or quantity<minimum:raise ValueError('below_venue_minimum')
        asks=normalize(book.get('asks'),venue.get('tick'));bids=normalize(book.get('bids'),venue.get('tick'))
        if bids[-1][0]>=asks[0][0]:raise ValueError('crossed_book')
        remaining=quantity;gross=D(0);limit=None;used=[]
        for price,size in asks:
            take=min(remaining,size)
            if take:used.append([str(price),str(take)]);gross+=price*take;remaining-=take;limit=price
            if remaining==0:break
        if remaining:raise ValueError('insufficient_actual_NO_depth')
        if fees.get('unit')!=rules['collateral'] or fees.get('quantity')!=str(quantity) or fees.get('limit')!=str(limit) or fees.get('book_sha256')!=digest(book):
            raise ValueError('fee_units_or_quote_binding_unknown')
        if not fees.get('policy_ref') or costs.get('scope')!='all_applicable_holding_exit_redemption_other_costs' or costs.get('quantity')!=str(quantity):
            raise ValueError('incomplete_fee_policy_or_cost_scope')
        if 'holding_days' not in costs or costs['holding_days']!=intent.get('holding_days'):
            raise ValueError('holding_cost_assumptions_mismatch')
        fee=num(fees.get('cap'),'fee_cap');extra=num(costs.get('cap'),'other_cost_cap')
        reserve=quantity*limit+fee+extra;net=quantity*p-reserve
        days=intent.get('holding_days')
        if days is not None:num(days,'holding_days')
        result.update(quantity=str(quantity),gross_at_saved_depth=str(gross),limit=str(limit),used_levels=used,
            total_cost_cap=str(reserve),fee_cap=str(fee),other_cost_cap=str(extra),expected_net=str(net),
            probability=str(p),break_even_probability=str(reserve/quantity),holding_days=days,
            calculation='under supplied reviewed probability and complete collateral cost caps; worst price limit')
        if net<=0:result.update(state='REJECT_NONPOSITIVE_NET',reason='expected_net_not_strictly_positive');return result
        if account.get('orders_known') is not True or account.get('fills_reconciled') is not True:raise ValueError('account_unknown')
        at=account.get('asof_ms')
        if type(at) is not int or not 0<=now_ms-at<=10000:raise ValueError('account_snapshot_stale')
        if type(account.get('entry_paused')) is not bool:raise ValueError('owner_pause_unknown')
        if account['entry_paused']:result.update(state='WAIT_ACCOUNT',reason='owner_paused');return result
        cash=num(account.get('cash'),'cash');reserved=num(account.get('reserved'),'reserved')
        if reserved>cash:raise ValueError('invalid_account_reserves')
        if reserve>cash-reserved:result.update(state='WAIT_FUNDS',reason='insufficient_available_cash');return result
        result.update(state='READY_PAPER_INTENT',reason='positive_under_reviewed_inputs',paper_admit=True)
    except (ValueError,TypeError,KeyError,ArithmeticError) as exc:
        result.update(state='WAIT_EVIDENCE',reason=str(exc),paper_admit=False)
    return result
