"""Offline source/hash/time/token audit. Technical baselines cannot prove a boundary."""
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo
from aaa_boundary_capture import parse_source,verify_books,CONDITION

ROOT=Path(__file__).resolve().parents[1]
FOLDER=ROOT/'reports/2026-11-20/aaa_baseline_audit'
RULE_HASH='0c6de41be8881d453973c22969c25f3b61b4d813274c323d5a3683416cc24290'


def boundary_utc(day):
    return datetime.combine(day,datetime.min.time()).replace(hour=10,tzinfo=ZoneInfo('America/New_York')).astimezone(timezone.utc)


def review(snapshot,html,previous=None):
    if snapshot.get('kind')!='technical_baseline' or snapshot.get('error'):raise ValueError('successful_technical_baseline_required')
    m=snapshot['market']
    if snapshot.get('condition')!=CONDITION or m.get('conditionId')!=CONDITION:raise ValueError('market_identity_mismatch')
    rule_hash=hashlib.sha256(m['description'].encode()).hexdigest()
    if rule_hash!=RULE_HASH:raise ValueError('rule_version_requires_separate_review')
    strike=re.search(r'\$(\d+(?:\.\d+)?)\s*\(High\)',m.get('question',''))
    if not strike or Decimal(strike[1])!=Decimal('4.40'):raise ValueError('market_question_threshold_mismatch')
    source_calls=[r for r in snapshot['requests'] if r['url']=='https://gasprices.aaa.com/']
    book_calls=[r for r in snapshot['requests'] if r['url']=='https://clob.polymarket.com/books']
    if len(source_calls)!=1 or len(book_calls)!=1:raise ValueError('unique_source_book_requests_required')
    source_call,book_call=source_calls[0],book_calls[0]
    if source_call.get('http')!=200 or hashlib.sha256(html).hexdigest()!=source_call.get('sha256'):
        raise ValueError('source_html_hash_or_http_mismatch')
    if book_call.get('http')!=200 or not (source_call['sent_ms']<=source_call['received_ms']<=book_call['sent_ms']<=book_call['received_ms']):
        raise ValueError('source_book_clock_or_sequence_mismatch')
    parsed=parse_source(html.decode('utf8',errors='strict'));declared=snapshot['source']
    day=datetime.strptime(declared['price_as_of'],'%m/%d/%y').date()
    if parsed['price_as_of']!=day.isoformat() or any(parsed[k]!=declared[k] for k in ('regular_usd','yesterday_regular_usd')):
        raise ValueError('html_metadata_fields_mismatch')
    observed=datetime.fromtimestamp(source_call['received_ms']/1000,timezone.utc)
    declared_time=datetime.fromisoformat(declared['observed_utc'])
    if declared_time.tzinfo is None or abs(declared_time.timestamp()*1000-source_call['received_ms'])>1:
        raise ValueError('observation_time_mismatch')
    et=observed.astimezone(ZoneInfo('America/New_York'))
    if declared.get('date_is_today_et') is not (day==et.date()):raise ValueError('today_flag_mismatch')
    labels=json.loads(m['outcomes']) if isinstance(m['outcomes'],str) else m['outcomes']
    tokens=json.loads(m['clobTokenIds']) if isinstance(m['clobTokenIds'],str) else m['clobTokenIds']
    if labels!=['Yes','No'] or len(tokens)!=2 or len(set(tokens))!=2 or any(not isinstance(t,str) or not t.isdigit() for t in tokens):
        raise ValueError('outcome_token_mapping_requires_review')
    books=verify_books(snapshot['books'],tokens);by_id={b['asset_id']:b for b in books}
    views={}
    for label,token in zip(labels,tokens):
        b=by_id[token]
        asks=sorted((Decimal(p['price']),Decimal(p['size'])) for p in b['asks'])
        bids=sorted(((Decimal(p['price']),Decimal(p['size'])) for p in b['bids']),reverse=True)
        if any(not p.is_finite() or not q.is_finite() or not 0<p<1 or q<0 for p,q in asks+bids):raise ValueError('invalid_book_level')
        asks=[(p,q) for p,q in asks if q>0];bids=[(p,q) for p,q in bids if q>0]
        views[label]=dict(token=token,best_ask=None if not asks else str(asks[0][0]),best_bid=None if not bids else str(bids[0][0]),
            min_order_size=b.get('min_order_size'),tick_size=b.get('tick_size'))
    prior_match=None
    if previous is not None:
        prev_day=datetime.strptime(previous['source']['price_as_of'],'%m/%d/%y').date()
        prior_match=(previous.get('condition')==CONDITION and prev_day==day-timedelta(days=1)
            and Decimal(previous['source']['regular_usd'])==Decimal(parsed['yesterday_regular_usd']))
    return dict(technical_baseline_integrity=True,html_sha256=hashlib.sha256(html).hexdigest(),rule_sha256=rule_hash,
        source_fields=parsed,observed_utc=observed.isoformat(),observed_et=et.isoformat(),
        boundary_utc=boundary_utc(day).isoformat(),observed_on_source_date=day==et.date(),
        seconds_after_source_day_10_et=str(Decimal(source_call['received_ms'])/1000-Decimal(str(boundary_utc(day).timestamp()))),
        yesterday_matches_previous_saved_baseline=prior_match,previous_rule_observation_proved=False,
        book_request_after_source_received_ms=book_call['sent_ms']-source_call['received_ms'],
        books_by_outcome=views,wire_book_order_matches_outcomes=[b['asset_id'] for b in books]==tokens,
        book_raw_response_hash_reverified=False,
        price_meets_4_40=Decimal(parsed['regular_usd'])>=Decimal('4.40'),
        locked_yes=False,locked_no=False,qualified_rule_observation=False,expected_net=None,
        blockers=['no_verified_10_et_or_first_valid_or_day_end_observation',
            'previous_date_rule_price_not_independently_proved','no_complete_month_path_for_no',
            'no_publication_transition_with_actionable_book_latency','fees_fills_and_additional_costs_unverified'],
        actual_orders=0,live_admitted=False)


