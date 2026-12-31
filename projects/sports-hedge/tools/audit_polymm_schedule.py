"""Saved PolyMM case: explicit UTC schedule comparison and >0 net arithmetic.

No provider requests, credentials, paid credits, orders or claimed maker fills.
"""
from datetime import datetime,timezone
from decimal import Decimal,ROUND_HALF_UP,InvalidOperation
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'reports/2026-11-19/polymm_live'
FOLDER=ROOT/'reports/2026-11-21/polymm_schedule'
CONDITION='0xa6319871e39acdb207eceb1962f360b7010cff612222ca1b23456ae43260f4ae'
EVENT='3c082b72aa002131c276ff5e24bada1b'
ESPN_EVENT='401910019'
FULL_NAMES={'Warriors':'Golden State Warriors','Grizzlies':'Memphis Grizzlies'}
D=Decimal


def utc(value):
    if not isinstance(value,str):raise ValueError('explicit_datetime_required')
    at=datetime.fromisoformat(value.replace('Z','+00:00'))
    if at.tzinfo is None:raise ValueError('timezone_required')
    return at.astimezone(timezone.utc)


def num(value):
    if isinstance(value,bool) or value is None:raise ValueError('number_required')
    try:value=D(str(value))
    except InvalidOperation:raise ValueError('number_required')
    if not value.is_finite():raise ValueError('finite_number_required')
    return value


def compare_schedule(provider,espn,market,clob):
    if provider.get('id')!=EVENT or provider.get('sport_key')!='basketball_nba':raise ValueError('provider_event_identity')
    if provider.get('home_team')!=FULL_NAMES['Grizzlies'] or provider.get('away_team')!=FULL_NAMES['Warriors']:
        raise ValueError('provider_home_away_identity')
    if espn.get('id')!=ESPN_EVENT or len(espn.get('competitions',[]))!=1:raise ValueError('espn_event_identity')
    competition=espn['competitions'][0]
    roles={c['homeAway']:c['team']['displayName'] for c in competition['competitors']}
    if len(competition['competitors'])!=2 or roles!={'home':FULL_NAMES['Grizzlies'],'away':FULL_NAMES['Warriors']}:
        raise ValueError('espn_home_away_identity')
    if market.get('conditionId')!=CONDITION or clob.get('c')!=CONDITION:raise ValueError('polymarket_identity')
    times=dict(gamma=utc(market['gameStartTime']),clob=utc(clob['gst']),espn=utc(espn['date']),competition=utc(competition['date']))
    if len(set(times.values()))!=1:raise ValueError('canonical_schedule_sources_disagree')
    canonical=times['gamma'];provider_time=utc(provider['commence_time'])
    delta=(provider_time-canonical).total_seconds()
    if provider_time.date()!=canonical.date():raise ValueError('event_utc_dates_differ')
    return dict(identity_candidate=True,manual_research_mapping_only=True,
        schedule_sources={k:v.isoformat() for k,v in times.items()},provider_start=provider_time.isoformat(),
        difference_seconds=str(D(str(delta))),schedule_exact_match=delta==0,
        automatic_schedule_join=delta==0,
        discrepancy_cause=None,actual_tipoff_observed=False,
        note='No tolerance was added; equivalent timezone formatting is normalized, unresolved differences remain visible.')


