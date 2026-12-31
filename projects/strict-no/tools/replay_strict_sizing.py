"""I026 technical-size sensitivity on modeled history prices, never fills."""
from decimal import Decimal,ROUND_CEILING,ROUND_HALF_UP
import json
from audit_strict_rules import OUT
D=lambda x:Decimal(str(x))


def position(price,rate,no_won):
    p,r=D(price),D(rate)
    if not 0<p<1 or r<0:raise ValueError('invalid price/rate')
    q=(max(D(5),1/p)*100).to_integral_value(rounding=ROUND_CEILING)/100
    fee=(q*r*p*(1-p)).quantize(D('.00001'),rounding=ROUND_HALF_UP)
    cost=q*p+fee;pay=q*D(no_won)
    return dict(shares=str(q),fee=str(fee),cost=str(cost),payout=str(pay),pnl=str(pay-cost))


def main():
    audit=json.loads((OUT/'audit.json').read_text(encoding='utf-8'))
    entries=json.loads((OUT/'entries.json').read_text(encoding='utf-8'));keys={tuple(k) for k in audit['selected_by_positive_training_only']}
    rows=[r for r in entries if r['part']=='val' and (r['family'],r['days']) in keys and not r['after_recorded_close'] and not r['before_recorded_start']]
    positions=[dict(signal=r,modeled=position(r['no_price'],r['rate'],r['no_won'])) for r in rows]
    total=lambda field:sum((D(r['modeled'][field]) for r in positions),D(0))
    events=[]
    for p in positions:
        r=p['signal'];amount=D(p['modeled']['cost'])
        events.extend([(r['target_s'],1,amount),(r['target_s']+r['hold_to_recorded_close_h']*3600,0,-amount)])
    locked=peak=D(0)
    for t,kind,change in sorted(events):locked+=change;peak=max(peak,locked)
    result=dict(scope='assumed 5-share/$1 minima; modeled NO=1-YES+0.01, cached fee; not actual ask/fills/redemption',
        entries=len(positions),cost=str(total('cost')),payout=str(total('payout')),fees=str(total('fee')),pnl=str(total('pnl')),
        roi=str(total('pnl')/total('cost')),peak_locked_cost_using_recorded_close=str(peak),positions=positions)
    (OUT/'sizing.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print({k:v for k,v in result.items() if k!='positions'})


if __name__=='__main__':main()
