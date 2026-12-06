"""Estimated investment returns of members of Congress, executive-branch
officials and company insiders, from the trades they disclosed.

Two jobs:
  python performance.py [--budget 1500]   fetch daily closing prices for every
                                          ticker they bought (Yahoo Finance,
                                          Stooq as a fallback) into insider.db
  build(con)                              called by report.py: returns the
                                          data behind the Returns tab

Method (shown on the page too)
------------------------------
Each disclosed purchase is a "lot". Congress and officials report a dollar
range, not an amount, so a lot's size is a range: low end, midpoint (the
likely estimate) and high end. A purchase costs the closing price on its
trade date. Later sales of the same ticker by the same person close lots
first-in, first-out at that day's close; a lot nobody sold is valued at the
latest close. Company insiders (SEC Form 4) report exact shares and prices,
so their sizes and prices are exact and their range collapses to one number.

For a period (year to date, 1 year, 3 years, all), every lot held at some
point in it counts from the later of its purchase or the period start to the
earlier of its sale or the period end. The return is dollar-weighted: total
gain divided by the money at work. Best and worst cases pick, for every lot,
the low or high end of its reported range so the return is as high (or as
low) as the disclosures allow. Likely uses midpoints. The S&P 500 figure is
what the same dollars would have earned in SPY over the same days.

Sales of shares we never saw bought are left out (we don't know their cost);
so are options, crypto and assets without a price history.
"""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import json
import os
import re
import sqlite3
import time
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("INSIDER_DB", os.path.join(HERE, "insider.db"))
HISTORY_START = dt.date(2022, 12, 1)    # earliest price we ever need
BENCH = "SPY"

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock_prices (
    ticker TEXT NOT NULL,
    day    TEXT NOT NULL,
    close  REAL NOT NULL,          -- adjusted for splits and dividends when the source gives it
    PRIMARY KEY (ticker, day)
);
CREATE TABLE IF NOT EXISTS stock_price_meta (
    ticker  TEXT PRIMARY KEY,
    fetched TEXT NOT NULL,         -- UTC date of the last attempt
    status  TEXT NOT NULL          -- ok / none (no source has it)
);
"""

SKIP_ATYPE = re.compile(r"^(OP|CT)$|option|crypto", re.I)   # options and crypto: price ≠ the stock's


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.executescript(SCHEMA)
    return con


def symbol(t: str | None) -> str | None:
    """A ticker as Yahoo spells it, or None if it can't be one."""
    t = (t or "").strip().upper().replace(".", "-").replace("/", "-")
    return t if re.fullmatch(r"[A-Z][A-Z0-9\-]{0,7}", t) and t not in ("N-A", "NA", "NONE") else None


def side(tx: str | None) -> str | None:
    tx = (tx or "").lower()
    if tx in ("p", "buy", "purchase") or tx.startswith("purchase"):
        return "buy"
    if tx == "s" or "sale" in tx or "sell" in tx or "sold" in tx:
        return "sell"
    return None


# ---------------------------------------------------------------- investors and trades

