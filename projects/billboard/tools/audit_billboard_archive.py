"""Offline audit: a dated URL/HTTP200 without chart content is not a result."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import gzip
import hashlib
import json
from pathlib import Path
from audit_rt_archive import Page, first_price_after

ROOT = Path(__file__).resolve().parents[1]
BASE = Path('research-data').resolve()
FOLDER = ROOT / 'reports/2026-11-21/billboard_archive'
MARKET = '2007917'
CONDITION = '0x46f5e45eeceee5858819542b423ed2df8084ecc6216d97701e377c2e3dc4bc9f'
CATALOG = BASE / 'data/endgame/markets/2026-05-01.jsonl.gz'
CATALOG_SHA = '5a32b701d985e7aec48104b0da7cdb1d5c4b0e024aa40e30731e6965ff1dcb26'
HISTORY = BASE / 'data/slow_sources/1195658860221997691495893638946744155279_1777325814.json'
HISTORY_SHA = '86becabcd246de9769cbbe3a4b80efd56d58fa9271421000225602dad298b3aa'
WIRE_SHA = 'b348f2fc8264cf7851e31c6665339784549d5b89f9a460a08d5d691d274962a2'
HTML_SHA = '52fb26f908f3920ae02a8d50b72c95ebe16910c97b91d11fd698f985b6361896'


def checked(path, expected):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected: raise ValueError('saved_source_changed')
    return raw


def main():
    checked(CATALOG, CATALOG_SHA)
    selection = json.loads((FOLDER / 'selection.json').read_text(encoding='utf8'))
    index = json.loads((FOLDER / 'catalog_index.json').read_text(encoding='utf8'))
    assert selection['catalog_files_scanned'] == len(index['files']) == 181
    assert selection['unique_markets'] == len(index['markets']) == 199
    assert min(index['markets'], key=lambda m: int(m['id']))['id'] == MARKET
    market = json.loads((FOLDER / ('market-' + MARKET + '.json')).read_text(encoding='utf8'))
    with gzip.open(CATALOG, 'rt', encoding='utf8') as stream:
        originals = [json.loads(line) for line in stream if '"' + MARKET + '"' in line]
    assert market in originals and market == selection['market'] and market['conditionId'] == CONDITION
    assert all(text in market['description'] for text in ('each Tuesday', 'Week of May 2, 2026',
        'as soon as the relevant chart is published', '14 calendar days', '“Other”'))
    tokens = dict(zip(json.loads(market['outcomes']), json.loads(market['clobTokenIds'])))
    assert set(tokens) == {'Yes', 'No'} and HISTORY.name.startswith(tokens['No'][:40] + '_')
    points = json.loads(checked(HISTORY, HISTORY_SHA))
    assert len(points) == 5756
    raw = checked(FOLDER / 'chart.response.bin', WIRE_SHA)
    html = checked(FOLDER / 'chart.html', HTML_SHA)
    assert gzip.decompress(raw) == html
    receipt = json.loads((FOLDER / 'chart_receipt.json').read_text())
    at = datetime(2026, 4, 27, 1, 26, 44, tzinfo=timezone.utc)
    assert receipt['status'] == 200 and parsedate_to_datetime(receipt['headers']['Memento-Datetime']) == at
    assert receipt['final_url'] == 'https://web.archive.org/web/20260427012644id_/https://www.billboard.com/charts/hot-100/2026-05-02/'
    page = Page(); text = html.decode('utf8'); page.feed(text)
    assert page.canonical == ['https://www.billboard.com/charts/hot-100/']
    assert '2026-05-02' not in text and 'Drop Dead' not in text and "Choosin" not in text
    articles = [json.loads(s) for a, s in page.scripts if a.get('type') == 'application/ld+json']
    article = next(a for a in articles if a.get('@type') == 'NewsArticle')
    assert article['datePublished'] == '2013-01-02T14:48:25+00:00'
    canada = json.loads((FOLDER / 'cdx_canada.json').read_text())
    assert canada['status'] == 200 and json.loads(canada['body']) == []
    ordered = sorted(points)
    first = datetime.fromtimestamp(ordered[0][0], timezone.utc)
    last = datetime.fromtimestamp(ordered[-1][0], timezone.utc)
    result = dict(version='billboard-archive.1', market_id=MARKET, condition=CONDITION, tokens=tokens,
        selection='Minimum numeric id in199 legacy-pattern markets, all181 saved files; no volume/outcome/price filters.',
        catalog_sha256=CATALOG_SHA, catalog_filename_is_not_observation_time=True,
        rules=market['description'], week_label='2026-05-02', week_label_is_not_publication_time=True,
        publication_time=None, expected_release_weekday_in_rules='Tuesday', fallback='Other after14 calendar days, not automatic NO',
        capture_at=at.isoformat(), chart_wire_sha256=WIRE_SHA, chart_html_sha256=HTML_SHA,
        captured_canonical=page.canonical[0], generic_page_date_published=article['datePublished'],
        chart_week_in_body_verified=False, ranked_songs_in_body_verified=False, dated_snapshot_qualifies=False,
        current_licensed_chart_note=json.loads((FOLDER / 'web_evidence_note.json').read_text(encoding='utf8'))['licensed_current_page'],
        history_sha256=HISTORY_SHA, history_points=len(points), history_side='No',
        history_first=first.isoformat(), history_last=last.isoformat(),
        history_price_min=str(min(p for t, p in points)), history_price_max=str(max(p for t, p in points)),
        price_after_nonqualifying_capture=first_price_after(points, at), price_after_verified_publication=None,
        reaction_latency=None, available_ask=None, depth=None, historical_fee=None,
        expected_net=None, realized_pnl=None, historical_ready_entry=False,
        direct_http_calls=3, web_tool_calls=5, replay_http_calls=0, paid_credits_used=0, actual_orders=0)
    (FOLDER / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(json.dumps({k: v for k, v in result.items() if k not in ('rules', 'tokens', 'current_licensed_chart_note')}, ensure_ascii=False))


if __name__ == '__main__': main()
