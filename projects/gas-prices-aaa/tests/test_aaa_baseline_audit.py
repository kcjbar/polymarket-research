from copy import deepcopy
from datetime import date,datetime,timezone
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import audit_aaa_baselines as audit

REAL_RULE_HASH=audit.RULE_HASH
FIXTURE_RULE='SYNTHETIC offline rule profile'


def fixture():
    html=b'Price as of 11/17/26 <td>Current Avg.</td><td>$3.7818</td><td>Yesterday Avg.</td><td>$3.8118</td>'
    at=datetime(2026,11,17,19,12,28,tzinfo=timezone.utc);ms=int(at.timestamp()*1000)
    s=dict(kind='technical_baseline',condition=audit.CONDITION,qualified_rule_observation=False,
        market=dict(conditionId=audit.CONDITION,question='Will US gas hit $4.40 (High) in November?',description=FIXTURE_RULE,
            outcomes='["Yes","No"]',clobTokenIds='["1","2"]'),
        requests=[dict(url='https://gasprices.aaa.com/',sent_ms=ms-100,received_ms=ms,http=200,sha256=hashlib.sha256(html).hexdigest()),
            dict(url='https://clob.polymarket.com/books',sent_ms=ms+10,received_ms=ms+100,http=200)],
        source=dict(price_as_of='11/17/26',regular_usd='3.7818',yesterday_regular_usd='3.8118',observed_utc=at.isoformat(),date_is_today_et=True),
        books=[dict(asset_id='1',market=audit.CONDITION,asks=[dict(price='.013',size='10')],bids=[dict(price='.004',size='10')]),
            dict(asset_id='2',market=audit.CONDITION,asks=[dict(price='.996',size='10')],bids=[dict(price='.987',size='10')])])
    return s,html


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.patcher=patch.object(audit,'RULE_HASH',hashlib.sha256(FIXTURE_RULE.encode()).hexdigest());self.patcher.start()
    def tearDown(self):self.patcher.stop()

    def test_valid_baseline_is_not_qualified_rule_observation(self):
        s,h=fixture();r=audit.review(s,h)
        self.assertTrue(r['technical_baseline_integrity']);self.assertFalse(r['qualified_rule_observation'])
        self.assertFalse(r['locked_no']);self.assertIsNone(r['expected_net'])
    def test_html_hash_mismatch_rejected(self):
        s,h=fixture()
        with self.assertRaisesRegex(ValueError,'hash'):audit.review(s,h+b'changed')
    def test_html_metadata_date_and_price_mismatch_rejected(self):
        for field,value in [('price_as_of','11/18/26'),('regular_usd','3.7819')]:
            s,h=fixture();s['source'][field]=value
            with self.assertRaisesRegex(ValueError,'metadata_fields'):audit.review(s,h)
    def test_book_before_source_and_reversed_clock_rejected(self):
        s,h=fixture();s['requests'][1]['sent_ms']=s['requests'][0]['received_ms']-1
        with self.assertRaisesRegex(ValueError,'clock_or_sequence'):audit.review(s,h)
    def test_wrong_market_and_rule_version_rejected(self):
        s,h=fixture();s['condition']='different'
        with self.assertRaises(ValueError):audit.review(s,h)
        s,h=fixture();s['market']['description']+='new'
        with self.assertRaisesRegex(ValueError,'rule_version'):audit.review(s,h)
    def test_duplicate_and_foreign_book_token_rejected(self):
        for token in ('1','3'):
            s,h=fixture();s['books'][1]['asset_id']=token
            with self.assertRaises(ValueError):audit.review(s,h)
    def test_reversed_book_order_uses_asset_id(self):
        s,h=fixture();s['books'].reverse();r=audit.review(s,h)
        self.assertFalse(r['wire_book_order_matches_outcomes'])
        self.assertEqual(r['books_by_outcome']['Yes']['best_ask'],'0.013')
        self.assertEqual(r['books_by_outcome']['No']['best_ask'],'0.996')
    def test_matching_yesterday_is_not_previous_rule_proof(self):
        s,h=fixture();previous=dict(condition=audit.CONDITION,source=dict(price_as_of='11/16/26',regular_usd='3.8118'),qualified_rule_observation=True)
        r=audit.review(s,h,previous)
        self.assertTrue(r['yesterday_matches_previous_saved_baseline']);self.assertFalse(r['previous_rule_observation_proved'])
    def test_optimistic_stored_flag_cannot_promote_baseline(self):
        s,h=fixture();s['qualified_rule_observation']=True
        self.assertFalse(audit.review(s,h)['qualified_rule_observation'])
    def test_four_decimal_price_above_strike_is_not_locked_yes_without_rule_proof(self):
        s,h=fixture();h=h.replace(b'3.7818',b'4.4000');s['source']['regular_usd']='4.4000'
        s['requests'][0]['sha256']=hashlib.sha256(h).hexdigest();r=audit.review(s,h)
        self.assertEqual(r['source_fields']['regular_usd'],'4.4000');self.assertTrue(r['price_meets_4_40']);self.assertFalse(r['locked_yes'])
    def test_new_york_boundary_handles_winter_and_summer(self):
        self.assertEqual(audit.boundary_utc(date(2026,11,17)).hour,15)
        self.assertEqual(audit.boundary_utc(date(2026,6,17)).hour,14)
    def test_zero_size_ask_is_not_actionable_top_level(self):
        s,h=fixture();s['books'][0]['asks'].append(dict(price='.001',size='0'))
        self.assertEqual(audit.review(s,h)['books_by_outcome']['Yes']['best_ask'],'0.013')
    def test_failed_capture_rejected(self):
        s,h=fixture();s['error']=dict(type='ZoneInfoNotFoundError')
        with self.assertRaisesRegex(ValueError,'successful'):audit.review(s,h)
    def test_actual_two_saved_baselines_and_yesterday_chain(self):
        root=Path(__file__).resolve().parents[1];previous=None;rows=[]
        with patch.object(audit,'RULE_HASH',REAL_RULE_HASH):
            for f in ('reports/2026-11-17/aaa_snapshot/20261117T191227Z.json','reports/2026-11-19/aaa_snapshot/20261119T053612Z.json'):
                if not (root/f).is_file() or not (root/f).with_suffix('.html').is_file():
                    self.skipTest('Original provider snapshots are not bundled')
                p=root/f;s=json.loads(p.read_text(encoding='utf8'));r=audit.review(s,p.with_suffix('.html').read_bytes(),previous)
                rows.append(r);previous=s
        self.assertEqual([r['source_fields']['regular_usd'] for r in rows],['3.7818','3.7502'])
        self.assertTrue(rows[1]['yesterday_matches_previous_saved_baseline'])
        self.assertFalse(rows[1]['observed_on_source_date']);self.assertFalse(any(r['qualified_rule_observation'] for r in rows))


if __name__=='__main__':unittest.main()
