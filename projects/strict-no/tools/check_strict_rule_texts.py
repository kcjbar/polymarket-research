"""Read full current rules for the 18 fixed validation targets, reusing two saved calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
import json
import re
from urllib.parse import urlencode

from audit_strict_rules import OUT
from audit_saved_arb import request


def rule_features(desc):
    return dict(third_calendar_clause=bool(re.search(r'third calendar (?:day|date)',desc,re.I)),
        no_if_unconfirmed_clause=bool(re.search(r'cannot be confirmed.*third calendar.*resolve to\s*["“]No',desc,re.I|re.S)),
        announcement_immediately=bool(re.search(r'announcement of .{0,120}(?:will )?immediately resolve',desc,re.I|re.S)),
        announcement_yes=bool(re.search(r'announcement of .{0,120}(?:will )?immediately resolve.{0,60}["“]Yes',desc,re.I|re.S)))


def main():
    execution=json.loads((OUT/'execution.json').read_text(encoding='utf-8'))
    pool={m['cond']:m for m in json.loads((OUT/'pool.json').read_text(encoding='utf-8'))['markets']}
    existing={c['signal']['cond']:c for c in execution['rule_checks']}
    previous_file=OUT/'full_rules.json'
    previous=json.loads(previous_file.read_text(encoding='utf-8')) if previous_file.exists() else {}
    for check in previous.get('checks',[]):
        if check['market'] is not None:existing[check['cond']]=check
    ids=list(dict.fromkeys(t['cond'] for t in sorted(execution['observations'],key=lambda t:(t['signal']['target_s'],t['cond']))))
    def one(cd):
        if cd in existing:return existing[cd]
        call=request('https://gamma-api.polymarket.com/markets?'+urlencode({'condition_ids':cd,'closed':'true','limit':1}))
        response=call.get('response');market=response[0] if isinstance(response,list) and response and response[0].get('conditionId')==cd else None
        return dict(call=call,market=market)
    with ThreadPoolExecutor(max_workers=3) as ex:checks=list(ex.map(one,ids))
    result=[]
    for cd,check in zip(ids,checks):
        m=check['market'];old=pool[cd];desc=m.get('description','') if m else ''
        result.append(dict(cond=cd,family=old['family'],call=check['call'],market=m,
            archive_description_chars=len(old['description']),full_description_chars=len(desc),
            prefix_matches=bool(m and desc[:len(old['description'])]==old['description']),
            **rule_features(desc)))
    out=dict(created_utc=datetime.now(timezone.utc).isoformat(),targets=len(ids),new_requests=sum(cd not in existing for cd in ids),
        prior_failed_calls=previous.get('prior_failed_calls',[])+[r['call'] for r in previous.get('checks',[]) if r['market'] is None],
        available=sum(r['market'] is not None for r in result),prefix_matches=sum(r['prefix_matches'] for r in result),
        third_calendar_clause=sum(r['third_calendar_clause'] for r in result),
        no_if_unconfirmed=sum(r['no_if_unconfirmed_clause'] for r in result),
        announcement_immediately=sum(r['announcement_immediately'] for r in result),checks=result,
        warning='Current full text and matching archived prefix do not prove historical remainder unchanged.')
    (OUT/'full_rules.json').write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print({k:v for k,v in out.items() if k!='checks'})


if __name__=='__main__':main()
