"""Read-only collector for official 2026 US election returns in NC and CA and matching Polymarket books (I023).

Poll official returns and YES books every POLL_S seconds. Store compressed returns and best quotes when they change.

    python tools/watch.py --db elec.db
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timezone

GAMMA, CLOB = "https://gamma-api.polymarket.com", "https://clob.polymarket.com"
POLL_S, LIST_S = 30, 6 * 3600
VERSION = 'elec-observability.1'
SOURCE_HISTORY_MS = 7 * 86400000
SOURCES = {"nc": "https://er.ncsbe.gov/enr/20261103/data/results_0.txt",
           "ca_status": "https://api.sos.ca.gov/returns/status",
           "ca_gov": "https://api.sos.ca.gov/returns/governor",
           "ca_house": "https://api.sos.ca.gov/returns/us-rep/district/all",
           "ca_props": "https://api.sos.ca.gov/returns/ballot-measures"}
RX = re.compile(r"\b(North Carolina|California|NC-\d+|CA-\d+)\b")
SCHEMA = """
CREATE TABLE IF NOT EXISTS snap (ms INTEGER, src TEXT, sha TEXT, body BLOB);
CREATE TABLE IF NOT EXISTS mk (tok TEXT PRIMARY KEY, cond TEXT, ev TEXT, title TEXT, q TEXT, item TEXT, end_iso TEXT, rate REAL);
CREATE TABLE IF NOT EXISTS q (ms INTEGER, tok TEXT, bid REAL, bid_sz REAL, ask REAL, ask_sz REAL);
CREATE INDEX IF NOT EXISTS q_tok ON q (tok, ms);
CREATE TABLE IF NOT EXISTS log (ms INTEGER, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS source_fetches (
 id INTEGER PRIMARY KEY, src TEXT NOT NULL, url TEXT NOT NULL, attempt INTEGER NOT NULL,
 request_ms INTEGER NOT NULL, received_ms INTEGER, finished_ms INTEGER,
 status TEXT NOT NULL, http INTEGER, body_bytes INTEGER, sha TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS source_fetches_status ON source_fetches(status,id);
CREATE INDEX IF NOT EXISTS source_fetches_finished ON source_fetches(finished_ms);
CREATE TABLE IF NOT EXISTS source_health (
 src TEXT PRIMARY KEY, url TEXT NOT NULL, last_request_ms INTEGER,
 last_received_ms INTEGER, last_finished_ms INTEGER, last_success_ms INTEGER,
 last_change_ms INTEGER, last_status TEXT, last_http INTEGER,
 consecutive_errors INTEGER NOT NULL DEFAULT 0, total_requests INTEGER NOT NULL DEFAULT 0,
 last_error TEXT);
"""


def fetch(url, js=True, trace=None):
    """Optional per-attempt trace; successful body persistence is outside HTTP retry handling."""
    for k in range(3):
        meta = dict(attempt=k+1, request_ms=int(time.time()*1000), received_ms=None, http=None)
        if trace:
            trace('request', meta)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (copypoly-research)",
                                                       "Content-Type": "application/json"})
            if url.startswith(f"{GAMMA}/"):
                req.add_header("Accept-Encoding", "gzip")
            with urllib.request.urlopen(req, timeout=25) as response:
                meta['http'] = response.status
                body = response.read()
                meta['received_ms'] = int(time.time()*1000)
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    body = gzip.decompress(body)
                value = json.loads(body) if js else body
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, urllib.error.HTTPError):
                meta.update(http=exc.code, received_ms=int(time.time()*1000))
            meta.update(finished_ms=int(time.time()*1000), error=type(exc).__name__)
            if trace:
                trace('error', meta)
            if k == 2:
                raise
            time.sleep(2 + 2 * k)
        else:
            meta.update(finished_ms=int(time.time()*1000), body_bytes=len(body))
            if trace:
                trace('success', meta, body)
            return value


def post(url, data):
    req = urllib.request.Request(url, data=json.dumps(data).encode(), headers={"User-Agent": "copypoly-research", "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


class Watch:
    def __init__(self, a):
        self.db = sqlite3.connect(a.db, isolation_level=None, timeout=20)
        self.db.execute("PRAGMA journal_mode=WAL").fetchone()
        self.db.executescript(SCHEMA)
        prior = self.db.execute("SELECT src, sha, max(ms) FROM snap GROUP BY src").fetchall()
        self.last_sha = {s: h for s, h, _ in prior}
        self.last_snapshot_ms = {s: ms for s, _, ms in prior}
        self.last_q = {}
        self.toks = []
        self.last_source_prune = 0
        self.recover_source_requests()

    def recover_source_requests(self):
        """A previous process's unfinished request must not remain a successful heartbeat."""
        stamp = int(time.time()*1000)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self.db.execute("""UPDATE source_fetches SET status='error', finished_ms=?,
                error='InterruptedBeforeCompletion' WHERE status='request'""", (stamp,))
            self.db.execute("""UPDATE source_health SET last_status='error', last_http=NULL,
                last_finished_ms=?, last_error='InterruptedBeforeCompletion',
                consecutive_errors=consecutive_errors+1 WHERE last_status='request'""", (stamp,))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def begin_source_request(self, src, url, meta):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            cursor = self.db.execute("""INSERT INTO source_fetches(src,url,attempt,request_ms,status)
                VALUES(?,?,?,?,'request')""", (src,url,meta['attempt'],meta['request_ms']))
            self.db.execute("""INSERT INTO source_health(src,url,last_request_ms,last_change_ms,last_status,total_requests)
                VALUES(?,?,?,?,'request',1) ON CONFLICT(src) DO UPDATE SET url=excluded.url,
                last_request_ms=excluded.last_request_ms,last_status='request',last_http=NULL,
                total_requests=source_health.total_requests+1""",
                (src,url,meta['request_ms'],self.last_snapshot_ms.get(src)))
            self.db.commit()
            return cursor.lastrowid
        except Exception:
            self.db.rollback()
            raise

    def finish_source_request(self, fetch_id, src, meta, body=None):
        error = meta.get('error')
        sha = hashlib.sha1(body).hexdigest() if body is not None else None
        changed = body is not None and sha != self.last_sha.get(src)
        status = 'error' if error else 'success' if changed else 'unchanged'
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if changed:
                self.db.execute('INSERT INTO snap VALUES(?,?,?,?)',
                                (meta['received_ms'],src,sha,zlib.compress(body,6)))
            self.db.execute("""UPDATE source_fetches SET received_ms=?,finished_ms=?,status=?,
                http=?,body_bytes=?,sha=?,error=? WHERE id=?""",
                (meta['received_ms'],meta['finished_ms'],status,meta['http'],meta.get('body_bytes'),sha,error,fetch_id))
            if error:
                self.db.execute("""UPDATE source_health SET last_received_ms=coalesce(?,last_received_ms),
                    last_finished_ms=?,last_status='error',last_http=?,last_error=?,
                    consecutive_errors=consecutive_errors+1 WHERE src=?""",
                    (meta['received_ms'],meta['finished_ms'],meta['http'],error,src))
            else:
                self.db.execute("""UPDATE source_health SET last_received_ms=?,last_finished_ms=?,
                    last_success_ms=?,last_change_ms=coalesce(?,last_change_ms),last_status=?,
                    last_http=?,last_error=NULL,consecutive_errors=0 WHERE src=?""",
                    (meta['received_ms'],meta['finished_ms'],meta['received_ms'],
                     meta['received_ms'] if changed else None,status,meta['http'],src))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        if changed:
            if src in self.last_sha:
                self.log('source: changed', {'src':src,'bytes':len(body)})
            self.last_sha[src] = sha
            self.last_snapshot_ms[src] = meta['received_ms']

    def prune_source_fetches(self):
        stamp = int(time.time()*1000)
        if stamp-self.last_source_prune < 3600000:
            return
        self.db.execute('''DELETE FROM source_fetches WHERE id IN (
            SELECT id FROM source_fetches WHERE finished_ms<? ORDER BY finished_ms LIMIT 5000)''',
            (stamp-SOURCE_HISTORY_MS,))
        self.last_source_prune = stamp

    def log(self, kind, d):
        self.db.execute("INSERT INTO log VALUES (?, ?, ?)", (int(time.time() * 1000), kind, json.dumps(d, ensure_ascii=False)))
        print(f"[{datetime.now(timezone.utc):%m-%d %H:%M:%S}] {kind}: {json.dumps(d, ensure_ascii=False)}", flush=True)

    def list_markets(self):
        n_ev, toks = 0, []
        for off in range(0, 2000, 100):
            evs = fetch(f"{GAMMA}/events?active=true&closed=false&limit=100&offset={off}&tag_slug=elections") or []
            for e in evs:
                if not ("2026-11-03" <= (e.get("endDate") or "")[:10] <= "2026-11-12"):
                    continue
                tags = " ".join(t.get("slug") or "" for t in e.get("tags") or [])
                if not (RX.search(e.get("title") or "") or "north-carolina" in tags or "california" in tags):
                    continue
                n_ev += 1
                for m in e.get("markets") or []:
                    tk = json.loads(m.get("clobTokenIds") or "[]")
                    if len(tk) != 2 or m.get("closed"):
                        continue
                    fs = m.get("feeSchedule") or {}
                    rate = float(fs["rate"]) if "rate" in fs else (0.0 if not m.get("feesEnabled", True) else 0.04)
                    self.db.execute("INSERT OR REPLACE INTO mk VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                    (str(tk[0]), m["conditionId"], e.get("slug"), e.get("title"), m.get("question"), m.get("groupItemTitle"),
                                     m.get("endDate") or e.get("endDate"), rate))
                    toks.append(str(tk[0]))
            if len(evs) < 100:
                break
        self.toks = toks
        self.log("markets", {"events": n_ev, "markets": len(toks)})

    def sources(self):
        for src, url in SOURCES.items():
            fetch_id = None
            def trace(kind, meta, body=None):
                nonlocal fetch_id
                if kind == 'request':
                    fetch_id = self.begin_source_request(src,url,meta)
                else:
                    self.finish_source_request(fetch_id,src,meta,body)
            try:
                fetch(url, js=False, trace=trace)
            except Exception as ex:  # noqa: BLE001
                self.log("source: error", {"src": src, "error": str(ex)[:120]})
                continue
        self.prune_source_fetches()

    def books(self):
        ms = int(time.time() * 1000)
        for i in range(0, len(self.toks), 200):
            try:
                bs = post(f"{CLOB}/books", [{"token_id": t} for t in self.toks[i:i + 200]]) or []
            except Exception as ex:  # noqa: BLE001
                self.log("books: error", str(ex)[:120])
                continue
            for b in bs:
                bids = [(float(x["price"]), float(x["size"])) for x in b.get("bids") or []]
                asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []]
                bb = max(bids, default=(None, None))
                aa = min(asks, default=(None, None))
                row = (bb[0], bb[1], aa[0], aa[1])
                t = str(b.get("asset_id"))
                if row != self.last_q.get(t):
                    self.db.execute("INSERT INTO q VALUES (?, ?, ?, ?, ?, ?)", (ms, t) + row)
                    self.last_q[t] = row

    def run(self):
        self.log("start", {"version":VERSION,"sources": list(SOURCES), "poll_seconds": POLL_S})
        last_list = 0.0
        while True:
            t0 = time.time()
            try:
                if t0 - last_list >= LIST_S:
                    self.list_markets()
                    last_list = t0
                self.sources()
                self.books()
            except Exception as ex:  # noqa: BLE001
                self.log("error", str(ex)[:200])
            time.sleep(max(3.0, POLL_S - (time.time() - t0)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    Watch(ap.parse_args()).run()


if __name__ == "__main__":
    main()