def load_events(con) -> tuple[dict, dict, dict]:
    """investors: id -> metadata; events: (id, ticker) -> trades; coverage: group -> first date."""
    import report   # reuse the loaders the other tabs use
    investors, events, skipped = {}, defaultdict(list), defaultdict(lambda: defaultdict(int))
    coverage = {}

    def add(iid, meta, ticker, date, sd, lo, hi, *, shares=None, price=None, atype="", url="", asset=""):
        if not date or sd is None:
            return
        tk = symbol(ticker)
        if SKIP_ATYPE.search(atype or ""):
            skipped[iid]["options/crypto"] += 1
            return
        if not tk:
            skipped[iid]["no ticker"] += 1
            return
        if lo is None:
            return
        hi = hi if hi and hi >= lo else lo
        investors.setdefault(iid, meta)
        events[(iid, tk)].append({"d": date, "s": sd, "lo": float(lo), "hi": float(hi), "sh": shares,
                                  "px": price, "url": url, "asset": asset})

    # Congress (House PDFs and Senate data pushed from the home PC), all history we hold.
    cong = report.load_congress(con, "1990-01-01")["trades"]
    for r in cong:
        if r.get("paper"):
            continue
        iid = "m:" + r["mkey"]
        meta = {"name": r["member"], "group": "Congress",
                "sub": "Senate" if r["chamber"] == "Senate" else f"House · {r['state']}".rstrip(" ·")}
        add(iid, meta, r["ticker"], r["date"], side(r["tx"]), r["lo"], r["hi"], atype=r.get("atype"),
            url=r["url"], asset=r.get("asset", ""))
    # Coverage = earliest disclosure we hold (trade dates can be years older or mistyped).
    dates = [r["filed"] for r in cong if r.get("filed") and not r.get("paper")]
    if dates:
        coverage["Congress"] = min(dates)

    # Executive branch (OGE 278-T).
    ex = report.load_executive(con, "1990-01-01")
    for r in ex["trades"]:
        if r.get("paper"):
            continue
        meta = {"name": r["member"], "group": "Executive",
                "sub": ", ".join(x for x in (r.get("title"), r.get("agency")) if x)}
        add(r["mkey"], meta, r["ticker"], r["date"], side(r["tx"]), r["lo"], r["hi"], url=r["url"],
            asset=r.get("asset", ""))
    dates = [r["filed"] for r in ex["trades"] if r.get("filed") and not r.get("paper")]
    if dates:
        coverage["Executive"] = min(dates)

    # Company insiders: open-market buys (P) and sales (S) on Form 4, exact shares and prices.
    try:
        q = """
        SELECT f.accession, f.ticker, f.issuer_name, f.url, t.code, MIN(t.trans_date) AS d,
               SUM(t.shares) AS sh, SUM(t.value) AS v
        FROM filings f JOIN transactions t USING (accession)
        WHERE f.form IN ('4','4/A') AND t.is_derivative = 0 AND t.code IN ('P','S')
        GROUP BY f.accession, t.code"""
        owners = {}
        for o in con.execute("SELECT accession, owner_cik, owner_name, is_director, is_officer, "
                             "is_ten_pct, officer_title FROM owners"):
            owners.setdefault(o[0], o)
        for acc, ticker, issuer, url, code, d, sh, v in con.execute(q):
            o = owners.get(acc)
            if not o or not sh or not v or not d:
                continue
            px = v / sh
            if v > 5e9 or (px > 20000 and not (ticker or "").startswith("BRK")):
                continue   # a price typed in the wrong unit; report.py flags these too
            role = o[6] or ("Director" if o[3] else "10% owner" if o[5] else "Officer" if o[4] else "")
            meta = {"name": report.title_case(o[2]), "group": "Insider",
                    "sub": ", ".join(x for x in (role, issuer) if x)}
            # Sized by the exact dollar value but priced at the day's close like everyone
            # else: Form 4 prices are not adjusted for later splits, our price history is.
            add("i:" + (o[1] or o[2]), meta, ticker, d, side(code), v, v, url=url)
        first = con.execute("SELECT MIN(day) FROM index_days").fetchone()[0]
        if first:
            coverage["Insider"] = first
    except sqlite3.OperationalError:
        pass
    return investors, events, {"coverage": coverage, "skipped": skipped}


# ---------------------------------------------------------------- prices

def wanted_tickers(con) -> dict[str, str]:
    """Ticker -> earliest date we need a price for (tickers someone bought, plus SPY)."""
    _, events, _ = load_events(con)
    need = {}
    for (_, tk), evs in events.items():
        if any(e["s"] == "buy" for e in evs):
            d = min(e["d"] for e in evs)
            need[tk] = min(need.get(tk, d), d)
    need[BENCH] = HISTORY_START.isoformat()
    return need


