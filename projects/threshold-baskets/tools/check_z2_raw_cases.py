"""Validate six selected Z2 examples against existing raw quote files, offline."""
from datetime import datetime,timezone
from decimal import Decimal
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'reports/2026-11-20/z2'
RAW=Path('research-data/data/endgame/tlx')


def gross_pnl(raws, yes):
    required=('ask','ask_sz') if yes else ('bid','bid_sz')
    if not all(raw and all(raw.get(k) is not None for k in required) for raw in raws):
        return None
    prices=[Decimal(str(r['ask'])) if yes else 1-Decimal(str(r['bid'])) for r in raws]
    size=min([Decimal(100)]+[Decimal(str(r['ask_sz'] if yes else r['bid_sz'])) for r in raws])
    return str(size*(Decimal(1 if yes else len(raws)-1)-sum(prices)))


def main():
    import duckdb
    data=json.loads((OUT/'audit.json').read_text(encoding='utf-8'))
    con=duckdb.connect(':memory:');con.execute("SET memory_limit='256MB'; SET threads=1")
    cases=[];files_seen=set()
    for case in data['cases']:
        legs=[]
        for leg in case['legs']:
            files=sorted(RAW.glob('*/'+leg['cond']+'.parquet'))
            files_seen.update(files)
            rows=con.execute('''SELECT timestamp_us,outcome,bid,bid_sz,ask,ask_sz
              FROM read_parquet(?) WHERE timestamp_us<=? ORDER BY timestamp_us DESC LIMIT 1''',
              [[p.as_posix() for p in files],case['t_us']]).fetchall() if files else []
            raw=dict(zip(['timestamp_us','outcome','bid','bid_sz','ask','ask_sz'],rows[0])) if rows else None
            legs.append(dict(cond=leg['cond'],files=len(files),minute=dict(q_us=leg['q_us'],bid=leg['bid'],
                bid_sz=leg['bid_sz'],ask=leg['ask'],ask_sz=leg['ask_sz']),raw=raw,
                same_price_size=bool(raw and all(raw[k]==leg[k] for k in ('bid','bid_sz','ask','ask_sz')))))
        raws=[leg['raw'] for leg in legs]
        pnl=gross_pnl(raws,case['side']=='YES')
        cases.append(dict(event=case['event'],side=case['side'],t_us=case['t_us'],legs=legs,
            original_minute_gross_pnl=case['pnl'],raw_zero_fee_gross_pnl=pnl))
    result=dict(created_utc=datetime.now(timezone.utc).isoformat(),cases=cases,files=len(files_seen),
        bytes=sum(p.stat().st_size for p in files_seen),scope='six hindsight-selected examples only; raw quotes are not fills')
    (OUT/'raw_cases.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('files',result['files'],'bytes',result['bytes'])
    for case in cases:
        print(case['side'],case['event'],case['original_minute_gross_pnl'],case['raw_zero_fee_gross_pnl'],
              'same',sum(l['same_price_size'] for l in case['legs']),'/',len(case['legs']))


if __name__=='__main__':main()
