"""Macro signals for the sector graph: rate expectations, a CPI nowcast, oil, risk,
and how the sector funds relate to each other and to those signals.

Why these: sectors react to what traders EXPECT rates to be (the 2-year Treasury
and the gap between it and the Fed's rate), not to the Fed's decision itself, and
to the SURPRISE in inflation reports, not their level. CPI is fairly predictable
from gasoline and oil (known daily), recent core inflation, shelter (which lags
market rents by most of a year) and producer prices. So this module builds:

  1. Collection (python macro.py): free public data into insider.db.
       FRED (St. Louis Fed): Treasury yields, fed funds rate and target, inflation
       breakevens, real yields, WTI and Brent oil, retail gasoline, VIX, high-yield
       credit spreads, the dollar, CPI (headline, core, shelter, used cars, food,
       energy), PPI final demand, payrolls, unemployment, jobless claims.
       With FRED_API_KEY (free; a repo secret, never in code) monthly numbers come
       with the date and value of their FIRST release, so nothing uses data before
       the public had it. Without a key, release dates are estimated and marked so.
       Zillow's observed rent index (ZORI), the market-rent lead for CPI shelter.
       FOMC meeting dates from federalreserve.gov.
       Daily prices for SPY, the 11 SPDR sector funds and a few rate- and
       oil-sensitive industry funds, back to 1999 where they exist.
  2. Features, point in time (a value counts from the day it was published):
       rate expectations (2y and its 5/20/60-day changes, 2y minus fed funds =
       the market-implied path, 3-month bill minus fed funds, curve 10y-2y,
       breakevens, real yields), oil and gasoline momentum, risk (VIX, credit
       spreads, dollar), CPI nowcast and the latest CPI surprise, each also as a
       z-score against its own past 3 years.
  3. CPI nowcast: walk-forward regression of monthly CPI (headline and core) on
       gasoline, oil, recent core, shelter, food and PPI, scored out of sample
       against a naive "same as last month" guess.
  4. Sector relationships: correlations of daily moves, raw and beta-adjusted
       (fund minus beta x SPY, beta from the prior year), for the last year,
       the year ending 3 years ago and all history; and each sector's
       sensitivity to rate, curve, oil, volatility, credit and dollar moves.
  5. Lead tests: does a signal today predict a sector's beta-adjusted move over
       the next 1/5/20/60 trading days, beyond the sector's own prior 60-day
       move? Checked with a placebo (the signal shifted in time 200 times),
       Benjamini-Hochberg q-values across all tests, and first-2/3 vs last-1/3
       consistency. Tail lift: how often a BIG move (beyond the fund's own 5th or
       95th percentile) follows an extreme signal, vs 5% by chance.
  6. Fed timing: average 2y yield and sector paths from 60 trading days before
       to 40 after each change in the Fed's target rate, to show how much moves
       before the decision.
  7. Graph exports (site/graph/*.csv): nodes, timestamped edges (quarterly
       snapshots), daily indicator features, daily sector moves, macro events.
       These feed the event-graph model later.

report.py calls build(con, site_dir) to write site/macro.json and site/graph/.
Nothing here is a forecast or investment advice.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import re
import sqlite3
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("INSIDER_DB", os.path.join(HERE, "insider.db"))
UA = "Mozilla/5.0 (compatible; InsiderAlert/1.0; +https://github.com/cybtinker/insider-alert)"
START = dt.date(1999, 1, 1)

SECTORS = {
    "XLK": "Technology", "XLC": "Communications", "XLY": "Consumer discretionary",
    "XLP": "Consumer staples", "XLV": "Health care", "XLF": "Financials",
    "XLE": "Energy", "XLI": "Industrials", "XLB": "Materials",
    "XLU": "Utilities", "XLRE": "Real estate",
}
# Industry funds that are especially rate- or oil-sensitive.
EXTRA = {"KRE": "Regional banks", "XHB": "Homebuilders", "JETS": "Airlines", "XOP": "Oil & gas producers",
         "SMH": "Semiconductors"}
FUNDS = {**SECTORS, **EXTRA}
GROUPS = {"Defensive": ["XLU", "XLP", "XLV"], "Growth": ["XLK", "XLY", "XLC"], "Value/cyclical": ["XLE", "XLF", "XLB", "XLI"]}

# FRED series: id -> (label, frequency, days after the period ends that it is public, when no exact date is known)
# Market prices are known at the close; monthly reports come out the next month.
SERIES = {
    "DGS3MO": ("3-month Treasury bill", "d", 0),
    "DGS2": ("2-year Treasury yield", "d", 0),
    "DGS10": ("10-year Treasury yield", "d", 0),
    "DFF": ("Effective fed funds rate", "d", 1),
    "DFEDTARU": ("Fed target, upper bound", "d", 0),
    "DFEDTAR": ("Fed target (before Dec 2008)", "d", 0),
    "T10YIE": ("10-year breakeven inflation", "d", 0),
    "DFII10": ("10-year real yield (TIPS)", "d", 0),
    "DCOILWTICO": ("WTI crude oil", "d", 0),
    "DCOILBRENTEU": ("Brent crude oil", "d", 0),
    "VIXCLS": ("VIX volatility index", "d", 0),
    "BAA10Y": ("Corporate credit spread (Baa minus 10-year)", "d", 0),
    "DTWEXBGS": ("Broad dollar index", "d", 0),
    "GASREGW": ("Retail gasoline, regular", "w", 1),
    "ICSA": ("Initial jobless claims", "w", 5),
    "CPIAUCSL": ("CPI, all items", "m", 13),
    "CPILFESL": ("Core CPI (ex food and energy)", "m", 13),
    "CUSR0000SAH1": ("CPI shelter", "m", 13),
    "CUSR0000SETA02": ("CPI used cars and trucks", "m", 13),
    "CPIUFDSL": ("CPI food", "m", 13),
    "CPIENGSL": ("CPI energy", "m", 13),
    "PPIFIS": ("PPI final demand", "m", 14),
    "CUSR0000SACL1E": ("CPI core goods (goods less food and energy)", "m", 13),
    "INDPRO": ("Industrial production", "m", 16),
    "TCU": ("Capacity utilization", "m", 16),
    "IR": ("Import prices, all", "m", 15),
    "IREXFUELS": ("Import prices excluding fuels", "m", 15),
    "PPCDFSA066MSFRBPHI": ("Philadelphia Fed factories: prices paid", "m", 0),
    "PPIIDC": ("PPI industrial commodities", "m", 14),
    "TSIFRGHT": ("Freight transportation index", "m", 45),
    "PAYEMS": ("Nonfarm payrolls", "m", 7),
    "UNRATE": ("Unemployment rate", "m", 7),
}
ZORI_URL = "https://files.zillowstatic.com/research/public_csvs/zori/Metro_zori_uc_sfrcondomfr_sm_month.csv"
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"

SCHEMA = """
CREATE TABLE IF NOT EXISTS macro_obs (
    series    TEXT NOT NULL,
    period    TEXT NOT NULL,      -- observation date (start of the month / week for monthly / weekly data)
    value     REAL NOT NULL,      -- latest value
    first     REAL,               -- value as first published (monthly series, with FRED_API_KEY)
    released  TEXT,               -- date first published; NULL = not known exactly
    PRIMARY KEY (series, period)
);
CREATE TABLE IF NOT EXISTS macro_prices (
    ticker    TEXT NOT NULL,
    day       TEXT NOT NULL,
    close     REAL NOT NULL,      -- adjusted for dividends and splits
    PRIMARY KEY (ticker, day)
);
CREATE TABLE IF NOT EXISTS macro_events (
    day       TEXT NOT NULL,
    kind      TEXT NOT NULL,      -- FOMC
    note      TEXT,
    PRIMARY KEY (day, kind)
);
"""


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.executescript(SCHEMA)
    return con


def get(url: str, retries: int = 4) -> bytes | None:
    for attempt in range(retries):
        try:
            with urlopen(Request(url, headers={"User-Agent": UA, "Accept": "*/*"}), timeout=60) as r:
                return r.read()
        except HTTPError as e:
            if e.code in (400, 404):
                print(f"  {url.split('api_key')[0][:100]}: HTTP {e.code}")
                return None
            if attempt < retries - 1:
                time.sleep(3 * 2 ** attempt)
                continue
            print(f"  {url.split('api_key')[0][:100]}: HTTP {e.code}")
        except (URLError, ConnectionError, TimeoutError, OSError) as e:
            if attempt < retries - 1:
                time.sleep(3 * 2 ** attempt)
                continue
            print(f"  {url.split('api_key')[0][:100]}: {e}")
    return None


# ---------------------------------------------------------------- collection

def _fredgraph(sid: str) -> list[tuple[str, float]]:
    raw = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={START}")
    if not raw:
        return []
    out = []
    rd = csv.reader(io.StringIO(raw.decode("utf-8", "replace")))
    head = next(rd, None)
    if not head or len(head) < 2:
        return []
    for row in rd:
        if len(row) >= 2 and row[1] not in ("", ".", "NA"):
            try:
                out.append((row[0], float(row[1])))
            except ValueError:
                pass
    return out


def _fred_api(sid: str, key: str, first: bool) -> list[dict]:
    q = {"series_id": sid, "api_key": key, "file_type": "json", "observation_start": START.isoformat()}
    if first:
        q.update(output_type=4, realtime_start="1776-07-04", realtime_end="9999-12-31")
    raw = get("https://api.stlouisfed.org/fred/series/observations?" + urlencode(q))
    if not raw:
        return []
    try:
        return [o for o in json.loads(raw).get("observations", []) if o.get("value") not in (None, ".", "")]
    except ValueError:
        return []


def collect_fred(con) -> dict:
    key = os.environ.get("FRED_API_KEY", "").strip()
    got = {}
    for sid, (_, freq, _) in SERIES.items():
        rows = _fredgraph(sid)
        if not rows and key:
            rows = [(o["date"], float(o["value"])) for o in _fred_api(sid, key, False)]
        if not rows:
            got[sid] = 0
            continue
        firsts = {}
        if key and freq == "m":
            for o in _fred_api(sid, key, True):
                firsts[o["date"]] = (float(o["value"]), o.get("realtime_start"))
            time.sleep(0.6)
        keep = {r[0]: r for r in con.execute("SELECT period, value, first, released FROM macro_obs WHERE series = ?", (sid,))}
        data = []
        for d, v in rows:
            f, rel = firsts.get(d, (None, None))
            if rel and freq == "m":
                # ALFRED's first vintage of an old series can be years after the month; that is not a release date.
                if (dt.date.fromisoformat(rel) - dt.date.fromisoformat(d)).days > 75:
                    f, rel = None, None
            if f is None and d in keep:
                f, rel = keep[d][2], keep[d][3]
            data.append((sid, d, v, f, rel))
        con.executemany("INSERT OR REPLACE INTO macro_obs VALUES (?,?,?,?,?)", data)
        con.commit()
        got[sid] = len(data)
        time.sleep(0.5)
    return got


def collect_zori(con) -> int:
    raw = get(ZORI_URL, retries=3)
    if not raw:
        return 0
    rd = csv.DictReader(io.StringIO(raw.decode("utf-8", "replace")))
    for row in rd:
        if (row.get("RegionName") or "").strip() == "United States":
            data = []
            for k, v in row.items():
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", k or "") and v not in (None, ""):
                    data.append(("ZORI", k[:8] + "01", float(v), None, None))
            con.executemany("INSERT OR REPLACE INTO macro_obs VALUES (?,?,?,?,?)", data)
            con.commit()
            return len(data)
    return 0


MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


def collect_fomc(con) -> int:
    """Scheduled and unscheduled FOMC meetings (decision = last day) from the Fed's calendar page."""
    raw = get(FOMC_URL, retries=3)
    if not raw:
        return 0
    html = raw.decode("utf-8", "replace")
    n = 0
    parts = re.split(r"(\d{4}) FOMC Meetings", html)
    for i in range(1, len(parts) - 1, 2):
        year, body = int(parts[i]), parts[i + 1]
        for mon, days in re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<',
                                    body, flags=re.S):
            mon = mon.strip().lower().split("/")[-1]
            m = MONTHS.get(mon) or next((v for k, v in MONTHS.items() if k.startswith(mon[:3])), None)
            nums = re.findall(r"\d+", days)
            if not m or not nums:
                continue
            try:
                d = dt.date(year, m, int(nums[-1]))
            except ValueError:
                continue
            note = "unscheduled" if "unscheduled" in days.lower() else ("projections" if "*" in days else "")
            con.execute("INSERT OR REPLACE INTO macro_events VALUES (?,?,?)", (d.isoformat(), "FOMC", note))
            n += 1
    # Older decisions: every FOMC statement's link carries its date.
    years = [int(r[0][:4]) for r in con.execute("SELECT MIN(day) FROM macro_events WHERE kind = 'FOMC'") if r[0]]
    for y in range(START.year, (years[0] if years else dt.date.today().year - 5)):
        raw = get(f"https://www.federalreserve.gov/monetarypolicy/fomchistorical{y}.htm", retries=2)
        if not raw:
            continue
        page = raw.decode("utf-8", "replace")
        for d in set(re.findall(r"monetary(\d{8})a\d?\.htm", page)) | set(re.findall(r"press/monetary/\d{4}/(\d{8})/", page)):
            if d[:4] == str(y):
                con.execute("INSERT OR IGNORE INTO macro_events VALUES (?,?,?)", (f"{d[:4]}-{d[4:6]}-{d[6:]}", "FOMC", "statement"))
                n += 1
        time.sleep(0.5)
    con.commit()
    return n


