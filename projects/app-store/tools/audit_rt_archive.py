"""Saved RT page/price case. Offline only; no trading or inferred executions."""
from datetime import datetime, timezone
from decimal import Decimal as D
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
BASE = Path('research-data').resolve()
FOLDER = ROOT / 'reports/2026-11-21/rt_archive'
URL = 'https://www.rottentomatoes.com/m/in_the_grey'
MARKET_ID = '2159340'
CONDITION = '0x922e3c5d4a7fa4f2615fb1aeb1b3f70a0fa88b73b32f880c6c5ec7fd1ae51103'
CATALOG = BASE / 'data/endgame/markets/2026-05-17.jsonl.gz'
CATALOG_SHA = '74de82e9dfcf3b7619f74223ca49d6a39133f704fd1548bed1983771122808bd'
HISTORY = BASE / 'data/slow_sources/4341155438283039290460059967766532178308_1779120593.json'
HISTORY_SHA = 'e36f1c3d97bdc634b379e4c482e0ba7f318cdd739a60c313571abfd8f2e9def4'
FIXING = datetime(2026, 5, 18, 14, tzinfo=timezone.utc)  # May18 10:00 EDT, UTC-04.


def checked(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest: raise ValueError('source_hash_mismatch')
    return raw


class Page(HTMLParser):
    def __init__(self):
        super().__init__(); self.scripts = []; self.current = None; self.canonical = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'link' and attrs.get('rel') == 'canonical': self.canonical.append(attrs.get('href'))
        if tag == 'script': self.current = [attrs, '']

    def handle_data(self, text):
        if self.current is not None: self.current[1] += text

    def handle_endtag(self, tag):
        if tag == 'script' and self.current is not None:
            self.scripts.append(self.current); self.current = None


def parse_rating(html):
    page = Page(); page.feed(html)
    if page.canonical != [URL]: raise ValueError('movie_canonical_mismatch')
    cards = [json.loads(s) for a, s in page.scripts if a.get('id') == 'media-scorecard-json']
    movies = [json.loads(s) for a, s in page.scripts if a.get('type') == 'application/ld+json']
    movies = [m for m in movies if isinstance(m, dict) and m.get('@type') == 'Movie']
    if len(cards) != 1 or len(movies) != 1: raise ValueError('unique_scorecard_and_movie_required')
    movie = movies[0]; score = cards[0]['criticsScore']; ld = movie['aggregateRating']
    if movie.get('name') != 'In the Grey' or score.get('title') != 'Tomatometer' or ld.get('name') != 'Tomatometer':
        raise ValueError('critic_metric_identity')
    value = D(str(score['score'])); count = D(str(score['reviewCount']))
    if not value.is_finite() or not 0 <= value <= 100 or not count.is_finite() or count <= 0 or count != count.to_integral_value():
        raise ValueError('invalid_score_or_count')
    if value != D(str(ld['ratingValue'])) or count != D(str(ld['reviewCount'])):
        raise ValueError('jsonld_scorecard_disagree')
    return dict(critic_score=str(value), critic_reviews=int(count), metric='Tomatometer',
        canonical=URL, all_critics_label_explicit='All Critics' in html,
        release_or_date_created_not_rating_time=movie.get('dateCreated'))


def archive_time(receipt):
    stamp = receipt['archive_timestamp_requested']
    url = urlparse(receipt['final_url'])
    if url.scheme != 'https' or url.netloc != 'web.archive.org' or url.path != '/web/' + stamp + 'id_/' + URL:
        raise ValueError('archive_redirect_identity_mismatch')
    expected = datetime.strptime(stamp, '%Y%m%d%H%M%S').replace(tzinfo=timezone.utc)
    if receipt['http_status'] != 200 or parsedate_to_datetime(receipt['headers']['Memento-Datetime']) != expected:
        raise ValueError('archive_memento_time_mismatch')
    return expected


def first_price_after(points, at):
    if at.tzinfo is None: raise ValueError('explicit_timezone_required')
    normalized = []; seen = set()
    for t, p in points:
        price = D(str(p))
        if isinstance(t, bool) or not isinstance(t, int) or t in seen or not price.is_finite() or not 0 <= price <= 1:
            raise ValueError('invalid_or_duplicate_price_point')
        seen.add(t); normalized.append((t, price))
    following = [p for p in sorted(normalized) if p[0] >= at.timestamp()]
    if not following: return None
    t, p = following[0]
    return dict(at_utc=datetime.fromtimestamp(t, timezone.utc).isoformat(), price=str(p),
        lag_seconds=str(D(str(t - at.timestamp()))), price_type='prices-history_unverified_quote_type',
        available_ask=None, executable_size=None, historical_fee=None, actual_fill=False)


def assess(snapshot_at, rating, *, fixing=FIXING):
    if snapshot_at.tzinfo is None or fixing.tzinfo is None: raise ValueError('explicit_timezone_required')
    return dict(snapshot_before_fixing=snapshot_at < fixing,
        hours_until_fixing=str(D(str((fixing - snapshot_at).total_seconds())) / D(3600)),
        below_60_in_snapshot=D(rating['critic_score']) < 60,
        snapshot_exactly_at_fixing=snapshot_at == fixing,
        score_at_fixing_verified=False,  # Default scorecard alone does not prove the rule's selector at fixing.
        probability_of_no_at_fixing=None, expected_net=None, live_admitted=False,
        observation_is_first_publication=False, publication_latency=None)


def main():
    checked(CATALOG, CATALOG_SHA)
    market = json.loads((FOLDER / ('market-' + MARKET_ID + '.json')).read_text(encoding='utf8'))
    # Verify extracted metadata against the original archive, not a hand-edited copy.
    import gzip
    with gzip.open(CATALOG, 'rt', encoding='utf8') as f:
        originals = [json.loads(line) for line in f if '"' + MARKET_ID + '"' in line]
    assert market in originals and market['conditionId'] == CONDITION
    description = market['description']
    assert '“All Critics”' in description and '10:00 AM ET on May 18, 2026' in description
    assert 'May 22, 2026, 11:59 PM ET' in description
    tokens = dict(zip(json.loads(market['outcomes']), json.loads(market['clobTokenIds'])))
    assert set(tokens) == {'Yes', 'No'} and HISTORY.name.startswith(tokens['No'][:40] + '_')
    points = json.loads(checked(HISTORY, HISTORY_SHA))
    snapshots = []
    for stamp in ('20260515231417', '20260518051259'):
        receipt = json.loads((FOLDER / ('receipt-' + stamp + '.json')).read_text())
        checked(FOLDER / ('rt-' + stamp + '.response.gz'), receipt['wire_sha256'])
        html = checked(FOLDER / ('rt-' + stamp + '.html'), receipt['decoded_sha256']).decode('utf8')
        at = archive_time(receipt); rating = parse_rating(html)
        snapshots.append(dict(archive_at=at.isoformat(), receipt=receipt, rating=rating,
            assessment=assess(at, rating), next_price=first_price_after(points, at)))
    sorted_points = sorted(points)
    legacy_t1 = next(t for i, (t, p) in enumerate(sorted_points) if p >= .9 and all(q >= .8 for _, q in sorted_points[i:]))
    result = dict(version='rt-archive.1', selection='First RT example in old frozen log, already winner-selected; evidence availability audit only.',
        market_id=MARKET_ID, condition=CONDITION, rules=description, tokens=tokens,
        catalog_sha256=CATALOG_SHA, history_sha256=HISTORY_SHA, history_points=len(points),
        history_identity_proof='NO token prefix40 plus closing-time filename; original full-token HTTP receipt absent.',
        catalog_filename_is_not_capture_time=True, fixing_utc=FIXING.isoformat(),
        market_end_date_field=market['endDate'], no_minimum_review_count_in_saved_rules=True,
        legacy_t1_utc=datetime.fromtimestamp(legacy_t1, timezone.utc).isoformat(), legacy_t1_uses_future_prices=True,
        snapshots=snapshots, first_price_after_fixing=first_price_after(points, FIXING),
        primary_score_at_fixing=None, executable_ask=None, net_after_costs=None, realized_pnl=None,
        historical_ready_entry=False, source_retrieval_http_calls=3, web_search_calls=1,
        replay_http_calls=0, actual_orders=0, paid_credits_used=0)
    (FOLDER / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(json.dumps({k: v for k, v in result.items() if k not in ('rules', 'tokens', 'snapshots')}, ensure_ascii=False))


if __name__ == '__main__': main()
