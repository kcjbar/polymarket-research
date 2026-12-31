"""Local I024 candidate handler, backed by the existing synthetic money journal.

Evidence reviews are explicit caller assessments, not cryptographic attestations.
No network, signer, live admission or mutation of the collector database.
"""
from copy import deepcopy
from decimal import Decimal as D
import hashlib
import json
from boxoffice_entry_quote import quote, num
from boxoffice_paper_journal import BoxOfficePaperJournal
from boxoffice_period import validate_source_period

VERSION='i024-candidate.2'
KINDS=('rules','venue','fees','probability','costs')

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)

def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()

def proof_body(candidate,kind,decision_ms):
    """Return a reviewed, time-bound body, or reject unknown/mismatched evidence."""
    proof=candidate.get('evidence',{}).get(kind)
    if not isinstance(proof,dict):raise ValueError(kind+'_evidence_missing')
    body=proof.get('body')
    if not isinstance(body,dict) or proof.get('sha256')!=fingerprint(body):raise ValueError(kind+'_hash_mismatch')
    if not isinstance(proof.get('review_ref'),str) or not proof['review_ref']:
        raise ValueError(kind+'_review_missing')
    if not isinstance(proof.get('source_ref'),str) or not proof['source_ref']:
        raise ValueError(kind+'_source_missing')
    if body.get('condition_id')!=candidate['condition_id'] or body.get('token')!=candidate['token']:
        raise ValueError(kind+'_identity_mismatch')
    observed=proof.get('observed_ms');asof=body.get('asof_ms');expires=body.get('expires_ms')
    if any(type(x) is not int for x in (observed,asof,expires)) or not 0<asof<=observed<=decision_ms<=expires:
        raise ValueError(kind+'_not_available_or_expired')
    return body

def evaluate(candidate,decision_ms,*,max_book_age_ms=10000,max_signal_age_ms=180000):
    """Assess the stated evidence; all unknowns remain a recorded WAIT_EVIDENCE."""
    result=dict(version=VERSION,state='WAIT_EVIDENCE',reasons=[],expected_net=None,quote=None,
                live_admitted=False,actual_orders=0)
    try:
        if type(decision_ms) is not int or decision_ms<=0:raise ValueError('invalid_decision_time')
        if not isinstance(candidate,dict):raise ValueError('candidate_object_required')
        if any(not isinstance(candidate.get(k),str) or not candidate[k] for k in ('condition_id','token')):
            raise ValueError('candidate_identity_missing')
        times=candidate.get('times',{})
        signal,request,received,server=(times.get(k) for k in ('signal_ms','request_ms','received_ms','server_ms'))
        if any(type(x) is not int for x in (signal,request,received,server)):
            raise ValueError('request_received_server_signal_time_missing')
        if not 0<signal<=request<=received<=decision_ms:
            raise ValueError('time_order_or_future_evidence')
        if decision_ms-signal>max_signal_age_ms or decision_ms-request>max_book_age_ms:
            raise ValueError('signal_or_book_request_expired')
        if not 0<server<=received+1000:raise ValueError('invalid_server_timestamp')
        # Last-change timestamps are not treated as snapshot receipt timestamps.
        # Freshness here is bounded by the actual request/receipt interval.
        bodies={}
        for kind in KINDS:
            try:bodies[kind]=proof_body(candidate,kind,decision_ms)
            except (ValueError,TypeError,KeyError) as exc:result['reasons'].append(str(exc))
        if result['reasons']:return result
        rules,venue,fees,prob,costs=(bodies[k] for k in KINDS)
        if not isinstance(rules.get('full_text'),str) or not rules['full_text'].strip():raise ValueError('full_rules_missing')
        if rules.get('binary_yes_payout')!='1' or rules.get('outcome')!='YES':raise ValueError('binary_yes_rules_missing')
        if not isinstance(rules.get('source_semantics'),str) or not rules['source_semantics']:
            raise ValueError('estimate_final_fallback_semantics_missing')
        if prob.get('rules_sha256')!=fingerprint(rules):raise ValueError('probability_rules_mismatch')
        if prob.get('signal_ms')!=signal:raise ValueError('probability_signal_mismatch')
        validate_source_period(candidate,rules,prob)
        if prob.get('method') not in ('calibrated_model','guaranteed_by_rules') or not prob.get('basis'):
            raise ValueError('probability_basis_missing')
        p=num(prob.get('p_yes'),'probability')
        if p>1:raise ValueError('probability_out_of_range')
        if fees.get('unit')!='collateral' or fees.get('formula')!='q*r*p*(1-p)' or fees.get('rounding')!='per_consumed_level_half_up_0.00001':
            raise ValueError('unsupported_or_unknown_fee_policy')
        if costs.get('scope')!='all_applicable_entry_hold_exit_redemption_costs':raise ValueError('incomplete_cost_scope')
        q=quote(candidate.get('asks'),candidate.get('quantity'),tick=venue.get('tick'),min_shares=venue.get('min_shares'),
            fee_rate=fees.get('rate'),additional_costs=costs.get('cap'),probability=str(p))
        result['quote']=q
        # The quote's conservative reserve policy is explicit; no actual fill is inferred.
        result['expected_net']=q['expected_net_at_limits']
        result['state']='READY_PAPER' if D(result['expected_net'])>0 else 'REJECT_NONPOSITIVE_NET'
        result['assumption']='expected net under supplied reviewed evidence and declared fee cap model'
    except (ValueError,TypeError,KeyError,ArithmeticError) as exc:
        result['reasons'].append(str(exc))
    return result

