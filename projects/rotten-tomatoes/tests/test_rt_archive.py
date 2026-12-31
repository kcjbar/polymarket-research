from datetime import datetime, timezone, timedelta
from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from audit_rt_archive import URL, FIXING, parse_rating, archive_time, first_price_after, assess


def html(score='48', reviews=27, *, audience='85', ld_score=None, title='Tomatometer', canonical=URL):
    card = dict(criticsScore=dict(score=score, reviewCount=reviews, title=title), audienceScore=dict(score=audience))
    ld = dict(**{'@type': 'Movie'}, name='In the Grey', dateCreated='2026-05-15', aggregateRating=dict(
        name='Tomatometer', ratingValue=score if ld_score is None else ld_score, reviewCount=reviews))
    return (f'<link rel="canonical" href="{canonical}"><script type="application/ld+json">' + json.dumps(ld) +
        '</script><script id="media-scorecard-json">' + json.dumps(card) + '</script>')


def receipt():
    stamp = '20260515231417'
    return dict(archive_timestamp_requested=stamp, http_status=200,
        final_url='https://web.archive.org/web/' + stamp + 'id_/' + URL,
        headers={'Memento-Datetime': 'Fri, 15 May 2026 23:14:17 GMT'})


class RtArchiveTests(unittest.TestCase):
    def test_critics_not_audience_or_average(self):
        r = parse_rating(html())
        self.assertEqual(r['critic_score'], '48'); self.assertEqual(r['critic_reviews'], 27)

    def test_date_created_not_publication_time(self):
        r = parse_rating(html()); self.assertEqual(r['release_or_date_created_not_rating_time'], '2026-05-15')
        self.assertNotIn('published_at', r)

    def test_wrong_film_rejected(self):
        with self.assertRaises(ValueError): parse_rating(html(canonical=URL + '_2'))

    def test_different_metrics_rejected(self):
        with self.assertRaises(ValueError): parse_rating(html(title='Popcornmeter'))

    def test_disagreeing_embedded_scores_rejected(self):
        with self.assertRaises(ValueError): parse_rating(html(ld_score='53'))

    def test_bad_values_rejected(self):
        for score in ('NaN', 'Infinity', '101', '-1'):
            with self.subTest(score=score), self.assertRaises(ValueError): parse_rating(html(score=score))
        with self.assertRaises(ValueError): parse_rating(html(reviews=0))

    def test_multiple_scorecards_rejected(self):
        with self.assertRaises(ValueError): parse_rating(html() + '<script id="media-scorecard-json">{}</script>')

    def test_archive_capture_time(self):
        at = archive_time(receipt())
        self.assertEqual(at, datetime(2026, 5, 15, 23, 14, 17, tzinfo=timezone.utc))

    def test_redirect_to_later_page_rejected(self):
        r = receipt(); r['final_url'] = r['final_url'].replace('20260515231417', '20260518051259')
        with self.assertRaises(ValueError): archive_time(r)

    def test_memento_disagreement_rejected(self):
        r = receipt(); r['headers']['Memento-Datetime'] = 'Mon, 18 May 2026 05:12:59 GMT'
        with self.assertRaises(ValueError): archive_time(r)

    def test_first_following_price_not_nearest_earlier(self):
        at = datetime.fromtimestamp(100, timezone.utc)
        r = first_price_after([[99, .5], [155, .895], [200, .99]], at)
        self.assertEqual(r['price'], '0.895'); self.assertEqual(r['lag_seconds'], '55.0')
        self.assertIsNone(r['available_ask']); self.assertFalse(r['actual_fill'])

    def test_no_later_price_no_fill(self):
        self.assertIsNone(first_price_after([[90, .5]], datetime.fromtimestamp(100, timezone.utc)))

    def test_duplicate_or_invalid_price_rejected(self):
        for rows in ([[100, .5], [100, .6]], [[100, 'NaN']], [[100, 1.1]]):
            with self.assertRaises(ValueError): first_price_after(rows, FIXING)

    def test_timezone_required(self):
        with self.assertRaises(ValueError): first_price_after([], datetime(2026, 5, 15))

    def test_early_low_score_not_guaranteed_no(self):
        r = assess(FIXING - timedelta(hours=9), parse_rating(html()))
        self.assertTrue(r['below_60_in_snapshot']); self.assertTrue(r['snapshot_before_fixing'])
        self.assertFalse(r['score_at_fixing_verified']); self.assertIsNone(r['probability_of_no_at_fixing'])
        self.assertIsNone(r['expected_net']); self.assertFalse(r['live_admitted'])

    def test_post_fixing_snapshot_not_backdated(self):
        r = assess(FIXING + timedelta(seconds=1), parse_rating(html()))
        self.assertFalse(r['snapshot_before_fixing']); self.assertFalse(r['score_at_fixing_verified'])


if __name__ == '__main__': unittest.main()
