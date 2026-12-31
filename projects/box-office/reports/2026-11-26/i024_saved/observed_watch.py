"""Weekend box office paper trading (I024). Uses read-only market data.

Poll open weekend box office markets and YES books every Q_S seconds. Poll Box Office Mojo every SRC_S seconds.
On first publication, simulate a STAKE-sized YES purchase in the matching range if the margin and ask pass the configured thresholds.

    python reports/2026-11-26/i024_saved/observed_watch.py --db boxoffice.db
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sqlite3
import sys
import time
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone

GAMMA, CLOB, BOM = "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://www.boxofficemojo.com"
Q_S, SRC_S, SETTLE_S = 120, 180, 1800
VERSION = 'b2026-11-21.2'
MAX_RESPONSE = 8*1024*1024
MAX_SIGNAL_AGE_MS = 180_000
MAX_BOOK_AGE_MS = 10_000
STAKE, MARGIN, MAX_ASK = 5.0, 0.03, 0.95
SCHEMA = """
CREATE TABLE IF NOT EXISTS mk (cond TEXT PRIMARY KEY, event TEXT, film TEXT, nth INTEGER, lo REAL, hi REAL, yes TEXT, end_iso TEXT, rate REAL, q TEXT);
CREATE TABLE IF NOT EXISTS q (ms INTEGER, cond TEXT, bid REAL, bid_sz REAL, ask REAL, ask_sz REAL);
CREATE INDEX IF NOT EXISTS q_cond ON q (cond, ms);
CREATE TABLE IF NOT EXISTS src (ms INTEGER, week TEXT, film TEXT, gross REAL, rank INTEGER);
CREATE TABLE IF NOT EXISTS bets (cond TEXT PRIMARY KEY, ms INTEGER, film TEXT, week TEXT, gross REAL, lo REAL, hi REAL, margin REAL, ask REAL,
    shares REAL, cost REAL, fee REAL, status TEXT, won INTEGER, pnl REAL, settled_ms INTEGER);
