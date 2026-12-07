"""Insider Alert report builder.

Reads insider.db (filled by collector.py) and writes:
  out/insider-alert.html   one self-contained report page
  out/trades-YYYY-MM-DD.csv the latest day's trades
  site/                     the installable website (index.html, index.json, days/*.json)

Usage: python report.py [--days 10]
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import zlib
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("INSIDER_DB", os.path.join(HERE, "insider.db"))
OUT = os.path.join(HERE, "out")

CODE_LABEL = {
    "P": "Buy", "S": "Sell", "A": "Grant", "M": "Option exercise", "F": "Tax withholding",
    "G": "Gift", "C": "Conversion", "X": "Option exercise", "D": "Return to issuer",
    "J": "Other", "W": "Inheritance", "I": "Discretionary", "K": "Swap", "V": "Voluntary",
    "E": "Expiration", "H": "Expiration", "L": "Small acquisition", "Z": "Trust deposit",
    "U": "Tender",
}
TOP_ROLE = re.compile(r"\b(CEO|chief executive|CFO|chief financial|president|chair(man|woman)?|COO|chief operating)\b", re.I)


def role_of(o) -> str:
    parts = []
    if o["officer_title"]:
        parts.append(o["officer_title"])
    elif o["is_officer"]:
        parts.append("Officer")
    if o["is_director"]:
        parts.append("Director")
    if o["is_ten_pct"]:
        parts.append("10% owner")
    return ", ".join(parts) or "Other"


def title_case(name: str) -> str:
    # EDGAR names are "LAST FIRST MIDDLE"; make them readable but keep order.
    if name and name.isupper():
        return " ".join(w.capitalize() if len(w) > 2 else w.title() for w in name.split())
    return name or ""


def load_rows(con, since: str):
    con.row_factory = sqlite3.Row
    owners = defaultdict(list)
    for o in con.execute("""SELECT o.* FROM owners o JOIN filings f USING (accession)
                            WHERE f.filed_date >= ?""", (since,)):
        owners[o["accession"]].append(o)
    q = """
    SELECT f.accession, f.form, f.filed_date, f.issuer_name, f.ticker, f.url,
           t.code, t.is_derivative, MIN(t.trans_date) AS trans_date,
           SUM(t.shares) AS shares, SUM(t.value) AS value,
           MAX(t.plan_10b5_1) AS plan, MAX(t.acq_disp) AS acq_disp,
           MAX(t.shares_after) AS shares_after
    FROM filings f JOIN transactions t USING (accession)
    WHERE f.filed_date >= ? AND f.form IN ('4','4/A')
    GROUP BY f.accession, t.code, t.is_derivative
    """
    trades = []
    for r in con.execute(q, (since,)):
        os_ = owners.get(r["accession"], [])
        if not os_:
            continue
        first = os_[0]
        name = title_case(first["owner_name"])
        if len(os_) > 1:
            name += f" +{len(os_) - 1}"
        value = r["value"] or 0
        shares = r["shares"] or 0
        price = value / shares if shares and value else None
        # Filers sometimes type a price in the wrong unit or currency. Flag it
        # and keep it out of totals and rankings rather than trusting it.
        suspect = bool(price and price > 20000 and not (r["ticker"] or "").startswith("BRK")) or value > 5e9
        trades.append({
            "id": r["accession"] + (r["code"] or "") + str(r["is_derivative"]),
            "acc": r["accession"], "filed": r["filed_date"], "date": r["trans_date"],
            "ticker": r["ticker"] or "", "issuer": r["issuer_name"] or "",
            "person": name, "pkey": (first["owner_cik"] or first["owner_name"]),
            "role": role_of(first), "top": bool(TOP_ROLE.search(first["officer_title"] or "")),
            "ten": bool(first["is_ten_pct"]),
            "code": r["code"] or "", "type": CODE_LABEL.get(r["code"] or "", r["code"] or "Other"),
            "deriv": bool(r["is_derivative"]), "shares": round(shares),
            "price": round(value / shares, 2) if shares and value else None,
            "value": round(value), "after": r["shares_after"],
            "plan": bool(r["plan"]), "amend": r["form"] == "4/A", "url": r["url"],
            "suspect": suspect,
        })
    holders = [dict(r) for r in con.execute(
        """SELECT accession AS acc, form, filed_date AS filed, issuer_name AS issuer,
                  ticker, filer_name AS filer, percent_class AS pct, url
           FROM filings WHERE filed_date >= ? AND form NOT IN ('4','4/A')
           ORDER BY filed_date DESC""", (since,))]
    for h in holders:
        h["kind"] = "13D (activist)" if "13D" in h["form"] else "13G (passive)"
        h["amend"] = h["form"].endswith("/A")
        h["filer"] = title_case(h["filer"] or "")
    return trades, holders


def score(trades):
    """Flag trades worth a look and explain why."""
    # Cluster buying: distinct insiders buying the same ticker in the 14
    # calendar days up to each filing.
    import datetime as _dt
    buys = defaultdict(list)    # ticker -> [(filed, person)]
    for t in trades:
        if t["code"] == "P" and not t["deriv"] and t["ticker"] and t["value"] >= 25_000:
            buys[t["ticker"]].append((t["filed"], t["pkey"]))

    def cluster(t):
        end = t["filed"]
        start = (_dt.date.fromisoformat(end) - _dt.timedelta(days=14)).isoformat()
        return len({p for f, p in buys.get(t["ticker"], ()) if start <= f <= end})
    for t in trades:
        s, why = 0, []
        if t["deriv"] or t["suspect"]:
            t["score"], t["why"] = 0, []
            continue
        v = t["value"]
        if t["code"] == "P":
            if v >= 100_000:
                s += 40
                why.append("Open-market buy")
            if t["top"]:
                s += 30
                why.append("CEO/CFO/Chair buying")
            if v >= 1_000_000:
                s += 20
                why.append("Over $1M")
            n = cluster(t)
            if n >= 2:
                s += 25
                why.append(f"Cluster: {n} insiders buying")
            if t["ten"] and v >= 1_000_000:
                s += 10
                why.append("10% owner adding")
        elif t["code"] == "S":
            if v >= 10_000_000:
                s += 35
                why.append("Sale over $10M")
            if v >= 10_000_000 and t["top"]:
                s += 15
                why.append("CEO/CFO/Chair selling")
            if v >= 10_000_000 and not t["plan"]:
                s += 5
                why.append("No 10b5-1 plan box ticked")
        t["score"], t["why"] = s, why
    return trades


def load_congress(con, since: str) -> dict:
    """House PTR trades disclosed on or after `since`, one row per trade.
    Scanned paper filings appear as a single row that links to the PDF."""
    con.row_factory = sqlite3.Row
    try:
        filings = list(con.execute(
            "SELECT * FROM congress_filings WHERE filed_date >= ? ORDER BY filed_date DESC", (since,)))
    except sqlite3.OperationalError:
        return {"trades": [], "since": since}
    trades = defaultdict(list)
    for t in con.execute("""SELECT t.* FROM congress_trades t JOIN congress_filings f USING (filing_id)
                            WHERE f.filed_date >= ? ORDER BY t.seq""", (since,)):
        trades[t["filing_id"]].append(t)
    rows = []
    for f in filings:
        base = {"member": f["member"], "state": f["state_dst"] or "", "chamber": f["chamber"],
                "mkey": f"{f['member']}|{(f['state_dst'] or '')[:2]}", "filed": f["filed_date"],
                "url": f["url"]}
        if not trades.get(f["filing_id"]):
            rows.append({**base, "id": f["filing_id"], "paper": True, "tx": "Paper filing",
                         "asset": "Scanned filing. Open the PDF to read it.", "ticker": "",
                         "owner": "", "atype": "", "date": None, "lo": None, "hi": None})
            continue
        for t in trades[f["filing_id"]]:
            rows.append({**base, "id": f"{f['filing_id']}-{t['seq']}", "paper": False,
                         "tx": t["tx_type"], "asset": t["asset"], "ticker": t["ticker"] or "",
                         "owner": t["owner"], "atype": t["asset_type"] or "",
                         "date": t["trade_date"], "lo": t["amount_min"], "hi": t["amount_max"]})
    rows += load_senate(since)
    rows.sort(key=lambda r: r["filed"] or "", reverse=True)
    return {"trades": rows, "since": since}


def load_senate(since: str) -> list[dict]:
    """Senate PTRs that senate.py (run on a home PC) pushed to data/senate.json."""
    path = os.path.join(HERE, "data", "senate.json")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        reports = json.load(f).get("reports", {})
    rows = []
    for rid, r in reports.items():
        if not r.get("filed") or r["filed"] < since:
            continue
        base = {"member": r["member"], "state": "", "chamber": "Senate",
                "mkey": f"{r['member']}|Senate", "filed": r["filed"], "url": r["url"]}
        if r.get("paper") or not r.get("trades"):
            rows.append({**base, "id": "S" + rid, "paper": True, "tx": "Paper filing",
                         "asset": "Scanned filing. Open it to read it.", "ticker": "", "owner": "",
                         "atype": "", "date": None, "lo": None, "hi": None})
            continue
        for t in r["trades"]:
            rows.append({**base, "id": f"S{rid}-{t['seq']}", "paper": False, "tx": t["tx"],
                         "asset": t["asset"], "ticker": t["ticker"], "owner": t["owner"],
                         "atype": t["atype"], "date": t["date"], "lo": t["lo"], "hi": t["hi"]})
    return rows



def tag_types(con, rows: list[dict]) -> None:
    """Give each trade row an investment type: cls (stock / crypto / realestate /
    other) and a short kind label (REIT, Bond, Crypto fund...)."""
    from assets import classify
    try:
        sic = {r[0]: r[1] for r in con.execute("SELECT ticker, sic FROM ticker_industry")}
    except sqlite3.OperationalError:
        sic = {}
    for r in rows:
        if r.get("paper"):
            r["cls"], r["kind"] = "", ""
            continue
        r["cls"], r["kind"] = classify(r.get("asset") or "", r.get("ticker") or "", r.get("atype") or "",
                                       sic.get(r.get("ticker") or ""))


def load_holdings(con) -> list[dict]:
    """Crypto and real estate from each House member's latest yearly
    Financial Disclosure (congress.py collect_annual)."""
    from assets import classify
    con.row_factory = sqlite3.Row
    try:
        docs = list(con.execute("SELECT * FROM congress_annual WHERE rows > 0"))
    except sqlite3.OperationalError:
        return []
    out = []
    for d in docs:
        base = {"member": d["member"], "state": d["state_dst"] or "", "mkey": f"{d['member']}|{(d['state_dst'] or '')[:2]}",
                "year": d["year"], "filed": d["filed_date"], "url": d["url"]}
        for h in con.execute("SELECT * FROM congress_holdings WHERE filing_id = ? ORDER BY seq", (d["filing_id"],)):
            cls, kind = classify(h["asset"], h["ticker"] or "", h["asset_type"] or "")
            out.append({**base, "asset": h["asset"], "ticker": h["ticker"] or "", "atype": h["asset_type"] or "",
                        "cls": cls, "kind": kind, "owner": h["owner"] or "", "location": h["location"] or "",
                        "lo": h["value_min"], "hi": h["value_max"], "rent": h["income"] == "Rent"})
    out.sort(key=lambda h: (h["member"], -(h["lo"] or 0)))
    return out


def _person(name: str) -> str:
    """'Trump, Donald J' -> 'Donald J Trump'."""
    last, _, first = (name or "").partition(",")
    return f"{first.strip()} {last.strip()}".strip()


def load_executive(con, since: str = "2025-01-01") -> dict:
    """Executive-branch trades and holdings from oge.py, plus the reports OGE
    only releases on request (so the page can say who is missing)."""
    con.row_factory = sqlite3.Row
    try:
        docs = list(con.execute("SELECT * FROM exec_docs"))
        idx = list(con.execute("SELECT * FROM exec_index"))
    except sqlite3.OperationalError:
        return {"trades": [], "officials": {}, "requestOnly": [], "since": since}
    meta = {}
    for r in sorted(idx, key=lambda r: r["doc_date"]):
        meta[r["name"]] = {"title": r["title"] or "", "agency": r["agency"] or "", "level": r["level"] or ""}
    rows, officials = [], {}
    tdocs = {d["url"]: d for d in docs if d["kind"].startswith("278 Transaction") and d["doc_date"] >= since}
    for t in con.execute("SELECT * FROM exec_trades ORDER BY url, seq"):
        d = tdocs.get(t["url"])
        if not d:
            continue
        key = "x:" + d["name"]
        rows.append({"id": f"X{zlib.crc32(t['url'].encode())}-{t['seq']}", "member": _person(d["name"]),
                     "mkey": key, "chamber": "Executive", "state": "", "title": meta.get(d["name"], {}).get("title") or d["title"],
                     "agency": d["agency"] or "", "filed": d["doc_date"], "url": d["url"], "paper": False,
                     "tx": t["tx_type"], "asset": t["asset"], "ticker": t["ticker"] or "", "owner": "",
                     "atype": "", "date": t["trade_date"], "lo": t["amount_min"], "hi": t["amount_max"],
                     "scan": bool(d["ocr"])})
    for d in tdocs.values():
        if not d["rows"]:   # a scan with no readable text: link it so nothing is silently missing
            rows.append({"id": f"X{zlib.crc32(d['url'].encode())}", "member": _person(d["name"]), "mkey": "x:" + d["name"],
                         "chamber": "Executive", "state": "", "title": meta.get(d["name"], {}).get("title") or d["title"],
                         "agency": d["agency"] or "", "filed": d["doc_date"], "url": d["url"], "paper": True,
                         "tx": "Unread report", "asset": "Scanned report we couldn't read. Open the PDF.", "ticker": "",
                         "owner": "", "atype": "", "date": None, "lo": None, "hi": None, "scan": True})
    for d in docs:
        key = "x:" + d["name"]
        o = officials.setdefault(key, {"name": _person(d["name"]), **meta.get(d["name"], {"title": d["title"], "agency": d["agency"], "level": ""}),
                                       "reports": 0, "holdings": [], "hdoc": None})
        if d["kind"].startswith("278 Transaction"):
            o["reports"] += 1
        elif not o["hdoc"] or d["doc_date"] > o["hdoc"]["date"]:
            o["hdoc"] = {"kind": d["kind"], "date": d["doc_date"], "url": d["url"]}
    for key, o in officials.items():
        if o["hdoc"]:
            o["holdings"] = [{"asset": h["asset"], "ticker": h["ticker"], "lo": h["value_min"], "hi": h["value_max"]}
                             for h in con.execute("SELECT * FROM exec_holdings WHERE url = ? ORDER BY seq", (o["hdoc"]["url"],))]
    # Reports since `since` that OGE only releases on request.
    public = {d["name"] for d in docs}
    req = defaultdict(lambda: {"n": 0, "last": ""})
    for r in idx:
        if r["kind"].startswith("278 Transaction") and not r["url"] and r["doc_date"] >= since:
            e = req[r["name"]]
            e["n"] += 1
            e["last"] = max(e["last"], r["doc_date"])
    senior = re.compile(r"White House|Executive Office|Vice President|Office of Management and Budget|"
                        r"Council of Economic|National Security|Trade Representative|Science and Technology", re.I)
    request_only = [{"name": _person(n), "title": meta.get(n, {}).get("title", ""), "agency": meta.get(n, {}).get("agency", ""),
                     "level": meta.get(n, {}).get("level", ""), "n": e["n"], "last": e["last"], "public": n in public,
                     "wh": bool(senior.search(meta.get(n, {}).get("agency", "")))}
                    for n, e in req.items()]
    request_only.sort(key=lambda r: (not r["wh"], r["level"] != "Level I", -r["n"]))
    rows.sort(key=lambda r: (r["filed"], r["date"] or ""), reverse=True)
    return {"trades": rows, "officials": officials, "requestOnly": request_only, "since": since,
            "requestCount": sum(e["n"] for e in req.values()),
            "form201": "https://extapps2.oge.gov/201/Presiden.nsf/201%20Request?OpenForm"}

# ------------------------------------------------------------ committee context

# Which industries each full committee oversees, as SEC SIC code ranges.
# Broad committees (Appropriations, Judiciary, Oversight...) are left out
# because they would match almost everything.
_DEFENSE = [(3480, 3489), (3720, 3729), (3730, 3732), (3760, 3769), (3795, 3795), (3812, 3812)]
_HEALTH = [(2833, 2836), (3841, 3845), (5122, 5122), (5912, 5912), (6324, 6324), (8000, 8099)]
_FINANCE = [(6000, 6799)]
_FARM = [(100, 999), (2000, 2099), (2870, 2879), (3523, 3523), (5150, 5159)]
_ENERGY = [(1000, 1499), (2900, 2999), (4610, 4619), (4900, 4991)]
_TELECOM_TECH = [(3570, 3579), (3660, 3679), (4800, 4899), (7370, 7379)]
_TRANSPORT = [(1600, 1629), (3710, 3716), (3720, 3729), (3740, 3743), (4000, 4799)]
JURISDICTION = {
    "HSAG": _FARM, "SSAF": _FARM,
    "HSAS": _DEFENSE, "SSAS": _DEFENSE,
    "HSBA": _FINANCE, "SSBK": _FINANCE,
    "HSIF": _HEALTH + _ENERGY + _TELECOM_TECH,
    "HSHM": _DEFENSE + [(7370, 7379)], "SSGA": [(3812, 3812), (7370, 7379)],
    "HSII": [(1000, 1499), (2400, 2499)],
    "HSPW": _TRANSPORT + [(4940, 4959)], "SSEV": [(1600, 1629), (4940, 4959), (4900, 4991)],
    "HSSY": [(3720, 3729), (3760, 3769), (3670, 3679)],
    "HSWM": [(6300, 6411), (8000, 8099)], "SSFI": [(2833, 2836), (6300, 6411), (8000, 8099)],
    "HSVR": [(8000, 8099)], "SSVA": [(8000, 8099)],
    "SSCM": _TRANSPORT + _TELECOM_TECH + [(3760, 3769)],
    "SSEG": _ENERGY, "SSHR": _HEALTH,
}
LATE_DAYS = 45            # STOCK Act: report within 45 days of the trade
WINDOW_BEFORE, WINDOW_AFTER = 30, 7   # trade up to 30 days before, or 7 after, a committee meeting


def _covers(code: str, sic) -> bool:
    return sic is not None and any(lo <= sic <= hi for lo, hi in JURISDICTION.get(code[:4], ()))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z ]", "", (s or "").lower().replace("-", " "))


def add_context(con, rows: list[dict]) -> dict:
    """Mark late filings, and link each trade to the member's committees:
    'overlap' when a committee they sit on oversees the company's industry,
    'timing' when that committee also met within days of the trade."""
    import datetime as _dt
    for r in rows:
        if r.get("date") and r.get("filed"):
            lag = (_dt.date.fromisoformat(r["filed"]) - _dt.date.fromisoformat(r["date"])).days
            if lag > LATE_DAYS:
                r["late"] = lag
    try:
        people = [dict(zip(("bio", "name", "first", "last", "chamber", "state", "district"), x))
                  for x in con.execute("SELECT * FROM legislators")]
        seats = defaultdict(list)
        for bio, code, name, title in con.execute("SELECT * FROM committee_seats"):
            seats[bio].append((code, name, title))
        sic = {t: (s, d) for t, s, d in con.execute("SELECT ticker, sic, sic_desc FROM ticker_industry")}
        meetings = defaultdict(list)
        for eid, ch, date, typ, status, title, codes, bills, url in con.execute(
                "SELECT * FROM committee_meetings WHERE date != ''"):
            if (status or "").lower() in ("canceled", "cancelled", "postponed"):
                continue
            for c in {c[:4] for c in json.loads(codes)}:
                meetings[c].append({"date": date, "type": typ or "Meeting", "title": title,
                                    "bills": json.loads(bills), "url": url, "code": c})
    except sqlite3.OperationalError:
        return {"members": 0, "meetings": 0}
    house = {(p["state"], p["district"]): p for p in people if p["chamber"] == "House"}
    senate = [p for p in people if p["chamber"] == "Senate"]

    def who(r):
        if r["chamber"] == "House":
            m = re.match(r"([A-Z]{2})(\d+)", r.get("state") or "")
            if m:
                p = house.get((m.group(1), int(m.group(2))))
                if p and _norm(p["last"]).split()[-1] in _norm(r["member"]):
                    return p
            return None
        name = _norm(r["member"])
        hits = [p for p in senate if _norm(p["last"]) and re.search(r"\b" + _norm(p["last"]) + r"\b", name)]
        if len(hits) > 1:
            hits = [p for p in hits if _norm(p["first"]) and _norm(p["first"]) in name] or hits[:0]
        return hits[0] if len(hits) == 1 else None

    full_names = {}
    for bio, lst in seats.items():
        for code, name, _ in lst:
            if len(code) == 4:
                full_names[code] = name
    cache = {}
    for r in rows:
        key = r["mkey"]
        if key not in cache:
            cache[key] = who(r)
        p = cache[key]
        if p:
            r["bio"] = p["bio"]
        if not p or r.get("paper") or not r.get("ticker") or r["ticker"] not in sic:
            continue
        s, desc = sic[r["ticker"]]
        mine = {c[:4] for c, _, _ in seats.get(p["bio"], [])}
        over = sorted(c for c in mine if _covers(c, s))
        if not over:
            continue
        ctx = {"cmte": [full_names.get(c, c) for c in over], "ind": (desc or "").title(), "meet": []}
        if r.get("date"):
            td = _dt.date.fromisoformat(r["date"])
            near = []
            for c in over:
                for m in meetings.get(c, ()):
                    gap = (_dt.date.fromisoformat(m["date"]) - td).days
                    if -WINDOW_AFTER <= gap <= WINDOW_BEFORE:
                        near.append({**m, "days": gap, "cmte": full_names.get(c, c)})
            # Markups and hearings with bills first, then the closest in time.
            near.sort(key=lambda m: (m["type"] != "Markup", not m["bills"], abs(m["days"])))
            ctx["meet"] = [{k: m[k] for k in ("date", "type", "title", "bills", "url", "days", "cmte")}
                           for m in near[:3]]
        r["ctx"] = ctx
        r["flag"] = "timing" if ctx["meet"] else "overlap"
    return {"members": len(people), "meetings": sum(len(v) for v in meetings.values())}


# ------------------------------------------------------------ cross-signals

def cross_signals(trades, holders, congress_rows, end: str, days: int = 30) -> list[dict]:
    """Tickers where two or more independent sources point the same way in
    the last `days` days: company insiders, 5% holders (13D), and Congress."""
    import datetime as _dt
    start = (_dt.date.fromisoformat(end) - _dt.timedelta(days=days)).isoformat()
    by = defaultdict(lambda: {"buy": defaultdict(list), "sell": defaultdict(list), "issuer": ""})
    for t in trades:
        if not t["ticker"] or t["deriv"] or t["suspect"] or not (start <= t["filed"] <= end):
            continue
        e = by[t["ticker"]]
        e["issuer"] = e["issuer"] or t["issuer"]
        if t["code"] == "P" and t["value"] >= 25_000:
            e["buy"]["insider"].append({"who": t["person"], "role": t["role"], "value": t["value"], "date": t["filed"]})
        elif t["code"] == "S" and t["value"] >= 1_000_000 and not t["plan"]:
            e["sell"]["insider"].append({"who": t["person"], "role": t["role"], "value": t["value"], "date": t["filed"]})
    for h in holders:
        if h["ticker"] and "13D" in h["form"] and start <= h["filed"] <= end:
            e = by[h["ticker"]]
            e["issuer"] = e["issuer"] or h["issuer"]
            e["buy"]["fund"].append({"who": h["filer"], "pct": h["pct"], "date": h["filed"], "url": h["url"]})
    for r in congress_rows:
        if r.get("paper") or not r.get("ticker") or not (start <= r["filed"] <= end):
            continue
        side = "buy" if r["tx"] == "Buy" else "sell" if re.search("Sell|Partial", r["tx"] or "") else None
        if side:
            by[r["ticker"]][side]["congress"].append(
                {"who": r["member"], "mkey": r["mkey"], "lo": r["lo"], "hi": r["hi"], "date": r["filed"],
                 "flag": r.get("flag")})
    out = []
    for tk, e in by.items():
        for side in ("buy", "sell"):
            src = {k: v for k, v in e[side].items() if v}
            if len(src) < 2:
                continue
            people = sum(len({x["who"] for x in v}) for v in src.values())
            out.append({"ticker": tk, "issuer": e["issuer"], "side": side, "sources": src,
                        "n": len(src), "people": people,
                        "last": max(x["date"] for v in src.values() for x in v)})
    out.sort(key=lambda x: x["last"], reverse=True)
    out.sort(key=lambda x: (-x["n"], -x["people"]))
    return out[:24]


# ------------------------------------------------------------ relationship network

NET_WINDOW = 30           # an insider and a member trading the same stock within this many days


def _side(code_or_tx: str) -> str | None:
    if code_or_tx in ("P", "Buy"):
        return "buy"
    if code_or_tx == "S" or re.search("Sell|Partial", code_or_tx or ""):
        return "sell"
    return None


def load_donations(con) -> list[dict]:
    """Insider -> member campaign contributions that fec.py matched."""
    try:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute("""
            SELECT d.*, l.name AS member, l.chamber, l.state, c.name AS insider, c.issuer
            FROM fec_donations d JOIN legislators l ON l.bioguide = d.bioguide
            LEFT JOIN fec_checked c ON c.owner_key = d.owner_key
            ORDER BY d.date DESC""")]
    except sqlite3.OperationalError:
        return []


def _cword(s: str) -> set[str]:
    """Distinctive words of a company name, for comparing it to an employer."""
    junk = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "LLC", "PLC", "LP", "THE", "HOLDINGS",
            "HOLDING", "GROUP", "INCORPORATED", "SA", "NV", "AG", "SE", "TRUST", "BANCORP", "AND", "OF"}
    return {w for w in re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper()).split() if w not in junk and len(w) >= 3}


def insider_companies(con, keys, limit: int = 6) -> dict[str, list[dict]]:
    """Companies where each person filed as an insider (Forms 3, 4 and 5 in
    the database), newest filing first: {owner_key: [{t, n, r}]} with the
    ticker, issuer name and the person's role there."""
    keys = sorted({str(k) for k in keys if k})
    out: dict[str, list[dict]] = {}
    con.row_factory = sqlite3.Row
    for i in range(0, len(keys), 400):
        chunk = keys[i:i + 400]
        qs = ",".join("?" * len(chunk))
        try:
            rows = con.execute(f"""
                SELECT COALESCE(o.owner_cik, o.owner_name) AS k, f.ticker, f.issuer_name, f.filed_date,
                       o.officer_title, o.is_officer, o.is_director, o.is_ten_pct
                FROM owners o JOIN filings f USING (accession)
                WHERE COALESCE(o.owner_cik, o.owner_name) IN ({qs})
                ORDER BY f.filed_date DESC""", chunk).fetchall()
        except sqlite3.OperationalError:
            return out
        for r in rows:
            lst = out.setdefault(str(r["k"]), [])
            tk, nm = (r["ticker"] or "").upper(), r["issuer_name"] or ""
            if tk in ("NONE", "N/A", "NA", "-"):
                tk = ""
            if len(lst) >= limit or any((c["t"] and c["t"] == tk) or c["n"] == nm for c in lst):
                continue
            lst.append({"t": tk, "n": nm, "r": role_of(r), "last": r["filed_date"]})
    return out


