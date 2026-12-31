"""One shared counterfactual ledger on the fresh two-basket snapshot, no network.

Leaves one modeled position OPEN. Ordinary payouts/abort receipts live in
separate scenario databases, never in the open-paper account.
"""
from copy import deepcopy
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from decimal import ROUND_CEILING

from arb_paper_ledger import D,PaperLedger,fee
from check_negrisk_limits import limit_at
from replay_arb_paper import quote

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/2026-11-20/shared_baskets'


def canonical_key(tokens):
    return 'buy-'+hashlib.sha256('|'.join(sorted(tokens)).encode()).hexdigest()[:24]


def leg_reserve(leg):
    q,r=D(leg['qty']),D(leg['rate'])
    return q*D(leg['limit'])+(q*r/4+D('.0001') if r else D(0))


def plans_for(source):
    books={b['asset_id']:b for b in source['books_call']['response']};plans=[]
    for candidate in source['candidates']:
        if candidate['errors'] or not candidate['rules_same_as_verified']:continue
        n=len(candidate['legs'])
        if n!=len(candidate['rates']) or n!=len(candidate['markets']) or len(set(candidate['legs']))!=n:
            raise ValueError('candidate_shape')
        assert all(json.loads(m['outcomes'])==['Yes','No'] for m in candidate['markets'])
        basket=candidate.get('minimum_basket')
        if not basket or D(basket['trading_net'])<=0:continue
        q=D(basket['shares']);key=canonical_key(candidate['legs']);legs=[]
        for i,(token,rate) in enumerate(zip(candidate['legs'],candidate['rates'])):
            limit=limit_at(books[token],q)
            assert limit/D(books[token]['tick_size'])==(limit/D(books[token]['tick_size'])).to_integral_value()
            assert q>=D(books[token]['min_order_size']) and q*limit>=1
            legs.append(dict(id=key+'-L'+str(i),token=token,qty=str(q),limit=str(limit),rate=rate))
        bound=sum(map(leg_reserve,legs),D(0))
        exact_at_limits=sum((q*D(l['limit'])+fee(q,D(l['limit']),D(l['rate'])) for l in legs),D(0))
        leads=[]
        for i,l in enumerate(legs):
            buy=quote(books[l['token']],q,'asks',l['rate']);paid=D(buy['gross'])+D(buy['fee'])
            total=paid+bound-leg_reserve(l)
            leads.append(dict(index=i,observed_cost=str(paid),remaining_reserved=str(bound-leg_reserve(l)),
                floor_after_observed_first=str(q-total),can_guard_remaining=total<q))
        plans.append(dict(id=candidate['id'],basket_key=key,aliases=candidate['aliases'],quantity=str(q),legs=legs,
            current_trading_net=basket['trading_net'],conservative_reserved=str(bound),
            floor_if_all_fills_at_limits=str(q-exact_at_limits),lead_checks=leads,
            payout_cases=candidate['payout_cases']))
    return plans,books


def existing_paper(result_path):
    if not result_path.exists():return None
    previous=json.loads(result_path.read_text(encoding='utf-8'))
    name=previous.get('paper_database')
    if not name:return None
    path=Path(name)
    if not path.exists():raise ValueError('paper_database_missing_reconcile_first')
    c=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
    try:row=c.execute('SELECT value FROM state WHERE id=1').fetchone()
    finally:c.close()
    if row is None:raise ValueError('paper_state_missing_reconcile_first')
    state=json.loads(row[0])
    return dict(database=str(path),mode=state['mode'],cash=state['cash'],positions=state['positions'])


def cancel_all(ledger):
    for oid,o in ledger.state()['orders'].items():
        if o['state'] not in ('filled','cancelled','rejected'):
            prior=ledger.account()['reserved'];ledger.cancel_request('cancel-request-'+oid,oid)
            assert ledger.account()['reserved']==prior
            ledger.cancel_ack('cancel-ack-'+oid,oid)


def sell_all(ledger,rates):
    residual=[]
    for token,qty in ledger.state()['positions'].items():
        if D(qty)<=0:continue
        available=sum((D(q) for p,q in ledger.state()['books'][token]['bids']),D(0))
        amount=min(D(qty),available)
        if amount>0:ledger.sell('exit-'+token,token,str(amount),rates[token])
        if amount<D(qty):residual.append(dict(token=token,quantity=str(D(qty)-amount)))
    return residual