def _yahoo(ticker: str, start: dt.date) -> list[tuple[str, float]]:
    p1 = int(dt.datetime.combine(start, dt.time()).replace(tzinfo=dt.timezone.utc).timestamp())
    p2 = int(time.time()) + 86400
    for host in ("query1", "query2"):
        raw = get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{ticker}?period1={p1}&period2={p2}"
                  f"&interval=1d&events=div%2Csplit", retries=3)
        if not raw:
            continue
        try:
            res = json.loads(raw)["chart"]["result"][0]
            off = res["meta"].get("gmtoffset", -18000)
            closes = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") \
                or res["indicators"]["quote"][0]["close"]
            out = [(dt.datetime.fromtimestamp(ts + off, dt.timezone.utc).date().isoformat(), float(c))
                   for ts, c in zip(res["timestamp"], closes) if c]
            if out:
                return out
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return []


def _stooq(ticker: str, start: dt.date) -> list[tuple[str, float]]:
    raw = get(f"https://stooq.com/q/d/l/?s={ticker.lower()}.us&i=d&d1={start:%Y%m%d}", retries=2)
    if not raw or not raw.startswith(b"Date"):
        return []
    return [(r["Date"], float(r["Close"])) for r in csv.DictReader(io.StringIO(raw.decode()))
            if r.get("Close") not in (None, "", "null")]


def collect_prices(con) -> dict:
    got = {}
    for t in ["SPY", *FUNDS]:
        rows = _yahoo(t, START) or _stooq(t, START)
        if rows:
            # Whole history each time: adjusted closes are rescaled after every dividend.
            con.execute("DELETE FROM macro_prices WHERE ticker = ?", (t,))
            con.executemany("INSERT OR REPLACE INTO macro_prices VALUES (?,?,?)", [(t, d, c) for d, c in rows])
            con.commit()
        got[t] = len(rows)
        time.sleep(1)
    return got


# ---------------------------------------------------------------- panel (point in time)

def _add_days(d: str, n: int) -> str:
    return (dt.date.fromisoformat(d) + dt.timedelta(days=n)).isoformat()


def _period_end(d: str, freq: str) -> str:
    x = dt.date.fromisoformat(d)
    if freq == "m":
        nxt = dt.date(x.year + (x.month == 12), x.month % 12 + 1, 1)
        return (nxt - dt.timedelta(days=1)).isoformat()
    if freq == "w":
        return d
    return d


def load(con) -> dict:
    """Everything the study needs, from the database."""
    obs = {}
    for s, p, v, f, rel in con.execute("SELECT series, period, value, first, released FROM macro_obs ORDER BY series, period"):
        obs.setdefault(s, []).append((p, v, f, rel))
    px = {}
    for t, d, c in con.execute("SELECT ticker, day, close FROM macro_prices ORDER BY day"):
        px.setdefault(t, {})[d] = c
    fomc = [r[0] for r in con.execute("SELECT day FROM macro_events WHERE kind = 'FOMC' ORDER BY day")]
    return {"obs": obs, "px": px, "fomc": fomc}