def quote_review(provider,market,clob,books,quantity='10'):
    names=json.loads(market['outcomes']) if isinstance(market['outcomes'],str) else market['outcomes']
    tokens=json.loads(market['clobTokenIds']) if isinstance(market['clobTokenIds'],str) else market['clobTokenIds']
    if len(names)!=2 or set(names)!=set(FULL_NAMES) or len(tokens)!=2 or len(set(tokens))!=2:raise ValueError('outcome_token_mapping')
    mapping=dict(zip(names,tokens))
    if {t['o']:t['t'] for t in clob['t']}!=mapping:raise ValueError('clob_token_mapping_mismatch')
    if len(books)!=2 or {b['asset_id'] for b in books}!=set(tokens) or any(b.get('market')!=CONDITION for b in books):raise ValueError('book_identity')
    fd=clob.get('fd',{});fs=market.get('feeSchedule',{})
    if fd.get('r') is None or num(fd['r'])!=num(fs.get('rate')) or fd.get('e')!=1 or fs.get('exponent')!=1 or fd.get('to') is not True or fs.get('takerOnly') is not True:
        raise ValueError('fee_evidence_mismatch_or_unknown')
    rate=num(fd['r']);q=num(quantity)
    if not 0<=rate<=1 or q<=0:raise ValueError('rate_or_quantity')
    matches=[m for b in provider['bookmakers'] if b.get('key')=='draftkings' for m in b.get('markets',[]) if m.get('key')=='h2h']
    if len(matches)!=1 or len(matches[0]['outcomes'])!=2:raise ValueError('unique_h2h_line_required')
    odds={o['name']:num(o['price']) for o in matches[0]['outcomes']}
    if set(odds)!=set(FULL_NAMES.values()) or any(x<=1 for x in odds.values()):raise ValueError('decimal_odds_identity_or_value')
    raw={name:1/value for name,value in odds.items()};total=sum(raw.values());fair={name:value/total for name,value in raw.items()}
    by_token={b['asset_id']:b for b in books};legs=[]
    for name in names:
        book=by_token[mapping[name]]
        asks=sorted((num(x['price']),num(x['size'])) for x in book['asks'])
        bids=sorted(((num(x['price']),num(x['size'])) for x in book['bids']),reverse=True)
        tick=num(book['tick_size']);minimum=num(book['min_order_size'])
        if not asks or not bids or q<minimum or tick<=0 or any(not 0<p<1 or size<0 or p%tick for p,size in asks+bids):raise ValueError('book_levels_tick_or_minimum')
        asks=[(p,size) for p,size in asks if size>0];bids=[(p,size) for p,size in bids if size>0]
        if not asks or not bids:raise ValueError('empty_actionable_book')
        quote=bids[0][0]+tick
        if not 0<quote<1:raise ValueError('quote_out_of_range')
        left=q;gross=fee=D(0)
        for price,size in asks:
            if price>quote:break
            take=min(left,size);gross+=take*price
            fee+=(take*rate*price*(1-price)).quantize(D('.00001'),rounding=ROUND_HALF_UP)
            left-=take
            if not left:break
        model_fair=fair[FULL_NAMES[name]]
        expected=None if left else model_fair*q-gross-fee
        resting=bids[0][0]
        legs.append(dict(outcome=name,token=mapping[name],quantity=str(q),fair_from_proportional_devig=str(model_fair),
            proposed_bid_plus_tick=str(quote),best_bid=str(resting),best_ask=str(asks[0][0]),
            crosses_ask=quote>=asks[0][0],unfilled_depth=str(left),gross=str(gross),fee_model=str(fee),
            expected_net_if_taker_filled=None if expected is None else str(expected),
            passes_positive_net=None if expected is None else expected>0,
            resting_best_bid_sensitivity=dict(price=str(resting),post_only_does_not_cross_in_saved_book=resting<asks[0][0],
                expected_net_if_maker_filled_at_zero_fee=str(q*(model_fair-resting)),
                actual_fill_verified=False,queue_and_adverse_selection_measured=False)))
    pair_complete=all(num(x['unfilled_depth'])==0 for x in legs)
    cost=sum(num(x['gross'])+num(x['fee_model']) for x in legs)
    return dict(legs=legs,probability_calibration_verified=False,model='proportional_de_vig_not_true_probability_proof',
        pair_complete_depth=pair_complete,pair_cost=str(cost),pair_pnl_if_complete=None if not pair_complete else str(q-cost),
        economic_policy='expected net strictly >0 after costs; former .05 edge cutoff not used',
        maker_sensitivity_is_different_unfilled_quote=True,live_admitted=False)


def find_events(value):
    rows=[]
    if isinstance(value,dict):
        if value.get('id')==EVENT and 'commence_time' in value:rows.append(value)
        for v in value.values():rows.extend(find_events(v))
    elif isinstance(value,list):
        for v in value:rows.extend(find_events(v))
    return rows


def main():
    FOLDER.mkdir(parents=True,exist_ok=True)
    paths={n:SOURCE/n for n in ('matched_1795076833.json','oddsapi_access.json','espn.json','clarifications.json')}
    data={n:json.loads(p.read_text(encoding='utf8'),parse_float=D) for n,p in paths.items()}
    probe=data['matched_1795076833.json']['probe'];calls=probe['calls']
    events=find_events(data['matched_1795076833.json']);prior=find_events(data['oddsapi_access.json'])
    assert len(events)==len(prior)==1
    provider=events[0];market=next(m for c in calls if isinstance(c['response'],list) for e in c['response'] if isinstance(e,dict)
        for m in e.get('markets',[]) if m.get('conditionId')==CONDITION)
    clob=next(c['response'] for c in calls if isinstance(c['response'],dict) and c['response'].get('c')==CONDITION)
    books=next(c['response'] for c in calls if isinstance(c['response'],list) and c['response'] and 'asset_id' in c['response'][0])
    espn=next(e for e in data['espn.json']['events'] if e['id']==ESPN_EVENT)
    schedule=compare_schedule(provider,espn,market,clob);quotes=quote_review(provider,market,clob,books)
    odds_call=next(c for c in calls if isinstance(c['response'],dict) and c['response'].get('id')==EVENT)
    line=next(m for b in provider['bookmakers'] if b['key']=='draftkings' for m in b['markets'] if m['key']=='h2h')
    age=D(odds_call['received_ms'])-D(str(utc(line['last_update']).timestamp()))*1000
    result=dict(mode='saved_polymm_schedule_and_net_review',schedule=schedule,quotes=quotes,
        prior_provider_start=prior[0]['commence_time'],provider_start_repeated_unchanged=prior[0]['commence_time']==provider['commence_time'],
        line_timestamp_age_ms=str(age),line_timestamp_is_not_verified_bookmaker_publication=True,
        source_sha256={n:hashlib.sha256(p.read_bytes()).hexdigest() for n,p in paths.items()},
        new_provider_requests=0,new_paid_credits_used=0,actual_http_calls=0,actual_orders=0,live_admitted=False)
    assert schedule['difference_seconds']=='600.0' and quotes['pair_pnl_if_complete']=='-0.28995'
    assert all(not leg['passes_positive_net'] for leg in quotes['legs'])
    (FOLDER/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print('UTC delta',schedule['difference_seconds'],'cause unproved; ordinary pair',quotes['pair_pnl_if_complete'],'new credits0')
    for leg in quotes['legs']:print(leg['outcome'],leg['expected_net_if_taker_filled'],leg['resting_best_bid_sensitivity']['expected_net_if_maker_filled_at_zero_fee'])


if __name__=='__main__':main()
