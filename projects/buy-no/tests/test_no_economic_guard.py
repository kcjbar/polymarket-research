from copy import deepcopy
from pathlib import Path
import sys,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from no_economic_guard import assess,digest

NOW=2000000
def fixtures(price='0.99',p='0.995',days=60):
    book=dict(origin='direct_NO',condition_id='cond',token='no',asks=[[price,'20']],bids=[['0.1','20']],request_ms=NOW-300,received_ms=NOW-100,server_ms=NOW-200)
    intent=dict(condition_id='cond',event_id='event',no_token='no',yes_token='yes',outcomes={'NO':'no','YES':'yes'},quantity='5',holding_days=days,evidence={})
    common=dict(condition_id='cond',token='no',asof_ms=NOW-1000,expires_ms=NOW+1000)
    bodies=dict(rules=dict(full_text='SYNTHETIC full rules',event_id='event',payout_no='1',collateral='pUSD'),
        venue=dict(tick='.001',min_size='5'),probability=dict(p_no=p,method='calibrated_model',basis='SYNTHETIC declared scenario'),
        fees=dict(unit='pUSD',quantity='5.00',limit=price,book_sha256=digest(book),policy_ref='SYNTHETIC exact fee policy',cap='0'),
        costs=dict(scope='all_applicable_holding_exit_redemption_other_costs',quantity='5.00',holding_days=days,cap='0'))
    for k,v in bodies.items():
        body=dict(common,**v)
        if k=='probability':body['rules_sha256']=intent['evidence']['rules']['sha256']
        intent['evidence'][k]=dict(body=body,sha256=digest(body),received_ms=NOW-500,source_ref='SYNTHETIC:'+k,review_ref='SYNTHETIC:review')
    account=dict(orders_known=True,fills_reconciled=True,entry_paused=False,cash='5',reserved='0',asof_ms=NOW-10)
    return intent,book,account

def repin(i,kind):i['evidence'][kind]['sha256']=digest(i['evidence'][kind]['body'])
def run(i,b,a):return assess(i,b,a,now_ms=NOW)

class NoTests(unittest.TestCase):
    def test_expensive_NO_low_capital_and_low_daily_return_allowed(self):
        i,b,a=fixtures();r=run(i,b,a)
        self.assertTrue(r['paper_admit']);self.assertEqual(r['expected_net'],'0.02500')
        self.assertFalse(r['live_admitted']);self.assertEqual(r['fills_created'],0)
    def test_strict_plus_zero_and_negative_no_epsilon(self):
        for p,allowed in [('0.9900000001',True),('0.99',False),('0.98',False)]:
            self.assertEqual(run(*fixtures(p=p))['paper_admit'],allowed)
    def test_holding_only_is_descriptive(self):
        self.assertEqual(run(*fixtures(days=1))['expected_net'],run(*fixtures(days=900))['expected_net'])
        self.assertTrue(run(*fixtures(days=None))['paper_admit'])
    def test_unknown_p_fee_other_costs_never_zero(self):
        for kind,key in [('probability','p_no'),('fees','cap'),('costs','cap')]:
            i,b,a=fixtures();i['evidence'][kind]['body'][key]=None;repin(i,kind)
            r=run(i,b,a);self.assertFalse(r['paper_admit']);self.assertIsNone(r['expected_net'])
    def test_missing_each_proof(self):
        for kind in fixtures()[0]['evidence']:
            i,b,a=fixtures();del i['evidence'][kind];self.assertFalse(run(i,b,a)['paper_admit'])
    def test_identity_and_direct_NO_required(self):
        for key,value in [('token','yes'),('origin','mirror_yes_bid'),('condition_id','foreign')]:
            i,b,a=fixtures();b[key]=value;self.assertFalse(run(i,b,a)['paper_admit'])
    def test_depth_is_consumed_and_worst_price_funded(self):
        i,b,a=fixtures(price='0.6',p='0.9');b['asks']=[['0.6','2'],['0.8','3']]
        i['evidence']['fees']['body'].update(book_sha256=digest(b),limit='0.8');repin(i,'fees')
        r=run(i,b,a);self.assertTrue(r['paper_admit']);self.assertEqual(r['gross_at_saved_depth'],'3.600');self.assertEqual(r['total_cost_cap'],'4.000')
    def test_insufficient_or_duplicate_depth_and_venue_minimum(self):
        for asks in [[['0.99','2']],[['0.99','3'],['0.99','3']]]:
            i,b,a=fixtures();b['asks']=asks;self.assertFalse(run(i,b,a)['paper_admit'])
        i,b,a=fixtures();i['quantity']='4.999';self.assertFalse(run(i,b,a)['paper_admit'])
    def test_proof_future_expired_hash_and_review(self):
        for patch in ['future','expired','hash','review']:
            i,b,a=fixtures();v=i['evidence']['probability']
            if patch=='future':v['received_ms']=NOW+1
            elif patch=='expired':v['body']['expires_ms']=NOW-1;repin(i,'probability')
            elif patch=='hash':v['body']['p_no']='1'
            else:v['review_ref']=''
            self.assertFalse(run(i,b,a)['paper_admit'])
    def test_stale_book_account_and_unknown_pause(self):
        i,b,a=fixtures();b['request_ms']=NOW-10001;self.assertFalse(run(i,b,a)['paper_admit'])
        i,b,a=fixtures();a['asof_ms']=NOW-10001;self.assertFalse(run(i,b,a)['paper_admit'])
        i,b,a=fixtures();a.pop('entry_paused');self.assertFalse(run(i,b,a)['paper_admit'])
    def test_real_cash_reserves_and_owner_pause(self):
        i,b,a=fixtures();a['reserved']='.1';self.assertEqual(run(i,b,a)['state'],'WAIT_FUNDS')
        a['entry_paused']=True;self.assertEqual(run(i,b,a)['state'],'WAIT_ACCOUNT')
    def test_fee_binding_and_holding_expense_match(self):
        i,b,a=fixtures();b['asks']=[['0.98','20']];self.assertFalse(run(i,b,a)['paper_admit'])
        i,b,a=fixtures();i['holding_days']=900;self.assertFalse(run(i,b,a)['paper_admit'])
    def test_fee_units_and_rules_binding(self):
        i,b,a=fixtures();i['evidence']['fees']['body']['unit']='shares';repin(i,'fees');self.assertFalse(run(i,b,a)['paper_admit'])
        i,b,a=fixtures();i['evidence']['rules']['body']['full_text']='new rules';repin(i,'rules');self.assertFalse(run(i,b,a)['paper_admit'])
    def test_no_mutation_of_inputs_or_account(self):
        i,b,a=fixtures();before=deepcopy((i,b,a));run(i,b,a);self.assertEqual((i,b,a),before)
    def test_nonfinite_negative_and_boolean_amounts_reject(self):
        for value in ['NaN','Infinity',True,'-1']:
            i,b,a=fixtures();i['evidence']['probability']['body']['p_no']=value;repin(i,'probability')
            self.assertFalse(run(i,b,a)['paper_admit'])

if __name__=='__main__':unittest.main()
