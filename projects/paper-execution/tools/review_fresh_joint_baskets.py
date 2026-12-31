"""Diagnostic replay of one public snapshot; never starts a forward paper account."""
import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import closing
import tempfile

from arb_paper_ledger import D,PaperLedger
from audit_joint_basket_cost import diagnose
from run_shared_basket_paper import plans_for
from replay_arb_paper import quote

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/2026-11-21/shared_baskets_fresh'
MAIN_SHA='588887be7544e550a84e31fed6530d7bd94da1185d92be7e91f32fa7b7cc8c33'


def review(source):
    calls=source['metadata_calls']+source['fee_calls']+source['zero_fee_calls']+[source['books_call']]
    if any(c.get('http')!=200 or 'error' in c for c in calls):raise ValueError('incomplete_public_snapshot')
    for candidate in source['candidates']:
        if candidate['errors'] or not candidate['rules_same_as_verified']:raise ValueError('unverified_candidate')
    diagnostics=diagnose(source);plans,books=plans_for(source)
    pair=next(x for x in plans if x['id']=='unemployment-6-10')
    result=dict(mode='diagnostic_snapshot_replay_only',forward_paper_started=False,actual_orders=0,actual_fills=0,
                signed_orders=0,source_book_request_ms=source['books_call']['sent_ms'],source_book_received_ms=source['books_call']['received_ms'],
                public_requests=len(calls),joint_diagnostics=diagnostics,other_costs=None,economic_net=None,live_admission=False)
    result['quote_timing']=[dict(token=token,server_ms=int(books[token]['timestamp']),age_at_received_ms=source['books_call']['received_ms']-int(books[token]['timestamp'])) for plan in plans for leg in plan['legs'] for token in [leg['token']]]
    result['candidate_totals']=[dict(id=x['id'],rates=x['rates'],minimum_basket=x['minimum_basket']) for x in source['candidates']]
    joint=next(x for x in diagnostics if x['id']==pair['id'])
    legs=joint['legs'];q=pair['quantity'];basket=pair['basket_key']
    for leg in legs:
        book=books[leg['token']];qty=D(leg['qty']);limit=D(leg['limit']);tick=D(book['tick_size'])
        if qty<D(book['min_order_size']) or limit/tick!=(limit/tick).to_integral_value() or qty!=qty.quantize(D('.01')):
            raise ValueError('invalid_quantity_tick_or_minimum')
    result['unsigned_decimal_amounts']=[dict(token=l['token'],maker_units=int(D(l['qty'])*D(l['limit'])*1000000),taker_units=int(D(l['qty'])*1000000)) for l in legs]
    scenarios=[]
    with tempfile.TemporaryDirectory(prefix='fresh-joint-baskets-') as tmp:
        for name in ('full_open','unknown_second','abort_first','partial_fee_cap'):
            path=Path(tmp)/(name+'.db');ledger=PaperLedger(path,books=books,capital='250')
            ledger.prepare('prepare',legs,basket=basket,buy_budget=q,cost_policy='joint_v1')
            if name=='partial_fee_cap':
                ledger.fill('partial-1',legs[0]['id'],'1');ledger.cancel_request('cancel',legs[0]['id']);ledger.fill('partial-late',legs[0]['id'],'1')
                before=ledger.state()
                try:ledger.fill('too-many-charges',legs[0]['id'],'1')
                except ValueError as exc:assert str(exc)=='fee_charge_cap_exceeded'
                else:raise AssertionError('fee count guard missing')
                assert ledger.state()==before
                ledger.unknown('reconcile',legs[0]['id'])
            else:
                ledger.fill('first',legs[0]['id'],q)
                if name=='full_open':
                    ledger.fill('second',legs[1]['id'],q);saved=ledger.state();ledger.db.close();ledger=PaperLedger(path)
                    ledger.fill('second',legs[1]['id'],q);assert ledger.state()==saved
                elif name=='unknown_second':
                    ledger.unknown('unknown',legs[1]['id']);reserved=ledger.account()['reserved']
                    try:ledger.prepare('retry',[dict(legs[1],id='retry')],expected_legs=1,cost_policy='joint_v1')
                    except ValueError as exc:assert str(exc)=='reconciliation_pending'
                    else:raise AssertionError('unknown allowed retry')
                    assert ledger.account()['reserved']==reserved
                else:
                    ledger.cancel_request('cancel',legs[1]['id']);ledger.cancel_ack('ack',legs[1]['id'])
                    ledger.sell('abort-sell',legs[0]['token'],q,legs[0]['rate'])
            state=ledger.state();assert not state['redemptions'] and not state['receipts']
            scenarios.append(dict(name=name,account=ledger.account(),cash_change=str(D(state['cash'])-D(state['initial'])),
                order_states={k:dict(state=o['state'],filled=o['filled'],fee_charge_count=o['fee_charge_count']) for k,o in state['orders'].items()},
                credited_payout='0',scenario_fills_only=True))
            ledger.db.close()
    result['scenarios']=scenarios;result['temporary_scenarios_cleaned']=True
    return result


if __name__=='__main__':
    pointer=json.loads((ROOT/'reports/2026-11-20/shared_baskets/paper_result.json').read_text(encoding='utf8'));main=Path(pointer['paper_database'])
    assert hashlib.sha256(main.read_bytes()).hexdigest()==MAIN_SHA
    raw=(OUT/'refresh.json').read_bytes();source=json.loads(raw);result=review(source)
    result['source_sha256']=hashlib.sha256(raw).hexdigest()
    with closing(sqlite3.connect('file:'+main.as_posix()+'?mode=ro',uri=True)) as c:
        state=json.loads(c.execute('SELECT value FROM state WHERE id=1').fetchone()[0])
    books={b['asset_id']:b for b in source['books_call']['response']};rates={t:r for x in source['candidates'] for t,r in zip(x['legs'],x['rates'])}
    marks=[]
    for token,qty in state['positions'].items():
        try:mark=quote(books[token],D(qty),'bids',rates[token]);marks.append(dict(token=token,quantity=qty,**mark))
        except ValueError as exc:marks.append(dict(token=token,quantity=qty,error=str(exc)))
    basis=D(state['initial'])-D(state['cash'])
    result['existing_maduro_model']=dict(cost_basis=str(basis),marks=marks,not_a_fill=True,position_unchanged=True)
    if not any('error' in x for x in marks):
        value=sum((D(x['gross'])-D(x['fee']) for x in marks),D(0))
        result['existing_maduro_model'].update(modeled_bid_value=str(value),modeled_exit_difference_before_other_costs=str(value-basis))
    assert hashlib.sha256(main.read_bytes()).hexdigest()==MAIN_SHA
    result['main_paper_unchanged']=True;result['main_paper_sha256']=MAIN_SHA
    (OUT/'review.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps(dict(public_requests=result['public_requests'],scenarios=[dict(name=s['name'],cash_change=s['cash_change'],reserved=s['account']['reserved']) for s in result['scenarios']],maduro=result['existing_maduro_model'],main_paper_unchanged=True,live_admission=False),ensure_ascii=True))
