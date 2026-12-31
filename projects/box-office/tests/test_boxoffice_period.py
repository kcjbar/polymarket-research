from copy import deepcopy
from pathlib import Path
import sys,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from boxoffice_period import page_period,validate_source_period
from boxoffice_candidate_handler import evaluate,fingerprint
from test_boxoffice_candidate_handler import candidate,NOW

class PeriodTests(unittest.TestCase):
    def test_exact_heading(self):
        self.assertEqual(page_period('<h4>November 27-29, 2026</h4>'),dict(start='2026-11-27',end='2026-11-29'))
    def test_holidays_and_missing_heading(self):
        for body in ['<h4>November 25-29, 2026</h4>','<h4>November 26-29, 2026</h4>','Week 2','<h4>November 20-22, 2026</h4><h4>November 27-29, 2026</h4>']:
            with self.assertRaises(ValueError):page_period(body)
    def test_ordinal_week_two_cannot_replace_dates(self):
        c=candidate();c['source_observation'].update(start='2026-11-13',end='2026-11-15',week=2)
        self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')
    def test_missing_dates_cannot_borrow_market_enddate(self):
        c=candidate();c['source_observation'].pop('start');c['endDate']='2026-11-22T12:00:00Z'
        self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')
    def test_estimate_or_unknown_is_not_guaranteed(self):
        for status in (True,None):
            c=candidate();c['source_observation']['is_estimate']=status
            p=c['evidence']['probability'];p['body']['method']='guaranteed_by_rules';p['sha256']=fingerprint(p['body'])
            self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')
    def test_final_fallback_is_not_primary_guarantee(self):
        c=candidate();c['source_observation']['is_estimate']=False
        p=c['evidence']['probability'];p['body']['method']='guaranteed_by_rules';p['sha256']=fingerprint(p['body'])
        self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')
        c['source_observation']['source']='TheNumbers'
        self.assertEqual(evaluate(c,NOW)['state'],'READY_PAPER')
    def test_calibrated_estimate_still_requires_exact_film(self):
        c=candidate();self.assertEqual(evaluate(c,NOW)['state'],'READY_PAPER')
        c['source_observation']['film']='other';self.assertEqual(evaluate(c,NOW)['state'],'WAIT_EVIDENCE')

if __name__=='__main__':unittest.main()