def collect_prices(con, budget: float) -> None:
    import rules
    need = wanted_tickers(con)
    today = dt.date.today().isoformat()
    meta = {r[0]: (r[1], r[2]) for r in con.execute("SELECT * FROM stock_price_meta")}
    last = dict(con.execute("SELECT ticker, MAX(day) FROM stock_prices GROUP BY ticker"))
    # New tickers first, then the stalest; tickers no source has are retried weekly.
    todo = []
    for tk in need:
        f, status = meta.get(tk, ("", "new"))
        if f == today:
            continue
        if status == "none" and f > (dt.date.today() - dt.timedelta(days=7)).isoformat():
            continue
        todo.append((status != "new", f, tk))
    todo.sort()
    t0, done, full, failed = time.time(), 0, 0, 0
    print(f"Prices: {len(need)} tickers wanted, {len(todo)} to refresh", flush=True)
    for _, _, tk in todo:
        if time.time() - t0 > budget:
            print(f"  budget reached; {len(todo) - done} left for the next run")
            break
        start = max(HISTORY_START, dt.date.fromisoformat(need[tk]) - dt.timedelta(days=10))
        rows = None
        if tk in last:
            # Recent month only; if the overlap no longer matches (a new dividend
            # or split re-scales adjusted history), fetch everything again.
            recent = rules._yahoo(tk, dt.date.today() - dt.timedelta(days=35))
            old = dict(con.execute("SELECT day, close FROM stock_prices WHERE ticker = ? AND day >= ?",
                                   (tk, (dt.date.today() - dt.timedelta(days=35)).isoformat())))
            same = [d for d, c in recent if d in old]
            if recent and same and all(abs(old[d] / c - 1) < 0.002 for d, c in recent if d in old):
                rows = recent
            first = con.execute("SELECT MIN(day) FROM stock_prices WHERE ticker = ?", (tk,)).fetchone()[0]
            if rows and first and first > (start + dt.timedelta(days=10)).isoformat():
                rows = None   # we now need older history than we hold
        if rows is None:
            rows = rules._yahoo(tk, start) or rules._stooq(tk.replace("-", "."), start)
            if rows:
                con.execute("DELETE FROM stock_prices WHERE ticker = ?", (tk,))
                full += 1
        if rows:
            con.executemany("INSERT OR REPLACE INTO stock_prices VALUES (?,?,?)", [(tk, d, c) for d, c in rows])
        else:
            failed += 1
        con.execute("INSERT OR REPLACE INTO stock_price_meta VALUES (?,?,?)",
                    (tk, today, "ok" if rows or tk in last else "none"))
        done += 1
        if done % 50 == 0:
            con.commit()
            print(f"  {done}/{len(todo)} ({full} full histories, {failed} without prices)", flush=True)
        time.sleep(0.3)
    con.commit()
    print(f"Prices: refreshed {done} tickers ({full} full histories, {failed} without prices) "
          f"in {time.time() - t0:.0f}s")


class Prices:
    def __init__(self, con):
        self.days, self.close = {}, {}
        rows = defaultdict(list)
        for tk, d, c in con.execute("SELECT ticker, day, close FROM stock_prices ORDER BY ticker, day"):
            rows[tk].append((d, c))
        for tk, r in rows.items():
            self.days[tk] = [d for d, _ in r]
            self.close[tk] = [c for _, c in r]

    def has(self, tk):
        return tk in self.days

    def first_ok(self, tk) -> str:
        """Trades more than 5 days before a ticker's first price are a different (renamed or reused) symbol."""
        return (dt.date.fromisoformat(self.days[tk][0]) - dt.timedelta(days=5)).isoformat()

    def last_day(self, tk):
        return self.days[tk][-1] if tk in self.days else None

    def at(self, tk, day: str) -> float | None:
        """Close on `day`, or the last one before it (or the first one after, for a day before listing)."""
        ds = self.days.get(tk)
        if not ds:
            return None
        i = bisect.bisect_right(ds, day) - 1
        return self.close[tk][max(i, 0)]


# ---------------------------------------------------------------- lots

