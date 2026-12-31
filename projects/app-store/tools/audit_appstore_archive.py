"""Offline evidence audit of one fixed App Store case; no strategy or network."""
from datetime import datetime, timezone
from decimal import Decimal as D
import gzip
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from audit_rt_archive import first_price_after

ROOT = Path(__file__).resolve().parents[1]
BASE = Path('research-data').resolve()
FOLDER = ROOT / 'reports/2026-11-21/appstore_archive'
CATALOG = BASE / 'data/endgame/markets/2026-04-30.jsonl.gz'
CATALOG_SHA = '5975bd50d4a04ba8d46fcbc3e8ad1d5c0b285c06e09f32c14025ffa4a3b0ca84'
HISTORY = BASE / 'data/slow_sources/3247937266119144077966986623457411913208_1777666992.json'
HISTORY_SHA = '43bdafb01e7be715c885481f829143301b7d893c52c0ac056db043404b41e53a'
MARKET = '2107228'
CONDITION = '0x66a5a159f70576b424eb6511df4aaa6326b45da2d5951af9c405afaa035070ee'
FIXING = datetime(2026, 5, 1, 16, tzinfo=timezone.utc)  # May1 12:00 EDT, UTC-04.
CDX_PATTERNS = dict(cdx_access='apps.apple.com/us/charts/iphone',
    cdx_family='apps.apple.com/us/charts/iphone*', cdx_rss='itunes.apple.com/us/rss/topfreeapplications/*')


def checked(path, expected):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected: raise ValueError('saved_source_changed')
    return raw


def main():
    checked(CATALOG, CATALOG_SHA)
    market = json.loads((FOLDER / ('market-' + MARKET + '.json')).read_text(encoding='utf8'))
    with gzip.open(CATALOG, 'rt', encoding='utf8') as stream:
        original = [json.loads(line) for line in stream if '"' + MARKET + '"' in line]
    assert len(original) == 1 and market == original[0] and market['conditionId'] == CONDITION
    rules = market['description']
    assert all(text in rules for text in ('United States', 'iPhone', 'overall Top Charts', '"Free Apps"',
        '12:00 PM ET', 'https://apps.apple.com/us/charts/iphone'))
    assert market['question'] == 'Will ChatGPT be #1 Free App in the US Apple App Store on May 1?'
    tokens = dict(zip(json.loads(market['outcomes']), json.loads(market['clobTokenIds'])))
    assert set(tokens) == {'Yes', 'No'} and HISTORY.name.startswith(tokens['Yes'][:40] + '_')
    points = json.loads(checked(HISTORY, HISTORY_SHA))
    following = first_price_after(points, FIXING)
    assert len(points) == 4138 and following['at_utc'] == '2026-05-01T16:00:06+00:00' and following['price'] == '0.9985'
    queries = {}
    for name, pattern in CDX_PATTERNS.items():
        path = FOLDER / (name + '.json'); raw = path.read_bytes(); saved = json.loads(raw)
        request = urlparse(saved['url']); args = parse_qs(request.query)
        assert request.netloc == 'web.archive.org' and request.path == '/cdx/search/cdx'
        assert args['url'] == [pattern] and args['from'] == ['20260428'] and args['to'] == ['20260501160000']
        assert saved.get('http_status', saved.get('status')) == 200 and saved['attempts'] == 1
        records = json.loads(saved['body'])
        assert records == []
        queries[name] = dict(url=saved['url'], response_sha256=hashlib.sha256(raw).hexdigest(), returned_records=0)
    ordered = sorted(points)
    legacy_t1 = next(t for i, (t, p) in enumerate(ordered) if p >= .9 and all(q >= .8 for _, q in ordered[i:]))
    result = dict(version='appstore-archive.1', selection='First old App Store log example; winner-selected evidence audit, not independent backtest.',
        market_id=MARKET, condition=CONDITION, rules=rules, tokens=tokens,
        catalog_sha256=CATALOG_SHA, catalog_filename_is_not_observation_time=True,
        history_sha256=HISTORY_SHA, history_points=len(points), history_side='Yes',
        history_mapping='Token prefix40 plus closing-time filename; original full-token HTTP receipt absent.',
        fixing_utc=FIXING.isoformat(), end_date_field=market['endDate'],
        required_chart=dict(country='US', device='iPhone', category='overall', kind='Free Apps', rank=1),
        app_identity=dict(name='ChatGPT', apple_id='6448311069', developer='OpenAI',
            current_productivity_rank_is_not_historical_overall_rank=True,
            source='https://apps.apple.com/us/app/chatgpt/id6448311069'),
        cdx_queries=queries, matching_primary_chart_found=False, chart_rank_at_fixing=None,
        cdx_absence_is_not_global_archive_absence=True,
        first_price_after_fixing=following, one_minus_observed_price=str(D(1) - D(following['price'])),
        price_complement_is_not_profit=True,
        legacy_t1_utc=datetime.fromtimestamp(legacy_t1, timezone.utc).isoformat(),
        legacy_t1_uses_future_prices=True, source_publication_time=None, reaction_latency=None,
        ask=None, depth=None, historical_fee=None, probability_of_yes=None,
        expected_net=None, realized_pnl=None, historical_ready_entry=False,
        source_http_calls=3, web_search_calls=1, replay_http_calls=0, actual_orders=0, paid_credits_used=0)
    (FOLDER / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(json.dumps({k: v for k, v in result.items() if k not in ('rules', 'tokens', 'cdx_queries')}, ensure_ascii=False))


if __name__ == '__main__': main()