def build_network(trades, holders, congress_rows, donations=(), window: int = NET_WINDOW,
                  companies: dict | None = None) -> dict:
    """A graph of people and companies linked by public filings.

    Nodes are members of Congress and Administration officials (OGE 278-T
    rows, chamber "Executive", mkey "x:..."), company insiders, 13D filers (funds) and
    the companies they traded. Only companies that a member of Congress
    traded *and* an insider or fund also traded are kept, because those are
    the only places where the two groups meet.

    Links:
      trade    person -> company (open-market buys/sells, 13D stakes)
      overlap  member <-> insider: same stock, same direction, trade dates
               within `window` days of each other
      oversees member -> company: the trade falls under one of the member's
               committees (from add_context)
      donation insider -> member: FEC individual contributions (from fec.py)
    These show overlap in public records, not that anyone knows anyone."""
    import datetime as _dt

    def day(s):
        try:
            return _dt.date.fromisoformat(s)
        except (TypeError, ValueError):
            return None

    # Company-insider trades: open market only, no derivatives, no bad prices.
    ins = defaultdict(list)          # ticker -> [trade]
    names = {}
    for t in trades:
        side = _side(t["code"])
        if not side or t["deriv"] or t["suspect"] or not t["ticker"] or t["value"] < 10_000:
            continue
        ins[t["ticker"]].append({**t, "side": side})
        names[t["ticker"]] = names.get(t["ticker"]) or t["issuer"]
    funds = defaultdict(list)
    for h in holders:
        if h["ticker"] and "13D" in h["form"]:
            funds[h["ticker"]].append(h)
            names[h["ticker"]] = names.get(h["ticker"]) or h["issuer"]
    # Members' stock trades on the same tickers. Member trade dates reach
    # further back than the insider data, so skip anything older than it.
    first = min((t["filed"] for v in ins.values() for t in v), default=None)
    if first:
        first = (_dt.date.fromisoformat(first) - _dt.timedelta(days=window)).isoformat()
    mem = defaultdict(list)
    for r in congress_rows:
        side = _side(r.get("tx"))
        tk = (r.get("ticker") or "").upper()
        if r.get("paper") or not side or not tk or tk not in ins and tk not in funds:
            continue
        if first and (r.get("date") or r["filed"]) < first:
            continue
        mem[tk].append({**r, "side": side})

    nodes, links = {}, {}

    def node(nid, kind, label, **extra):
        n = nodes.setdefault(nid, {"id": nid, "kind": kind, "label": label, "buy": 0, "sell": 0, "n": 0, **extra})
        return n

    def link(a, b, kind, **extra):
        key = (a, b, kind) if a < b or kind != "overlap" else (b, a, kind)
        e = links.setdefault(key, {"s": key[0], "t": key[1], "kind": kind, "ev": [], **extra})
        return e

    for tk, rows in mem.items():
        c = node("c:" + tk, "company", tk, name=names.get(tk, ""))
        for r in rows:
            m = node("m:" + r["mkey"], "member", r["member"], chamber=r["chamber"],
                     state=(r.get("state") or "")[:2], mkey=r["mkey"])
            if r["chamber"] == "Executive":     # Administration official (OGE 278-T)
                m["title"] = r.get("title") or ""
            m["n"] += 1; c["n"] += 1
            m[r["side"]] += 1
            e = link(m["id"], c["id"], "trade")
            e["ev"].append({"side": r["side"], "date": r.get("date"), "filed": r["filed"],
                            "lo": r.get("lo"), "hi": r.get("hi"), "url": r["url"], "flag": r.get("flag")})
            if r.get("ctx"):
                o = link(m["id"], c["id"], "oversees", cmte=r["ctx"]["cmte"], ind=r["ctx"]["ind"])
                if r.get("flag") == "timing":
                    o["timing"] = True
                    o["meet"] = (o.get("meet") or []) + [x for x in r["ctx"]["meet"] if x not in (o.get("meet") or [])]
        for t in ins.get(tk, ()):
            p = node("i:" + str(t["pkey"]), "insider", t["person"], role=t["role"], pkey=t["pkey"])
            p[t["side"]] += 1; p["n"] += 1; c["n"] += 1
            e = link(p["id"], c["id"], "trade")
            e["ev"].append({"side": t["side"], "date": t["date"], "filed": t["filed"],
                            "value": t["value"], "url": t["url"]})
            # Same stock, same direction, close in time -> a direct overlap link.
            td = day(t["date"] or t["filed"])
            for r in rows:
                rd = day(r.get("date") or r["filed"])
                if r["side"] != t["side"] or not td or not rd:
                    continue
                gap = (td - rd).days
                if abs(gap) <= window:
                    o = link("m:" + r["mkey"], p["id"], "overlap")
                    o["ev"].append({"ticker": tk, "side": t["side"], "mdate": r.get("date") or r["filed"],
                                    "idate": t["date"] or t["filed"], "gap": gap,
                                    "murl": r["url"], "iurl": t["url"], "value": t["value"],
                                    "lo": r.get("lo"), "hi": r.get("hi")})
        for h in funds.get(tk, ()):
            f = node("f:" + _norm(h["filer"]), "fund", h["filer"])
            f["buy"] += 1; f["n"] += 1; c["n"] += 1
            e = link(f["id"], c["id"], "trade")
            e["ev"].append({"side": "buy", "date": h["filed"], "filed": h["filed"],
                            "pct": h["pct"], "url": h["url"]})

    # Campaign donations: insider -> member. Members who didn't trade a
    # linked stock get a node keyed by their Bioguide id.
    by_bio = {}
    for r in congress_rows:
        if r.get("bio") and "m:" + r["mkey"] in nodes:
            by_bio.setdefault(r["bio"], "m:" + r["mkey"])
    people = {}
    for t in trades:
        people.setdefault(str(t["pkey"]), t)
    for d in donations:
        mid = by_bio.get(d["bioguide"]) or "m:bio:" + d["bioguide"]
        if mid not in nodes:
            node(mid, "member", d["member"], chamber=d["chamber"], state=d["state"], mkey=None)
        iid = "i:" + str(d["owner_key"])
        if iid not in nodes:
            t = people.get(str(d["owner_key"]))
            node(iid, "insider", t["person"] if t else title_case(d.get("insider") or d.get("donor") or ""),
                 role=t["role"] if t else (d.get("issuer") or ""),
                 pkey=d["owner_key"] if t else None)
        e = link(iid, mid, "donation")
        e["ev"].append({"date": d["date"], "amount": d["amount"], "committee": d["committee"],
                        "employer": d["employer"], "occupation": d["occupation"], "url": d["url"]})
        e.setdefault("issuer", d.get("issuer"))   # the company fec.py matched the employer against

    # Which company each insider is an insider of (Form 4 issuer), so a
    # donor reads as "CEO of Apple (AAPL)", not just a name.
    companies = companies or {}
    for n in nodes.values():
        if n["kind"] == "insider":
            cos = companies.get(n["id"][2:])
            if cos:
                n["cos"] = cos
                if not n.get("pkey"):          # donor with no recent trade
                    n["role"] = cos[0]["r"]

    # Keep only companies where Congress meets an insider or fund.
    keep = {n["id"] for n in nodes.values() if n["kind"] == "company"
            and any(e["t"] == n["id"] and e["s"][:2] in ("i:", "f:") for e in links.values())}
    out_links = []
    for e in links.values():
        if e["kind"] in ("trade", "oversees") and e["t"] not in keep:
            continue
        if e["kind"] == "donation":
            e["ev"].sort(key=lambda x: x["date"] or "", reverse=True)
            # The employer the donor gave the FEC, next to the Form 4 company.
            emps = []
            for x in e["ev"]:
                v = (x.get("employer") or "").strip()
                if v and v.upper() not in (y.upper() for y in emps):
                    emps.append(v)
            e["emp"] = emps[:3]
            cos = nodes[e["s"] if e["s"].startswith("i:") else e["t"]].get("cos") or []
            words = set().union(*(_cword(c["n"]) for c in cos)) if cos else _cword(e.get("issuer") or "")
            e["emp_match"] = bool(emps) and any(_cword(v) & words for v in emps)
            e["w"] = len(e["ev"])
            e["total"] = round(sum(x["amount"] or 0 for x in e["ev"]))
            e["ev"] = e["ev"][:12]
        elif e["kind"] == "overlap":
            # One evidence row per stock and pair of dates is plenty.
            seen, ev = set(), []
            for x in sorted(e["ev"], key=lambda x: abs(x["gap"])):
                k = (x["ticker"], x["mdate"], x["idate"])
                if k not in seen:
                    seen.add(k); ev.append(x)
            e["ev"] = ev[:12]
            e["w"] = len({x["ticker"] for x in ev})
            e["best"] = min(abs(x["gap"]) for x in ev)
        else:
            e["ev"].sort(key=lambda x: x.get("date") or x.get("filed") or "", reverse=True)
            e["w"] = len(e["ev"])
            e["ev"] = e["ev"][:12]
        out_links.append(e)
    used = {x for e in out_links for x in (e["s"], e["t"])}
    out_nodes = [n for n in nodes.values() if n["id"] in used]
    return {"nodes": out_nodes, "links": out_links, "window": window,
            "since": first, "overlaps": sum(1 for e in out_links if e["kind"] == "overlap"),
            "donations": sum(1 for e in out_links if e["kind"] == "donation"), "fec": bool(donations)}