def lots_for(evs: list[dict], prices: Prices, tk: str) -> tuple[list[dict], int, float, int]:
    """FIFO lots for one person and ticker. Returns (lots, unmatched sales, unmatched $, unpriced buys)."""
    open_, closed, unmatched, unmatched_usd, unpriced = [], [], 0, 0.0, 0
    for e in sorted(evs, key=lambda e: (e["d"], e["s"] != "buy")):
        mid = (e["lo"] + e["hi"]) / 2
        if e["d"] < prices.first_ok(tk):
            if e["s"] == "buy":
                unpriced += 1
            continue
        px = e["px"] or prices.at(tk, e["d"])
        if not px:
            continue
        sh = e["sh"] or mid / px
        if e["s"] == "buy":
            open_.append({"b": e["d"], "p0": px, "sh": sh, "klo": e["lo"] / mid, "khi": e["hi"] / mid,
                          "x": None, "p1": None, "url": e["url"]})
            continue
        left = sh
        while left > 1e-9 and open_:
            lot = open_[0]
            take = min(left, lot["sh"])
            closed.append({**lot, "sh": take, "x": e["d"], "p1": px})
            lot["sh"] -= take
            left -= take
            if lot["sh"] <= 1e-9:
                open_.pop(0)
        if left > sh * 0.05:
            unmatched += 1
            unmatched_usd += left * px
    return closed + open_, unmatched, unmatched_usd, unpriced


def period_parts(lots, prices: Prices, tk: str, start: str, end: str) -> list[tuple]:
    """(capital at period start or purchase, return, benchmark return, klo, khi) for each lot held in the period."""
    out = []
    for L in lots:
        if L["b"] > end or (L["x"] and L["x"] <= start):
            continue
        s_day = max(L["b"], start)
        e_day = min(L["x"], end) if L["x"] else end
        p_s = L["p0"] if L["b"] >= start else prices.at(tk, start)
        p_e = L["p1"] if L["x"] and L["x"] <= end else prices.at(tk, end)
        b_s, b_e = prices.at(BENCH, s_day), prices.at(BENCH, e_day)
        if not p_s or not p_e:
            continue
        cap = L["sh"] * p_s
        out.append((cap, p_e / p_s - 1, (b_e / b_s - 1) if b_s and b_e else 0.0, L["klo"], L["khi"]))
    return out


def summarize(parts) -> list | None:
    """[worst, likely, best return, worst, likely, best gain $, capital (likely), S&P 500 return, lots]."""
    if not parts:
        return None
    cap = sum(c for c, *_ in parts)
    if cap <= 0:
        return None
    likely = sum(c * r for c, r, *_ in parts) / cap
    bench = sum(c * b for c, _, b, *_ in parts) / cap

    def extreme(sign):
        # Dinkelbach: the best (worst) dollar-weighted return puts each lot at the
        # high end of its range if it beats (trails) the current ratio, else the low end.
        R = likely
        for _ in range(30):
            w = [c * (kh if sign * (r - R) > 0 else kl) for c, r, _, kl, kh in parts]
            R2 = sum(wi * p[1] for wi, p in zip(w, parts)) / sum(w)
            if abs(R2 - R) < 1e-12:
                break
            R = R2
        return R

    g_mid = sum(c * r for c, r, *_ in parts)
    g_hi = sum(c * r * (kh if r > 0 else kl) for c, r, _, kl, kh in parts)
    g_lo = sum(c * r * (kl if r > 0 else kh) for c, r, _, kl, kh in parts)
    rnd = lambda x: round(x, 4)
    return [rnd(extreme(-1)), rnd(likely), rnd(extreme(1)), round(g_lo), round(g_mid), round(g_hi),
            round(cap), rnd(bench), len(parts)]


def periods(as_of: dt.date) -> list[dict]:
    y = lambda n: as_of.replace(year=as_of.year - n) if not (as_of.month == 2 and as_of.day == 29) \
        else as_of.replace(year=as_of.year - n, day=28)
    return [{"key": "ytd", "label": "Year to date", "start": dt.date(as_of.year, 1, 1).isoformat()},
            {"key": "1y", "label": "1 year", "start": y(1).isoformat()},
            {"key": "2y", "label": "2 years", "start": y(2).isoformat()},
            {"key": "3y", "label": "3 years", "start": y(3).isoformat()}]


