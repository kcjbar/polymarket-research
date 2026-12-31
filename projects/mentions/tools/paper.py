"""Forward paper trading for word-mention markets (I004.9). Uses read-only market data.

Poll open mention markets every Q_S seconds. Combine historical and settled results to estimate frequency by speaker and word.
Between 26 and 22 hours before the deadline, simulate a STAKE-sized NO purchase if the YES midpoint exceeds the frequency by at least EDGE. Infer NO asks from YES bids.

    python tools/paper.py --db mentions.db --base mentions_base.json
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sqlite3
import time
import urllib.request
from datetime import datetime, timezone

GAMMA, CLOB = "https://gamma-api.polymarket.com", "https://clob.polymarket.com"
Q_S, SETTLE_S = 300, 1800
STAKE, EDGE, MIN_N, MAX_NO = 5.0, 0.15, 4, 0.97
WIN_LO_S, WIN_HI_S = 22 * 3600, 26 * 3600
RX = re.compile(r'^Will (.{2,40}?) say "([^"]{2,40})"', re.I)
SCHEMA = """
CREATE TABLE IF NOT EXISTS mk (cond TEXT PRIMARY KEY, ev TEXT, pair TEXT, yes TEXT, end_ts INTEGER, rate REAL, q TEXT);
CREATE TABLE IF NOT EXISTS bets (cond TEXT PRIMARY KEY, ms INTEGER, ev TEXT, pair TEXT, base REAL, n_base INTEGER, mid REAL, edge REAL,
    no_ask REAL, no_ask_sz REAL, shares REAL, cost REAL, fee REAL, status TEXT, won_yes INTEGER, pnl REAL, settled_ms INTEGER);