def main():
    FOLDER.mkdir(exist_ok=True);baseline_rows=[];inventory=[];previous=None
    files=sorted(p for p in (ROOT/'reports').rglob('*.json') if any(part.lower() in ('aaa_snapshot','aaa_boundary') for part in p.parts))
    for path in files:
        data=json.loads(path.read_text(encoding='utf8'));row=dict(path=str(path.relative_to(ROOT)),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            kind=data.get('kind'),error=data.get('error'),cycles=len(data.get('cycles',[])),qualified=data.get('qualified_rule_observation'))
        inventory.append(row)
        if data.get('kind')=='technical_baseline' and not data.get('error'):
            html=path.with_suffix('.html').read_bytes();checked=review(data,html,previous)
            baseline_rows.append(dict(path=row['path'],**checked));previous=data
    copies=[]
    archive=Path('research-data/data/audit/git-push-unblock/20261117T193921Z/handoff/non_rewards/reviews')
    originals={Path(r['path']).name:ROOT/r['path'] for r in inventory}
    if archive.exists():
        for path in archive.rglob('*.json'):
            if path.name not in originals:continue
            original=originals[path.name]
            a=json.loads(path.read_text(encoding='utf-8-sig'));b=json.loads(original.read_text(encoding='utf-8-sig'))
            copies.append(dict(path=str(path),same_json_as_original=a==b,new_observation=False if a==b else None))
    result=dict(mode='offline_AAA_saved_baseline_audit',inventory=inventory,baselines=baseline_rows,archive_copies=copies,
        baseline_count=len(baseline_rows),qualified_observations=0,actual_http_calls=0,actual_orders=0,
        expected_net=None,live_admitted=False)
    assert len(baseline_rows)==2 and all(r['technical_baseline_integrity'] for r in baseline_rows)
    (FOLDER/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print('2 technical baselines integrity PASS; qualified observations0; archive copies',len(copies))
    for row in baseline_rows:print(row['source_fields'],row['observed_et'],row['wire_book_order_matches_outcomes'])


if __name__=='__main__':main()
