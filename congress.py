"""Congressional stock trades (STOCK Act Periodic Transaction Reports).

Senate: efdsearch.senate.gov refuses automated clients (HTTP 403 from its
CDN, tested from both a cloud container and GitHub Actions in Nov 2026),
so only the House is collected for now.

House: the Clerk publishes a yearly index (YEARFD.zip) of every disclosure;
filings of type "P" are PTRs, each a PDF. Electronically filed PDFs have a
text layer we parse; scanned paper filings are kept as links only.

Usage: SEC_USER_AGENT="InsiderAlert you@example.com" python congress.py [--year 2026]
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import re
import sqlite3
import time
import zipfile

from collector import connect, fetch

HOUSE = "https://disclosures-clerk.house.gov/public_disc/"

SCHEMA = """
CREATE TABLE IF NOT EXISTS congress_filings (
    filing_id   TEXT PRIMARY KEY,      -- chamber + doc id
    chamber     TEXT NOT NULL,         -- House / Senate
    member      TEXT NOT NULL,
    state_dst   TEXT,
    filed_date  TEXT NOT NULL,
    url         TEXT NOT NULL,
    parsed      INTEGER NOT NULL,      -- 1 text parsed, 0 scanned/unreadable
    fetched_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS congress_trades (
    filing_id   TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    owner       TEXT,                  -- Self, Spouse, Joint, Dependent
    asset       TEXT,
    ticker      TEXT,
    asset_type  TEXT,                  -- ST stock, OP option, GS govt security...
    tx_type     TEXT,                  -- Buy / Sell / Partial sale / Exchange
    trade_date  TEXT,
    notified    TEXT,
    amount_min  INTEGER,
    amount_max  INTEGER,
    PRIMARY KEY (filing_id, seq)
);
CREATE TABLE IF NOT EXISTS congress_annual (       -- yearly Financial Disclosure reports read
    filing_id   TEXT PRIMARY KEY,
    member      TEXT NOT NULL,
    state_dst   TEXT,
    year        INTEGER NOT NULL,      -- the calendar year the report covers
    filed_date  TEXT NOT NULL,
    url         TEXT NOT NULL,
    rows        INTEGER NOT NULL,      -- -1 = scanned/unreadable
    fetched_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS congress_holdings (     -- Schedule A rows that are crypto or real estate
    filing_id   TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    owner       TEXT,
    asset       TEXT,
    ticker      TEXT,
    asset_type  TEXT,                  -- RP real property, RE REIT, CT crypto...
    location    TEXT,
    value_min   INTEGER,
    value_max   INTEGER,
    income      TEXT,
    PRIMARY KEY (filing_id, seq)
);
CREATE INDEX IF NOT EXISTS ix_cf_date ON congress_filings(filed_date);
CREATE INDEX IF NOT EXISTS ix_ct_ticker ON congress_trades(ticker);
"""

OWNERS = {"SP": "Spouse", "JT": "Joint", "DC": "Dependent", "SELF": "Self"}
TX = {"P": "Buy", "S": "Sell", "S (partial)": "Partial sale", "E": "Exchange"}
ROW = re.compile(r"\s(P|S \(partial\)|S|E)\s+(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\s+"
                 r"(Over \$[\d,]+|\$[\d,]+(?:\s*-\s*(?:\$[\d,]+)?)?)")
META_LINE = re.compile(r"^[A-Z](?:\s+[A-Z])?\s*:\s")   # "F S : New", "S O : Schwab", "D : ..."
FILING_STATUS = re.compile(r"^F\s+S\s*:")
HEADER_BITS = ("ID Owner Asset", "Type Date Gains", "$200?", "Filing ID #")


def iso(mdy: str) -> str | None:
    try:
        m, d, y = (int(x) for x in mdy.split("/"))
        return dt.date(y, m, d).isoformat()
    except (ValueError, AttributeError):
        return None


def money(s: str) -> int | None:
    m = re.search(r"[\d,]+", s or "")
    return int(m.group(0).replace(",", "")) if m else None


def parse_ptr_text(text: str) -> list[dict]:
    """Turn the text of an e-filed House PTR into transactions."""
    text = text.replace("\x00", "")
    start = text.find("$200?")
    end = text.find("* For the complete list")
    if start < 0:
        return []
    body = text[start + 5:end if end > 0 else None].splitlines()
    blocks, cur = [], []
    for line in body:
        line = line.strip()
        if not line or any(h in line for h in HEADER_BITS):
            continue
        if FILING_STATUS.match(line):
            if cur:
                blocks.append(" ".join(cur))
            cur = []
            continue
        if META_LINE.match(line):
            continue
        cur.append(line)
    if cur:
        blocks.append(" ".join(cur))

    out = []
    for i, b in enumerate(blocks):
        m = ROW.search(" " + b)
        if not m:
            continue
        b = " " + b
        tx, tdate, ndate, amt = m.groups()
        rest = (b[:m.start()] + " " + b[m.end():]).strip()
        lo, hi = None, None
        if amt.startswith("Over"):
            lo = money(amt)
        else:
            lo = money(amt)
            nums = re.findall(r"\$[\d,]+", amt)
            if len(nums) > 1:
                hi = money(nums[1])
            elif amt.rstrip().endswith("-"):
                m2 = re.search(r"\$[\d,]+", rest)   # upper bound wrapped onto the next line
                if m2:
                    hi = money(m2.group(0))
                    rest = (rest[:m2.start()] + rest[m2.end():]).strip()
        owner = "Self"
        om = re.match(r"^(SP|JT|DC)\s+", rest)
        if om:
            owner = OWNERS[om.group(1)]
            rest = rest[om.end():]
        tk = re.search(r"\(([A-Z][A-Z0-9.\-]{0,7})\)", rest)
        at = re.search(r"\[([A-Z]{2})\]", rest)
        asset = re.sub(r"\([A-Z][A-Z0-9.\-]{0,7}\)|\[[A-Z]{2}\]", "", rest)
        asset = re.sub(r"\s+-\s+Common Stock|\s+Common Stock", "", asset)
        asset = re.sub(r"\s+", " ", asset).strip(" -")
        out.append({"seq": i, "owner": owner, "asset": asset,
                    "ticker": tk.group(1) if tk else None,
                    "asset_type": at.group(1) if at else None,
                    "tx": TX.get(tx, tx), "trade_date": iso(tdate), "notified": iso(ndate),
                    "lo": lo, "hi": hi})
    return out


# Value brackets on the annual report: the lower bound fixes the upper one.
VALUE_BRACKETS = [1, 1001, 15001, 50001, 100001, 250001, 500001, 1000001, 5000001, 25000001, 50000001]
NOT_HOLDINGS = {"DO", "BA", "IH", "WU", "VA", "VI", "DB", "PE", "FN", "5C", "5P", "4K", "IR", "DS"}
TAG = re.compile(r"\[([A-Z0-9]{2})\]")
INCOME_WORDS = re.compile(r"\b(Capital Gains|Dividends|Interest|Rent(al)?( income)?|Royalties|Tax-Deferred|"
                          r"Partnership income|Distributions?|None|Not Applicable)\b,?", re.I)


def _bracket(lo: int) -> int | None:
    for i, b in enumerate(VALUE_BRACKETS[:-1]):
        if lo == b:
            return VALUE_BRACKETS[i + 1] - 1
    return None


def parse_annual_text(text: str) -> list[dict]:
    """Schedule A (assets) rows of a House annual Financial Disclosure that
    are crypto or real estate, with owner, value range and location."""
    from assets import classify
    text = text.replace("\x00", " ")
    a = re.search(r"S\s+A:\s*A", text)
    end = re.search(r"\nS\s+B:", text)
    if not a:
        return []
    body = text[a.end():end.start() if end else None]
    lines = [l.strip() for l in body.split("\n", 1)[-1].splitlines()]   # skip the rest of the title line
    rows, buf, cur = [], [], None
    for line in lines:
        if not line or line.startswith(("Asset Owner Value", "$1,000?", "Filing ID #", "* For the complete")):
            continue
        meta = re.match(r"^([A-Z])\s*:\s*(.*)", line)
        if meta:
            if cur and meta.group(1) == "L":
                cur["location"] = meta.group(2).strip()
            elif cur and meta.group(1) == "D":
                cur["desc"] = meta.group(2).strip()
            continue
        if cur and not buf and re.fullmatch(r"[\$\d,\s\-]+", line):
            cur["text"] += " " + line          # wrapped upper bounds
            continue
        buf.append(line)
        tag = TAG.search(line)
        if tag:
            cur = {"text": " ".join(buf), "code": tag.group(1), "location": "", "desc": ""}
            rows.append(cur)
            buf = []
    out = []
    for i, r in enumerate(rows):
        t = r["text"]
        tk = re.search(r"\(([A-Z][A-Z0-9.\-]{0,7})\)", t)
        owner = re.search(r"\s(SP|JT|DC)\s", " " + t + " ")
        money = [int(x.replace(",", "")) for x in re.findall(r"\$([\d,]+)", t)]
        lo = hi = None
        over = re.search(r"Over \$([\d,]+)", t)
        if over and (not money or money[0] == int(over.group(1).replace(",", ""))):
            lo = int(over.group(1).replace(",", ""))
        elif money and not re.match(r"^[^$]*\bNone\b", t.split("$")[0] + " "):
            lo, hi = money[0], _bracket(money[0])
        name = TAG.sub("", t)
        name = re.sub(r"Over \$[\d,]+|\$[\d,]+\s*-?", " ", name)
        name = INCOME_WORDS.sub(" ", name)
        name = re.sub(r"(^|\s)(SP|JT|DC)(\s|$)", " ", name)
        if "⇒" in name:
            name = name.split("⇒")[-1]
        name = re.sub(r"\s+", " ", name).strip(" -,")
        name = re.sub(r"^(income|type\(s\))\s+", "", name, flags=re.I)
        if r["code"] in NOT_HOLDINGS:
            continue
        cls, kind = classify(name, tk.group(1) if tk else "", r["code"])
        if cls not in ("crypto", "realestate"):
            continue
        out.append({"seq": i, "owner": OWNERS.get(owner.group(1)) if owner else "Self", "asset": name,
                    "ticker": tk.group(1) if tk else None, "asset_type": r["code"], "location": r["location"],
                    "lo": lo, "hi": hi, "income": "Rent" if re.search(r"\bRent", t) else ""})
    return out


def collect_annual(con, budget: int = 600) -> int:
    """Latest yearly Financial Disclosure for each current House member, for
    the crypto and real estate they hold. Annual reports cover the prior
    calendar year and are due each May, so last year's index has most of them."""
    this = dt.date.today().year
    have = {r[0] for r in con.execute("SELECT filing_id FROM congress_annual")}
    todo, seen = [], set()
    for year in (this - 1, this - 2):
        idx = [r for r in house_index(year, "O")]
        for r in sorted(idx, key=lambda r: r["filed"] or "", reverse=True):
            key = (r["member"], (r["state"] or "")[:2])
            if key in seen:
                continue
            seen.add(key)
            if f"A{r['doc']}" not in have:
                todo.append(r)
    todo = todo[:budget]
    print(f"House annual reports: {len(todo)} to read", flush=True)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    for n, r in enumerate(todo, 1):
        url = f"{HOUSE}financial-pdfs/{r['year']}/{r['doc']}.pdf"
        try:
            raw = fetch(url)
            text = pdf_text(raw) if raw else ""
        except Exception as e:
            print("  skip", r["doc"], e)
            continue
        rows = parse_annual_text(text) if "Asset Owner" in text else None
        fid = f"A{r['doc']}"
        con.execute("INSERT OR REPLACE INTO congress_annual VALUES (?,?,?,?,?,?,?,?)",
                    (fid, r["member"], r["state"], r["year"], r["filed"], url,
                     -1 if rows is None else len(rows), now))
        con.execute("DELETE FROM congress_holdings WHERE filing_id = ?", (fid,))
        con.executemany("INSERT INTO congress_holdings VALUES (?,?,?,?,?,?,?,?,?,?)",
                        [(fid, h["seq"], h["owner"], h["asset"], h["ticker"], h["asset_type"], h["location"],
                          h["lo"], h["hi"], h["income"]) for h in rows or []])
        if n % 50 == 0:
            con.commit()
            print(f"  {n}/{len(todo)}", flush=True)
    con.commit()
    return len(todo)


def pdf_text(raw: bytes) -> str:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)


def house_index(year: int, kind: str = "P") -> list[dict]:
    raw = fetch(f"{HOUSE}financial-pdfs/{year}FD.zip")
    if not raw:
        return []
    z = zipfile.ZipFile(io.BytesIO(raw))
    xml = z.read(f"{year}FD.xml").decode("utf-8-sig")
    rows = []
    for m in re.findall(r"<Member>(.*?)</Member>", xml, re.S):
        g = lambda t: (re.search(f"<{t}>(.*?)</{t}>", m) or [None, ""])[1].strip()
        if g("FilingType") != kind:
            continue
        first = re.sub(r"\b(Mr|Mrs|Ms|Dr|Hon)\.?(\s|$)", " ", g("First"))
        name = re.sub(r"\s+", " ", " ".join(x for x in (first, g("Last"), g("Suffix")) if x)).strip()
        rows.append({"doc": g("DocID"), "member": name, "state": g("StateDst"),
                     "filed": iso(g("FilingDate")), "year": year})
    return rows


def collect_house(con, year: int, since: str | None = None, deadline: float | None = None) -> int:
    have = {r[0] for r in con.execute("SELECT filing_id FROM congress_filings WHERE chamber='House'")}
    todo = [r for r in house_index(year)
            if f"H{r['doc']}" not in have and r["filed"] and (not since or r["filed"] >= since)]
    print(f"House {year}: {len(todo)} new PTRs", flush=True)
    n = 0
    for r in todo:
        if deadline and time.time() > deadline:
            print(f"  time budget reached; {len(todo) - n} left for the next run", flush=True)
            break
        url = f"{HOUSE}ptr-pdfs/{year}/{r['doc']}.pdf"
        try:
            raw = fetch(url)
        except Exception as e:  # keep going past one bad file
            print("  skip", r["doc"], e)
            continue
        if not raw:
            continue
        try:
            trades = parse_ptr_text(pdf_text(raw))
        except Exception:
            trades = []
        fid = f"H{r['doc']}"
        con.execute("INSERT OR REPLACE INTO congress_filings VALUES (?,?,?,?,?,?,?,?)",
                    (fid, "House", r["member"], r["state"], r["filed"], url, 1 if trades else 0,
                     dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")))
        for t in trades:
            con.execute("INSERT OR REPLACE INTO congress_trades VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (fid, t["seq"], t["owner"], t["asset"], t["ticker"], t["asset_type"],
                         t["tx"], t["trade_date"], t["notified"], t["lo"], t["hi"]))
        n += 1
        if n % 50 == 0:
            con.commit()
            print(f"  {n}/{len(todo)}", flush=True)
    con.commit()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, default=dt.date.today().year)
    ap.add_argument("--since", help="only filings on or after YYYY-MM-DD")
    ap.add_argument("--history-from", type=int, metavar="YEAR",
                    help="also backfill every House PTR filed from this year on (for multi-year returns)")
    ap.add_argument("--history-budget", type=float, default=2400,
                    help="seconds a run may spend on that backfill; the rest waits for the next run")
    ap.add_argument("--annual-budget", type=int, default=600, help="max annual reports to read this run")
    ap.add_argument("--no-annual", action="store_true", help="skip yearly crypto/real estate holdings")
    a = ap.parse_args()
    con = connect()
    con.executescript(SCHEMA)
    collect_house(con, a.year, a.since)
    # Keep about 13 months of history: last year's filings back to that point.
    floor = (dt.date.today() - dt.timedelta(days=400)).isoformat()
    collect_house(con, a.year - 1, max(a.since or floor, floor))
    if a.history_from:
        # Older years for the Returns tab; filings already read are skipped, so
        # a long backfill spreads over several runs and then costs nothing.
        deadline = time.time() + a.history_budget
        for y in range(a.year - 1, a.history_from - 1, -1):
            if time.time() > deadline:
                break
            try:
                collect_house(con, y, deadline=deadline)
            except Exception as e:  # history is extra: never let it stop the daily run
                print(f"House {y} backfill stopped: {e}")
    if not a.no_annual:
        try:
            collect_annual(con, a.annual_budget)
        except Exception as e:  # holdings are extra context: keep the trades
            print("Annual reports skipped:", e)


if __name__ == "__main__":
    main()