def main():
    prior=existing_paper(OUT/'paper_result.json')
    if prior:
        print('Existing modeled paper entry retained; no new cash/positions/orders created:',prior['database']);return
    source_path=OUT/'refresh.json';source=json.loads(source_path.read_text(encoding='utf-8'))
    plans,books=plans_for(source)
    folder=OUT/'paper'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ');folder.mkdir(parents=True)
    (folder/'source_refresh.json').write_bytes(source_path.read_bytes())
    capital=(sum((D(p['conservative_reserved']) for p in plans),D(0))+1).quantize(D('.01'),rounding=ROUND_CEILING)
    if not plans:
        (OUT/'paper_result.json').write_text(json.dumps(dict(no_entry=True,reason='No verified positive current basket'),indent=2)+'\n',encoding='utf-8');return
    def fresh(name,altered=None):return PaperLedger(folder/(name+'.db'),books=altered or books,capital=str(capital))
    checks=[];probe=fresh('simultaneous-admission')
    for p in plans:
        before=probe.state()
        try:
            probe.prepare('prepare-'+p['basket_key'],p['legs'],expected_legs=len(p['legs']),basket=p['basket_key'],buy_budget=p['quantity'])
            checks.append(dict(id=p['id'],result='accepted'))
        except ValueError as exc:
            assert probe.state()==before;checks.append(dict(id=p['id'],result='rejected',reason=str(exc),rollback=True))
    probe.db.close()
    choices=[(p,lead) for p in plans for lead in p['lead_checks'] if lead['can_guard_remaining']]
    choices.sort(key=lambda item:(len(item[0]['legs']),item[0]['id'],item[1]['index']))
    if not choices:raise SystemExit('No staged positive plan under the existing conservative ledger guard')
    selected,lead=choices[0];q=D(selected['quantity']);lead_i=lead['index'];legs=selected['legs'];key=selected['basket_key']
    order=[lead_i]+[i for i in range(len(legs)) if i!=lead_i]
    rates={l['token']:l['rate'] for l in legs};trace=[]
    main_path=folder/'open-paper.db';ledger=PaperLedger(main_path,books=books,capital=str(capital))
    def mark(label):trace.append(dict(label=label,**ledger.account()))
    mark('initial_shared_cash')
    ledger.prepare('lead-intent',[legs[lead_i]],expected_legs=1,basket=key);mark('first_intent_unhedged')
    ledger.fill('lead-fill',legs[lead_i]['id'],str(q));mark('first_fill_is_modeled')
    ledger.prepare('remaining-intents',[legs[i] for i in order[1:]],expected_legs=len(legs)-1,basket=key,buy_budget=str(q))
    assert q-ledger.basket_max_cost(ledger.state(),key)==D(lead['floor_after_observed_first'])
    mark('remaining_orders_reserved_under_total_budget')
    before=ledger.state();duplicate_error=None
    try:
        ledger.prepare('duplicate-alias',[{**l,'id':l['id']+'-dup'} for l in legs],expected_legs=len(legs),basket=key,buy_budget=str(q))
        raise AssertionError('Duplicate shared basket accepted')
    except ValueError as exc:
        duplicate_error=str(exc);assert ledger.state()==before
    for i in order[1:]:ledger.fill('fill-'+str(i),legs[i]['id'],str(q));mark('fill-'+str(i)+'-is-modeled')
    snapshot=ledger.account();ledger.db.close();ledger=PaperLedger(main_path)
    ledger.fill('lead-fill',legs[lead_i]['id'],str(q));assert ledger.account()==snapshot
    ledger.db.close();scenarios=[]
    def finish(name,account,details=None):
        scenarios.append(dict(name=name,account=account,pnl=str(D(account['cash'])-capital),
            details=details or {},all_fills_and_receipts_are_modeled=True))
    for winner,payouts in enumerate(selected['payout_cases']):
        name='ordinary-'+str(winner);target=folder/(name+'.db')
        src=sqlite3.connect(main_path);dst=sqlite3.connect(target)
        try:src.backup(dst)
        finally:dst.close();src.close()
        l=PaperLedger(target);mapping=dict(zip([leg['token'] for leg in legs],map(str,payouts)))
        before=l.account()
        try:l.redemption_request('unknown-cost','r',mapping,None);raise AssertionError('Unknown redemption cost accepted')
        except ValueError as exc:assert str(exc)=='unknown_redemption_cost' and l.account()==before
        l.redemption_request('request','r',mapping,'0');assert l.account()==before
        l.redemption_confirm('confirm','r','SIMULATED-receipt-'+name)
        after=l.account();l.db.close();l=PaperLedger(target);l.redemption_confirm('confirm-again','r','SIMULATED-receipt-'+name)
        assert l.account()==after;l.db.close();finish(name,after,dict(redemption_cost='0 assumed only in this diagnostic scenario',restart_and_duplicates='PASS'))
    for prefix in range(1,len(legs)):
        name='abort-after-'+str(prefix);l=fresh(name)
        l.prepare('lead-intent',[legs[lead_i]],expected_legs=1,basket=key);l.fill('lead-fill',legs[lead_i]['id'],str(q))
        l.prepare('remaining',[legs[i] for i in order[1:]],expected_legs=len(legs)-1,basket=key,buy_budget=str(q))
        for i in order[1:prefix]:l.fill('fill-'+str(i),legs[i]['id'],str(q))
        cancel_all(l);residual=sell_all(l,rates);finish(name,l.account(),dict(residual=residual,exit_order_acceptance_unverified=True));l.db.close()
    l=fresh('late-partial');l.prepare('lead',[legs[lead_i]],expected_legs=1,basket=key);l.fill('lead-fill',legs[lead_i]['id'],str(q))
    l.prepare('remaining',[legs[i] for i in order[1:]],expected_legs=len(legs)-1,basket=key,buy_budget=str(q))
    for i in order[1:-1]:l.fill('fill-'+str(i),legs[i]['id'],str(q))
    last=legs[order[-1]]['id'];part=min(D(10),q/4).quantize(D('.01'));late=min(D(2),(q-part)/4).quantize(D('.01'))
    l.fill('partial',last,str(part));prior=l.account()['reserved'];l.cancel_request('cancel-last',last)
    assert l.account()['reserved']==prior;l.fill('late',last,str(late));l.cancel_ack('ack-last',last)
    cancel_all(l);residual=sell_all(l,rates);finish('late-partial',l.account(),dict(late_fill=str(late),residual=residual));l.db.close()
    altered=deepcopy(books);altered[legs[lead_i]['token']]['asks']=[dict(price=legs[lead_i]['limit'],size=str(q))]
    l=fresh('expensive-lead',altered);l.prepare('lead',[legs[lead_i]],expected_legs=1,basket=key);l.fill('lead-fill',legs[lead_i]['id'],str(q));before=l.state()
    try:
        l.prepare('remaining',[legs[i] for i in order[1:]],expected_legs=len(legs)-1,basket=key,buy_budget=str(q));raise AssertionError('Losing completion admitted')
    except ValueError as exc:assert str(exc)=='basket_budget_exceeded' and l.state()==before
    residual=sell_all(l,rates);finish('expensive-lead',l.account(),dict(remaining_rejected=True,artificial_stress_book=True,residual=residual));l.db.close()
    result=dict(created_utc=datetime.now(timezone.utc).isoformat(),refresh_sha256=hashlib.sha256(source_path.read_bytes()).hexdigest(),
        plans=plans,simultaneous_admission=checks,selected=selected['id'],lead_index=lead_i,order=order,
        paper_database=str(main_path),source_archive=str(folder/'source_refresh.json'),paper_capital=str(capital),paper_capital_is_not_real_funds=True,
        trace=trace,open_account=snapshot,open_positions_are_modeled=True,
        conditional_full_trading_profit=str(D(selected['current_trading_net'])),
        duplicate_basket_rejected=duplicate_error,scenarios=scenarios,
        live_admitted=False,actual_orders=0,actual_fills=0,actual_redemptions=0,
        additional_costs_known=False,first_leg_is_unhedged_before_conditional_guard=True)
    (OUT/'paper_result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('selected',result['selected'],'capital',capital,'open account',snapshot,'scenarios',len(scenarios))
    print('admission',checks,'first conditional floor',lead['floor_after_observed_first'])
    for s in scenarios:print(s['name'],s['pnl'],s['details'])


if __name__=='__main__':main()