class BoxOfficeCandidateHandler(BoxOfficePaperJournal):
    """Atomic candidate assessment + simulated intent; inherited exits stay available."""
    def prepare_entry(self,*args,**kwargs):
        raise ValueError('use_submit_candidate_no_direct_entry')

    def assess(self, candidate, decision_ms):
        return evaluate(candidate, decision_ms)

    def validation_fault(self,command,error):
        if command[0]=='I024_candidate':return False
        return super().validation_fault(command,error)

    def submit_candidate(self,event,candidate_id,candidate,*,decision_ms):
        frozen=deepcopy(candidate)
        # The canonical bytes bind retries to the same evidence, quantity and depth.
        canonical(frozen)
        def change(s):
            if not isinstance(candidate_id,str) or not candidate_id:raise ValueError('candidate_id_required')
            records=s.setdefault('candidate_records',{})
            assessment=self.assess(frozen,decision_ms)
            previous=records.get(candidate_id)
            if previous and previous['candidate']!=frozen:
                raise ValueError('candidate_is_immutable_use_new_candidate_id')
            if previous and previous.get('order_id'):
                return  # Different delivery IDs never create a second intent.
            order_id='I024:'+candidate_id
            record=dict(candidate=frozen,sha256=fingerprint(frozen),decision_ms=decision_ms,assessment=assessment,order_id=None)
            records[candidate_id]=record
            if assessment['state']!='READY_PAPER':return
            if self.projection(s)['blocked']:
                assessment.update(state='WAIT_ACCOUNT',reasons=['entry_paused_or_reconciliation_pending']);return
            if any(e['condition_id']==frozen['condition_id'] or e['token']==frozen['token'] for e in s['entry_records'].values()):
                assessment.update(state='REJECT_DUPLICATE',reasons=['duplicate_condition_or_token']);return
            q=assessment['quote'];extra=frozen['evidence']['costs']['body']['cap']
            if D(q['reserve_model'])+num(extra,'costs')>D(self.projection(s)['available']):
                assessment.update(state='WAIT_FUNDS',reasons=['insufficient_available_cash']);return
            if order_id in s['orders']:raise ValueError('order_identity_conflict')
            s['orders'][order_id]=dict(id=order_id,token=frozen['token'],quantity=q['quantity'],limit=q['limit'],
                fee_cap=q['fee_cap_model'],side='BUY',order_type='FAK',basket=frozen['condition_id'],
                exchange_id=None,response='intent',trades={},closed=False)
            s['entry_records'][order_id]=dict(condition_id=frozen['condition_id'],token=frozen['token'],quote=q,
                source_ref='SYNTHETIC:I024-candidate:'+record['sha256'],additional_cost_cap=str(extra),
                fee_unit='collateral',historical_admission_verified=False,candidate_id=candidate_id)
            s['baskets'].append(frozen['condition_id']);s['revision']+=1
            record['order_id']=order_id;assessment['state']='PAPER_INTENT'
        applied=self._apply(event,['I024_candidate',candidate_id,frozen,decision_ms],change)
        record=self.state().get('candidate_records',{}).get(candidate_id,{})
        # ok acknowledges durable delivery, not a purchase or economic admission.
        return dict(applied,candidate_state=record.get('assessment',{}).get('state'),
            order_id=record.get('order_id'),actual_orders=0,live_admitted=False)