CREATE TABLE IF NOT EXISTS log (ms INTEGER, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS source_week(week TEXT PRIMARY KEY,baseline INTEGER,seen_empty INTEGER,
 last_success_ms INTEGER,first_data_ms INTEGER,last_attempt_ms INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS source_estimate(week TEXT,film TEXT,gross REAL,first_ms INTEGER,
 updated_ms INTEGER,eligible INTEGER,PRIMARY KEY(week,film));
CREATE TABLE IF NOT EXISTS source_fetches(ms INTEGER,week TEXT,status TEXT,http INTEGER,bytes INTEGER,
 films INTEGER,hash TEXT,error TEXT);
CREATE TABLE IF NOT EXISTS source_raw(hash TEXT PRIMARY KEY,ms INTEGER,payload BLOB);
CREATE TABLE IF NOT EXISTS source_empty_archive(week TEXT,slot INTEGER,ms INTEGER,url TEXT,
 http INTEGER,bytes INTEGER,hash TEXT,PRIMARY KEY(week,slot));
CREATE TABLE IF NOT EXISTS paper_evidence(ms INTEGER,cond TEXT,version TEXT,signal_ms INTEGER,
 book_ms INTEGER,received_ms INTEGER,reason TEXT,asks TEXT);
"""
NUM = r"\$?([\d.]+)\s*(m|million|k)?"


def get(url, data=None, raw=False, meta_out=None):
    for k in range(4):
        try:
            req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0 (copypoly-research)", "Content-Type": "application/json"})
            if url.startswith(f"{GAMMA}/"):
                req.add_header("Accept-Encoding", "gzip")
            with urllib.request.urlopen(req, timeout=20) as response:
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    with gzip.GzipFile(fileobj=response) as decoded:
                        body = decoded.read(MAX_RESPONSE + 1)
                else:
                    body = response.read(MAX_RESPONSE + 1)
                if len(body)>MAX_RESPONSE:raise ValueError('response exceeds 8 MiB')
                if meta_out is not None:meta_out.update(http=response.status,bytes=len(body))
            return body.decode("utf-8", "replace") if raw else json.loads(body)
        except Exception:  # noqa: BLE001
            if k == 3:
                raise
            time.sleep(2 + 3 * k)


def money(x, unit):
    v = float(x)
    return v * 1e3 if (unit or "").lower() == "k" else v * 1e6


def bucket(q):
    """Return the range bounds in dollars, or None for an unsupported question."""
    s = q.lower()
    m = re.search(r"between " + NUM + r" and " + NUM, s)
    if m:
        return money(m.group(1), m.group(2) or m.group(4)), money(m.group(3), m.group(4))
    m = re.search(r"(?:less than|below|under) " + NUM, s)
    if m:
        return 0.0, money(m.group(1), m.group(2))
    m = re.search(r"(?:at least|greater than|more than|above|over) " + NUM, s)
    if m:
        return money(m.group(1), m.group(2)), float("inf")
    return None


def norm(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def bom_week(end_iso):
    """Return the ISO week of the Friday before the Sunday or Monday market deadline."""
    d = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
    fri = d - timedelta(days=(d.weekday() - 4) % 7)
    y, w, _ = fri.isocalendar()
    return f"{y}W{w:02d}"


class Watch:
    def __init__(self, a):
        self.db = sqlite3.connect(a.db, isolation_level=None)
        self.db.executescript(SCHEMA)
        self.last_src = {}
        # Historical source rows have no proof of an empty-before-publication observation.
        self.db.execute('''INSERT OR IGNORE INTO source_week(week,baseline,seen_empty,last_success_ms,first_data_ms)
            SELECT week,1,0,max(ms),min(ms) FROM src GROUP BY week''')
        self.baseline = {r[0] for r in self.db.execute('SELECT week FROM source_week WHERE baseline=1')}
        for wk,film,gross in self.db.execute('SELECT week,film,gross FROM source_estimate'):
            self.last_src.setdefault(wk,{})[film]=(film,gross,None)
        self.book_meta = {}

    def log(self, kind, d):
        stamp = int(time.time() * 1000)
        payload = json.dumps(d, ensure_ascii=False)
        try:
            self.db.execute("INSERT INTO log VALUES (?, ?, ?)", (stamp, kind, payload))
        except sqlite3.OperationalError as exc:
            code = getattr(exc, 'sqlite_errorcode', None)
            busy = (code & 0xff) in (5, 6) if isinstance(code, int) else str(exc).lower() in (
                'database is locked', 'database table is locked')
            # Only the loop's error report may bypass SQLite. Failed source,
            # quote, paper or settlement writes still abort their current cycle.
            if kind != 'error' or not busy:
                raise
            print(json.dumps(dict(ms=stamp, kind=kind, detail=d,
                fallback='sqlite_error_log_unavailable', sqlite_error=str(exc),
                sqlite_errorcode=code), ensure_ascii=False), file=sys.stderr, flush=True)
            return
        print(f"[{datetime.now(timezone.utc):%m-%d %H:%M:%S}] {kind}: {payload}", flush=True)

    def markets(self):
        out = []
        for e in get(f"{GAMMA}/events?active=true&closed=false&tag_slug=box-office&limit=100") or []:
            t = e.get("title") or ""
            m0 = re.match(r'^"(.+)"\s+(?:(\d+)(?:st|nd|rd|th)\s+|Opening\s+)Weekend Box Office', t)
            if not m0:
                continue
            film, nth = m0.group(1), int(m0.group(2) or 1)
            for m in e.get("markets") or []:
                b = bucket(m.get("question") or "")
                toks = json.loads(m.get("clobTokenIds") or "[]")
                if not b or len(toks) != 2 or m.get("closed"):
                    continue
                fs = m.get("feeSchedule") or {}
                rate = float(fs["rate"]) if "rate" in fs else (0.0 if not m.get("feesEnabled", True) else 0.05)
                row = (m["conditionId"], e.get("slug"), film, nth, b[0], b[1], toks[0], m.get("endDate") or e.get("endDate"), rate, m.get("question"))
                self.db.execute("INSERT OR REPLACE INTO mk VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
                out.append(row)
        return out

    def quotes(self, mks):
        books = {}
        toks = [r[6] for r in mks]
        for i in range(0, len(toks), 200):
            request_ms=int(time.time()*1000)
            for b in get(f"{CLOB}/books", data=json.dumps([{"token_id": t} for t in toks[i:i + 200]]).encode()) or []:
                bids = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids") or []), reverse=True)
                asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks") or [])
                books[b.get("asset_id")] = (bids, asks)
                try:server_ms=int(b.get('timestamp') or 0)
                except (ValueError,TypeError):server_ms=0
                self.book_meta[b.get('asset_id')]={'server_ms':server_ms,'received_ms':int(time.time()*1000),'request_ms':request_ms}
        ms = int(time.time() * 1000)
        for r in mks:
            bids, asks = books.get(r[6], ([], []))
            self.db.execute("INSERT INTO q VALUES (?, ?, ?, ?, ?, ?)", (ms, r[0], bids[0][0] if bids else None, bids[0][1] if bids else None,
                                                                         asks[0][0] if asks else None, asks[0][1] if asks else None))
        return books

    def archive_empty(self, wk, stamp, url, meta, h, digest):
        """Keep first and latest exact empty response per week, not every dynamic script hash."""
        prior = self.db.execute('SELECT hash FROM source_empty_archive WHERE week=? AND slot=1', (wk,)).fetchone()
        self.db.execute('INSERT OR IGNORE INTO source_raw VALUES (?,?,?)', (digest, stamp, zlib.compress(h.encode())))
        row = (wk, stamp, url, meta.get('http'), meta.get('bytes'), digest)
        self.db.execute('INSERT OR IGNORE INTO source_empty_archive VALUES (?,0,?,?,?,?,?)', row)
        self.db.execute('INSERT OR REPLACE INTO source_empty_archive VALUES (?,1,?,?,?,?,?)', row)
        if prior and prior[0] != digest:
            self.db.execute('''DELETE FROM source_raw WHERE hash=?
                AND NOT EXISTS (SELECT 1 FROM source_empty_archive WHERE hash=source_raw.hash)
                AND NOT EXISTS (SELECT 1 FROM source_fetches WHERE hash=source_raw.hash AND status IN ('changed','parse_unknown'))''', (prior[0],))

    def source(self, weeks):
        out = {}
        for wk in weeks:
            stamp=int(time.time()*1000)
            state=self.db.execute('SELECT baseline,seen_empty,last_success_ms,first_data_ms,last_attempt_ms FROM source_week WHERE week=?',(wk,)).fetchone()
            recent={(datetime.now(timezone.utc)-timedelta(days=d)).strftime('%G W%V').replace(' ','') for d in [0,7]}
            interval=SRC_S if wk in recent else 6*3600
            if state and stamp-(state[4] or 0)<interval*1000:
                out[wk]=self.last_src.get(wk,{})
                continue
            self.db.execute('INSERT OR IGNORE INTO source_week(week,baseline,seen_empty,last_success_ms,first_data_ms,last_attempt_ms) VALUES (?,0,0,0,NULL,0)',(wk,))
            self.db.execute('UPDATE source_week SET last_attempt_ms=? WHERE week=?',(stamp,wk))
            meta={}
            try:
                h = get(f"{BOM}/weekend/{wk}/", raw=True,meta_out=meta)
            except Exception as exc:
                self.db.execute('INSERT INTO source_fetches VALUES (?,?,?,?,?,?,?,?)',(stamp,wk,'error',getattr(exc,'code',None),None,None,None,type(exc).__name__))
                self.log('source: error',{'week':wk,'error':type(exc).__name__})
                continue
            rows = {}
            for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", h, re.S):         # Table rows may have attributes.
                t = re.search(r'release/rl\d+/[^"]*"[^>]*>([^<]+)</a>', tr)
                g = re.search(r"\$([\d,]{4,})", tr)
                rk = re.search(r'mojo-field-type-rank[^>]*>(\d+)<', tr)
                if t and g:
                    rows.setdefault(norm(t.group(1)), (t.group(1), float(g.group(1).replace(",", "")), int(rk.group(1)) if rk else None))
            baseline=bool(state[0]) if state else False
            seen_empty=bool(state[1]) if state else False
            if not rows and 'No data available' in h:seen_empty=True
            if rows and (not state or state[3] is None) and not seen_empty:baseline=True
            if baseline:self.baseline.add(wk)
            status='changed' if rows and rows!=self.last_src.get(wk) else 'unchanged' if rows else 'empty' if 'No data available' in h else 'parse_unknown'
            digest=hashlib.sha256(h.encode()).hexdigest()
            self.db.execute('INSERT INTO source_fetches VALUES (?,?,?,?,?,?,?,?)',(stamp,wk,status,meta.get('http'),meta.get('bytes'),len(rows),digest,None))
            # Dynamic page scripts vary; archive changed economic tables or unknown parses only.
            if status in ('changed','parse_unknown'):
                self.db.execute('INSERT OR IGNORE INTO source_raw VALUES (?,?,?)',(digest,stamp,zlib.compress(h.encode())))
            elif status == 'empty':
                self.archive_empty(wk, stamp, f'{BOM}/weekend/{wk}/', meta, h, digest)
            if status!='parse_unknown':
                self.db.execute('UPDATE source_week SET baseline=?,seen_empty=?,last_success_ms=?,first_data_ms=coalesce(first_data_ms,?) WHERE week=?',
                                (baseline,seen_empty,stamp,stamp if rows else None,wk))
            if rows and rows != self.last_src.get(wk):
                ms = int(time.time() * 1000)
                for _, (title, gross, rk) in rows.items():
                    self.db.execute("INSERT INTO src VALUES (?, ?, ?, ?, ?)", (ms, wk, title, gross, rk))
                    self.db.execute('''INSERT INTO source_estimate VALUES (?,?,?,?,?,?)
                        ON CONFLICT(week,film) DO UPDATE SET gross=excluded.gross,updated_ms=excluded.updated_ms''',
                        (wk,norm(title),gross,ms,ms,int(not baseline and seen_empty)))
                self.log("source: table changed", {"week": wk, "films": len(rows), "first": [v[0] for v in list(rows.values())[:3]]})
                self.last_src[wk] = rows
            out[wk] = rows
        self.db.execute('DELETE FROM source_empty_archive WHERE ms<?',(int(time.time()*1000)-14*86400000,))
        self.db.execute('DELETE FROM source_raw WHERE ms<? AND NOT EXISTS (SELECT 1 FROM source_empty_archive WHERE hash=source_raw.hash)',(int(time.time()*1000)-14*86400000,))
        self.db.execute('DELETE FROM source_fetches WHERE ms<?',(int(time.time()*1000)-30*86400000,))
        return out

    def paper(self, mks, books, src):
        for cond, ev, film, nth, lo, hi, yes, end_iso, rate, q in mks:
            if self.db.execute("SELECT 1 FROM bets WHERE cond = ?", (cond,)).fetchone():
                continue
            wk = bom_week(end_iso)
            if wk in self.baseline:
                continue
            row = (src.get(wk) or {}).get(norm(film))
            if not row or not (lo <= row[1] < hi):
                continue
            now=int(time.time()*1000)
            signal=self.db.execute('SELECT first_ms,eligible FROM source_estimate WHERE week=? AND film=?',(wk,norm(film))).fetchone()
            meta=self.book_meta.get(yes,{})
            reason=('old_or_unknown_signal' if not signal or not signal[1] or not 0<=now-signal[0]<=MAX_SIGNAL_AGE_MS else
                    'stale_book' if not 0< meta.get('server_ms',0)<=now+1000 or not 0<=now-meta.get('request_ms',0)<=MAX_BOOK_AGE_MS or meta.get('request_ms',0)<signal[0] else 'fresh')
            self.db.execute('INSERT INTO paper_evidence VALUES (?,?,?,?,?,?,?,?)',
                (now,cond,VERSION,signal[0] if signal else None,meta.get('server_ms'),meta.get('received_ms'),reason,json.dumps(books.get(yes,([],[]))[1])))
            if reason!='fresh':continue
            gross = row[1]
            margin = min(gross - lo, hi - gross) / gross
            bids, asks = books.get(yes, ([], []))
            ms = int(time.time() * 1000)
            ask0 = asks[0][0] if asks else None
            if margin < MARGIN or ask0 is None or ask0 > MAX_ASK:
                st = "skip: near boundary" if margin < MARGIN else ("skip: no asks" if ask0 is None else f"skip: price {ask0:.3f}")
                self.db.execute("INSERT INTO bets (cond, ms, film, week, gross, lo, hi, margin, ask, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                (cond, ms, film, wk, gross, lo, hi, margin, ask0, st))
                self.log("paper", {"film": film, "gross": gross, "range": q[:70], "result": st})
                continue
            sh = cost = f = 0.0
            for p, s in asks:
                if p > MAX_ASK or cost >= STAKE:
                    break
                take = min(s, (STAKE - cost) / p)
                sh += take
                cost += take * p
                f += take*rate*p*(1-p)
            self.db.execute("INSERT INTO bets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)",
                            (cond, ms, film, wk, gross, lo, hi, margin, ask0, sh, cost, f, "bought" if sh >= 1 else "skip: too few shares"))
            self.log("paper: bought", {"film": film, "gross": gross, "range": q[:70], "price": ask0, "shares": round(sh, 2), "$": round(cost, 2)})

    def settle(self):
        for cond, sh, cost, f in self.db.execute("SELECT cond, shares, cost, fee FROM bets WHERE status IN ('bought', '\u043a\u0443\u043f\u043b\u0435\u043d\u043e') AND settled_ms IS NULL").fetchall():
            try:
                m = (get(f"{GAMMA}/markets?condition_ids={cond}&closed=true") or [None])[0]
            except Exception:  # noqa: BLE001
                continue
            if not m or not m.get("closed"):
                continue
            pr = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
            if len(pr) != 2 or max(pr) < 0.99:
                continue
            won = int(pr[0] > 0.5)
            self.db.execute("UPDATE bets SET won = ?, pnl = ?, settled_ms = ?, status = 'settled' WHERE cond = ?",
                            (won, (sh if won else 0.0) - cost - f, int(time.time() * 1000), cond))
            self.log("settlement", {"market": cond[:12], "won": won})

    def run(self):
        self.log("start", {"version":VERSION,"Q_S": Q_S, "SRC_S": SRC_S, "stake_usd": STAKE, "margin": MARGIN})
        last_src = last_settle = 0.0
        src = {}
        while True:
            t0 = time.time()
            try:
                mks = self.markets()
                books = self.quotes(mks)
                if time.time() - last_src >= SRC_S:
                    src = self.source(sorted({bom_week(r[7]) for r in mks if r[7]}))
                    last_src = time.time()
                candidates=[]
                for r in mks:
                    signal=self.db.execute('SELECT first_ms,eligible FROM source_estimate WHERE week=? AND film=?',(bom_week(r[7]),norm(r[2]))).fetchone()
                    if signal and signal[1] and 0<=int(time.time()*1000)-signal[0]<=MAX_SIGNAL_AGE_MS and not self.db.execute('SELECT 1 FROM bets WHERE cond=?',(r[0],)).fetchone():
                        candidates.append(r)
                if candidates:
                    fresh=self.quotes(candidates)
                    self.paper(candidates,fresh,src)
                if time.time() - last_settle >= SETTLE_S:
                    self.settle()
                    last_settle = time.time()
            except Exception as ex:  # noqa: BLE001
                self.log("error", str(ex)[:200])
            time.sleep(max(5.0, Q_S - (time.time() - t0)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    Watch(ap.parse_args()).run()


if __name__ == "__main__":
    main()