CREATE TABLE IF NOT EXISTS seen (cond TEXT PRIMARY KEY, ms INTEGER, pair TEXT, base REAL, n_base INTEGER, mid REAL, bid REAL, ask REAL);
CREATE TABLE IF NOT EXISTS own (cond TEXT PRIMARY KEY, pair TEXT, won_yes INTEGER, ms INTEGER);
CREATE TABLE IF NOT EXISTS log (ms INTEGER, kind TEXT, detail TEXT);
"""


def get(url, data=None):
    for k in range(4):
        try:
            req = urllib.request.Request(url, data=data, headers={"User-Agent": "copypoly-mentions", "Content-Type": "application/json"})
            if url.startswith(f"{GAMMA}/"):
                req.add_header("Accept-Encoding", "gzip")
            with urllib.request.urlopen(req, timeout=40) as response:
                body = response.read()
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    body = gzip.decompress(body)
                return json.loads(body)
        except Exception:  # noqa: BLE001
            if k == 3:
                raise
            time.sleep(2 + 3 * k)


def ts(s):
    try:
        return int(datetime.fromisoformat((s or "").replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def pair_of(q):
    m = RX.search(q or "")
    return f"{m.group(1).strip().lower()}|{m.group(2).lower()}" if m else None


def buy_no(yes_bids, stake):
    """Model a dollar-sized NO purchase using one minus the YES bid. Return shares and cost."""
    sh = cost = 0.0
    for p, s in sorted(yes_bids, reverse=True):
        px = 1 - p
        if px > MAX_NO or cost >= stake:
            break
        take = min(s, (stake - cost) / px)
        sh += take
        cost += take * px
    return sh, cost


class Paper:
    def __init__(self, a):
        self.db = sqlite3.connect(a.db, isolation_level=None)
        self.db.executescript(SCHEMA)
        self.base = {k: list(v) for k, v in json.load(open(a.base, encoding="utf-8")).items()}   # pair -> [market count, YES count]
        for pair, won in self.db.execute("SELECT pair, won_yes FROM own"):
            v = self.base.setdefault(pair, [0, 0])
            v[0] += 1
            v[1] += won

    def log(self, kind, d):
        self.db.execute("INSERT INTO log VALUES (?, ?, ?)", (int(time.time() * 1000), kind, json.dumps(d, ensure_ascii=False)))
        print(f"[{datetime.now(timezone.utc):%m-%d %H:%M:%S}] {kind}: {json.dumps(d, ensure_ascii=False)}", flush=True)

    def markets(self):
        out = []
        for off in range(0, 1000, 100):
            evs = get(f"{GAMMA}/events?active=true&closed=false&tag_slug=mention-markets&limit=100&offset={off}") or []
            for e in evs:
                for m in e.get("markets") or []:
                    pair = pair_of(m.get("question"))
                    toks = json.loads(m.get("clobTokenIds") or "[]")
                    end = ts(m.get("endDate") or e.get("endDate"))
                    if not pair or len(toks) != 2 or not end or m.get("closed"):
                        continue
                    fs = m.get("feeSchedule") or {}
                    rate = float(fs["rate"]) if "rate" in fs else (0.0 if not m.get("feesEnabled", True) else 0.04)
                    row = (m["conditionId"], e.get("slug"), pair, str(toks[0]), end, rate, m.get("question"))
                    self.db.execute("INSERT OR REPLACE INTO mk VALUES (?, ?, ?, ?, ?, ?, ?)", row)
                    out.append(row)
            if len(evs) < 100:
                break
        return out

    def books(self, toks):
        out = {}
        for i in range(0, len(toks), 200):
            for b in get(f"{CLOB}/books", data=json.dumps([{"token_id": t} for t in toks[i:i + 200]]).encode()) or []:
                out[b.get("asset_id")] = ([(float(x["price"]), float(x["size"])) for x in b.get("bids") or []],
                                          [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []])
        return out

    def step(self):
        now = time.time()
        mks = self.markets()
        due = [r for r in mks if WIN_LO_S <= r[4] - now <= WIN_HI_S
               and not self.db.execute("SELECT 1 FROM seen WHERE cond = ?", (r[0],)).fetchone()]
        if not due:
            return len(mks), 0
        bk = self.books([r[3] for r in due])
        ms = int(now * 1000)
        for cond, ev, pair, yes, end, rate, q in due:
            bids, asks = bk.get(yes, ([], []))
            n, w = self.base.get(pair, [0, 0])
            bid = max((p for p, _ in bids), default=None)
            ask = min((p for p, _ in asks), default=None)
            mid = (bid + ask) / 2 if bid is not None and ask is not None else None
            base = w / n if n else None
            self.db.execute("INSERT INTO seen VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (cond, ms, pair, base, n, mid, bid, ask))
            if n < MIN_N or mid is None or mid - base < EDGE:
                continue
            sh, cost = buy_no(bids, STAKE)
            px = cost / sh if sh else None
            fee = sh * rate * px * (1 - px) if sh else 0.0
            st = "bought" if sh >= 1 else "skip: too few shares"
            self.db.execute("INSERT INTO bets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL)",
                            (cond, ms, ev, pair, base, n, mid, mid - base, 1 - bid, sum(s for p, s in bids if p == bid), sh, cost, fee, st))
            self.log("paper", {"pair": pair, "frequency": round(base, 2), "sample_size": n, "yes_mid": round(mid, 3), "no_price": round(1 - bid, 3),
                                "shares": round(sh, 1), "$": round(cost, 2), "result": st})
        return len(mks), len(due)

    def settle(self):
        rows = self.db.execute("SELECT cond, pair FROM seen WHERE cond NOT IN (SELECT cond FROM own)").fetchall()
        for cond, pair in rows:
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
            self.db.execute("INSERT INTO own VALUES (?, ?, ?, ?)", (cond, pair, won, int(time.time() * 1000)))
            v = self.base.setdefault(pair, [0, 0])
            v[0] += 1
            v[1] += won
            b = self.db.execute("SELECT shares, cost, fee FROM bets WHERE cond = ? AND status IN ('bought', '\u043a\u0443\u043f\u043b\u0435\u043d\u043e')", (cond,)).fetchone()
            if b:
                pnl = (0.0 if won else b[0]) - b[1] - b[2]
                self.db.execute("UPDATE bets SET won_yes = ?, pnl = ?, settled_ms = ?, status = 'settled' WHERE cond = ?",
                                (won, pnl, int(time.time() * 1000), cond))
                self.log("settlement", {"pair": pair, "said": won, "$": round(pnl, 2)})

    def run(self):
        self.log("start", {"historical_pairs": len(self.base), "edge": EDGE, "stake_usd": STAKE, "window_hours": [WIN_LO_S / 3600, WIN_HI_S / 3600]})
        last_settle = 0.0
        while True:
            t0 = time.time()
            try:
                n, d = self.step()
                if time.time() - last_settle >= SETTLE_S:
                    self.settle()
                    last_settle = time.time()
                    self.log("cycle", {"markets": n, "new_in_window": d})
            except Exception as ex:  # noqa: BLE001
                self.log("error", str(ex)[:200])
            time.sleep(max(5.0, Q_S - (time.time() - t0)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--base", required=True)
    Paper(ap.parse_args()).run()


if __name__ == "__main__":
    main()
