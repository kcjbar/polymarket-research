"""I015.1: read-only historical replay, exact arithmetic and shared top-depth audit."""
from collections import defaultdict
from datetime import datetime,timezone
from decimal import Decimal,ROUND_FLOOR,ROUND_CEILING,ROUND_HALF_UP
import ast
import hashlib
import json
from pathlib import Path
import sqlite3

ROOT=Path(__file__).resolve().parents[1]
SRC = Path('research-data').resolve()
OUT=ROOT/'reports/2026-11-20/ladder'
D=lambda x:Decimal(str(x))


def old_parser():
    """Only compile the declared pure parser; never execute rates_for or main."""
    text=Path(__file__).with_name('ladder_parser_snapshot.py').read_text(encoding='utf-8')
    tree=ast.parse(text)
    names={'UP','DOWN','HIT','BY','EXACT','MONTHS','MRE'}
    nodes=[node for node in tree.body if isinstance(node,ast.Import) and any(a.name in ('calendar','re') for a in node.names)
        or isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id in names for t in node.targets)
        or isinstance(node,ast.FunctionDef) and node.name in ('date_key','direction')]
    env={};exec(compile(ast.Module(body=nodes,type_ignores=[]),'legacy_ladder_parser','exec'),env)
    return env


def episodes(points):
    by_pair=defaultdict(list)
    for r in points:by_pair[(r['yes_cond'],r['no_cond'])].append(r)
    result=[]
    for pair,rows in by_pair.items():
        rows.sort(key=lambda r:r['ms']);current=[]
        for row in rows:
            if current and row['ms']-current[-1]['ms']>11*60000:
                result.append(current);current=[]
            current.append(row)
        if current:result.append(current)
    return result


def total(points,days):
    windows=episodes(points);best=[max(w,key=lambda r:D(r['pnl'])) for w in windows]
    first=[w[0] for w in windows]
    return dict(snapshots=len(points),pairs=len({(r['yes_cond'],r['no_cond']) for r in points}),windows=len(windows),
        best_sum=str(sum((D(r['pnl']) for r in best),D(0))),first_sum=str(sum((D(r['pnl']) for r in first),D(0))),
        best_per_day=str(sum((D(r['pnl']) for r in best),D(0))/D(days)),
        first_per_day=str(sum((D(r['pnl']) for r in first),D(0))/D(days)),
        top=sorted(best,key=lambda r:-D(r['pnl']))[:15])


def rounded_pair(p_yes,p_no,r_yes,r_no,quantity):
    q=D(quantity);py,pn,ry,rn=map(D,(p_yes,p_no,r_yes,r_no))
    fy=(q*ry*py*(1-py)).quantize(D('.00001'),rounding=ROUND_HALF_UP)
    fn=(q*rn*pn*(1-pn)).quantize(D('.00001'),rounding=ROUND_HALF_UP)
    cost=q*(py+pn)+fy+fn
    return dict(quantity=str(q),cost=str(cost),min_payout=str(q),pnl=str(q-cost),fees=str(fy+fn))


def parser_flags(pair,markets,parser):
    if pair['group'][2]!='d':return []
    flags=[]
    for cd in (pair['yes_cond'],pair['no_cond']):
        match=parser['MRE'].search(markets[cd]['q'] or '')
        if not match or match.group(3) is None:
            flags.append('question_deadline_year_missing');break
    ends=[markets[cd].get('end_iso') for cd in (pair['yes_cond'],pair['no_cond'])]
    if all(ends):
        parsed=[datetime.fromisoformat(x.replace('Z','+00:00')) for x in ends]
        if parsed[0]<=parsed[1]:flags.append('recorded_expiry_order_not_later')
    return flags


