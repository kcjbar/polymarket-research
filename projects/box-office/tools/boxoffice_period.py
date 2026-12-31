"""Exact source periods: ordinal weeks and endDate are never sufficient evidence."""
from datetime import date, timedelta
import html
import re

MONTHS={m:i+1 for i,m in enumerate(['January','February','March','April','May','June','July','August','September','October','November','December'])}

def period(start,end):
    if not isinstance(start,str) or not isinstance(end,str):raise ValueError('explicit_period_dates_required')
    a=date.fromisoformat(start);b=date.fromisoformat(end)
    if b-a!=timedelta(days=2):raise ValueError('three_day_period_required')
    return start,end

def page_period(body):
    headings=re.findall(r'<h[1-6]\b[^>]*>(.*?)</h[1-6]>',body,re.S)
    found=set()
    for heading in headings:
        text=html.unescape(re.sub('<[^>]+>',' ',heading))
        for month,first,last,year in re.findall(r'([A-Z][a-z]+)\s+(\d{1,2})\s*[-–]\s*(\d{1,2}),\s*(\d{4})',text):
            if month not in MONTHS:continue
            found.add((date(int(year),MONTHS[month],int(first)).isoformat(),date(int(year),MONTHS[month],int(last)).isoformat()))
    if len(found)!=1:raise ValueError('source_period_missing_or_ambiguous')
    start,end=period(*next(iter(found)))
    return dict(start=start,end=end)

def validate_source_period(candidate,rules,probability):
    rule_period=rules.get('period') or {};observation=candidate.get('source_observation') or {}
    expected=period(rule_period.get('start'),rule_period.get('end'))
    actual=period(observation.get('start'),observation.get('end'))
    if actual!=expected:raise ValueError('source_period_mismatch')
    if not rules.get('film') or observation.get('film')!=rules['film']:raise ValueError('source_film_mismatch')
    if probability.get('method')=='guaranteed_by_rules':
        if observation.get('is_estimate') is not False:raise ValueError('final_source_not_verified')
        if not rules.get('primary_source') or observation.get('source')!=rules['primary_source']:
            raise ValueError('primary_source_required_for_guaranteed_path')