def name_index(trades, holders) -> dict:
    """Search list for the Track box: every ticker and insider in the
    published days, with the days each insider filed (newest 30) so the
    page can load an insider's full history on demand."""
    tick, ppl = {}, {}
    for t in trades:
        if t["ticker"]:
            tick.setdefault(t["ticker"], t["issuer"])
        e = ppl.get(t["pkey"])
        if not e:
            e = ppl[t["pkey"]] = {"n": t["person"].split(" +")[0], "r": t["role"], "t": t["ticker"], "d": set(), "last": ""}
        e["d"].add(t["filed"])
        if t["filed"] >= e["last"]:
            e["last"], e["t"], e["r"] = t["filed"], t["ticker"] or e["t"], t["role"]
    for h in holders:
        if h["ticker"]:
            tick.setdefault(h["ticker"], h["issuer"])
    return {"t": sorted([k, v] for k, v in tick.items()),
            "p": [[k, e["n"], e["r"], e["t"], sorted(e["d"])[-30:]] for k, e in ppl.items()]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=65, help="filing days to publish (about 3 months)")
    ap.add_argument("--preview-days", type=int, default=10, help="days embedded in the single-file preview")
    a = ap.parse_args()
    import datetime as _dt
    import shutil
    con = sqlite3.connect(DB_PATH)
    days = sorted(r[0] for r in con.execute(
        "SELECT DISTINCT filed_date FROM filings WHERE filed_date IN (SELECT day FROM index_days) "
        "ORDER BY filed_date DESC LIMIT ?", (a.days,)))
    if not days:
        raise SystemExit("No filings in the database yet. Run collector.py first.")
    trades, holders = load_rows(con, days[0])
    score(trades)
    by_day = {d: {"trades": [], "holders": []} for d in days}
    for t in trades:
        if t["filed"] in by_day:
            by_day[t["filed"]]["trades"].append(t)
    for h in holders:
        if h["filed"] in by_day:
            by_day[h["filed"]]["holders"].append(h)
    generated = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    tpl = open(os.path.join(HERE, "report_template.html"), encoding="utf-8").read()

    # 1. Single-file preview (Claude artifact): the last few days embedded.
    os.makedirs(OUT, exist_ok=True)
    pdays = days[-a.preview_days:]
    since = (_dt.date.today() - _dt.timedelta(days=400)).isoformat()
    congress = load_congress(con, since)
    ctx_stats = add_context(con, congress["trades"])
    congress["ctx"] = {**ctx_stats, "late_days": LATE_DAYS,
                       "window": [WINDOW_BEFORE, WINDOW_AFTER]}
    executive = load_executive(con)
    tag_types(con, congress["trades"])
    tag_types(con, executive["trades"])
    congress["holdings"] = load_holdings(con)
    signals = cross_signals(trades, holders, congress["trades"], days[-1])
    donations = load_donations(con)
    network = build_network(trades, holders, congress["trades"] + executive["trades"], donations,
                            companies=insider_companies(con, {t["pkey"] for t in trades} | {d["owner_key"] for d in donations}))
    try:
        import rules
        rule_study = rules.study(con)
        p = (rule_study or {}).get("policy")
        if p:
            print(f"Rules and bills: {p['obs']} observations, {len(p['groups'])} patterns, held up: {p['held']}, "
                  f"by chance: {(p.get('chance') or {}).get('held')}")
    except Exception as e:  # the Rules tab is extra: never let it stop the report
        print(f"Rules study skipped: {e}")
        rule_study = None
    try:
        import performance
        perf = performance.build(con)
    except Exception as e:  # the Returns tab is extra: never let it stop the report
        print(f"Returns skipped: {e}")
        perf = None
    preview = {"days": pdays, "generated": generated, "byDay": {d: by_day[d] for d in pdays},
               "names": name_index([t for t in trades if t["filed"] in pdays], [h for h in holders if h["filed"] in pdays]),
               "congress": congress, "executive": executive, "signals": signals, "network": network, "rules": rule_study}
    blob = json.dumps(preview, separators=(",", ":")).replace("</", "<\\/")
    with open(os.path.join(OUT, "insider-alert.html"), "w", encoding="utf-8") as f:
        f.write(tpl.replace("/*__DATA__*/null", blob))

    # 2. Website (GitHub Pages): shell, index.json, one JSON file per day, PWA files.
    site = os.path.join(HERE, "site")
    shutil.rmtree(site, ignore_errors=True)
    os.makedirs(os.path.join(site, "days"))
    static = os.path.join(HERE, "site_static")
    for name in os.listdir(static):
        if name != "head.html":
            shutil.copy(os.path.join(static, name), site)
    head = open(os.path.join(static, "head.html"), encoding="utf-8").read()
    with open(os.path.join(site, "index.html"), "w", encoding="utf-8") as f:
        f.write(head + tpl + "\n</body>\n</html>\n")
    with open(os.path.join(site, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"days": days, "generated": generated, "signals": signals}, f, separators=(",", ":"))
    with open(os.path.join(site, "congress.json"), "w", encoding="utf-8") as f:
        json.dump({**congress, "generated": generated}, f, separators=(",", ":"))
    with open(os.path.join(site, "executive.json"), "w", encoding="utf-8") as f:
        json.dump({**executive, "generated": generated}, f, separators=(",", ":"))
    with open(os.path.join(site, "network.json"), "w", encoding="utf-8") as f:
        json.dump({**network, "generated": generated}, f, separators=(",", ":"))
    if rule_study:
        with open(os.path.join(site, "rules.json"), "w", encoding="utf-8") as f:
            json.dump({**rule_study, "generated": generated}, f, separators=(",", ":"))
    if perf:
        with open(os.path.join(site, "perf-holdings.json"), "w", encoding="utf-8") as f:
            json.dump(perf.pop("holdings"), f, separators=(",", ":"))
        with open(os.path.join(site, "perf.json"), "w", encoding="utf-8") as f:
            json.dump({**perf, "generated": generated}, f, separators=(",", ":"))
        print(f"Returns: {len(perf['investors'])} investors, {perf['tickersPriced']} tickers priced, as of {perf['asOf']}")
    with open(os.path.join(site, "names.json"), "w", encoding="utf-8") as f:
        json.dump(name_index(trades, holders), f, separators=(",", ":"))
    try:
        import macro
        mac = macro.build(con, site)
        if mac:
            print(f"Macro: {mac['lead']['summary']['tests']} lead tests, {mac['lead']['summary']['held']} held up, "
                  f"{mac['edges']} graph edges")
    except Exception as e:  # the Macro tab is extra: never let it stop the report
        print(f"Macro skipped: {e}")
    for d, payload in by_day.items():
        with open(os.path.join(site, "days", f"{d}.json"), "w", encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"))

    # 3. CSV of the latest day.
    latest = days[-1]
    with open(os.path.join(OUT, f"trades-{latest}.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["filed", "trade_date", "ticker", "issuer", "insider", "role", "type",
                    "shares", "avg_price", "value_usd", "shares_after", "10b5_1_plan", "sec_link"])
        for t in sorted(by_day[latest]["trades"], key=lambda t: -t["value"]):
            w.writerow([t["filed"], t["date"], t["ticker"], t["issuer"], t["person"], t["role"],
                        t["type"], t["shares"], t["price"], t["value"], t["after"],
                        "yes" if t["plan"] else "", t["url"]])
    print(f"{len(congress['trades'])} congressional trade rows since {since}; "
          f"{sum(1 for r in congress['trades'] if r.get('flag') == 'timing')} timing flags, "
          f"{sum(1 for r in congress['trades'] if r.get('flag') == 'overlap')} industry overlaps, "
          f"{sum(1 for r in congress['trades'] if r.get('late'))} late filings; {len(signals)} cross-signals; "
          f"network {len(network['nodes'])} nodes, {len(network['links'])} links, {network['overlaps']} overlaps, {network['donations']} donation links")
    by_cls = defaultdict(int)
    for r in congress["trades"] + executive["trades"]:
        by_cls[r.get("cls") or "paper"] += 1
    print("Officials' trades by investment type: " + ", ".join(f"{k} {v}" for k, v in sorted(by_cls.items())) +
          f"; {len(congress['holdings'])} yearly crypto/real estate holdings")
    print(f"{len(executive['trades'])} executive-branch trade rows from {len(executive['officials'])} officials; "
          f"{executive.get('requestCount', 0)} transaction reports available only by OGE request")
    print(f"{len(trades)} trades, {len(holders)} ownership filings across {len(days)} days "
          f"({days[0]} to {days[-1]}) -> {site}")


if __name__ == "__main__":
    main()