def allocate(points,technical=False):
    """One accepted entry per pair; each (leg,side,price) depth spent at most once.

    A conservative counterfactual: observed maximum capacity at a price minus all
    prior modeled spending, even if the price disappears and returns. No claim
    of measured replenishment or optimal packing.
    """
    spent=defaultdict(lambda:D(0));used=set();accepted=[];skips=defaultdict(int)
    for row in sorted(points,key=lambda r:(r['ms'],r['yes_cond'],r['no_cond'])):
        pair=(row['yes_cond'],row['no_cond'])
        if pair in used:continue
        keys=[(row['yes_cond'],'ask',row['p_yes']),(row['no_cond'],'mirror_ask',row['p_no'])]
        capacity=[max(D(0),D(row[field])-spent[key]) for field,key in zip(('yes_size','no_size'),keys)]
        q=(min(capacity)*100).to_integral_value(rounding=ROUND_FLOOR)/100
        minimum=max(D(5),1/D(row['p_yes']),1/D(row['p_no'])) if technical else D('.01')
        minimum=(minimum*100).to_integral_value(rounding=ROUND_CEILING)/100
        if q<minimum:skips['depth_or_assumed_minimum']+=1;continue
        value=rounded_pair(row['p_yes'],row['p_no'],row['r_yes'],row['r_no'],q)
        if D(value['pnl'])<=0:skips['rounded_net_not_positive']+=1;continue
        for key in keys:spent[key]+=q
        used.add(pair);accepted.append(dict(**row,modeled=value))
    return dict(entries=len(accepted),min_payout=str(sum((D(r['modeled']['min_payout']) for r in accepted),D(0))),
        cost=str(sum((D(r['modeled']['cost']) for r in accepted),D(0))),
        pnl=str(sum((D(r['modeled']['pnl']) for r in accepted),D(0))),
        assumed_minimum='5 shares and $1 each leg' if technical else '0.01 shares',
        skips=dict(skips),rows=accepted)


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    db=SRC/'data/ladders.db';c=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)
    c.row_factory=sqlite3.Row
    markets={r['cond']:dict(r) for r in c.execute('SELECT * FROM lad')}
    books=defaultdict(dict)
    for r in c.execute('SELECT ms,cond,bid,bid_sz,ask,ask_sz FROM q'):books[r['ms']][r['cond']]=dict(r)
    c.close();times=sorted(books);days=(times[-1]-times[0])/86400000
    parser=old_parser();groups=defaultdict(list)
    for cd,m in markets.items():
        key=parser['date_key'](m['q']) if m['kind']=='d' else m['k']
        if key is not None:groups[(m['ev'],m['tpl'],m['kind'])].append((key,cd,m['q']))
    pairs=[];taken=0
    for g,ms in groups.items():
        dirs={parser['direction'](q,g[2]) for k,cd,q in ms};direction=next(iter(dirs)) if len(dirs)==1 else None
        if direction is None or len({k for k,cd,q in ms})!=len(ms):continue
        taken+=1;ms.sort(key=lambda v:v[0])
        for a in ms:
            for b in ms:
                if direction==1 and a[0]>b[0] or direction==-1 and a[0]<b[0]:
                    pair=dict(group=list(g),direction=direction,yes_cond=a[1],no_cond=b[1],yes_key=a[0],no_key=b[0])
                    pair['parser_flags']=parser_flags(pair,markets,parser);pairs.append(pair)
    cache_file=SRC/'data/fee_rates.json';cache=json.loads(cache_file.read_text(encoding='utf-8'))
    fee_src=SRC/'tools/feemodel.py';fee_env={'__file__':str(fee_src)}
    exec(compile(fee_src.read_bytes(),str(fee_src),'exec'),fee_env)
    rates={cd:cache.get(cd) if cache.get(cd) is not None else fee_env['rate_of'](m['q']) for cd,m in markets.items()}
    sets=defaultdict(list);legacy_float=[];overlap=[]
    for ms,bk in sorted(books.items()):
        shared=defaultdict(list)
        for pair in pairs:
            cy,cn=pair['yes_cond'],pair['no_cond'];y,n=bk.get(cy),bk.get(cn)
            if not y or not n or y['ask'] is None or n['bid'] is None:continue
            py,pn=y['ask'],1-n['bid'];ry,rn=rates[cy],rates[cn]
            size=min(y['ask_sz'] or 0,n['bid_sz'] or 0)
            fedge=1-py-pn-(ry*py*(1-py)+rn*pn*(1-pn))
            base=dict(**pair,ms=ms,yes_question=markets[cy]['q'],no_question=markets[cn]['q'],
                p_yes=str(D(y['ask'])),p_no=str(1-D(n['bid'])),yes_size=str(D(y['ask_sz'] or 0)),no_size=str(D(n['bid_sz'] or 0)),
                r_yes=str(ry),r_no=str(rn),rate_source_yes='saved_cache' if cache.get(cy) is not None else 'question_fallback',
                rate_source_no='saved_cache' if cache.get(cn) is not None else 'question_fallback',
                yes_end=markets[cy]['end_iso'],no_end=markets[cn]['end_iso'])
            if fedge>0:legacy_float.append(dict(**base,edge=str(fedge),quantity=str(size),pnl=str(fedge*size)))
            dy,dn,rdy,rdn=map(D,(base['p_yes'],base['p_no'],ry,rn))
            for name,edge in [('old_formula',1-dy-dn-D('.1')*(min(dy,1-dy)+min(dn,1-dn))),
                ('cached_rate',1-dy-dn-rdy*dy*(1-dy)-rdn*dn*(1-dn)),('fee_zero',1-dy-dn)]:
                if edge<=0:continue
                row=dict(**base,edge=str(edge),quantity=str(size),pnl=str(edge*D(size)))
                sets[name].append(row)
                if name=='cached_rate':
                    shared[(cy,'ask')].append(row);shared[(cn,'mirror_ask')].append(row)
        for (cond,side),rows in shared.items():
            capacity=D(rows[0]['yes_size'] if side=='ask' else rows[0]['no_size'])
            demand=sum((D(r['quantity']) for r in rows),D(0))
            if demand>capacity:overlap.append(dict(ms=ms,cond=cond,side=side,pairs=len(rows),demand=str(demand),capacity=str(capacity)))
    valid=[r for r in sets['cached_rate'] if 0<D(r['p_yes'])<=1 and 0<D(r['p_no'])<=1 and D(r['quantity'])>0]
    screened=[r for r in valid if not r['parser_flags']]
    allocations=dict(conservative=allocate(valid),technical_minimum_scenario=allocate(valid,True),
        parser_screened=allocate(screened),parser_screened_technical=allocate(screened,True))
    result=dict(created_utc=datetime.now(timezone.utc).isoformat(),source=str(db),source_sha256=hashlib.sha256(db.read_bytes()).hexdigest(),
        fee_cache_sha256=hashlib.sha256(cache_file.read_bytes()).hexdigest(),fee_source_sha256=hashlib.sha256(fee_src.read_bytes()).hexdigest(),
        snapshots=len(times),days=days,start_ms=times[0],stop_ms=times[-1],groups=len(groups),eligible_groups=taken,pairs=len(pairs),
        markets=len(markets),cached_rates=sum(cache.get(cd) is not None for cd in markets),fallback_rates=sum(cache.get(cd) is None for cd in markets),
        legacy_float=total(legacy_float,days),scenarios={k:total(v,days) for k,v in sets.items()},
        parser_screened=total(screened,days),parser_flagged_pairs=sum(bool(p['parser_flags']) for p in pairs),
        shared_depth=dict(violations=len(overlap),snapshots=len({r['ms'] for r in overlap}),examples=overlap[:20]),
        allocations=allocations)
    (OUT/'points.json').write_text(json.dumps(sets,ensure_ascii=False)+'\n',encoding='utf-8')
    (OUT/'audit.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (OUT/'markets.json').write_text(json.dumps(markets,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('snapshots/groups/eligible/pairs',len(times),len(groups),taken,len(pairs),'rates cached/fallback',result['cached_rates'],result['fallback_rates'])
    for name,s in [('legacy_float',result['legacy_float'])]+list(result['scenarios'].items()):
        print(name,'windows',s['windows'],'best',s['best_sum'],'first',s['first_sum'],'best/day',s['best_per_day'])
    for name,a in allocations.items():print(name,'entries',a['entries'],'cost',a['cost'],'pnl',a['pnl'])
    print('shared depth violations',result['shared_depth']['violations'],'snapshots',result['shared_depth']['snapshots'])


if __name__=='__main__':main()