def build(con) -> dict | None:
    con.executescript(SCHEMA)
    prices = Prices(con)
    if not prices.has(BENCH):
        return None
    as_of = prices.last_day(BENCH)
    investors, events, info = load_events(con)
    cov = info["coverage"]
    pers = periods(dt.date.fromisoformat(as_of))
    stale_cut = (dt.date.fromisoformat(as_of) - dt.timedelta(days=10)).isoformat()
    by_inv = defaultdict(dict)
    for (iid, tk), evs in events.items():
        by_inv[iid][tk] = evs
    out, detail = [], {}
    for iid, tks in by_inv.items():
        meta = investors[iid]
        holdings, all_parts = [], {p["key"]: [] for p in pers}
        unpriced, unmatched, unmatched_usd = 0, 0, 0.0
        for tk, evs in tks.items():
            if not any(e["s"] == "buy" for e in evs):
                unmatched += sum(1 for e in evs if e["s"] == "sell")
                continue
            if not prices.has(tk):
                unpriced += sum(1 for e in evs if e["s"] == "buy")
                continue
            lots, um, um_usd, up = lots_for(evs, prices, tk)
            unpriced += up
            unmatched += um
            unmatched_usd += um_usd
            h = {"t": tk, "asset": next((e["asset"] for e in evs if e.get("asset")), ""),
                 "open": round(sum(L["sh"] for L in lots if not L["x"]) * prices.at(tk, as_of)),
                 "stale": prices.last_day(tk) < stale_cut,
                 "tr": [[e["d"], e["s"][0], round(e["lo"]), round(e["hi"]), e["url"]] for e in sorted(evs, key=lambda e: e["d"])],
                 "p": {}}
            for p in pers:
                parts = period_parts(lots, prices, tk, p["start"], as_of)
                all_parts[p["key"]] += parts
                s = summarize(parts)
                if s:
                    h["p"][p["key"]] = s
            if h["p"]:
                holdings.append(h)
        res = {k: s for k, v in all_parts.items() if (s := summarize(v))}
        if not res:
            continue
        sk = info["skipped"].get(iid, {})
        detail[iid] = holdings
        out.append({"id": iid, **meta, "p": res,
                    "skip": {"unpriced": unpriced, "unmatched": unmatched, "unmatchedUsd": round(unmatched_usd),
                             **{k: v for k, v in sk.items()}}})
    out.sort(key=lambda r: -max(s[4] for s in r["p"].values()))
    bench = {p["key"]: round(prices.at(BENCH, as_of) / prices.at(BENCH, p["start"]) - 1, 4) for p in pers}
    # Holdings go in a second file the page loads only when someone opens a person.
    return {"asOf": as_of, "periods": pers, "coverage": cov, "spy": bench, "investors": out,
            "tickersPriced": len(prices.days), "holdings": detail}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=float, default=1500, help="seconds to spend fetching prices")
    ap.add_argument("--summary", action="store_true", help="print the top of each ranking")
    a = ap.parse_args()
    con = connect()
    if a.budget > 0:
        collect_prices(con, a.budget)
    if a.summary:
        d = build(con)
        if not d:
            print("No benchmark prices yet")
            return
        print(f"as of {d['asOf']}; coverage {d['coverage']}; {len(d['investors'])} investors; "
              f"{d['tickersPriced']} tickers priced; SPY {d['spy']}")
        h = d.pop("holdings")
        print(f"perf.json {len(json.dumps(d, separators=(',', ':'))) / 1e6:.2f} MB, "
              f"perf-holdings.json {len(json.dumps(h, separators=(',', ':'))) / 1e6:.2f} MB")
        for g in ("Congress", "Executive", "Insider"):
            rs = [r for r in d["investors"] if r["group"] == g]
            sk = defaultdict(int)
            for r in rs:
                for k, v in r["skip"].items():
                    sk[k] += v
            print(f"{g}: {len(rs)} people, {sum(len(h[r['id']]) for r in rs)} holdings; left out {dict(sk)}")
        for g in ("Congress", "Executive", "Insider"):
            for k in ("ytd", "1y", "3y"):
                rows = [r for r in d["investors"] if r["group"] == g and k in r["p"] and r["p"][k][8] >= 3]
                rows.sort(key=lambda r: -r["p"][k][1])
                print(f"-- {g} {k}: {len(rows)} with 3+ lots")
                for r in rows[:5]:
                    s = r["p"][k]
                    print(f"   {r['name'][:28]:28} {s[1]*100:7.1f}% ({s[0]*100:.1f}..{s[2]*100:.1f}) "
                          f"gain ${s[4]:,} cap ${s[6]:,} spy {s[7]*100:.1f}% lots {s[8]}")


if __name__ == "__main__":
    main()
