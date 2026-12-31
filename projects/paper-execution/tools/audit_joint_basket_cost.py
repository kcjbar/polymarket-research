"""Frozen-book diagnostic for both paper consumers; never edits the open account."""
from copy import deepcopy
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import tempfile

from arb_paper_ledger import D,PaperLedger
from joint_buy_cost import bound,highest_limit
from run_shared_basket_paper import plans_for
from replay_arb_paper import quote

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/2026-11-21/joint_basket_cost'


def diagnose(source):
    plans,books=plans_for(source);results=[]
    with tempfile.TemporaryDirectory(prefix='joint-basket-cost-') as tmp:
        for plan in plans:
            q=D(plan['quantity']);legs=[]
            for leg in plan['legs']:
                count=sum(1 for x in books[leg['token']]['asks'] if D(x['price'])<=D(leg['limit']) and D(x['size'])>0) if D(leg['rate']) else 0
                legs.append(dict(leg,fee_charge_cap=count))
            caps=[bound(l['qty'],l['limit'],l['rate'],l['fee_charge_cap']) for l in legs]
            ledger=PaperLedger(Path(tmp)/(plan['id']+'-all.db'),books=books,capital='1000');before=ledger.state()
            try:
                ledger.prepare('all',legs,expected_legs=len(legs),basket=plan['basket_key'],buy_budget=str(q),cost_policy='joint_v1');blocked=False
            except ValueError as exc:
                assert str(exc)=='basket_budget_exceeded';blocked=True;assert ledger.state()==before
            ledger.db.close()
            firsts=[]
            for i,first in enumerate(legs):
                ledger=PaperLedger(Path(tmp)/(plan['id']+'-'+str(i)+'.db'),books=books,capital='1000')
                ledger.prepare('first',[first],expected_legs=1,basket=plan['basket_key'],cost_policy='joint_v1')
                fill=ledger.fill('first-fill',first['id'],str(q));paid=D(fill['gross'])+D(fill['fee'])
                remaining=[l for j,l in enumerate(legs) if j!=i];remaining_cap=sum((x for j,x in enumerate(caps) if j!=i),D(0))
                admitted=paid+remaining_cap<q
                before_tail=ledger.state()
                try:
                    ledger.prepare('tail',remaining,expected_legs=len(remaining),basket=plan['basket_key'],buy_budget=str(q),cost_policy='joint_v1')
                    assert admitted
                    for j,leg in enumerate(remaining):ledger.fill('tail-fill-'+str(j),leg['id'],str(q))
                    state=ledger.state();spent=D(state['initial'])-D(state['cash'])
                    assert sum((D(o['gross'])+D(o['fee']) for o in state['orders'].values()),D(0))==spent
                    assert not state['receipts'] and not state['redemptions']
                    complete=dict(modeled_spent=str(spent),ordinary_payout_if_complete=str(q),conditional_trading_net=str(q-spent),credited_profit='0')
                except ValueError as exc:
                    assert not admitted and str(exc)=='basket_budget_exceeded';assert ledger.state()==before_tail;complete=None
                firsts.append(dict(index=i,modeled_first_paid=str(paid),strict_first_paid_ceiling=str(q-remaining_cap),conditional_floor_after_first=str(q-paid-remaining_cap),tail_admitted=admitted,completed=complete,first_leg_at_risk_before_completion=str(paid),first_leg_is_unhedged_before_completion=True))
                ledger.db.close()
            # Tick-aware alternative for the pair only; preserve the original quantity.
            alternative=None
            if len(legs)==2:
                limit=highest_limit(q,legs[1]['rate'],q-caps[0],legs[1]['fee_charge_cap'],books[legs[1]['token']]['tick_size'])
                available=sum((D(x['size']) for x in books[legs[1]['token']]['asks'] if limit is not None and D(x['price'])<=limit),D(0))
                alternative=dict(other_leg_limit=str(legs[0]['limit']),largest_positive_second_limit=str(limit) if limit else None,available_at_limit=str(available),required=str(q),enough_depth=available>=q)
            results.append(dict(id=plan['id'],aliases=plan['aliases'],quantity=str(q),legs=legs,joint_caps=list(map(str,caps)),joint_max_cost=str(sum(caps,D(0))),floor_at_all_limits=str(q-sum(caps,D(0))),legacy_reserved=plan['conservative_reserved'],full_prepare_blocked=blocked,first_leg_scenarios=firsts,tick_alternative=alternative,other_costs=None,ready_for_real_orders=False))
    return results


if __name__=='__main__':
    OUT.mkdir(parents=True,exist_ok=True)
    pointer=json.loads((ROOT/'reports/2026-11-20/shared_baskets/paper_result.json').read_text(encoding='utf8'))
    path=Path(pointer['paper_database']);before=hashlib.sha256(path.read_bytes()).hexdigest()
    assert before=='588887be7544e550a84e31fed6530d7bd94da1185d92be7e91f32fa7b7cc8c33'
    raw=(ROOT/'reports/2026-11-20/shared_baskets/refresh.json').read_bytes();source=json.loads(raw)
    results=diagnose(source)
    after=hashlib.sha256(path.read_bytes()).hexdigest();assert before==after
    result=dict(at=datetime.now(timezone.utc).isoformat(),source_generated=source['generated_utc'],source_sha256=hashlib.sha256(raw).hexdigest(),model='q*rate*p*(1-p), HALF_UP .00001 per modeled level; explicit bounded charge count',scenario_only=True,main_paper_unchanged=True,main_paper_sha256=after,results=results,network_calls=0,actual_orders=0,live_admission=False)
    (OUT/'audit.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps(result,ensure_ascii=True))