class Panel:
    """Trading-day grid with each series as of each day (a value counts from its public date)."""

    def __init__(self, D: dict):
        self.days = sorted(D["px"].get("SPY", {}))
        self.n = len(self.days)
        self.idx = {d: i for i, d in enumerate(self.days)}
        self.obs = D["obs"]
        self.exact = {}
        self.cache = {}

    def release(self, sid: str, period: str, rel: str | None) -> str:
        if rel:
            return rel
        freq, lag = (SERIES[sid][1], SERIES[sid][2]) if sid in SERIES else ("m", 15)
        if freq == "m":
            return _add_days(_period_end(period, "m"), lag)
        return _add_days(period, lag)

    def pos(self, date: str) -> int:
        """Index of the first trading day on or after date (n if after the last)."""
        import bisect
        return bisect.bisect_left(self.days, date)

    def asof(self, sid: str) -> np.ndarray:
        """Daily array: latest value public by each day's close."""
        if sid in self.cache:
            return self.cache[sid]
        out = np.full(self.n, np.nan)
        rows = self.obs.get(sid, [])
        evs = sorted((self.release(sid, p, rel), v) for p, v, f, rel in rows)
        for rel, v in evs:
            i = self.pos(rel)
            if i < self.n:
                out[i] = v
        # forward fill
        last = np.nan
        for i in range(self.n):
            if np.isnan(out[i]):
                out[i] = last
            else:
                last = out[i]
        self.cache[sid] = out
        return out

    def monthly(self, sid: str, first: bool = True) -> dict[str, tuple[float, str, bool]]:
        """period -> (value, public date, date is exact). Uses the first-published value when known."""
        out = {}
        for p, v, f, rel in self.obs.get(sid, []):
            val = f if (first and f is not None) else v
            out[p[:7]] = (val, self.release(sid, p, rel), bool(rel))
        return out


def zscore(x: np.ndarray, win: int = 756, minp: int = 252) -> np.ndarray:
    """Point-in-time z-score against the series' own previous `win` days."""
    n = len(x)
    out = np.full(n, np.nan)
    v = np.where(np.isnan(x), 0.0, x)
    ok = (~np.isnan(x)).astype(float)
    c1, c2, cn = np.concatenate([[0], np.cumsum(v)]), np.concatenate([[0], np.cumsum(v * v)]), np.concatenate([[0], np.cumsum(ok)])
    for i in range(minp, n):
        lo = max(0, i - win)
        k = cn[i] - cn[lo]
        if k < minp or np.isnan(x[i]):
            continue
        m = (c1[i] - c1[lo]) / k
        var = (c2[i] - c2[lo]) / k - m * m
        if var > 1e-12:
            out[i] = (x[i] - m) / math.sqrt(var)
    return out


