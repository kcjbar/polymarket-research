"""Typed paper evidence, never an ownership verifier or live-trading authorization."""
from receipt_paper_ledger import uint,digest

REQUIRED_COSTS={'builder_surcharge','matching_gas','approval_wrap','redeem_merge','bridge_withdrawal','financing','fee_uncertainty','other'}
OPTIONAL_OPERATIONS={'approval_wrap','redeem_merge','bridge_withdrawal','financing'}
ZERO='0x'+'00'*32

def amount(record,context_id):
    if not isinstance(record,dict):return None,'missing_record'
    state=record.get('state')
    if state not in ('known','not_used'):return None,'unconfirmed_condition_or_amount'
    proof=record.get('evidence')
    if not isinstance(proof,dict) or not isinstance(proof.get('ref'),str) or not proof['ref'] or proof.get('context_id')!=context_id or proof.get('scope') not in ('scenario','account_route') or proof.get('condition_satisfied') is not True:
        return None,'missing_specific_evidence'
    if proof['scope']=='scenario' and (proof.get('kind')!='synthetic_fixture' or not proof['ref'].startswith('SYNTHETIC:')):return None,'scenario_must_be_explicit'
    if proof['scope']=='account_route' and proof.get('kind') not in ('account_observation','route_quote'):return None,'documentation_is_not_account_observation'
    if state=='not_used':
        if record.get('amount_units') is not None or not isinstance(record.get('usage_rule'),str) or not record['usage_rule']:return None,'unused_operation_requires_reason_not_paid_zero'
        return 0,None
    value=record.get('amount_units')
    if value is None:return None,'unknown_amount'
    uint(value);return value,None

def assess(bundle):
    if not isinstance(bundle,dict) or not isinstance(bundle.get('context_id'),str) or not bundle['context_id']:
        return dict(other_cost_units=None,per_order_extra_units=None,failure_allowance_units=None,issues=['missing_context'],scenario_only=True,live_admission=False)
    records=bundle.get('costs',{});issues=[];total=0
    if not isinstance(records,dict) or set(records)!=REQUIRED_COSTS:
        issues.append('complete_cost_matrix_required');records=records if isinstance(records,dict) else {}
    for name in sorted(REQUIRED_COSTS):
        record=records.get(name)
        value,error=(None,'risk_or_charge_cannot_be_marked_unused') if isinstance(record,dict) and record.get('state')=='not_used' and name not in OPTIONAL_OPERATIONS else amount(record,bundle['context_id'])
        if error:issues.append(name+':'+error)
        else:total+=value
    other=None if issues else total
    per,error=amount(bundle.get('per_recovery_order'),bundle['context_id'])
    if isinstance(bundle.get('per_recovery_order'),dict) and bundle['per_recovery_order'].get('state')=='not_used':per,error=None,'order_cost_cannot_be_marked_unused'
    if error:issues.append('per_recovery_order:'+error)
    risk,error=amount(bundle.get('execution_risk'),bundle['context_id'])
    if isinstance(bundle.get('execution_risk'),dict) and bundle['execution_risk'].get('state')=='not_used':risk,error=None,'execution_risk_cannot_be_marked_unused'
    if error:issues.append('execution_risk:'+error)
    return dict(other_cost_units=other,per_order_extra_units=per,failure_allowance_units=risk,issues=issues,
        evidence_digest=digest(bundle),scenario_only=True,live_admission=False)

def check_unsigned(bundle,intent):
    if not isinstance(bundle,dict):return dict(ok=False,state='WAIT_ADMISSION_EVIDENCE')
    templates=bundle.get('unsigned_orders')
    if not isinstance(templates,list):return dict(ok=False,state='WAIT_UNSIGNED_TEMPLATE')
    rows=[r for r in templates if isinstance(r,dict) and r.get('token')==intent['token'] and r.get('side')==intent['side'] and r.get('requested_quantity_units')==intent['quantity_units']]
    if len(rows)!=1:return dict(ok=False,state='WAIT_UNSIGNED_TEMPLATE')
    row=rows[0]
    if row.get('taker_units')!=intent['quantity_units']:return dict(ok=False,state='UNSIGNED_QUANTITY_CHANGED')
    if any(type(row.get(k)) is not int for k in ('requested_quantity_units','taker_units','maker_units')):return dict(ok=False,state='WAIT_UNSIGNED_TEMPLATE')
    if row['maker_units']!=intent['gross_limit_units']:return dict(ok=False,state='UNSIGNED_LIMIT_CHANGED')
    if row.get('order_type')!='FOK' or row.get('builder')!=ZERO or intent['builder']!=ZERO:return dict(ok=False,state='WAIT_UNSIGNED_EXECUTION_PROFILE')
    proof=row.get('evidence',{})
    if not isinstance(proof,dict) or proof.get('kind') not in ('numeric_encoding','synthetic_fixture'):return dict(ok=False,state='WAIT_UNSIGNED_PROVENANCE')
    if proof['kind']=='synthetic_fixture' and not str(proof.get('ref','')).startswith('SYNTHETIC:'):return dict(ok=False,state='WAIT_UNSIGNED_PROVENANCE')
    if not isinstance(proof.get('ref'),str) or not proof['ref'] or proof.get('context_id')!=bundle.get('context_id') or proof.get('scope')!='unsigned_template' or proof.get('condition_satisfied') is not True:return dict(ok=False,state='WAIT_UNSIGNED_PROVENANCE')
    return dict(ok=True,state='UNSIGNED_SHARE_EXACT',template_digest=digest(row),order_type='FOK')