def change(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    out[k:] = x[k:] - x[:-k]
    return out


def logret(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        out[k:] = np.log(x[k:] / x[:-k])
    return out


# ---------------------------------------------------------------- CPI nowcast

def _mavg(P: Panel, sid: str) -> dict[str, float]:
    """Calendar-month average of a daily or weekly series (by observation date)."""
    acc = {}
    for p, v, f, rel in P.obs.get(sid, []):
        acc.setdefault(p[:7], []).append(v)
    return {m: sum(v) / len(v) for m, v in acc.items()}


def _prev(m: str, k: int = 1) -> str:
    y, mo = int(m[:4]), int(m[5:7]) - k
    while mo <= 0:
        mo += 12
        y -= 1
    return f"{y:04d}-{mo:02d}"


def nowcast(P: Panel) -> dict | None:
    """Walk-forward CPI nowcasts (headline and core month-over-month %), and the surprise at each release."""
    cpi, core = P.monthly("CPIAUCSL"), P.monthly("CPILFESL")
    shel, food, ppi, used = P.monthly("CUSR0000SAH1"), P.monthly("CPIUFDSL"), P.monthly("PPIFIS"), P.monthly("CUSR0000SETA02")
    gas, oil = _mavg(P, "GASREGW"), _mavg(P, "DCOILWTICO")
    zori = {p[:7]: v for p, v, f, rel in P.obs.get("ZORI", [])}
    if len(cpi) < 60:
        return None

    def mm(series, m):
        a, b = series.get(m), series.get(_prev(m))
        if not a or not b or not b[0]:
            return None
        return 100 * (a[0] / b[0] - 1)

    def raw_mm(d, m):
        a, b = d.get(m), d.get(_prev(m))
        return 100 * math.log(a / b) if a and b else None

    feats = ["gasoline", "oil", "core_3m", "shelter_1m", "food_1m", "ppi_1m", "used_cars_1m"]
    months = sorted(cpi)
    rows = {}
    for m in months:
        x = {"gasoline": raw_mm(gas, m), "oil": raw_mm(oil, m),
             "core_3m": None, "shelter_1m": mm(shel, _prev(m)), "food_1m": mm(food, _prev(m)),
             "ppi_1m": mm(ppi, _prev(m)), "used_cars_1m": mm(used, _prev(m))}
        c3 = [mm(core, _prev(m, k)) for k in (1, 2, 3)]
        x["core_3m"] = sum(c3) / 3 if all(v is not None for v in c3) else None
        rows[m] = x
    # The next unreleased month(s) get nowcasts too (gasoline/oil averages so far this month).
    today = P.days[-1] if P.days else dt.date.today().isoformat()
    last = months[-1]
    pending = []
    nm = last
    while True:
        nm = _prev(nm, -1)
        if nm > today[:7]:
            break
        pending.append(nm)
        x = {"gasoline": raw_mm(gas, nm), "oil": raw_mm(oil, nm), "shelter_1m": mm(shel, _prev(nm)),
             "food_1m": mm(food, _prev(nm)), "ppi_1m": mm(ppi, _prev(nm)), "used_cars_1m": mm(used, _prev(nm))}
        c3 = [mm(core, _prev(nm, k)) for k in (1, 2, 3)]
        x["core_3m"] = sum(c3) / 3 if all(v is not None for v in c3) else None
        if pending and len(pending) > 1:
            # Two months out: last month's core and shelter are not out yet; carry the latest known.
            for k in ("shelter_1m", "food_1m", "ppi_1m", "used_cars_1m"):
                if x[k] is None:
                    x[k] = rows.get(_prev(nm), {}).get(k)
            if x["core_3m"] is None:
                x["core_3m"] = rows.get(_prev(nm), {}).get("core_3m")
        rows[nm] = x

    out = {}
    # Market rents 9 months back (Zillow, from 2016): CPI shelter follows them with a lag.
    for m, x in rows.items():
        zm, zp = zori.get(_prev(m, 9)), zori.get(_prev(m, 21))
        x["rents_9m_ago"] = 100 * (zm / zp - 1) / 12 if zm and zp else None
    for target, series, use in (("headline", cpi, feats + ["rents_9m_ago"]),
                                ("core", core, ["core_3m", "shelter_1m", "used_cars_1m", "ppi_1m", "gasoline", "rents_9m_ago"])):
        hist = []
        for m in sorted(rows):
            # PPI final demand starts late 2009; the model uses it only where present via a has-flag-free fit from 2010.
            y = mm(series, m) if m in series else None
            hist.append((m, y, rows[m]))
        res = _walk_forward(hist, use, series, P)
        if res:
            out[target] = res
    if not out:
        return None
    # Shelter lead from market rents: correlation of ZORI y/y at lags 0..15 months with CPI shelter m/m (annualised).
    lead = []
    for lag in range(0, 16, 3):
        xs, ys = [], []
        for m in sorted(shel):
            zm, zp = zori.get(_prev(m, lag)), zori.get(_prev(m, lag + 12))
            s = mm(shel, m)
            if zm and zp and s is not None:
                xs.append(100 * (zm / zp - 1))
                ys.append(s * 12)
        if len(xs) >= 24:
            lead.append({"lag": lag, "n": len(xs), "corr": round(float(np.corrcoef(xs, ys)[0, 1]), 2)})
    out["shelter_lead"] = lead
    out["goods_leads"] = goods_leads(P, mm)
    out["pending"] = pending
    return out


GOODS_CANDIDATES = {
    # key: (label, series, transform) - "mm" = month-over-month %, "lvl" = level, "d" = change in level
    "imports_xfuel": ("Import prices excluding fuels", "IREXFUELS", "mm"),
    "imports": ("Import prices, all", "IR", "mm"),
    "ppi_ind": ("PPI industrial commodities", "PPIIDC", "mm"),
    "philly_paid": ("Philadelphia Fed factories: prices paid", "PPCDFSA066MSFRBPHI", "lvl"),
    "indpro": ("Industrial production", "INDPRO", "mm"),
    "tcu": ("Capacity utilization", "TCU", "d"),
    "freight": ("Freight transportation index", "TSIFRGHT", "mm"),
    "dollar": ("Dollar (monthly average)", "DTWEXBGS", "avg_mm"),
    "used_cars": ("CPI used cars", "CUSR0000SETA02", "mm"),
}


def goods_leads(P: Panel, mm) -> list[dict]:
    """Do manufacturing, production and import figures lead CPI core goods (month-over-month)?
    Correlation at 1-6 month leads, and whether adding the figure (lagged 1-2 months, so it was
    public in time) to a goods nowcast that uses goods' own last 3 months lowers the out-of-sample error."""
    goods = P.monthly("CUSR0000SACL1E")
    if len(goods) < 60:
        return []
    months = sorted(goods)
    tgt = {m: mm(goods, m) for m in months}
    out = []
    for key, (label, sid, tf) in GOODS_CANDIDATES.items():
        if tf == "avg_mm":
            avg = _mavg(P, sid)
            val = {m: 100 * (avg[m] / avg[_prev(m)] - 1) for m in avg if avg.get(_prev(m))}
        else:
            ser = P.monthly(sid)
            if not ser:
                continue
            if tf == "mm":
                val = {m: mm(ser, m) for m in ser}
            elif tf == "lvl":
                val = {m: v[0] for m, v in ser.items()}
            else:
                val = {m: ser[m][0] - ser[_prev(m)][0] for m in ser if _prev(m) in ser}
        val = {m: v for m, v in val.items() if v is not None}
        if len(val) < 48:
            continue
        cors = {}
        for lag in (1, 2, 3, 6):
            pairs = [(val[_prev(m, lag)], tgt[m]) for m in months if tgt.get(m) is not None and _prev(m, lag) in val]
            if len(pairs) >= 36:
                a = np.array(pairs)
                cors[lag] = round(float(np.corrcoef(a[:, 0], a[:, 1])[0, 1]), 2)
        # Walk-forward: goods' own last 3 months vs that plus this figure 1 and 2 months back.
        rows = []
        for m in months:
            y = tgt.get(m)
            own = [tgt.get(_prev(m, k)) for k in (1, 2, 3)]
            f1, f2 = val.get(_prev(m, 1)), val.get(_prev(m, 2))
            if y is None or None in own or f1 is None or f2 is None:
                continue
            rows.append((m, y, sum(own) / 3, f1, f2))
        e0, e1 = [], []
        for i in range(48, len(rows)):
            tr = rows[max(0, i - 180):i]
            Y = np.array([r[1] for r in tr])
            for cols, errs in (((2,), e0), ((2, 3, 4), e1)):
                X = np.array([[1.0] + [r[c] for c in cols] for r in tr])
                lam = 0.5 * np.eye(X.shape[1])
                lam[0, 0] = 0
                b = np.linalg.solve(X.T @ X + lam, X.T @ Y)
                errs.append(rows[i][1] - float(np.array([1.0] + [rows[i][c] for c in cols]) @ b))
        if len(e0) < 24:
            continue
        r0, r1 = math.sqrt(np.mean(np.square(e0))), math.sqrt(np.mean(np.square(e1)))
        # Is the gain more than luck? Paired test on squared errors (Diebold-Mariano style).
        dlt = np.square(e0) - np.square(e1)
        tstat = float(dlt.mean() / (dlt.std(ddof=1) / math.sqrt(len(dlt)))) if dlt.std() > 0 else 0.0
        out.append({"k": key, "label": label, "from": rows[0][0], "n": len(e0), "corr": cors,
                    "rmse_base": round(r0, 3), "rmse_with": round(r1, 3), "gain": round(1 - r1 / r0, 3), "t": round(tstat, 1)})
    return sorted(out, key=lambda r: -r["gain"])


def _walk_forward(hist, use, series, P):
    names = list(use)
    pred, eval_rows = {}, []
    for i, (m, y, x) in enumerate(hist):
        if m < "2003-01":
            continue
        # Train on months released before this one, using the features this month has; drop the
        # sparsest feature (e.g. rents before 2016) until there are 4+ years of training months.
        past = [(xx, yy) for mm_, yy, xx in hist[:i] if yy is not None]
        cols = [k for k in names if x.get(k) is not None]
        while cols:
            tr = [(xx, yy) for xx, yy in past if all(xx.get(k) is not None for k in cols)]
            if len(tr) >= 48:
                break
            cols.remove(min(cols, key=lambda k: sum(1 for xx, _ in past if xx.get(k) is not None)))
        if not cols:
            continue
        tr = tr[-180:]          # last 15 years: weights drift (shelter, energy shares)
        X = np.array([[1.0] + [xx[k] for k in cols] for xx, _ in tr])
        Y = np.array([yy for _, yy in tr])
        lam = 0.5 * np.eye(X.shape[1])
        lam[0, 0] = 0
        b = np.linalg.solve(X.T @ X + lam, X.T @ Y)
        xv = np.array([1.0] + [x[k] for k in cols])
        p = float(xv @ b)
        contrib = {k: round(float(b[j + 1] * x[k]), 3) for j, k in enumerate(cols)}
        contrib["base"] = round(float(b[0]), 3)
        pred[m] = (p, contrib, {k: round(float(b[j + 1]), 3) for j, k in enumerate(cols)})
    if not pred:
        return None
    hist_out, errs, naive = [], [], []
    prev_y = None
    for m, y, x in hist:
        if m in pred:
            p, contrib, coef = pred[m]
            rel = series.get(m)
            row = {"m": m, "nowcast": round(p, 3), "actual": None if y is None else round(y, 3),
                   "released": rel[1] if rel else None, "exact": rel[2] if rel else False}
            if y is not None:
                row["surprise"] = round(y - p, 3)
                errs.append(y - p)
                if prev_y is not None:
                    naive.append(y - prev_y)
            hist_out.append(row)
        prev_y = y if y is not None else prev_y
    rmse = lambda e: round(math.sqrt(sum(v * v for v in e) / len(e)), 3) if e else None
    recent_e = [r["surprise"] for r in hist_out if r.get("surprise") is not None][-60:]
    lastact = max((r["m"] for r in hist_out if r["actual"] is not None), default="")
    pend = [r["m"] for r in hist_out if r["actual"] is None and r["m"] > lastact]
    last_m = pend[0] if pend else hist_out[-1]["m"]
    return {"hist": hist_out[-240:], "rmse": rmse(errs), "rmse_naive": rmse(naive), "rmse_5y": rmse(recent_e),
            "n": len(errs), "latest": {"m": last_m, **{k: v for k, v in zip(("nowcast", "contrib", "coef"), pred[last_m])}}}


# ---------------------------------------------------------------- features

FEATURES = {
    # key: (label, family, unit)
    "y2": ("2-year Treasury yield", "Rates", "%"),
    "y2_d5": ("2-year yield, 5-day change", "Rates", "bp"),
    "y2_d20": ("2-year yield, 20-day change", "Rates", "bp"),
    "y2_d60": ("2-year yield, 60-day change", "Rates", "bp"),
    "path": ("Market-implied rate path (2y minus fed funds)", "Rates", "bp"),
    "bill_ff": ("Next-3-month path (3m bill minus fed funds)", "Rates", "bp"),
    "curve": ("Yield curve (10y minus 2y)", "Rates", "bp"),
    "curve_d20": ("Yield curve, 20-day change", "Rates", "bp"),
    "real10_d20": ("10-year real yield, 20-day change", "Rates", "bp"),
    "be10_d20": ("10-year breakeven inflation, 20-day change", "Inflation", "bp"),
    "wti_r5": ("WTI oil, 5-day change", "Oil", "%"),
    "wti_r20": ("WTI oil, 20-day change", "Oil", "%"),
    "wti_r60": ("WTI oil, 60-day change", "Oil", "%"),
    "gas_r4w": ("Retail gasoline, 4-week change", "Oil", "%"),
    "vix": ("VIX", "Risk", "pts"),
    "vix_d5": ("VIX, 5-day change", "Risk", "pts"),
    "hy_d20": ("Corporate credit spread, 20-day change", "Risk", "bp"),
    "usd_r20": ("Dollar, 20-day change", "Risk", "%"),
    "claims_4w": ("Jobless claims, 4-week avg vs prior 4 weeks", "Jobs", "%"),
    "cpi_nowcast": ("CPI nowcast for the next report (m/m)", "Inflation", "%"),
    "cpi_surprise": ("Last CPI surprise vs nowcast", "Inflation", "pp"),
    "core_surprise": ("Last core CPI surprise vs nowcast", "Inflation", "pp"),
    "def_vs_growth": ("Defensive minus growth sectors, 20-day", "Rotation", "%"),
}
# Signals put through the lead tests (z-scored).
LEAD = ["y2_d5", "y2_d20", "y2_d60", "path", "bill_ff", "curve_d20", "real10_d20", "be10_d20", "wti_r5", "wti_r20",
        "wti_r60", "gas_r4w", "vix_d5", "hy_d20", "usd_r20", "claims_4w", "cpi_nowcast", "cpi_surprise", "def_vs_growth"]
# Concurrent drivers for sensitivity edges (5-day changes).
DRIVERS = {"y2": "2y yield", "curve": "Curve 10y-2y", "real10": "Real yield", "be10": "Breakeven inflation",
           "wti": "Oil", "vix": "VIX", "hy": "Credit spread", "usd": "Dollar"}
H = (1, 5, 20, 60)


def sector_moves(P: Panel, px: dict) -> dict:
    """Daily log returns, prior-year beta vs SPY, and beta-adjusted ("residual") returns."""
    spy = np.array([px["SPY"].get(d, np.nan) for d in P.days])
    rs = np.full(P.n, np.nan)
    rs[1:] = np.log(spy[1:] / spy[:-1])
    out = {"SPY": {"ret": rs}}
    for t in FUNDS:
        p = np.array([px.get(t, {}).get(d, np.nan) for d in P.days])
        if np.sum(~np.isnan(p)) < 300:
            continue
        r = np.full(P.n, np.nan)
        with np.errstate(divide="ignore", invalid="ignore"):
            r[1:] = np.log(p[1:] / p[:-1])
        beta = np.full(P.n, np.nan)
        ok = ~np.isnan(r) & ~np.isnan(rs)
        x, y = np.where(ok, rs, 0), np.where(ok, r, 0)
        cx, cy, cxx, cxy, cn = (np.concatenate([[0], np.cumsum(a)]) for a in (x, y, x * x, x * y, ok.astype(float)))
        for i in range(126, P.n):
            lo = max(0, i - 252)
            k = cn[i] - cn[lo]
            if k < 120:
                continue
            mx, my = (cx[i] - cx[lo]) / k, (cy[i] - cy[lo]) / k
            vx = (cxx[i] - cxx[lo]) / k - mx * mx
            if vx > 0:
                beta[i] = ((cxy[i] - cxy[lo]) / k - mx * my) / vx
        out[t] = {"ret": r, "beta": beta, "resid": r - beta * rs}
    return out


def fwd(x: np.ndarray, h: int) -> np.ndarray:
    """Sum of x over the next h days (t+1 .. t+h)."""
    n = len(x)
    v = np.where(np.isnan(x), 0, x)
    bad = np.isnan(x).astype(int)
    c, cb = np.concatenate([[0], np.cumsum(v)]), np.concatenate([[0], np.cumsum(bad)])
    out = np.full(n, np.nan)
    i = np.arange(n - h)
    s = c[i + h + 1] - c[i + 1]
    nb = cb[i + h + 1] - cb[i + 1]
    out[: n - h] = np.where(nb == 0, s, np.nan)
    return out


def back(x: np.ndarray, h: int) -> np.ndarray:
    """Sum of x over the last h days (t-h+1 .. t)."""
    n = len(x)
    v = np.where(np.isnan(x), 0, x)
    bad = np.isnan(x).astype(int)
    c, cb = np.concatenate([[0], np.cumsum(v)]), np.concatenate([[0], np.cumsum(bad)])
    out = np.full(n, np.nan)
    i = np.arange(h - 1, n)
    out[h - 1:] = np.where(cb[i + 1] - cb[i + 1 - h] == 0, c[i + 1] - c[i + 1 - h], np.nan)
    return out


def features(P: Panel, M: dict, nc: dict | None) -> dict[str, np.ndarray]:
    y2, y10, y3m, ff = P.asof("DGS2"), P.asof("DGS10"), P.asof("DGS3MO"), P.asof("DFF")
    wti, gas, vix, hy, usd = P.asof("DCOILWTICO"), P.asof("GASREGW"), P.asof("VIXCLS"), P.asof("BAA10Y"), P.asof("DTWEXBGS")
    real, be, claims = P.asof("DFII10"), P.asof("T10YIE"), P.asof("ICSA")
    F = {
        "y2": y2, "y2_d5": 100 * change(y2, 5), "y2_d20": 100 * change(y2, 20), "y2_d60": 100 * change(y2, 60),
        "path": 100 * (y2 - ff), "bill_ff": 100 * (y3m - ff), "curve": 100 * (y10 - y2), "curve_d20": 100 * change(y10 - y2, 20),
        "real10_d20": 100 * change(real, 20), "be10_d20": 100 * change(be, 20),
        "wti_r5": 100 * logret(wti, 5), "wti_r20": 100 * logret(wti, 20), "wti_r60": 100 * logret(wti, 60),
        "gas_r4w": 100 * logret(gas, 20), "vix": vix, "vix_d5": change(vix, 5), "hy_d20": 100 * change(hy, 20),
        "usd_r20": 100 * logret(usd, 20),
    }
    c4 = np.full(P.n, np.nan)
    # 4-week average of weekly claims vs the previous 4 weeks ~ 20 vs 20 trading days on the as-of series.
    a, b = back(claims, 20) / 20, np.full(P.n, np.nan)
    b[20:] = a[:-20]
    with np.errstate(divide="ignore", invalid="ignore"):
        c4 = 100 * (a / b - 1)
    F["claims_4w"] = c4
    # CPI nowcast for the next report and the latest surprise, each stepped in on its public date.
    for k in ("cpi_nowcast", "cpi_surprise", "core_surprise"):
        F[k] = np.full(P.n, np.nan)
    if nc and "headline" in nc:
        for tgt, key in (("headline", "cpi_surprise"), ("core", "core_surprise")):
            if tgt not in nc:
                continue
            for r in nc[tgt]["hist"]:
                if r.get("surprise") is not None and r.get("released"):
                    i = P.pos(r["released"])
                    if i < P.n:
                        F[key][i] = r["surprise"]
            _ffill(F[key])
        # Nowcast for month m becomes "the next report" once month m-1 is released; it is recomputed at month end
        # only in the live version, so history uses the final in-month value (oil/gas averages are public daily).
        for r in nc["headline"]["hist"]:
            prev_rel = next((x["released"] for x in nc["headline"]["hist"] if x["m"] == _prev(r["m"])), None)
            if prev_rel:
                i = P.pos(prev_rel)
                if i < P.n:
                    F["cpi_nowcast"][i] = r["nowcast"]
        _ffill(F["cpi_nowcast"])
    dg = [M[t]["resid"] for t in GROUPS["Defensive"] if t in M]
    gr = [M[t]["resid"] for t in GROUPS["Growth"] if t in M]
    if dg and gr:
        F["def_vs_growth"] = 100 * (back(np.nanmean(dg, axis=0), 20) - back(np.nanmean(gr, axis=0), 20))
    return F


def _ffill(a: np.ndarray) -> None:
    last = np.nan
    for i in range(len(a)):
        if np.isnan(a[i]):
            a[i] = last
        else:
            last = a[i]


# ---------------------------------------------------------------- statistics

def _rank(x: np.ndarray) -> np.ndarray:
    out = np.full(len(x), np.nan)
    ok = ~np.isnan(x)
    if ok.sum() < 3:
        return out
    r = np.argsort(np.argsort(x[ok])).astype(float)
    out[ok] = (r - r.mean()) / (r.std() or 1)
    return out


def _corr_masked(S: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Pearson correlation of each row of S with y over pairs where both exist."""
    ok = ~np.isnan(S) & ~np.isnan(y)[None, :]
    k = ok.sum(1)
    s = np.where(ok, S, 0)
    t = np.where(ok, y[None, :], 0)
    ms, mt = s.sum(1) / np.maximum(k, 1), t.sum(1) / np.maximum(k, 1)
    cov = (s * t).sum(1) / np.maximum(k, 1) - ms * mt
    vs = (s * s).sum(1) / np.maximum(k, 1) - ms ** 2
    vt = (t * t).sum(1) / np.maximum(k, 1) - mt ** 2
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where((k > 100) & (vs > 0) & (vt > 0), cov / np.sqrt(vs * vt), np.nan)


def _bh(ps: list[float]) -> list[float]:
    n = len(ps)
    order = sorted(range(n), key=lambda i: ps[i])
    q = [1.0] * n
    prev = 1.0
    for rank, i in reversed(list(enumerate(order, 1))):
        prev = min(prev, ps[i] * n / rank)
        q[i] = prev
    return q


def _resid_on(y: np.ndarray, x: np.ndarray) -> np.ndarray:
    ok = ~np.isnan(y) & ~np.isnan(x)
    out = np.full(len(y), np.nan)
    if ok.sum() < 50:
        return y.copy()
    A = np.vstack([np.ones(ok.sum()), x[ok]]).T
    b = np.linalg.lstsq(A, y[ok], rcond=None)[0]
    out[ok] = y[ok] - A @ b
    return out


def lead_tests(P: Panel, F: dict, M: dict, shifts: int = 200, seed: int = 2026) -> dict:
    """Does a z-scored signal today predict a fund's beta-adjusted move over the next h days,
    beyond the fund's own prior 60-day move? Placebo = the signal shifted in time."""
    rng = np.random.default_rng(seed)
    n = P.n
    Z = {k: zscore(F[k]) for k in LEAD if k in F}
    offs = rng.integers(252, max(253, n - 252), size=shifts)
    tests = []
    funds = [t for t in FUNDS if t in M]
    # Precompute targets: forward residual move, cleaned of the prior 60-day move, ranked.
    targ, big = {}, {}
    for t in funds:
        mom = back(M[t]["resid"], 60)
        for h in H:
            f = fwd(M[t]["resid"], h)
            fc = _resid_on(f, mom)
            targ[(t, h)] = _rank(fc)
            ok = ~np.isnan(f)
            lo, hi = (np.nanpercentile(f, 5), np.nanpercentile(f, 95)) if ok.sum() > 200 else (np.nan, np.nan)
            big[(t, h)] = (np.where(ok, f <= lo, False), np.where(ok, f >= hi, False), ok)
    third = int(n * 2 / 3)
    for k, z in Z.items():
        zr = _rank(z)
        S = np.vstack([np.roll(zr, o) for o in offs])
        Sz = np.vstack([np.roll(z, o) for o in offs])
        ext_hi, ext_lo = z >= 1.65, z <= -1.65
        for t in funds:
            for h in H:
                y = targ[(t, h)]
                ic = _corr_masked(zr[None, :], y)[0]
                if np.isnan(ic):
                    continue
                null = _corr_masked(S, y)
                null = null[~np.isnan(null)]
                p = _p_from_null(ic, null)
                e = _corr_masked(zr[None, :third], y[:third])[0]
                l = _corr_masked(zr[None, third:], y[third:])[0]
                dn, up, ok = big[(t, h)]
                # Tail: after an extreme signal (|z| >= 1.65, about the top or bottom 5%), how often a big move followed.
                tail = {}
                for side, mask in (("hi", ext_hi), ("lo", ext_lo)):
                    mk = mask & ok
                    m = int(mk.sum())
                    if m < 20:
                        continue
                    eps = _episodes(mk, h)
                    rd, ru = float(dn[mk].mean()), float(up[mk].mean())
                    tail[side] = {"days": m, "episodes": eps, "down": round(rd, 3), "up": round(ru, 3)}
                    # Placebo for the tail rate: same extreme days shifted.
                    wd = max(rd, ru)
                    sd = dn if rd >= ru else up
                    nulls = []
                    for row in Sz[:60]:
                        mm = (row >= 1.65 if side == "hi" else row <= -1.65) & ok
                        if mm.sum() >= 20:
                            nulls.append(float(sd[mm].mean()))
                    # Extreme days come in clusters, so count independent episodes, not days: a binomial
                    # on episodes with the placebo's own big-move rate (at least the 5% chance level).
                    p0 = max(0.05, float(np.mean(nulls))) if nulls else 0.05
                    tail[side]["p"] = round(_binom_sf(round(wd * eps), eps, p0), 5)
                tests.append({"sig": k, "fund": t, "h": h, "ic": round(float(ic), 4), "p": round(float(p), 4),
                              "early": None if np.isnan(e) else round(float(e), 4),
                              "late": None if np.isnan(l) else round(float(l), 4), "tail": tail})
    qs = _bh([x["p"] for x in tests])
    for x, q in zip(tests, qs):
        x["q"] = round(q, 4)
        same = x["early"] is not None and x["late"] is not None and np.sign(x["early"]) == np.sign(x["late"]) == np.sign(x["ic"])
        if q < 0.10 and same and abs(x["late"]) >= 0.02:
            x["v"] = "Held up"
        elif q < 0.10:
            x["v"] = "Faded"
        else:
            x["v"] = "Noise"
    tp = [(i, s, v["p"]) for i, x in enumerate(tests) for s, v in x["tail"].items() if v["episodes"] >= 5]
    tq = _bh([p for _, _, p in tp]) if tp else []
    for (i, s, _), q in zip(tp, tq):
        tests[i]["tail"][s]["q"] = round(q, 4)
    summary = {"tests": len(tests), "pass_q10": sum(1 for x in tests if x["q"] < 0.10),
               "held": sum(1 for x in tests if x["v"] == "Held up"),
               "tail_pass": sum(1 for x in tests for v in x["tail"].values() if v.get("q", 1) < 0.10),
               "tail_tests": len(tp), "shifts": shifts}
    return {"tests": tests, "summary": summary}


def _p_from_null(x: float, null: np.ndarray, two_sided: bool = True) -> float:
    """p-value from the spread of the time-shifted copies. The shifts keep each series' own
    autocorrelation (overlapping windows, slow-moving signals), so their spread is an honest
    standard error; a normal tail gives p-values finer than 1 / number of shifts."""
    if len(null) < 20:
        return 1.0
    sd = float(np.std(null))
    if sd <= 0:
        return 1.0
    z = (x - float(np.mean(null))) / sd
    return math.erfc(abs(z) / math.sqrt(2)) if two_sided else 0.5 * math.erfc(z / math.sqrt(2))


def _binom_sf(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    return float(min(1.0, sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))))


def _episodes(mask: np.ndarray, gap: int) -> int:
    idx = np.flatnonzero(mask)
    if not len(idx):
        return 0
    return int(1 + np.sum(np.diff(idx) > max(gap, 5)))


def correlations(P: Panel, M: dict) -> dict:
    funds = [t for t in FUNDS if t in M]
    last = P.n
    wins = {"Last year": (last - 252, last), "Year ending 3 years ago": (last - 4 * 252, last - 3 * 252),
            "Since 2019": (P.pos("2019-01-01"), last)}
    out = {"funds": funds, "windows": {}}
    for name, (a, b) in wins.items():
        a = max(a, 1)
        res = {}
        for kind, key in (("raw", "ret"), ("beta", "resid")):
            R = np.vstack([M[t][key][a:b] for t in funds])
            C = np.full((len(funds), len(funds)), np.nan)
            for i in range(len(funds)):
                C[i] = _corr_masked(R, R[i])
            res[kind] = [[None if np.isnan(v) else round(float(v), 2) for v in row] for row in C]
        out["windows"][name] = {"from": P.days[a], "to": P.days[b - 1], **res}
    return out


def _driver_changes(P: Panel, k: int = 5) -> dict[str, np.ndarray]:
    return {"y2": 100 * change(P.asof("DGS2"), k), "curve": 100 * change(P.asof("DGS10") - P.asof("DGS2"), k),
            "real10": 100 * change(P.asof("DFII10"), k), "be10": 100 * change(P.asof("T10YIE"), k),
            "wti": 100 * logret(P.asof("DCOILWTICO"), k), "vix": change(P.asof("VIXCLS"), k),
            "hy": 100 * change(P.asof("BAA10Y"), k), "usd": 100 * logret(P.asof("DTWEXBGS"), k)}


def sensitivities(P: Panel, M: dict, a: int, b: int, D: dict | None = None) -> dict:
    """Each fund's beta-adjusted 5-day move vs each driver's 5-day change (non-overlapping weeks):
    correlation, slope (% fund move per 1 standard deviation of the driver), t-stat."""
    D = D or _driver_changes(P)
    funds = [t for t in FUNDS if t in M]
    idx = np.arange(max(a, 5), b, 5)
    out = {}
    for t in funds:
        y = 100 * back(M[t]["resid"], 5)[idx]
        for dk, x in D.items():
            xv = x[idx]
            ok = ~np.isnan(xv) & ~np.isnan(y)
            n = int(ok.sum())
            if n < 40:
                continue
            xs, ys = xv[ok], y[ok]
            sx = xs.std()
            if sx == 0:
                continue
            r = float(np.corrcoef(xs, ys)[0, 1])
            slope = r * ys.std()      # % per 1 sd of driver
            tstat = r * math.sqrt((n - 2) / max(1e-9, 1 - r * r))
            out[f"{t}|{dk}"] = {"r": round(r, 3), "s": round(float(slope), 3), "t": round(tstat, 1), "n": n,
                                "sd": round(float(sx), 2)}
    return out


def fed_paths(P: Panel, M: dict, before: int = 60, after: int = 40) -> dict | None:
    """Average 2y yield and sector paths around changes in the Fed's target rate."""
    tgt = np.where(np.isnan(P.asof("DFEDTARU")), P.asof("DFEDTAR"), P.asof("DFEDTARU"))
    fomc = set(getattr(P, "fomc", []))
    ev = []
    for i in range(1, P.n):
        if not np.isnan(tgt[i]) and not np.isnan(tgt[i - 1]) and abs(tgt[i] - tgt[i - 1]) >= 0.1:
            # The new target usually takes effect the day after the decision: use the FOMC date when we have it.
            j = next((i - k for k in range(0, 4) if P.days[i - k] in fomc), i - 1)
            ev.append((j, float(tgt[i] - tgt[i - 1])))
    if not ev:
        return None
    # Cycle starts: first move after 6+ months without a move in that direction.
    groups = {"First cut of a cycle": [], "First hike of a cycle": [], "All cuts": [], "All hikes": []}
    last_dir = {}
    for j, d in ev:
        s = "cut" if d < 0 else "hike"
        groups["All cuts" if s == "cut" else "All hikes"].append(j)
        prev = last_dir.get(s)
        other = last_dir.get("hike" if s == "cut" else "cut")
        if prev is None or j - prev > 126 or (other is not None and other > prev):
            groups["First cut of a cycle" if s == "cut" else "First hike of a cycle"].append(j)
        last_dir[s] = j
    y2 = P.asof("DGS2")
    funds = [t for t in FUNDS if t in M]
    rel = list(range(-before, after + 1))
    out = {"rel": rel, "groups": {}}
    for g, js in groups.items():
        js = [j for j in js if j - before >= 0 and j + after < P.n]
        if len(js) < 2:
            continue
        paths = {"2y": [], **{t: [] for t in funds}}
        for j in js:
            base = y2[j - before]
            paths["2y"].append([100 * (y2[j + r] - base) for r in rel])
            for t in funds:
                res = M[t]["resid"][j - before + 1: j + after + 1]
                if np.isnan(res).any():
                    continue
                paths[t].append(list(100 * np.concatenate([[0], np.cumsum(res)])[: len(rel)]))
        agg = {}
        for k, ps in paths.items():
            if len(ps) >= 2:
                A = np.array(ps)
                agg[k] = {"avg": [round(float(v), 2) for v in np.nanmean(A, 0)], "n": len(ps)}
        tot = agg.get("2y", {}).get("avg")
        share = None
        if tot and abs(tot[-1]) > 1:
            share = round(tot[before] / tot[-1], 2)
        out["groups"][g] = {"n": len(js), "dates": [P.days[j] for j in js][-12:], "paths": agg, "share_before": share}
    return out


def event_days(P: Panel, M: dict, nc: dict | None) -> dict:
    """On FOMC and CPI days: the 2-year yield's move that day is the market's own surprise measure.
    How much does each fund move (beta-adjusted, same day and next 5/20 days) per 10bp surprise?"""
    y2 = P.asof("DGS2")
    d2 = np.full(P.n, np.nan)
    d2[1:] = 100 * (y2[1:] - y2[:-1])
    kinds = {"FOMC": [d for d in P.fomc]}
    if nc and "headline" in nc:
        kinds["CPI"] = [r["released"] for r in nc["headline"]["hist"] if r.get("exact") and r.get("released")]
    funds = [t for t in FUNDS if t in M]
    out = {}
    for kind, dates in kinds.items():
        idx = sorted({P.pos(d) for d in dates if P.pos(d) < P.n and P.days[P.pos(d)] == d})
        if len(idx) < 12:
            continue
        x = d2[idx]
        ok = ~np.isnan(x)
        res = {"n": int(ok.sum()), "sd_bp": round(float(np.nanstd(x)), 1), "funds": {}}
        for t in funds:
            row = {}
            for h in (0, 5, 20):
                y = M[t]["resid"][idx] if h == 0 else (np.array([np.nansum(M[t]["resid"][i: i + h + 1]) if i + h < P.n else np.nan for i in idx]))
                k = ok & ~np.isnan(y)
                if k.sum() < 12:
                    continue
                xs, ys = x[k], 100 * y[k]
                r = float(np.corrcoef(xs, ys)[0, 1])
                b = float(np.polyfit(xs, ys, 1)[0]) * 10
                row[str(h)] = {"per10": round(b, 2), "r": round(r, 2), "t": round(r * math.sqrt((k.sum() - 2) / max(1e-9, 1 - r * r)), 1)}
            res["funds"][t] = row
        out[kind] = res
    return out


# ---------------------------------------------------------------- graph exports

def snapshots(P: Panel, M: dict, every: int = 63, window: int = 504) -> list[dict]:
    """Timestamped edges for the temporal graph: quarterly, over the prior 2 years."""
    funds = [t for t in FUNDS if t in M]
    Dc = _driver_changes(P)
    rows = []
    for b in range(window, P.n + 1, every):
        a = b - window
        t_end = P.days[b - 1]
        R = np.vstack([M[t]["resid"][a:b] for t in funds])
        for i, ti in enumerate(funds):
            c = _corr_masked(R[i + 1:], R[i]) if i + 1 < len(funds) else []
            for j, v in enumerate(c):
                if not np.isnan(v):
                    rows.append({"src": f"fund:{ti}", "dst": f"fund:{funds[i + 1 + j]}", "type": "moves_with_beta_adj",
                                 "weight": round(float(v), 3), "t": t_end, "window_days": window})
        sens = sensitivities(P, M, a, b, Dc)
        for key, v in sens.items():
            t, dk = key.split("|")
            rows.append({"src": f"ind:{dk}", "dst": f"fund:{t}", "type": "drives_5d", "weight": v["r"], "t": t_end,
                         "window_days": window, "slope": v["s"], "tstat": v["t"], "n": v["n"]})
    return rows


def write_graph(site: str, P: Panel, F: dict, M: dict, lead: dict, snaps: list[dict], ev: dict, nc: dict | None) -> list[str]:
    g = os.path.join(site, "graph")
    os.makedirs(g, exist_ok=True)
    files = []

    def w(name, header, rows):
        with open(os.path.join(g, name), "w", newline="", encoding="utf-8") as f:
            cw = csv.writer(f)
            cw.writerow(header)
            cw.writerows(rows)
        files.append(name)

    nodes = [("ind:" + k, "Indicator", v, "") for k, v in DRIVERS.items()]
    nodes += [("sig:" + k, "Signal", FEATURES[k][0], FEATURES[k][1]) for k in LEAD if k in F]
    nodes += [("fund:" + t, "Sector" if t in SECTORS else "Industry", n, "") for t, n in FUNDS.items() if t in M]
    nodes += [("group:" + k, "SectorGroup", k, " ".join(v)) for k, v in GROUPS.items()]
    w("nodes.csv", ["id", "type", "label", "info"], nodes)
    erows = [(e["src"], e["dst"], e["type"], e["weight"], e["t"], e["window_days"], e.get("slope", ""), e.get("tstat", ""), e.get("n", ""))
             for e in snaps]
    for k, v in GROUPS.items():
        erows += [("fund:" + t, "group:" + k, "member_of", 1, "", "", "", "", "") for t in v if t in M]
    for x in lead["tests"]:
        if x["v"] == "Held up":
            erows.append(("sig:" + x["sig"], "fund:" + x["fund"], f"leads_{x['h']}d", x["ic"], P.days[-1], "", "", "", ""))
    w("edges.csv", ["src", "dst", "type", "weight", "t", "window_days", "slope", "tstat", "n"], erows)
    keys = [k for k in FEATURES if k in F]

    def fmt(v):
        return "" if v is None or (isinstance(v, float) and math.isnan(v)) else round(float(v), 4)
    w("indicator_daily.csv", ["day", *keys, *[k + "_z" for k in LEAD if k in F]],
      [[d, *[fmt(F[k][i]) for k in keys], *[fmt(lead["z"][k][i]) for k in LEAD if k in F]] for i, d in enumerate(P.days)])
    funds = [t for t in FUNDS if t in M]
    w("sector_daily.csv", ["day", *[f"{t}_ret" for t in funds], *[f"{t}_beta_adj" for t in funds], *[f"{t}_beta" for t in funds], "SPY_ret"],
      [[d, *[fmt(M[t]["ret"][i]) for t in funds], *[fmt(M[t]["resid"][i]) for t in funds], *[fmt(M[t]["beta"][i]) for t in funds],
        fmt(M["SPY"]["ret"][i])] for i, d in enumerate(P.days)])
    evr = [(d, "FOMC", "", "") for d in P.fomc]
    if nc and "headline" in nc:
        evr += [(r["released"], "CPI", r["m"], r.get("surprise", "")) for r in nc["headline"]["hist"] if r.get("released")]
    w("events.csv", ["day", "kind", "period", "surprise_vs_nowcast"], sorted(evr))
    return files


# ---------------------------------------------------------------- build

def _current(P: Panel, F: dict, Z: dict) -> list[dict]:
    out = []
    for k, (label, fam, unit) in FEATURES.items():
        if k not in F:
            continue
        x = F[k]
        i = P.n - 1
        while i > 0 and np.isnan(x[i]):
            i -= 1
        if np.isnan(x[i]):
            continue
        z = Z.get(k)
        zz = None if z is None or np.isnan(z[i]) else round(float(z[i]), 2)
        spark = [None if np.isnan(v) else round(float(v), 3) for v in x[max(0, P.n - 260)::5]]
        out.append({"k": k, "label": label, "fam": fam, "unit": unit, "v": round(float(x[i]), 3), "z": zz, "asof": P.days[i],
                    "spark": spark})
    return out


def _watch(lead: dict, Z: dict, P: Panel) -> list[dict]:
    """Signals that held up in testing and are extreme today."""
    out = []
    for x in lead["tests"]:
        z = Z.get(x["sig"])
        if z is None or np.isnan(z[-1]):
            continue
        zt = float(z[-1])
        side = "hi" if zt >= 1.65 else "lo" if zt <= -1.65 else None
        tail = x["tail"].get(side) if side else None
        tail_ok = tail and tail.get("q", 1) < 0.10
        if not side or not (x["v"] == "Held up" or tail_ok):
            continue
        exp = np.sign(x["ic"]) * np.sign(zt)
        both = tail and tail["down"] >= 0.08 and tail["up"] >= 0.08
        lift = max(tail["down"], tail["up"]) / 0.05 if tail else None
        level = "High" if (tail_ok and lift and lift >= 3) else "Elevated" if (tail_ok or (lift and lift >= 2)) else "Watch"
        out.append({"sig": x["sig"], "fund": x["fund"], "h": x["h"], "z": round(zt, 2), "dir": "either way (bigger moves)" if both else ("down" if tail and tail["down"] > tail["up"] else "up") if tail_ok else ("up" if exp > 0 else "down"),
                    "ic": x["ic"], "q": x["q"], "v": x["v"], "tail": tail, "lift": None if lift is None else round(lift, 1),
                    "level": level})
    order = {"High": 0, "Elevated": 1, "Watch": 2}
    return sorted(out, key=lambda r: (order[r["level"]], -(r["lift"] or 0)))[:40]


def study(con, site: str | None = None) -> dict | None:
    D = load(con)
    if "SPY" not in D["px"] or len(D["px"]["SPY"]) < 1000 or "DGS2" not in D["obs"]:
        return None
    P = Panel(D)
    P.fomc = D["fomc"]
    t0 = time.time()
    M = sector_moves(P, D["px"])
    nc = nowcast(P)
    F = features(P, M, nc)
    lead = lead_tests(P, F, M)
    Z = {k: zscore(F[k]) for k in FEATURES if k in F}
    lead["z"] = Z
    corr = correlations(P, M)
    sens = {"Last 2 years": sensitivities(P, M, P.n - 504, P.n), "All history": sensitivities(P, M, 1, P.n)}
    fed = fed_paths(P, M)
    ev = event_days(P, M, nc)
    snaps = snapshots(P, M)
    files = write_graph(site, P, F, M, lead, snaps, ev, nc) if site else []
    tests = [x for x in lead["tests"]]
    # Keep the page light: every test that passed or has a notable tail, plus the best few per signal.
    keep = [x for x in tests if x["q"] < 0.2 or any(v.get("q", 1) < 0.2 for v in x["tail"].values())]
    best = {}
    for x in tests:
        k = x["sig"]
        best.setdefault(k, []).append(x)
    for k, xs in best.items():
        keep += sorted(xs, key=lambda r: r["p"])[:3]
    seen, slim = set(), []
    for x in keep:
        key = (x["sig"], x["fund"], x["h"])
        if key not in seen:
            seen.add(key)
            slim.append(x)
    out = {
        "from": P.days[0], "to": P.days[-1], "days": P.n,
        "exact_dates": any(r[3] for r in D["obs"].get("CPIAUCSL", [])),
        "fred_key": bool(os.environ.get("FRED_API_KEY")),
        "funds": {t: FUNDS[t] for t in FUNDS if t in M}, "groups": GROUPS,
        "features": {k: {"label": v[0], "fam": v[1], "unit": v[2]} for k, v in FEATURES.items()},
        "drivers": DRIVERS, "current": _current(P, F, Z), "nowcast": nc,
        "corr": corr, "sens": sens, "fed": fed, "events": ev,
        "lead": {"summary": lead["summary"], "tests": slim}, "watch": _watch(lead, Z, P),
        "fomc_next": next((d for d in P.fomc if d > P.days[-1]), None),
        "graph_files": files, "edges": len(snaps), "secs": round(time.time() - t0, 1),
    }
    return _clean(out)


def _clean(o):
    if isinstance(o, float):
        return None if math.isnan(o) or math.isinf(o) else o
    if isinstance(o, (np.floating,)):
        return _clean(float(o))
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


def build(con, site: str) -> dict | None:
    """Called by report.py: writes site/macro.json and site/graph/*.csv."""
    try:
        res = study(con, site)
    except sqlite3.OperationalError:
        return None
    if res:
        res["generated"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        with open(os.path.join(site, "macro.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, separators=(",", ":"))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-collect", action="store_true", help="only run the study on stored data")
    ap.add_argument("--out", help="also write macro.json and graph files to this folder")
    a = ap.parse_args()
    con = connect()
    if not a.no_collect:
        got = collect_fred(con)
        print("FRED: " + ", ".join(f"{k} {v}" for k, v in got.items()))
        if not os.environ.get("FRED_API_KEY"):
            print("  no FRED_API_KEY: CPI/PPI/jobs release dates are estimated (set the repo secret for exact dates)")
        print(f"Zillow rents: {collect_zori(con)} months")
        print(f"FOMC meetings: {collect_fomc(con)}")
        got = collect_prices(con)
        print("Prices: " + ", ".join(f"{t} {c}" for t, c in got.items()))
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        res = build(con, a.out)
        if not res:
            print("Macro study: not enough data yet")
            return
        s = res["lead"]["summary"]
        print(f"Macro study: {res['from']} to {res['to']}, {s['tests']} lead tests, {s['pass_q10']} pass q<0.10, "
              f"{s['held']} held up, tails {s['tail_pass']}/{s['tail_tests']}; {res['edges']} graph edges; {res['secs']}s")


if __name__ == "__main__":
    main()
